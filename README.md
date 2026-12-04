# 公众号单篇图文抓取

输入公众号短链、长链或 ima 中的公众号文章标题，生成正文 Markdown、离线 HTML、本地图片和完整度报告。短链直接抓取。长链通过 SandBase 转成短链后抓取。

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

`--output` 必填；缺失时在联网和写文件前退出。可以传入临时目录。脚本在指定位置创建 `时间-标题-唯一标识/` 子目录，返回其路径，包含：

```text
article.md
article.html
manifest.json
source.html.txt
assets/
```

HTML 是可离线阅读的语义副本；Markdown 保留常见段落、链接、图片、列表、引用和简单表格。CSS 布局不会原样复制。图片按文件内容去重，正文中重复出现的位置保持不变。每次归档独立保存。

正文提取失败不创建文章目录。图片失败则保存可用正文与报告，退出码为 2；进程意外中断可能留下没有 manifest 的未完成目录，不能当作成功。图片下载有 25 秒单次超时和 40 MiB 上限；不自动进行大量重试。

## Codex 使用

让 Codex 读取本目录的 [SKILL.md](SKILL.md)，随后提供文章链接和输出目录。也可由上层工作流传入这两个参数并接收结果路径。

## 验证

```sh
.venv/bin/python -m unittest discover -s tests -v
```

测试使用合成 HTML 和图片，覆盖图文顺序、懒加载、本地图片、错误页、无效图片、GIF、嵌入缺项、HTML 清理、重复输出和必填输出目录。验证范围见 [validation.md](validation.md)。

## 发布范围

发布本 Skill 子目录的源码、文档和合成测试即可。`.gitignore` 排除虚拟环境、缓存和常用输出目录；不要把抓取结果、浏览器保存的网页、个人配置或运行日志加入发布内容。运行产物包含来源文章内容，不属于 Skill 源码。

方案与来源见 [research.md](research.md)，浏览器后备流程见 [browser-fallback.md](browser-fallback.md)。本实现独立编写，参考原项目的流程思路，未复制其脚本。
