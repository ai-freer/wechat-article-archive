# 公众号单篇图文抓取

输入公众号短链、长链或 ima 中的公众号文章标题，默认生成正文 Markdown、必要配图和来源清单。短链直接抓取。长链通过 SandBase 转成短链后抓取。

只负责抓取和生成文件。调用者决定输出位置，并独立处理最终存储、权限、知识库导入或同步。本项目不保存个人配置，不预设存储目录。

## 安装与使用

需要 Python 3.10+。在本目录运行：

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python scripts/archive_article.py 'https://mp.weixin.qq.com/s/ARTICLE_ID' --output '/path/to/output'
.venv/bin/python scripts/archive_article.py 'https://mp.weixin.qq.com/s?__biz=…&mid=…&idx=…&sn=…' --output '/path/to/output'
.venv/bin/python scripts/archive_article.py --ima-title '完整文章标题' --output '/path/to/output'
```

按标题检索使用已授权的 ima 官方 Skill（默认位于 `~/.codex/skills/ima-skill`，也可设置 `IMA_SKILL_DIR`），可加 `--ima-kb '知识库名称'` 限定搜索。长链转换需要 `SANDBASE_API_KEY` 或 macOS 钥匙串中的 `SandBase` 项目。

导入 Chrome 保存的页面：

```sh
.venv/bin/python scripts/archive_article.py 'https://mp.weixin.qq.com/s/ARTICLE_ID' --html '/path/to/article.html' --output '/path/to/output'
```

`--output` 必填，缺失时在联网和写文件前退出。每次在指定位置新建独立文章目录，返回 `article.md`、`manifest.json` 与 `assets/`。Markdown 保留正文、链接、列表、图片和表格。合并单元格以清理后的表格结构表达。

静态图片默认尝试原尺寸无损 WebP，验证像素与已保留的色彩元数据，取更小的合格文件。动图默认取关键帧，待复核图位会写入清单。已核对只传达视觉内容的图片可按图位降分辨率。确认动作或时序有用时，可以输出体积较小、经过逐帧检查的动态版本。

将图位决定写成 JSON，通过 `--image-decisions '/tmp/review.json'` 传入。键为清单中从 1 开始的图位，值为 `visual`、`keyframes`、`animate` 或 `omit`。例如：

```json
{"2":"visual","5":"animate","8":"omit"}
```

明确要求保留原规格时按需组合选项：

| 选项 | 输出 |
| --- | --- |
| `--original-images` | 静态原图字节 |
| `--original-gifs` | 完整原尺寸动图字节 |
| `--include-media` | 可直接获取的音视频源文件及本地链接 |
| `--backup-originals` | 本次抓取的原文件另存 `original/assets/`，与阅读版并列 |
| `--keep-html` | 清理后的离线 HTML 阅读版 |

内嵌音视频默认仅在正文原位留文字说明，不下载播放器、封面或音视频文件。显式归档音视频时，支持已保存的本地资源和白名单内可直接读取的常见音视频文件，不处理需要登录、授权验证、播放器解析或流式分片的内容。备份读取音视频也需要 `--include-media`。

正文提取失败时停止归档。实际图片失败、要求保留但未取得的媒体或无法表示的嵌入内容会在清单中标明，退出码为 2。按默认范围略过的音视频不计为缺项。资源下载有 25 秒单次超时和 40 MiB 上限。

## Codex 使用

让 Codex 读取本目录的 [SKILL.md](SKILL.md)，随后提供文章链接和输出目录。也可由上层工作流传入这两个参数并接收结果路径。

## 验证

```sh
.venv/bin/python -m unittest discover -s tests -v
```

测试使用合成 HTML 和图片，覆盖图文顺序、懒加载、本地图片、错误页、图片与动图转换、显式原件备份、默认媒体占位、可选 HTML 和必填输出目录。验证范围见 [validation.md](validation.md)。

## 发布范围

发布本 Skill 子目录的源码、文档和合成测试即可。`.gitignore` 排除虚拟环境、缓存和常用输出目录；不要把抓取结果、浏览器保存的网页、个人配置或运行日志加入发布内容。运行产物包含来源文章内容，不属于 Skill 源码。

方案与来源见 [research.md](research.md)，浏览器后备流程见 [browser-fallback.md](browser-fallback.md)。本实现独立编写，参考原项目的流程思路，未复制其脚本。
