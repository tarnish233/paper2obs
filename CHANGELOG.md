# Changelog

## 0.1.0 - 2026-12-07

首个公开版本。

- 支持从 arXiv 或本地 PDF 提取论文，按连续章节阅读并由当前模型分批翻译；CLI 只接收按 ID 返回的中文，校验占位符和覆盖范围后确定性生成笔记。
- Obsidian 阅读视图提供逐段左英右中布局，标题保留编号；图、组图和表格在原 PDF 页面上截取，成品不重建表格。
- 提供 `prepare`、`batch`、`submit`、`check`、`render`、`translate` 和 `css` 命令，以及同源的 `paper2obs` Skill。
- macOS Apple Silicon 独立包包含 Python 运行时、PyMuPDF/PyMuPDF4LLM、Skill、Obsidian CSS 和用户级安装脚本，不依赖预装 Python 或 `uv`。
- 可通过 Homebrew tap 安装：`brew install tarnish233/tap/paper2obs`。
- 默认使用 `method：title` 命名笔记；`--method` 为附件目录指定方法名，不覆盖已有笔记或附件。
- 项目以 AGPL-3.0-only 发布；第三方许可证和对应源码列在 `THIRD_PARTY_NOTICES.md`。

已知限制：

- 独立包仅支持 macOS arm64，尚未签名或公证。
- arXiv HTML 优先，HTML 不可用时回退 PDF；PDF 版面、读序、公式和图表定位均为尽力而为，扫描件需先 OCR。
- `translate` 使用 OpenAI 兼容接口；Skill 模式使用当前 Agent 模型的上下文和输出。
