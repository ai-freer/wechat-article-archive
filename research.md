# 路线评估（2026-09-12）

## 功能范围

抓取单个已知公众号链接，保留图文混排和图片，向调用者提供结果文件。存储位置、权限和后续知识库管理由调用者负责。

## 核实结果

| 路线 | 证据与判断 | 本项目决定 |
|---|---|---|
| yichen 的 download_urls.py | 默认把链接发到 down.mptext.top/api/public/v1/download；脚本以 HTTP 未异常作为成功，未验证图片与正文完整度 | 借鉴简单入口和失败清单，不复用下载通道 |
| wechat-article-exporter | 当前 README 公告 2026-07-30 停止维护、公开 API 下线；域名预计 2026-10-30 到期 | 不作为默认依赖；这是上游公告，未对旧 API 做运行成功声明 |
| Mac 直接 HTTP | 可请求公开文章 HTML，解析 #js_content 并下载 data-src 图片；是否被拦截依赖文章和网络 | 第一条轻量路线，严格验证标题/正文和图片 |
| 现有 Chrome | 浏览器内解析和本地图片 ZIP 已有公开项目实践 | 后备路线；当前实现完整网页导入，自动 DOM 抽取尚未实现 |
| 新开 Chrome CDP | 有开源实现，通过滚动和 DOM 提取后用 Turndown 转换 | 可行线索，当前采用完整网页导入，不自动启动独立浏览器 |

HTML → Markdown 会简化复杂 CSS 排版。当前默认输出 Markdown 和来源清单，合并单元格以清理后的表格结构表示。需要对照排版时可单独输出离线 HTML。原规格媒体和备份按明确请求启用。

## 来源

- [原公众号 Skill](https://github.com/mcncarl/yichen-skills/tree/main/yichen-wechat-mp-batch-exporter)
- [原下载脚本](https://github.com/mcncarl/yichen-skills/blob/main/yichen-wechat-mp-batch-exporter/scripts/download_urls.py)
- [exporter 当前 README](https://github.com/wechat-article/wechat-article-exporter)
- [停止维护说明 #200](https://github.com/wechat-article/wechat-article-exporter/issues/200)
- [WeChat to Markdown Chrome 扩展](https://github.com/wangshan9870/wechat-to-markdown)：README 描述浏览器本地解析、图片下载 ZIP、失败图片保留外链；作为文档参考，未经本项目运行验证。
- [wechat-article-downloader](https://github.com/acchaacc/wechat-article-downloader)：README 描述 Chrome CDP、滚动懒加载、图片下载及 Turndown；作为文档参考，未经本项目运行验证。

外部项目能力与服务状态会变化。上线/换通道前应重新核实；项目 README 不是本机实测结果。
