# Changelog

## 未发布

- arXiv HTML 中无标题的行内图片不再被替换成失败占位符，改为保留绝对链接；无法在配套 PDF 中定位的图表保留 HTML 原图链接并给出警告。
- 附件目录链接只编码 Markdown 目标中必须编码的字符，中文方法名在笔记里保持可读。
- 发布的笔记权限改为 0644；硬链接不可用的文件系统上改用独占创建，仍然不覆盖已有笔记。
- `translate` 在付费前检查已知的输出路径；按未翻译题名预测到的同名笔记只提示，不再静默跳过预检。
- PDF 元数据题名若是文件名或编辑器占位词会被忽略并给出警告，需要 `--name`。
- `translate` 对 429 和 5xx 响应做有限次退避重试。
- 新增 `python -m paper2obs` 入口；`install.sh` 容忍缺少末尾换行的 VERSION。
- 新增 CI 工作流（pytest、脚本单测、ruff）和标签触发的发布工作流；Homebrew tap 更新工作流升级到 Node 24 版本的 Actions。
- Skill 补充 CSS 启用方式、工作区复用判据、预算超限处理和 `--include-backmatter`。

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
