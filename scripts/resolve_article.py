"""Resolve an ima article title or a WeChat long link to a public short link."""
from __future__ import annotations

import getpass
import json
import os
import re
import subprocess
import sys
import unicodedata
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


ARTICLE_FIELDS = ("__biz", "mid", "idx", "sn")
SANDBASE_URL = "https://api.sandbase.ai/v1/api/wechat-mp/convert-article-link"


class ResolveError(ValueError):
    pass


def ima_request(operation, body):
    codex_home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    if os.environ.get("IMA_SKILL_DIR"):
        runner = Path(os.environ["IMA_SKILL_DIR"]).expanduser() / "ima_api.cjs"
    else:
        runner = codex_home / "skills" / "ima-skill" / "ima_api.cjs"
    if not runner.is_file():
        raise ResolveError("未找到 ima 官方 Skill。请安装 ima-skill 或设置 IMA_SKILL_DIR。")
    try:
        process = subprocess.run(
            ["node", str(runner), "openapi/wiki/v1/" + operation,
             json.dumps(body, ensure_ascii=False), '{"baseUrl":"https://ima.qq.com"}'],
            capture_output=True, text=True, encoding="utf-8", timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise ResolveError("ima 官方 Skill 无法运行。请检查 Node.js 和网络。") from None
    if process.returncode:
        try:
            code = json.loads(process.stderr).get("code")
        except ValueError:
            code = None
        if code == -200:
            raise ResolveError("ima 官方 Skill 提示需要更新，请更新后再试。")
        raise ResolveError("ima 官方 Skill 调用失败，请检查凭证和网络。")
    try:
        result = json.loads(process.stdout)
    except ValueError:
        raise ResolveError("ima OpenAPI 未返回有效 JSON。") from None
    if not isinstance(result, dict):
        raise ResolveError("ima OpenAPI 返回了无法识别的响应。")
    if result.get("code") != 0:
        raise ResolveError(f"ima OpenAPI {operation} 失败（错误码 {result.get('code')}）。")
    if not isinstance(result.get("data"), dict):
        raise ResolveError(f"ima OpenAPI {operation} 未返回数据。")
    return result["data"]


def ima_results(operation, **body):
    cursors = {""}
    cursor = ""
    while True:
        page = ima_request(operation, {**body, "cursor": cursor})
        yield from page.get("info_list") or []
        cursor = page.get("next_cursor")
        if page.get("is_end") is not False:
            return
        if not cursor or cursor in cursors:
            raise ResolveError("ima 返回了无效的分页游标，无法确认搜索结果完整。")
        cursors.add(cursor)


def title_key(value):
    return "".join(unicodedata.normalize("NFKC", value).split()).casefold()


def ima_article_url(title, knowledge_base=None):
    title = title.strip()
    if not title:
        raise ResolveError("请提供 ima 中的文章标题。")
    bases = list(ima_results("search_knowledge_base", query="", limit=20))
    if knowledge_base:
        bases = [base for base in bases
                 if title_key(base.get("kb_name") or base.get("name") or "") == title_key(knowledge_base)]
        if len(bases) != 1:
            raise ResolveError("指定的 ima 知识库不存在或名称不唯一。")
    personal = [base for base in bases if base.get("base_type") == "个人知识库"]
    other = [base for base in bases if base not in personal]
    for group in (personal, other):
        matches = {}
        for base in group:
            base_id = base.get("kb_id") or base.get("id")
            if not base_id:
                raise ResolveError("ima 知识库列表缺少知识库 ID。")
            for item in ima_results("search_knowledge", query=title[:30], knowledge_base_id=base_id):
                if (item.get("media_id") and title_key(item.get("title") or "") == title_key(title)
                        and item.get("media_type") in {None, 6, "6"}):
                    matches[item["media_id"]] = base.get("kb_name") or base.get("name") or "未命名知识库"
        if len(matches) > 1:
            names = "、".join(dict.fromkeys(matches.values()))
            raise ResolveError(f"找到多篇同名资料（{names}）。请指定知识库或提供文章链接。")
        if matches:
            data = ima_request("get_media_info", {"media_id": next(iter(matches))})
            url = (data.get("url_info") or {}).get("url")
            if str(data.get("media_type")) != "6" or not url:
                raise ResolveError("ima 中的命中项没有返回可用的公众号文章链接。")
            return url
    raise ResolveError("ima 知识库里没有找到标题完全匹配的公众号文章。")


def sandbase_key():
    key = os.environ.get("SANDBASE_API_KEY", "").strip()
    if key:
        return key
    if sys.platform == "darwin":
        try:
            result = subprocess.run(
                ["/usr/bin/security", "find-generic-password", "-a", getpass.getuser(), "-s", "SandBase", "-w"],
                capture_output=True, text=True, timeout=90,
            )
            if result.returncode == 0 and result.stdout.strip():
                return result.stdout.strip()
        except subprocess.TimeoutExpired:
            raise ResolveError("等待 macOS 钥匙串授权超时。") from None
    raise ResolveError("缺少 SandBase API Key，请检查 SANDBASE_API_KEY 或 macOS 钥匙串中的 SandBase 项目。")


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def sandbase_request(link):
    request = Request(SANDBASE_URL, method="POST", data=json.dumps({"link": link}).encode(),
                      headers={"Authorization": "Bearer " + sandbase_key(), "Content-Type": "application/json"})
    try:
        with build_opener(NoRedirect()).open(request, timeout=45) as response:
            return json.loads(response.read(1024 * 1024))
    except HTTPError as error:
        raise ResolveError(f"SandBase 转换失败（HTTP {error.code}）。") from None
    except (URLError, TimeoutError, ValueError):
        raise ResolveError("SandBase 请求失败或响应无效，未自动重试。") from None


def to_short_link(long_url):
    parsed = urlsplit(long_url)
    fields = parse_qs(parsed.query)
    if parsed.hostname != "mp.weixin.qq.com" or parsed.path != "/s" or any(
        len(fields.get(key, [])) != 1 for key in ARTICLE_FIELDS
    ):
        raise ResolveError("微信长链需要完整且唯一的 __biz、mid、idx、sn 参数。")
    clean = urlunsplit(("https", "mp.weixin.qq.com", "/s",
                        urlencode({key: fields[key][0] for key in ARTICLE_FIELDS}), ""))
    result = sandbase_request(clean)
    try:
        data = result.get("data") or result
        if "outputs" in data:
            data = data["outputs"][0]["data"]
        if isinstance(data, str):
            data = json.loads(data)
        returned = urlsplit(data["long_url"])
        short = urlsplit(data["short_url"])
    except (AttributeError, IndexError, KeyError, TypeError, ValueError):
        raise ResolveError("SandBase 未返回有效的微信长链和短链。") from None
    returned_fields = parse_qs(returned.query)
    if returned.hostname != "mp.weixin.qq.com" or returned.path != "/s" or any(
        returned_fields.get(key) != fields[key] for key in ARTICLE_FIELDS[:3]
    ):
        raise ResolveError("SandBase 返回的文章标识与输入长链不一致。")
    if (short.scheme not in {"http", "https"} or short.netloc != "mp.weixin.qq.com"
            or not re.fullmatch(r"/s/[A-Za-z0-9_-]+/?", short.path)):
        raise ResolveError("SandBase 未返回 mp.weixin.qq.com/s/ 格式的有效短链。")
    return urlunsplit(("https", "mp.weixin.qq.com", short.path.rstrip("/"), "", ""))
