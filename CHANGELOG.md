# Changelog

## 0.2.0 - 2026-12-08

- `paper2obs css --install --vault VAULT` 可安装双栏片段，不覆盖已有的不同内容，也不会修改 Obsidian 设置；不带参数仍导出 CSS。
- arXiv HTML 中无标题的行内图片不再被替换成失败占位符，改为保留绝对链接；无法在配套 PDF 中定位的图表保留 HTML 原图链接并给出警告。
- 附件目录链接只编码 Markdown 目标中必须编码的字符，中文方法名在笔记里保持可读。
- 预检与发布共用路径和附件判定；只复制成品实际引用的图片，围栏和行内代码原样保留。笔记权限为 0644，硬链接不可用时仍不覆盖；发布异常回滚本次的半成品。
- 修复旋转 PDF 的截图和文本提取，复用 PDF 页级表格检测；低层级附录不再因参考文献省略规则而漏译。
- 小节标题不再误升为论文名；保留合法的单词元数据题名。新成品用原 PDF 摘要或确定的 arXiv 版本作为 `source_id`。
- 新工作区保护带数字的技术术语，旧工作区保持原占位符顺序。同一工作区的提交和 API 翻译互斥。
- `translate` 对临时状态做有限重试，识别两种 `Retry-After` 并避免提前重试；HTTP 响应截断可正常报错或回退。
- 新增 `python -m paper2obs` 入口；`install.sh` 容忍缺少末尾换行的 VERSION。
- 新增 CI 和标签发布工作流；发版时校验标签、在固定的 conda-forge 运行时构建、执行离线端到端冒烟测试，并直接调用 Homebrew tap 更新。
- Skill 补充 CSS 安装和启用方式、工作区复用判据、预算超限处理和 `--include-backmatter`。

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
