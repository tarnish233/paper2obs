# paper2obs · macOS Apple Silicon 试用包

这个包包含 CLI、Python 运行时和依赖，不需要预装 Python、`uv` 或项目源码。仅支持 macOS arm64。

## 安装

从可信来源获取 `.tar.gz` 和对应的 `.sha256`，在解压前用 `shasum -a 256 -c` 检查校验文件。进入解压后的目录：

```bash
./app/paper2obs --version   # 不安装也可直接运行
./install.sh
paper2obs --help
```

安装器不需要 `sudo`；程序装到 `~/.local/share/paper2obs/<版本>/`，在 `~/.local/bin/` 建立命令链接。已有同名入口或目录不会被覆盖。请确保 `~/.local/bin` 在终端及 Agent 的 `PATH` 中；未加入时，可先用完整路径 `~/.local/bin/paper2obs`。不要只移动 `app/paper2obs`，`app/_internal/` 是同一运行时的一部分。

## Skill 与 Obsidian

- 用 Skill Studio 或 Agent 自带的安装方式部署 `skills/paper2obs/`。已有同名 Skill 时，更新一份就好，不要重复安装。Skill 使用 `paper2obs` CLI 和当前 Agent 的模型，不另配翻译 API。
- 在 Obsidian 打开 Vault 后，运行 `paper2obs css --install --vault "/你的/Vault"`（未安装 CLI 可用 `./app/paper2obs`）。再到「设置 → 外观 → CSS 代码片段」启用 `paper2obs-columns`，用阅读视图查看。安装脚本不修改 Vault；CSS 命令不改设置、不覆盖自定义片段。`paper2obs css` 仍可只导出 CSS。
- 本地 PDF 提取可以离线运行；arXiv 导入需要网络。独立终端的 `translate` 才需要设置模型和 OpenAI 兼容接口配置。

本包及其捆绑的 PyMuPDF/MuPDF 按 AGPL-3.0-only 发布；第三方声明和对应源码见包内 `THIRD_PARTY_NOTICES.md` 与 `LICENSE`。这是未做 Developer ID 签名和公证的构建。
