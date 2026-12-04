#!/usr/bin/env python3
"""Archive one public WeChat article without account credentials."""
from __future__ import annotations

import argparse
import hashlib
import html
import io
import json
import re
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from bs4 import BeautifulSoup
from markdownify import markdownify
from PIL import Image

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


def image_ext(data):
    try:
        with Image.open(io.BytesIO(data)) as im:
            fmt = im.format
            im.verify()
        return {"JPEG": ".jpg", "PNG": ".png", "GIF": ".gif", "WEBP": ".webp", "AVIF": ".avif"}[fmt]
    except Exception:
        raise ArchiveError("响应不是支持的有效图片（JPEG/PNG/GIF/WebP/AVIF）") from None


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
            raise ArchiveError("本地图片超过 40 MiB")
        return path.read_bytes()
    raise ArchiveError("图片地址缺失或不支持；请保存完整网页及资源文件夹")


def archive(source, url, output_root, *, local_html=None, fetcher=fetch):
    url = article_url(url)
    soup, body, meta = parse_article(source)
    output_root = Path(output_root).expanduser()
    output_root.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    slug = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", meta["title"])[:70].strip(" .") or "article"
    dest = Path(tempfile.mkdtemp(prefix=f"{stamp}-{slug}-", dir=output_root))
    (dest / "assets").mkdir()
    warnings, records = [], []
    image_cache = {}
    # This is evidence only, never an executable HTML preview.
    (dest / "source.html.txt").write_text(source, encoding="utf-8")
    for node in body.select("script, style, noscript, form, input, button, object, embed"):
        node.decompose()
    # Markdown cannot express CSS background images: place them at their DOM position.
    for node in list(body.select("[style]")):
        for src in re.findall(r'url\(\s*[\"\x27]?([^\)\"\x27]+)[\"\x27]?\s*\)', node.get("style", "")):
            image = soup.new_tag("img", src=src, alt="背景图")
            node.insert(0, image)
            warnings.append("CSS 背景图按所在位置转换为普通图片")
    images = list(body.find_all("img"))
    for node in images:
        # Chrome's saved local resource should win over the original lazy URL.
        src_attr = node.get("src", "")
        local_src = local_html and src_attr and not urllib.parse.urlsplit(src_attr).scheme and not src_attr.startswith("//")
        src = src_attr if local_src else (node.get("data-src") or src_attr)
        record = {"source": src if not src.startswith("data:") else "embedded-image", "status": "failed"}
        try:
            if src in image_cache:
                rel = image_cache[src]
            else:
                data = get_image(src, local_html, fetcher)
                ext = image_ext(data)
                rel = "assets/" + hashlib.sha256(data).hexdigest()[:24] + ext
                (dest / rel).write_bytes(data)
                image_cache[src] = rel
            record.update(status="saved", path=rel)
            node.attrs = {"src": rel, "alt": node.get("alt", "")}
        except (ArchiveError, OSError, ValueError) as exc:
            record["error"] = str(exc)
            replacement = soup.new_tag("p")
            replacement.string = f"[图片未归档：{node.get('alt') or '正文图片'}；详见 manifest.json]"
            node.replace_with(replacement)
        records.append(record)
    media = list(body.select("iframe, video, audio, mpvoice, mpvideo, mp-common-mpaudio, mp-common-videosnap, svg"))
    for node in media:
        if node.parent is None:
            continue
        info = {"kind": node.name, "src": node.get("src") or node.get("data-src", ""), "status": "not_archived"}
        records.append(info)
        placeholder = soup.new_tag("p")
        placeholder.string = f"[{node.name} 嵌入内容未归档；请查看原文]"
        node.replace_with(placeholder)
    for node in body.find_all(True):
        # Output is a semantic reading copy, without upstream scripts or CSS dependencies.
        node.attrs = {k: v for k, v in node.attrs.items() if k in {"src", "alt", "href", "colspan", "rowspan"}}
        if node.name == "a":
            target = urllib.parse.urljoin(url, node.get("href", ""))
            if urllib.parse.urlsplit(target).scheme in {"http", "https", "mailto"}:
                node["href"] = target
            else:
                node.attrs.pop("href", None)
    body.attrs = {}
    md = markdownify(str(body), heading_style="ATX", bullets="-", keep_inline_images_in=["p", "td", "th", "a", "span", "div", "section"])
    if any(node.get("colspan") or node.get("rowspan") for node in body.find_all(["td", "th"])):
        warnings.append("合并单元格在 Markdown 中可能简化；请查看 HTML 表格")
    meta.update(source_url=url, captured_at=datetime.now(timezone.utc).isoformat(),
                fetch_mode="saved_html" if local_html else "direct_http")
    frontmatter = "---\n" + "\n".join(f"{k}: {json.dumps(v, ensure_ascii=False)}" for k, v in meta.items()) + "\n---\n\n"
    (dest / "article.md").write_text(frontmatter + "# " + meta["title"] + "\n\n" + md.strip() + "\n", encoding="utf-8")
    page = '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
    page += '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; img-src \'self\'; style-src \'unsafe-inline\'">'
    page += "<title>" + html.escape(meta["title"]) + "</title><style>body{max-width:800px;margin:40px auto;padding:0 20px;font:18px/1.8 system-ui}img{max-width:100%;height:auto}pre{overflow:auto}table{border-collapse:collapse}td,th{border:1px solid #aaa;padding:6px}blockquote{border-left:3px solid #aaa;padding-left:16px}</style>"
    page += "<h1>" + html.escape(meta["title"]) + '</h1><p><a href="' + html.escape(url, quote=True) + '">原文</a></p>' + str(body) + "</html>"
    (dest / "article.html").write_text(page, encoding="utf-8")
    saved = sum(r["status"] == "saved" for r in records)
    missing = sum(r["status"] == "failed" for r in records)
    embedded = sum(r["status"] == "not_archived" for r in records)
    report = {**meta, "status": "partial" if missing or embedded else "complete", "image_occurrences": len(images),
              "images_saved": saved, "images_failed": missing, "unique_image_files": len(list((dest / "assets").iterdir())),
              "unsupported_embeds": embedded, "warnings": sorted(set(warnings)), "resources": records,
              "scope": "complete means detected body images saved; not pixel-perfect layout or proof of all upstream content"}
    (dest / "manifest.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return dest, report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url", nargs="?", help="微信公众号长链或短链")
    parser.add_argument("--ima-title", help="ima 知识库里的完整文章标题")
    parser.add_argument("--ima-kb", help="指定 ima 知识库的完整名称")
    parser.add_argument("--html", type=Path, help="Chrome 保存的完整网页 HTML；资源文件夹留在同级")
    parser.add_argument("--output", type=Path, required=True,
                        help="调用者指定的输出目录；不自动选择知识库或永久存储位置")
    args = parser.parse_args()
    if bool(args.url) == bool(args.ima_title):
        parser.error("请提供文章链接或 --ima-title，两者选一")
    if args.ima_kb and not args.ima_title:
        parser.error("--ima-kb 只能和 --ima-title 一起使用")
    if args.html and args.ima_title:
        parser.error("导入 HTML 时请提供原始文章链接")
    try:
        url = article_url(ima_article_url(args.ima_title, args.ima_kb) if args.ima_title else args.url)
        if not args.html and urllib.parse.urlsplit(url).path == "/s":
            url = to_short_link(url)
        source = args.html.read_text(encoding="utf-8-sig") if args.html else fetch(url).decode("utf-8-sig", errors="replace")
        dest, report = archive(source, url, args.output, local_html=args.html, fetcher=fetch)
        print(json.dumps({"output": str(dest.resolve()), "status": report["status"],
                          "source_url": report["source_url"],
                          "images_saved": report["images_saved"], "images_failed": report["images_failed"],
                          "unsupported_embeds": report["unsupported_embeds"], "warnings": report["warnings"]},
                         ensure_ascii=False))
        return 0 if report["status"] == "complete" else 2
    except (ArchiveError, OSError, ValueError) as exc:
        print(json.dumps({"status": "failed", "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
