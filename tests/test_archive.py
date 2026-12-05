import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
import wave
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from PIL import Image
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from archive_article import ArchiveError, ArchiveOptions, archive, article_url, get_image, main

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
        asset = dest / report["resources"][0]["path"]
        self.assertEqual(asset.suffix, ".webp")
        with Image.open(asset) as image, Image.open(io.BytesIO(png())) as expected:
            self.assertEqual(image.convert("RGB").tobytes(), expected.convert("RGB").tobytes())
        self.assertFalse((dest / "source.html.txt").exists())
        self.assertFalse((dest / "article.html").exists())

    def test_verification_and_empty_pages_rejected(self):
        for source in ('<h1>环境异常，请验证</h1>', page(""), '<div id="js_content">假正文</div>'):
            with self.assertRaises(ArchiveError):
                archive(source, URL, self.root)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_jpeg_is_archived_as_a_single_frame_with_exact_backup(self):
        buffer = io.BytesIO()
        Image.new("RGB", (96, 64), "navy").save(buffer, format="JPEG")
        jpeg = buffer.getvalue()
        src = "https://mmbiz.qpic.cn/mmbiz_jpg/example/0?wx_fmt=jpeg"
        dest, report = archive(page(f'<img src="{src}">'), URL, self.root, fetcher=lambda _: jpeg,
                               options=ArchiveOptions(backup_originals=True))
        self.assertEqual((report["status"], report["images_saved"], report["animations_to_review"]),
                         ("complete", 1, 0))
        record = report["resources"][0]
        self.assertEqual(record["frame_count"], 1)
        self.assertEqual((dest / record["original_backup_path"]).read_bytes(), jpeg)
        with Image.open(dest / record["path"]) as reading, Image.open(io.BytesIO(jpeg)) as original:
            self.assertEqual(reading.convert("RGB").tobytes(), original.convert("RGB").tobytes())
        self.assertIn(record["path"], (dest / "article.md").read_text())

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
        dest, report = archive(source, URL, self.root, options=ArchiveOptions(keep_html=True))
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

    def test_original_gif_bytes_preserved_when_requested(self):
        buf = io.BytesIO()
        Image.new("RGB", (8, 8), "red").save(buf, format="GIF", save_all=True,
                                               append_images=[Image.new("RGB", (8, 8), "blue")], duration=100, loop=0)
        data = buf.getvalue()
        dest, report = archive(page(f'<img src="{IMG}">'), URL, self.root, fetcher=lambda _: data,
                               options=ArchiveOptions(original_gifs=True))
        self.assertEqual((dest / report["resources"][0]["path"]).read_bytes(), data)


    def test_default_gif_keyframes_and_explicit_compact_animation(self):
        data = io.BytesIO()
        frames = [Image.new("RGB", (1080, 720), color) for color in ("red", "green", "blue")]
        frames[0].save(data, format="GIF", save_all=True, append_images=frames[1:], duration=[100, 150, 200], loop=0)
        source = page(f'<p>前</p><img src="{IMG}" alt="步骤"><p>后</p>')
        dest, report = archive(source, URL, self.root, fetcher=lambda _: data.getvalue())
        asset = report["resources"][0]
        self.assertEqual(asset["transformation"], "webp-keyframes")
        self.assertEqual(report["animations_to_review"], 1)
        reading = (dest / "article.md").read_text()
        for frame, capture in zip(frames, asset["files"]):
            with Image.open(dest / capture["path"]) as image:
                self.assertFalse(image.is_animated)
                self.assertEqual(image.convert("RGB").tobytes(), frame.tobytes())
            self.assertIn(capture["path"], reading)

        dest, report = archive(source, URL, self.root, fetcher=lambda _: data.getvalue(),
                               options=ArchiveOptions(image_decisions={1: "animate"}))
        asset = report["resources"][0]
        self.assertEqual(asset["transformation"], "webp-animation")
        self.assertEqual(report["animations_to_review"], 0)
        with Image.open(dest / asset["path"]) as animation:
            self.assertEqual(animation.n_frames, 3)
            self.assertEqual(animation.size, (960, 640))
            for i, duration in enumerate((100, 150, 200)):
                animation.seek(i)
                animation.load()
                self.assertEqual(animation.info["duration"], duration)

    def test_omit_and_backup_original_static_images(self):
        other = "https://mmbiz.qpic.cn/example/decorative.png"
        fetcher = unittest.mock.Mock(return_value=png())
        src = page(f'<img src="{IMG}"><img src="{other}">')
        dest, report = archive(src, URL, self.root, fetcher=fetcher,
                               options=ArchiveOptions(backup_originals=True, image_decisions={2: "omit"}))
        self.assertEqual(report["images_omitted"], 1)
        for record in report["resources"]:
            self.assertEqual((dest / record["original_backup_path"]).read_bytes(), png())
        self.assertNotIn("original/", (dest / "article.md").read_text())

        fetcher.reset_mock()
        dest, report = archive(src, URL, self.root, fetcher=fetcher,
                               options=ArchiveOptions(original_images=True, image_decisions={2: "omit"}))
        fetcher.assert_called_once_with(IMG)
        self.assertEqual((dest / report["resources"][0]["path"]).read_bytes(), png())

    def test_media_default_skips_payloads_and_player_fallback_images(self):
        src = page(f'正文<video src="https://v.qq.com/p/demo.mp4"><img src="{IMG}"></video>'
                   f'<audio src="https://weixin.qq.com/a/demo.wav"><img src="{IMG}"></audio>'
                   '<iframe src="//player.bilibili.com/player.html"></iframe>')
        fetcher = unittest.mock.Mock()
        dest, report = archive(src, URL, self.root, fetcher=fetcher)
        fetcher.assert_not_called()
        self.assertEqual((report["status"], report["media_skipped"], report["unsupported_embeds"]), ("complete", 3, 0))
        reading = (dest / "article.md").read_text()
        self.assertIn("音频占位", reading)
        self.assertIn("视频占位", reading)

    def test_explicit_saved_audio_and_unavailable_video(self):
        buffer = io.BytesIO()
        with wave.open(buffer, "wb") as sound:
            sound.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
            sound.writeframes(b"\\0\\0" * 40)
        path = self.root / "article_files"
        path.mkdir()
        audio = buffer.getvalue()
        (path / "audio.wav").write_bytes(audio)
        source = page('正文<audio><source src="article_files/audio.wav?token=secret"></audio>'
                      '<iframe src="//player.bilibili.com/player.html"></iframe>')
        fetcher = unittest.mock.Mock()
        dest, report = archive(source, URL, self.root / "out", local_html=self.root / "saved.html",
                               fetcher=fetcher, options=ArchiveOptions(include_media=True, backup_originals=True))
        fetcher.assert_not_called()
        self.assertEqual((report["status"], report["media_saved"], report["unsupported_embeds"]), ("partial", 1, 1))
        record = report["resources"][0]
        self.assertEqual((dest / record["path"]).read_bytes(), audio)
        self.assertEqual((dest / record["original_backup_path"]).read_bytes(), audio)
        self.assertNotIn("secret", (dest / "manifest.json").read_text())
        self.assertIn(record["path"], (dest / "article.md").read_text())

    def test_merged_table_relationships_survive_in_markdown(self):
        source = page('<table><tr><th colspan="2" onclick="bad()">列组</th></tr><tr><td>甲</td><td>乙</td></tr></table>')
        dest, _ = archive(source, URL, self.root)
        md = (dest / "article.md").read_text()
        self.assertIn('<th colspan="2">列组</th>', md)
        self.assertNotIn("onclick", md)
        self.assertFalse((dest / "article.html").exists())

    def test_review_manifest_validation_stops_before_fetch(self):
        path = self.root / "decisions.json"
        path.write_text('{"1":"unknown"}')
        with patch.object(sys, "argv", ["archive_article.py", URL, "--output", str(self.root),
                                         "--image-decisions", str(path)]), \
                patch("archive_article.fetch") as fetch, redirect_stderr(io.StringIO()) as error:
            self.assertEqual(main(), 1)
        fetch.assert_not_called()
        self.assertIn("图片处理清单", error.getvalue())


if __name__ == "__main__":
    unittest.main()
