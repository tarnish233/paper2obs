# paper2obs

把 **arXiv 论文或本地 PDF** 保存成 Obsidian 的逐段中英对照笔记。借鉴沉浸式翻译的阅读方式：标题同行、正文先英后中、列表同一项里放两种语言。**模型读整篇或连续章节，只返回当前翻译目标的 ID 和中文；CLI 用原文拼装 Markdown。**

## 安装

需要 Python 3.10+ 和 [uv](https://docs.astral.sh/uv/)。在本仓库中：

```bash
uv sync
uv run paper2obs --help
```

若希望在任意目录直接运行 `paper2obs`，可在本项目执行 `uv tool install .`。Skill 随源码提供，不会由 CLI 自动安装。本项目尚未发布到 PyPI；不要直接从 PyPI 安装同名包。

## 用 Pi 的当前模型翻译

本项目包含 [`paper2obs` Skill](.agents/skills/paper2obs/SKILL.md)。在项目目录中打开 Pi（当前会话可 `/reload`），例如：

```text
/skill:paper2obs 把 https://arxiv.org/abs/2305.17126v2 逐段翻译，保存到 ~/Notes/Papers
```

Skill 调用 CLI 提取、检查和渲染，翻译由当前会话的模型完成，不需要再配置翻译 API。若你希望把 Skill 拷贝到其他项目，需同时保证 `paper2obs` 命令已安装，或可通过 `uv run --project <本仓库路径> paper2obs` 调用。内容仍会交给当前会话的模型；私有 PDF 请确认该模型可接收其正文。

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

也可通过 `PAPER2OBS_MODEL` 设置模型。HTTPS 是远程接口的必需条件，本机 `http://127.0.0.1:<端口>/v1` 可用于本地模型。中断后重跑同样的命令只翻剩余块。arXiv 链接建议指定 `vN`，同一个工作目录不会自动升级到新版本。替换本地 PDF 时请创建新工作目录。

## 手动接入任何 LLM

```bash
uv run paper2obs prepare ./paper.pdf --work .paper2obs/paper --json
uv run paper2obs batches .paper2obs/paper
uv run paper2obs batch .paper2obs/paper > batch.json
# 用当前模型或别的 LLM 按照 targets 翻译成 response.jsonl
uv run paper2obs submit .paper2obs/paper response.jsonl
# 完成一批后再取下一批；拒绝缺占位符、ID 重复等问题
uv run paper2obs check .paper2obs/paper
uv run paper2obs render .paper2obs/paper --out "$HOME/Notes/Papers"
```

- `batch` 提供 `read_context`（适合一起理解的大段原文）和 `targets`（本次需译的块）。默认 `--read-chars 90000`；全文放不下就按章节，超长章节才取连续的块窗口。`--target-chars 6000` 增减一次要译的目标，**不会机械地把读取范围也切小**。两项均为字数预算，非模型 token 保证。
- `batch --targets-only` 只返回应读行范围，便于 Agent 直接读取 `source.md`；`batch --ids b00003 b00004` 可带完整上下文定向返修。
- 结果每行 `{"id":"b00003","zh":"优化目标函数 ⟦K1⟧。"}`；也接受 JSON 数组或 `{"translations":[...]}`。对应 `protected` 中的占位符必须各出现一次，提交时可用 `--expect <ID>...` 检查这批是否缺段。
- 工作目录有 `source.md`、`manifest.json`、`translations.jsonl` 和暂存图。可加 `glossary.md`（统一用词）或 `context.md`（全文提要／定义），它们会随批次提供给模型。只有 `check` 通过才生成最终笔记。`render` 不覆盖同名文件或附件目录。

输出大致如下（无须另装 Obsidian 插件）：

```markdown
## 3 Method · 方法

We optimize the loss $L$ using Adam.

我们使用 Adam 优化损失函数 $L$。

- The encoder has six layers.

  编码器有六层。

![Model architecture](./paper.assets/figure-001.png)

Figure 1: Model architecture.

图 1：模型架构。
```

## 第一版范围

- **arXiv**：优先官方 HTML，保留文档结构、可提取的 TeX 公式和图；没有可用 HTML 则下载同一 ID 对应的 PDF。不执行 TeX，不扫描其他站点。复杂 HTML 表格可能退为原文链接。
- **PDF**：提取本地文本、页位置及能识别的图表；章节识别和双栏阅读顺序是尽力而为，公式不保证转成 LaTeX。没有文本层的扫描件需提前做 OCR。PDF 提取依赖 PyMuPDF，分发时注意其 [AGPL／商业许可](https://pymupdf.readthedocs.io/en/latest/about.html#license-and-copyright)。
- 图、可识别的独立公式、表格、代码、块引用和参考文献保留一份；表格单元格和块引用第一版不翻译。翻译校验检查结构和受保护内容，不代表语义准确无误。
- 工作目录不自动写进 Vault。最终只发布 `.md` 和存在时的同名 `.assets/`，图片可离线打开。

开发测试：`uv run pytest`。
