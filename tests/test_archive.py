import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from PIL import Image
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from archive_article import ArchiveError, archive, article_url, get_image, main, parse_article

URL = "https://mp.weixin.qq.com/s/example"
LONG = "https://mp.weixin.qq.com/s?__biz=biz%3D%3D&mid=42&idx=1&sn=signature"
IMG = "https://mmbiz.qpic.cn/mmbiz_png/example/0?wx_fmt=png"


def png():
    buffer = io.BytesIO()
    Image.new("RGB", (8, 8), "red").save(buffer, format="PNG")
    return buffer.getvalue()


def page(body):
    return '<html><h1 id="activity-name">测试文章</h1><span id="js_name">测试号</span><div id="js_content">' + body + '</div></html>'


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)

    def test_lazy_images_preserve_order_and_deduplicate(self):
        calls = []
        def fetch(url):
            calls.append(url)
            return png()
        source = page(f'<p>开始</p><p><img data-src="{IMG}" src="data:placeholder"></p><p>中间</p><img data-src="{IMG}"><p>结束</p>')
        dest, report = archive(source, URL, self.root, fetcher=fetch)
        md = (dest / "article.md").read_text()
        self.assertEqual((report["images_saved"], report["unique_image_files"]), (2, 1))
        self.assertEqual(len(calls), 1)
        self.assertEqual(md.count("assets/"), 2)
        self.assertLess(md.index("开始"), md.index("assets/"))
        self.assertLess(md.index("assets/"), md.index("中间"))
        self.assertLess(md.rindex("assets/"), md.index("结束"))
        self.assertEqual(report["status"], "complete")

    def test_verification_and_empty_pages_rejected(self):
        for source in ('<h1>环境异常，请验证</h1>', page(""), '<div id="js_content">假正文</div>'):
            with self.assertRaises(ArchiveError):
                archive(source, URL, self.root)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_invalid_image_is_partial_and_not_saved(self):
        dest, report = archive(page(f'<img src="{IMG}">'), URL, self.root, fetcher=lambda _: b'<html>denied</html>')
        self.assertEqual(report["status"], "partial")
        self.assertEqual(report["images_failed"], 1)
        self.assertEqual(list((dest / "assets").iterdir()), [])
        self.assertIn("图片未归档", (dest / "article.md").read_text())

    def test_saved_chrome_image_preferred(self):
        image_dir = self.root / "article_files"
        image_dir.mkdir()
        (image_dir / "image.png").write_bytes(png())
        source = page(f'<img src="article_files/image.png" data-src="{IMG}">')
        local = self.root / "saved.html"
        local.write_text(source)
        def no_network(_):
            self.fail("Saved image must not require network")
        dest, report = archive(source, URL, self.root / "out", local_html=local, fetcher=no_network)
        self.assertEqual(report["images_saved"], 1)
        self.assertEqual(report["fetch_mode"], "saved_html")

    def test_embeds_and_background_image_reported(self):
        source = page(f'<section style="background-image:url({IMG})">背景文字</section><iframe src="https://example.com"></iframe>')
        dest, report = archive(source, URL, self.root, fetcher=lambda _: png())
        self.assertEqual(report["images_saved"], 1)
        self.assertEqual(report["unsupported_embeds"], 1)
        self.assertEqual(report["status"], "partial")
        self.assertIn("iframe 嵌入内容未归档", (dest / "article.md").read_text())

    def test_html_is_inert_and_preserves_table(self):
        source = page('<script>alert(1)</script><p onclick="evil()">文字<a href="javascript:evil()">链接</a></p><table><tr><th>A</th></tr><tr><td>B</td></tr></table>')
        dest, report = archive(source, URL, self.root)
        preview = (dest / "article.html").read_text()
        self.assertNotIn("evil", preview)
        self.assertNotIn("<script", preview)
        self.assertIn("<table>", preview)
        self.assertIn("| A |", (dest / "article.md").read_text())

    def test_repeated_runs_preserve_previous_archive(self):
        first, _ = archive(page("正文"), URL, self.root)
        second, _ = archive(page("正文"), URL, self.root)
        self.assertNotEqual(first, second)
        self.assertTrue((first / "article.md").exists())

    def test_url_credentials_removed_and_invalid_hosts_rejected(self):
        self.assertEqual(article_url("https://mp.weixin.qq.com/s?__biz=x&mid=1&idx=1&sn=z&key=secret&pass_ticket=secret#rd"),
                         "https://mp.weixin.qq.com/s?__biz=x&mid=1&idx=1&sn=z")
        for url in ("https://evil.com/s/x", "https://mp.weixin.qq.com.evil.com/s/x", "https://mp.weixin.qq.com/"):
            with self.assertRaises(ArchiveError):
                article_url(url)

    def test_local_path_escape_rejected(self):
        with self.assertRaises(ArchiveError):
            get_image("../private.png", self.root / "saved.html", lambda _: png())

    def test_missing_output_stops_before_fetch_or_write(self):
        with patch.object(sys, "argv", ["archive_article.py", URL]), \
                patch("archive_article.fetch") as fetch_mock, \
                patch("archive_article.archive") as archive_mock, \
                redirect_stderr(io.StringIO()) as error:
            with self.assertRaises(SystemExit) as result:
                main()
        self.assertEqual(result.exception.code, 2)
        self.assertIn("--output", error.getvalue())
        fetch_mock.assert_not_called()
        archive_mock.assert_not_called()

    def test_ima_title_resolves_once_and_reports_partial_archive(self):
        ima_responses = [
            {"info_list": [{"kb_id": "personal", "base_type": "个人知识库"}]},
            {"info_list": [{"media_id": "article", "title": "测试文章"}]},
            {"media_type": 6, "url_info": {"url": LONG + "&poc_token=private"}},
        ]
        conversion = {"outputs": [{"data": {"long_url": LONG, "short_url": URL}}]}
        output = io.StringIO()
        with patch.object(sys, "argv", ["archive_article.py", "--ima-title", "测试文章", "--output", str(self.root)]), \
                patch("resolve_article.ima_request", side_effect=ima_responses) as ima, \
                patch("resolve_article.sandbase_request", return_value=conversion) as sandbase, \
                patch("archive_article.fetch", side_effect=[page(f'正文<img src="{IMG}"><iframe></iframe>').encode(), png()]) as fetch, \
                redirect_stdout(output):
            self.assertEqual(main(), 2)
        self.assertEqual([call.args[0] for call in ima.call_args_list],
                         ["search_knowledge_base", "search_knowledge", "get_media_info"])
        sandbase.assert_called_once_with(LONG)
        self.assertEqual(fetch.call_args_list[0].args, (URL,))
        result = json.loads(output.getvalue())
        self.assertEqual((result["source_url"], result["images_saved"], result["unsupported_embeds"]), (URL, 1, 1))
        self.assertIn("正文", (Path(result["output"]) / "article.md").read_text())

    def test_mismatched_conversion_stops_before_fetch(self):
        conversion = {"outputs": [{"data": {"long_url": LONG.replace("mid=42", "mid=99"), "short_url": URL}}]}
        with patch.object(sys, "argv", ["archive_article.py", LONG, "--output", str(self.root)]), \
                patch("resolve_article.sandbase_request", return_value=conversion) as sandbase, \
                patch("archive_article.fetch") as fetch, redirect_stderr(io.StringIO()) as error:
            self.assertEqual(main(), 1)
        self.assertIn("文章标识", error.getvalue())
        sandbase.assert_called_once_with(LONG)
        fetch.assert_not_called()
        self.assertEqual(list(self.root.iterdir()), [])

    def test_ambiguous_title_stops_before_conversion(self):
        ima_responses = [
            {"info_list": [{"kb_id": "personal", "base_type": "个人知识库"}]},
            {"info_list": [{"media_id": "first", "title": "同名文章"},
                           {"media_id": "second", "title": "同名文章"}]},
        ]
        with patch.object(sys, "argv", ["archive_article.py", "--ima-title", "同名文章", "--output", str(self.root)]), \
                patch("resolve_article.ima_request", side_effect=ima_responses) as ima, \
                patch("resolve_article.sandbase_request") as sandbase, redirect_stderr(io.StringIO()) as error:
            self.assertEqual(main(), 1)
        self.assertIn("多篇同名资料", error.getvalue())
        self.assertEqual(ima.call_count, 2)
        sandbase.assert_not_called()

    def test_saved_long_link_does_not_require_sandbase(self):
        html_file = self.root / "saved.html"
        html_file.write_text(page("保存的正文"))
        with patch.object(sys, "argv", ["archive_article.py", LONG, "--html", str(html_file), "--output", str(self.root)]), \
                patch("resolve_article.sandbase_request") as sandbase, redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(), 0)
        sandbase.assert_not_called()
        self.assertEqual(json.loads(output.getvalue())["source_url"], LONG)

    def test_gif_bytes_preserved(self):
        buf = io.BytesIO()
        Image.new("RGB", (8, 8), "red").save(buf, format="GIF", save_all=True,
                                               append_images=[Image.new("RGB", (8, 8), "blue")], duration=100, loop=0)
        data = buf.getvalue()
        dest, report = archive(page(f'<img src="{IMG}">'), URL, self.root, fetcher=lambda _: data)
        self.assertEqual((dest / report["resources"][0]["path"]).read_bytes(), data)


if __name__ == "__main__":
    unittest.main()
