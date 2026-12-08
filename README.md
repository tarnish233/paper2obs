# paper2obs

把 **arXiv 论文或本地 PDF** 保存成 Obsidian **逐段左英右中**的双语笔记。模型读整篇或连续章节，只返回当前翻译目标的 ID 和中文；CLI 用原文拼装 Markdown。

## 安装

**Homebrew（推荐，macOS Apple Silicon）**不需要预装 Python 或 `uv`：

```bash
brew install tarnish233/tap/paper2obs
paper2obs --version
```

Formula 安装 GitHub Release 的预编译包。Homebrew 7 若提示需要信任，在确认来源后执行 `brew trust --formula tarnish233/tap/paper2obs`，再重试安装。升级用 `brew upgrade tarnish233/tap/paper2obs`，卸载用 `brew uninstall tarnish233/tap/paper2obs`。随包 Skill 位于 `$(brew --prefix paper2obs)/libexec/skills/paper2obs/SKILL.md`。目前只提供 macOS Apple Silicon 包。

**手动安装发布包**：解压后可以直接运行 `./app/paper2obs --version`，或执行 `./install.sh` 安装到用户目录。包内附 Skill 和 CSS，见[发布包安装说明](packaging/macos/README.md)。

**源码运行**需要 Python 3.10+ 和 [uv](https://docs.astral.sh/uv/)。在本仓库中：

```bash
uv sync
uv run paper2obs --help
```

已安装的包也可以用 `python -m paper2obs` 调用。

若希望在任意目录直接运行 `paper2obs`，可在本项目执行 `uv tool install .`。Skill 随源码提供，不会由 CLI 自动安装。本项目尚未发布到 PyPI；不要直接从 PyPI 安装同名包。

## 用 Pi 的当前模型翻译

本项目包含 [`paper2obs` Skill](.agents/skills/paper2obs/SKILL.md)。在项目目录中打开 Pi（当前会话可 `/reload`），例如：

```text
/skill:paper2obs 把 https://arxiv.org/abs/2305.17126v2 逐段翻译，保存到 ~/Notes/Papers
```

Skill 调用 CLI 提取、检查和渲染，翻译由当前会话的模型完成，不需要再配置翻译 API。若你希望把 Skill 拷贝到其他项目，需同时保证 `paper2obs` 命令已安装，或可通过 `uv run --project <本仓库路径> paper2obs` 调用。内容仍会交给当前会话的模型；私有 PDF 请确认该模型可接收其正文。

Skill 通过 `--method` 传入原文明确的方法名或简称。例如 `--method Transformer` 生成 `Transformer：注意力即你所需.md` 和 `Transformer.assets/`。没有明确方法名时，笔记和附件都用论文题名。arXiv ID 仍用于标识来源和默认工作目录。

确认 Vault 后，Skill 可在翻译前用 `source_id` 和笔记类型查重。本地 PDF 用原文件的 SHA-256，arXiv 用已确认的版本 ID；没有 `source_id` 时不能只凭文件名或未带版本的链接判重。指定了输出目录就用该目录；只给 Vault 时优先沿用已有细分类，路径有歧义会询问。可用 Obsidian CLI 查找和读回，不可用就走文件系统；发布仍由 `paper2obs render` 完成。独立 CLI 不扫描 Vault，仍需显式 `--out`。

## 在终端独立运行

`translate` 使用 OpenAI 兼容的 `chat/completions` 接口。密钥通过环境配置，不写进工作目录。

```bash
# 先在当前环境配置 PAPER2OBS_API_KEY（默认 OpenAI 也支持 OPENAI_API_KEY）
# 使用其他兼容端点时设置 PAPER2OBS_API_BASE，例如 https://example.com/v1
uv run paper2obs translate https://arxiv.org/abs/2305.17126v2 \
  --model "你的模型名" --out "$HOME/Notes/Papers"

uv run paper2obs translate ./paper.pdf --model "你的模型名" \
  --out "$HOME/Notes/Papers" --work .paper2obs/local-paper
```

也可通过 `PAPER2OBS_MODEL` 设置模型。HTTPS 是远程接口的必需条件，本机 `http://127.0.0.1:<端口>/v1` 可用于本地模型。中断后重跑同样的命令只翻剩余块；同一工作区只允许一个写入者。arXiv 链接建议指定 `vN`，同一个工作目录不会自动升级到新版本。新工作区会校验原 PDF 的文件摘要；替换本地 PDF 时请创建新工作目录。

## 手动接入任何 LLM

```bash
uv run paper2obs prepare ./paper.pdf --work .paper2obs/paper --json
uv run paper2obs batches .paper2obs/paper
uv run paper2obs batch .paper2obs/paper > batch.json
# 用当前模型或别的 LLM 按照 targets 翻译成 response.jsonl
uv run paper2obs submit .paper2obs/paper response.jsonl
# 完成一批后再取下一批；拒绝缺占位符、ID 重复等问题
uv run paper2obs check .paper2obs/paper
uv run paper2obs render .paper2obs/paper --out "$HOME/Notes/Papers" --method "方法名"
```

- `batch` 提供 `read_context`（适合一起理解的大段原文）和 `targets`（本次需译的块）。默认 `--read-chars 90000`；全文放不下就按章节，超长章节才取连续的块窗口。`--target-chars 6000` 增减一次要译的目标，**不会机械地把读取范围也切小**。两项均为字数预算，非模型 token 保证。
- `batch --targets-only` 只返回应读行范围，便于 Agent 直接读取 `source.md`；`batch --ids b00003 b00004` 可带完整上下文定向返修。
- 结果每行 `{"id":"b00003","zh":"优化目标函数 ⟦K1⟧。"}`；也接受 JSON 数组或 `{"translations":[...]}`。对应 `protected` 中的占位符必须各出现一次，提交时可用 `--expect <ID>...` 检查这批是否缺段。新工作区也会保护 `7B`、`32K`、`FP16` 等带数字的术语；旧工作区仍按原占位符规则续跑。
- 工作目录有 `source.md`、`manifest.json`、`translations.jsonl` 和暂存图。可加 `glossary.md`（统一用词）或 `context.md`（全文提要／定义），它们会随批次提供给模型。只有 `check` 通过才生成最终笔记。`render` 不覆盖同名文件或附件目录。
- 成品默认省略可识别的独立参考文献和致谢小节，保留正文中的引用编号、已有链接和附录。原文与翻译工作区不裁剪；要附带这两节，在 `render` 或 `translate` 中加 `--include-backmatter`。

## 在 Obsidian 阅读

在 Obsidian 中创建或打开 Vault 后，运行一次（传入 Vault 根目录，不是笔记子目录）：

```bash
paper2obs css --install --vault "$HOME/Notes"
```

命令把 CSS 片段放到 Vault 的 `.obsidian/snippets/`。同一版本无需重复安装；如果同名片段内容不同，命令会保留原文件并报错。然后在 Obsidian「设置 → 外观 → CSS 代码片段」启用 `paper2obs-columns`，用**阅读视图**查看。无需插件；CLI 不会替你启用片段或修改其他设置。只想导出 CSS 时，仍可运行 `paper2obs css`。

标题、正文、列表和图表说明左英右中，窄窗口也保持双栏。图、组图和表格都用原 PDF 截图，占整行，不重建 Markdown/HTML 表格；图表说明仍为双语文字，独立公式仍用公式。笔记用去重后的中英文标题做 `aliases`，以 `note_type: paper-translation` 区分双语译本和解读笔记。截图版工作区可直接 `render` 到新位置；旧版图表工作区须从原文重新 `prepare`，不覆盖原工作区。

## 许可

本项目以 [AGPL-3.0-only](LICENSE) 发布。随包 PDF 引擎 PyMuPDF/MuPDF 也按 AGPL 使用；第三方组件、许可证和对应源码见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。若不能接受 AGPL 的网络服务义务，可向 Artifex 购买 PyMuPDF/MuPDF 商业许可，并相应调整本项目的使用方式。

## 第一版范围

- **arXiv**：优先用官方 HTML 提取结构、正文和公式，图表在对应 PDF 的原页上裁剪。HTML 不可用时回退到同一 ID 的 PDF。不执行 TeX，也不访问其他来源的图表地址。无法在配套 PDF 中定位的图表保留 arXiv HTML 原图链接并在警告中说明，不生成猜测截图。
- **PDF**：优先用检测边界框，辅以图注、表注和原页边线定位。并列组图在同一原页合框截图；确认页码但无法可靠裁边时保留原页截图并注明，无法确认时报告未定位。原 PDF 不修改。章节、读序和公式提取仍是尽力而为；扫描件需提前 OCR。分发时注意 PyMuPDF 的 [AGPL／商业许可](https://pymupdf.readthedocs.io/en/latest/about.html#license-and-copyright)。
- 表格的提取文字可用于理解上下文，成品只显示截图，不翻译格内数据。独立公式、代码和块引用保留一份。结构校验不代表译文语义准确无误。
- 默认工作目录在当前目录的 `.paper2obs/` 下；从 Vault 内运行时，显式使用 `--work` 指向外部目录。最终只发布 `.md` 和对应的 `.assets/`（有图表时）。`render` 和 `translate` 的 `--method` 指定附件名，并在未传 `--name` 时加到笔记名前。`--name` 始终是完整文件名，冒号不用于推断方法；不传 `--method` 时附件采用完整笔记名。同名笔记或附件不会被覆盖。
- 默认优先使用译出的题名，其次用提取到的原题名，不额外调用模型。标题未识别时需要 `--name`；笔记属性不会把 arXiv ID 或原 PDF 文件名当成题名或别名。

## 构建发布包

在 macOS arm64 上，用 [构建环境](packaging/macos/environment.yml) 指定的 conda-forge 运行时（与第三方声明一致）：

```bash
micromamba create -f packaging/macos/environment.yml
runtime=$(micromamba run -n paper2obs-release python -c 'import sys; print(sys.executable)')
uv sync --locked --group release --python "$runtime"
uv run --no-sync python packaging/macos/build.py
```

制品和 SHA-256 校验文件写入 `dist/`。构建不会安装 CLI 到用户目录；需要另行运行发布包内的安装脚本。不要把 `--out` 指到 `/tmp`：本机在 `/tmp` 下新建的可执行文件会被系统终止。

推送 `v*` 标签时，Release 工作流先确认它是与包版本一致的稳定版 `vX.Y.Z`，在 macOS arm64 上构建并用冻结 CLI 验证离线 PDF → 双语笔记，随后校验和发布制品。发布 job 成功后直接用同一标签调用 Homebrew 更新，不依赖 Release 事件再触发一次。也可手动运行 `update-homebrew.yml`；不指定 `tag` 时同步最新稳定版。`main` 分支和 PR 会跑 CI（Python 3.10 与 3.13 的 pytest、脚本单测和 ruff）。

开发测试：`uv run pytest`。
