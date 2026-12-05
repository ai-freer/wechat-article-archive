#!/usr/bin/env python3
"""Archive one public WeChat article without account credentials."""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import re
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from bs4 import BeautifulSoup
from markdownify import MarkdownConverter
from PIL import Image

from media_assets import AUDIO_EXTENSIONS, VIDEO_EXTENSIONS, media_extension, prepare_image
from resolve_article import ima_article_url, to_short_link

MAX_BYTES = 40 * 1024 * 1024
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36"


class ArchiveError(Exception):
    pass


def article_url(value):
    parsed = urllib.parse.urlsplit(html.unescape(value.strip()))
    if parsed.scheme not in {"http", "https"} or parsed.hostname != "mp.weixin.qq.com":
        raise ArchiveError("需要 mp.weixin.qq.com 的单篇文章链接")
    if parsed.username or parsed.password or parsed.port not in {None, 80, 443}:
        raise ArchiveError("文章链接包含不支持的认证信息或端口")
    if parsed.path != "/s" and not parsed.path.startswith("/s/"):
        raise ArchiveError("仅支持 /s 或 /s/... 文章链接")
    # Keep only article identity; discard tracking and session credentials.
    query = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
    query = [(k, v) for k, v in query if k in {"__biz", "mid", "idx", "sn"}]
    return urllib.parse.urlunsplit(("https", "mp.weixin.qq.com", parsed.path,
                                    urllib.parse.urlencode(query), ""))


def public_url(url):
    p = urllib.parse.urlsplit(url)
    host = p.hostname or ""
    if p.scheme != "https" or p.username or p.password or p.port not in {None, 443}:
        raise ArchiveError("不支持的资源协议、认证信息或端口")
    if not any(host == d or host.endswith("." + d) for d in ("qpic.cn", "qlogo.cn", "weixin.qq.com", "wx.qq.com")):
        raise ArchiveError("资源域名不在微信资源白名单内")
    return url


class SafeRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        public_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch(url, timeout=25):
    public_url(url)
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": "https://mp.weixin.qq.com/"})
    try:
        with urllib.request.build_opener(SafeRedirect()).open(req, timeout=timeout) as response:
            data = response.read(MAX_BYTES + 1)
            if len(data) > MAX_BYTES:
                raise ArchiveError("单个文件超过 40 MiB 限制")
            return data
    except urllib.error.HTTPError as exc:
        raise ArchiveError(f"HTTP {exc.code}") from None
    except (urllib.error.URLError, TimeoutError, OSError):
        raise ArchiveError("网络连接失败或超时") from None


def parse_article(source):
    soup = BeautifulSoup(source, "html.parser")
    body = soup.select_one("#js_content")
    title_node = soup.select_one("#activity-name")
    title_meta = soup.select_one('meta[property="og:title"]')
    title = title_node.get_text(" ", strip=True) if title_node else (title_meta.get("content", "") if title_meta else "")
    if body is None or not title.strip() or not (body.get_text(strip=True) or body.find(["img", "video", "iframe", "mpvoice"])):
        raise ArchiveError("未识别到完整文章标题和正文；可能是验证页、删除页或未加载。请用现有 Chrome 打开并保存完整网页后导入")
    def text(selector):
        node = soup.select_one(selector)
        return node.get_text(" ", strip=True) if node else ""
    published = text("#publish_time")
    if not published:
        match = re.search(r'\bvar\s+ct\s*=\s*[\"\x27]?(\d{10})', source)
        if match:
            published = datetime.fromtimestamp(int(match[1]), timezone.utc).isoformat()
    return soup, body, {"title": title.strip(), "account": text("#js_name"),
                        "author": text("#js_author_name"), "published_at": published}


def get_image(src, local_html, fetcher):
    if src.startswith("data:image/"):
        import base64
        header, encoded = src.split(",", 1)
        if ";base64" not in header or len(encoded) > MAX_BYTES * 2:
            raise ArchiveError("不支持或过大的内嵌图片")
        try:
            return base64.b64decode(encoded, validate=True)
        except ValueError:
            raise ArchiveError("内嵌图片编码无效") from None
    return get_resource(src, local_html, fetcher)


def get_resource(src, local_html, fetcher):
    if src.startswith("//"):
        src = "https:" + src
    if src.startswith("http://"):
        src = "https://" + src[7:]
    if urllib.parse.urlsplit(src).scheme in {"http", "https"}:
        public_url(src)
        return fetcher(src)
    if local_html and not urllib.parse.urlsplit(src).scheme:
        base = local_html.resolve().parent
        path = (base / urllib.parse.unquote(src.split("?", 1)[0])).resolve()
        if not path.is_relative_to(base) or not path.is_file():
            raise ArchiveError("本地资源不存在或超出保存网页所在目录")
        if path.stat().st_size > MAX_BYTES:
            raise ArchiveError("本地资源超过 40 MiB")
        return path.read_bytes()
    raise ArchiveError("资源地址缺失或不支持；请保存完整网页及资源文件夹")


@dataclass(frozen=True)
class ArchiveOptions:
    original_images: bool = False
    original_gifs: bool = False
    include_media: bool = False
    backup_originals: bool = False
    keep_html: bool = False
    image_decisions: dict[int, str] = field(default_factory=dict)


class ArticleMarkdown(MarkdownConverter):
    def convert_table(self, el, text, parent_tags):
        if el.find(["th", "td"], attrs={"rowspan": True}) or el.find(["th", "td"], attrs={"colspan": True}):
            # The table is already sanitized. Keep its row/column relationships in Markdown.
            return "\n\n" + str(el) + "\n\n"
        return super().convert_table(el, text, parent_tags)


def safe_source(src):
    if src.startswith("data:"):
        return "embedded-resource"
    try:
        p = urllib.parse.urlsplit(src)
    except ValueError:
        return "invalid-resource"
    if p.username or p.password:
        return p.hostname or ""
    query = urllib.parse.parse_qsl(p.query, keep_blank_values=True)
    allowed = {"wx_fmt", "tp", "format", "__biz", "mid", "idx", "sn"}
    query = [(k, v) for k, v in query if k in allowed]
    return urllib.parse.urlunsplit((p.scheme, p.netloc, p.path, urllib.parse.urlencode(query), ""))


def write_asset(dest, data, ext, *, backup=False):
    checksum = hashlib.sha256(data).hexdigest()
    folder = "original/assets" if backup else "assets"
    path = f"{folder}/{checksum[:24]}{ext}"
    target = dest / path
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.exists():
        target.write_bytes(data)
    return path


def label_at(soup, node, text, *, path=None):
    note = soup.new_tag("span", **{"class": "archive-note"})
    if path is not None:
        link = soup.new_tag("a", href=path)
        link.string = text
        note.append(link)
    else:
        note.string = text
    node.replace_with(note)


AUDIO_TAGS = ("audio", "mpvoice", "mp-common-mpaudio", "qqmusic", "mp-common-qqmusic")
VIDEO_TAGS = ("video", "mpvideo", "mp-common-videosnap")


def embedded_kind(node, src):
    if node.name in AUDIO_TAGS:
        return "audio"
    if node.name in VIDEO_TAGS:
        return "video"
    if node.name != "iframe":
        return None
    try:
        url = urllib.parse.urlsplit(src)
    except ValueError:
        return None
    host = url.hostname or ""
    suffix = Path(url.path).suffix.lower()
    if suffix in AUDIO_EXTENSIONS or "audio_tmpl" in src:
        return "audio"
    if suffix in VIDEO_EXTENSIONS or "video_player_tmpl" in src or "video_iframe" in node.get("class", []) or host in {
        "v.qq.com", "player.bilibili.com", "www.youtube.com", "www.youtube-nocookie.com",
    }:
        return "video"
    return None


def resolve_embeds(soup, body, dest, options, local_html, fetcher):
    records = []
    selector = ", ".join(("iframe", "svg", *AUDIO_TAGS, *VIDEO_TAGS))
    for node in body.select(selector):
        if not any(parent is body for parent in node.parents):
            continue
        child = node.find("source", src=True)
        src = node.get("src") or node.get("data-src") or (child["src"] if child else "")
        kind = embedded_kind(node, src)
        record = {"kind": node.name, "src": safe_source(src), "status": "not_archived"}
        if kind:
            record["media_type"] = kind
        records.append(record)
        if not kind:
            label_at(soup, node, f"[{node.name} 嵌入内容未归档；请查看原文]")
            continue
        name = "音频" if kind == "audio" else "视频"
        if not options.include_media:
            record.update(status="skipped_media", wiki_required=False)
            label_at(soup, node, f"[{name}占位 · 按归档范围跳过；可查看原文]")
            continue
        try:
            if node.name == "iframe" and Path(urllib.parse.urlsplit(src).path).suffix.lower() not in AUDIO_EXTENSIONS | VIDEO_EXTENSIONS:
                raise ArchiveError("播放器未提供可直接读取的音视频文件")
            data = get_resource(src, local_html, fetcher)
            ext = media_extension(data, src, kind)
            if not ext:
                raise ArchiveError("未返回可保存的音视频文件")
            path = write_asset(dest, data, ext)
            record.update(status="saved_media", path=path, sha256=hashlib.sha256(data).hexdigest(), bytes=len(data))
            if options.backup_originals:
                record["original_backup_path"] = write_asset(dest, data, ext, backup=True)
            label_at(soup, node, f"打开{name}原件", path=path)
        except (ArchiveError, OSError, ValueError) as exc:
            record["error"] = str(exc)
            label_at(soup, node, f"[{name}原件未归档；详见 manifest.json]")
    return records


def render_image(soup, node, paths, frames):
    label = node.get("alt", "")
    replacements = []
    for path, frame in zip(paths, frames):
        alt = label if frame is None else f"{label or '动图'} · 关键帧 {frame}"
        replacements.append(soup.new_tag("img", src=path, alt=alt))
    if len(replacements) == 1:
        node.replace_with(replacements[0])
    else:
        container = soup.new_tag("span")
        for image in replacements:
            if container.contents:
                container.append(" ")
            container.append(image)
        node.replace_with(container)


def prepare_image_record(decision, dest, options, cache):
    data = cache.read_bytes()
    ext, frame_count, outputs, method = prepare_image(data, decision, original_images=options.original_images,
                                                      original_gifs=options.original_gifs)
    record = dict(original_sha256=hashlib.sha256(data).hexdigest(), original_bytes=len(data),
                  frame_count=frame_count, transformation=method)
    if options.backup_originals:
        record["original_backup_path"] = write_asset(dest, data, ext, backup=True)
    if decision == "omit":
        return dict(record, status="omitted_image", transformation="omitted", wiki_required=False)
    files = [dict(path=write_asset(dest, blob, out_ext), bytes=len(blob),
                  sha256=hashlib.sha256(blob).hexdigest(), frame_number=frame)
             for out_ext, blob, frame in outputs]
    record.update(status="saved", path=files[0]["path"], files=files)
    if method == "webp-keyframes" and decision != "keyframes":
        record["review_required"] = True
        if decision == "animate":
            record["animation_error"] = "未能生成保留时序的紧凑动图，已输出关键帧"
    return record


def resolve_images(soup, images, dest, options, local_html, fetcher, cache_dir):
    records, downloaded, prepared = [], {}, {}
    for position, node in enumerate(images, 1):
        src_attr = node.get("src", "")
        saved_resource = local_html and src_attr and not re.match(r"(?:[A-Za-z][\w+.-]*:|//)", src_attr)
        src = src_attr if saved_resource else (node.get("data-src") or src_attr)
        decision = options.image_decisions.get(position)
        record = {"position": position, "source": safe_source(src), "status": "failed"}
        records.append(record)
        if decision == "omit" and not options.backup_originals:
            record.update(status="omitted_image", transformation="omitted", wiki_required=False)
            node.decompose()
            continue
        try:
            key = (src, decision)
            if key not in prepared:
                if src not in downloaded:
                    cached = cache_dir / str(position)
                    cached.write_bytes(get_image(src, local_html, fetcher))
                    downloaded[src] = cached
                prepared[key] = prepare_image_record(decision, dest, options, downloaded[src])
            record.update(prepared[key])
            if decision == "omit":
                node.decompose()
            else:
                files = record["files"]
                render_image(soup, node, [f["path"] for f in files], [f["frame_number"] for f in files])
        except (ArchiveError, OSError, ValueError, Image.DecompressionBombError, KeyError) as exc:
            record["error"] = "未能解码或转换图片" if isinstance(exc, (KeyError, OSError)) else str(exc)
            label_at(soup, node, f"[图片未归档：{node.get('alt') or '正文图片'}，详见 manifest.json]")
    return records


def write_preview(dest, title, url, body):
    page = '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
    page += '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; img-src \'self\'; style-src \'unsafe-inline\'">'
    page += "<title>" + html.escape(title) + "</title><style>body{max-width:800px;margin:40px auto;padding:0 20px;font:18px/1.8 system-ui}img{max-width:100%;height:auto}pre{overflow:auto}table{border-collapse:collapse}td,th{border:1px solid #aaa;padding:6px}blockquote{border-left:3px solid #aaa;padding-left:16px}</style>"
    page += "<h1>" + html.escape(title) + '</h1><p><a href="' + html.escape(url, quote=True) + '">原文</a></p>' + str(body) + "</html>"
    (dest / "article.html").write_text(page, encoding="utf-8")


def archive(source, url, output_root, *, local_html=None, fetcher=fetch, options=None):
    options = options or ArchiveOptions()
    url = article_url(url)
    soup, body, meta = parse_article(source)
    output_root = Path(output_root).expanduser()

    for node in body.select("script, style, noscript, form, input, button, object, embed"):
        node.decompose()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    slug = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", meta["title"])[:70].strip(" .") or "article"
    output_root.mkdir(parents=True, exist_ok=True)
    dest = Path(tempfile.mkdtemp(prefix=f"{stamp}-{slug}-", dir=output_root))
    (dest / "assets").mkdir()
    embed_records = resolve_embeds(soup, body, dest, options, local_html, fetcher)
    warnings = []
    for node in list(body.select("[style]")):
        for src in re.findall(r'url\(\s*[\"\x27]?([^\)\"\x27]+)[\"\x27]?\s*\)', node.get("style", "")):
            node.insert(0, soup.new_tag("img", src=src, alt="背景图"))
            warnings.append("CSS 背景图按所在位置转换为普通图片")
    images = list(body.find_all("img"))
    invalid = set(options.image_decisions) - set(range(1, len(images) + 1))
    if invalid:
        raise ArchiveError("图片处理清单有超出正文范围的位置：" + "、".join(map(str, sorted(invalid))))
    with tempfile.TemporaryDirectory(prefix="wechat-article-images-") as directory:
        image_records = resolve_images(soup, images, dest, options, local_html, fetcher, Path(directory))
    records = image_records + embed_records
    local_media_paths = {r["path"] for r in embed_records if r["status"] == "saved_media"}
    for node in body.find_all(True):
        node.attrs = {k: v for k, v in node.attrs.items() if k in {"src", "alt", "href", "colspan", "rowspan"}}
        if node.name == "a" and node.get("href") not in local_media_paths:
            target = urllib.parse.urljoin(url, node.get("href", ""))
            if urllib.parse.urlsplit(target).scheme in {"http", "https", "mailto"}:
                node["href"] = target
            else:
                node.attrs.pop("href", None)
    body.attrs = {}
    md = ArticleMarkdown(heading_style="ATX", bullets="-",
                         keep_inline_images_in=["p", "td", "th", "a", "span", "div", "section"]).convert(str(body))
    meta.update(source_url=url, captured_at=datetime.now(timezone.utc).isoformat(),
                fetch_mode="saved_html" if local_html else "direct_http")
    frontmatter = "---\n" + "\n".join(f"{k}: {json.dumps(v, ensure_ascii=False)}" for k, v in meta.items()) + "\n---\n\n"
    (dest / "article.md").write_text(frontmatter + "# " + meta["title"] + "\n\n" + md.strip() + "\n", encoding="utf-8")
    if options.keep_html:
        write_preview(dest, meta["title"], url, body)
    saved = sum(r["status"] == "saved" for r in image_records)
    missing = sum(r["status"] == "failed" for r in image_records)
    embedded = sum(r["status"] == "not_archived" for r in embed_records)
    unresolved = sum("animation_error" in r for r in image_records)
    reviews = sum(r.get("review_required", False) for r in image_records)
    media_saved = sum(r["status"] == "saved_media" for r in embed_records)
    report = {**meta, "status": "partial" if missing or embedded or unresolved else "complete",
              "image_occurrences": len(images), "images_saved": saved, "images_failed": missing,
              "images_omitted": sum(r["status"] == "omitted_image" for r in image_records),
              "unique_image_files": len({f["path"] for r in image_records for f in r.get("files", [])}),
              "unsupported_embeds": embedded, "media_saved": media_saved,
              "media_skipped": sum(r["status"] == "skipped_media" for r in embed_records),
              "animations_to_review": reviews, "warnings": sorted(set(warnings)), "resources": records,
              "scope": "complete means body images represented within the requested scope; flagged animations may need review"}
    (dest / "manifest.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return dest, report


def load_image_decisions(path):
    if path is None:
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ArchiveError(f"无法读取图片处理清单：{exc}") from None
    if not isinstance(raw, dict) or any(not re.fullmatch(r"[1-9][0-9]*", k) or not isinstance(v, str)
                                        or v not in {"visual", "keyframes", "animate", "omit"} for k, v in raw.items()):
        raise ArchiveError("图片处理清单须为 JSON 对象，键为从 1 起的位置，值为 visual、keyframes、animate 或 omit")
    return {int(k): v for k, v in raw.items()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url", nargs="?", help="微信公众号长链或短链")
    parser.add_argument("--ima-title", help="ima 知识库里的完整文章标题")
    parser.add_argument("--ima-kb", help="指定 ima 知识库的完整名称")
    parser.add_argument("--html", type=Path, help="Chrome 保存的完整网页 HTML；资源文件夹留在同级")
    parser.add_argument("--output", type=Path, required=True,
                        help="调用者指定的输出目录；不自动选择知识库或永久存储位置")
    parser.add_argument("--original-images", action="store_true", help="保留静态原图文件的精确字节")
    parser.add_argument("--original-gifs", action="store_true", help="保留完整原尺寸动图的精确字节")
    parser.add_argument("--include-media", action="store_true", help="尝试归档可直接读取的音视频原件")
    parser.add_argument("--backup-originals", action="store_true", help="在 original/assets 中单独备份源文件")
    parser.add_argument("--keep-html", action="store_true", help="额外保存清理后的离线 HTML 阅读版")
    parser.add_argument("--image-decisions", type=Path, help="按正文位置指定 visual、keyframes、animate 或 omit 的 JSON 清单")
    args = parser.parse_args()
    if bool(args.url) == bool(args.ima_title):
        parser.error("请提供文章链接或 --ima-title，两者选一")
    if args.ima_kb and not args.ima_title:
        parser.error("--ima-kb 只能和 --ima-title 一起使用")
    if args.html and args.ima_title:
        parser.error("导入 HTML 时请提供原始文章链接")
    try:
        options = ArchiveOptions(
            original_images=args.original_images, original_gifs=args.original_gifs, include_media=args.include_media,
            backup_originals=args.backup_originals, keep_html=args.keep_html,
            image_decisions=load_image_decisions(args.image_decisions))
        url = article_url(ima_article_url(args.ima_title, args.ima_kb) if args.ima_title else args.url)
        if not args.html and urllib.parse.urlsplit(url).path == "/s":
            url = to_short_link(url)
        source = args.html.read_text(encoding="utf-8-sig") if args.html else fetch(url).decode("utf-8-sig", errors="replace")
        dest, report = archive(source, url, args.output, local_html=args.html, fetcher=fetch, options=options)
        print(json.dumps({"output": str(dest.resolve()), "status": report["status"],
                          "source_url": report["source_url"],
                          "images_saved": report["images_saved"], "images_failed": report["images_failed"],
                          "unsupported_embeds": report["unsupported_embeds"], "warnings": report["warnings"],
                          "media_saved": report["media_saved"], "media_skipped": report["media_skipped"],
                          "animations_to_review": report["animations_to_review"]},
                         ensure_ascii=False))
        return 0 if report["status"] == "complete" else 2
    except (ArchiveError, OSError, ValueError) as exc:
        print(json.dumps({"status": "failed", "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
