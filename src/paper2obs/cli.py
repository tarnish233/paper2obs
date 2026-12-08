"""paper2obs executable and machine-readable workflow commands."""

import argparse
from importlib.metadata import version
from importlib.resources import files
import json
from pathlib import Path
import sys

from . import PaperError
from .api import ApiSettings, complete
from .extract import file_sha256, slug_for, source_locator
from .protocol import BatchRejected, Status, batch_payload, checkpoint_writer, status, submit
from .render import preflight, render
from .work import READ_CHARS, TARGET_CHARS, load, plan_batches, prepare, reading_context, select_blocks


def _json_option(parser):
    parser.add_argument("--json", action="store_true", help="仅在标准输出写 JSON；日志走 stderr")


def _render_options(parser):
    parser.add_argument("--name", help="完整的成品文件名（不含目录；省略时使用论文题名）")
    parser.add_argument("--method", help="原文中的方法名或简称；用于附件目录，并在未指定 --name 时为笔记加前缀")
    parser.add_argument("--include-backmatter", action="store_true", help="成品中附带参考文献和致谢（默认省略独立章节）")


def _budgets(parser):
    parser.add_argument("--read-chars", type=int, default=READ_CHARS, help="只读原文字数预算（默认 %(default)s）")
    parser.add_argument("--target-chars", type=int, default=TARGET_CHARS, help="每批翻译目标的软字数预算（默认 %(default)s）")


def parser():
    p = argparse.ArgumentParser(prog="paper2obs", description="把 arXiv 论文或本地 PDF 转成 Obsidian 逐段左英右中的双语笔记。")
    p.add_argument("--version", action="version", version=f"%(prog)s {version('paper2obs')}")
    s = p.add_subparsers(dest="command", required=True)
    command = s.add_parser("prepare", help="提取论文原文，创建翻译工作目录")
    command.add_argument("input", help="arXiv ID／链接或本地 PDF")
    command.add_argument("--work", type=Path, help="工作目录（默认 .paper2obs/<slug>）")
    _json_option(command)
    for name, help_text in [("batches", "列出待翻译批次和各自读取范围"), ("batch", "导出翻译目标和只读上下文")]:
        command = s.add_parser(name, help=help_text)
        command.add_argument("work", type=Path)
        _budgets(command)
        _json_option(command)
        if name == "batch":
            g = command.add_mutually_exclusive_group()
            g.add_argument("--index", type=int, help="待翻译批次序号，从 1 开始；默认第一批")
            g.add_argument("--ids", nargs="+", help="指定目标 ID；可用于按原上下文返修")
            command.add_argument("--targets-only", action="store_true", help="仅输出上下文行范围，原文直接读 source.md")
    command = s.add_parser("submit", help="校验 JSON／JSONL 译文并写入工作目录")
    command.add_argument("work", type=Path)
    command.add_argument("file", help="JSON 或 JSONL 文件；- 表示 stdin")
    command.add_argument("--expect", nargs="+", help="指定本批目标 ID，防止意外丢项或写错批次")
    _json_option(command)
    command = s.add_parser("check", help="检查缺译、占位符和记录格式")
    command.add_argument("work", type=Path)
    _json_option(command)
    command = s.add_parser("render", help="校验通过后，把笔记和附件写到目标目录")
    command.add_argument("work", type=Path)
    command.add_argument("--out", type=Path, required=True, help="输出目录，例如 Obsidian Vault 的 Papers 子目录")
    _render_options(command)
    _json_option(command)
    command = s.add_parser("translate", help="使用 OpenAI 兼容 API 一键翻译，支持续跑")
    command.add_argument("input", help="arXiv ID／链接或本地 PDF")
    command.add_argument("--work", type=Path, help="工作目录（默认 .paper2obs/<slug>）")
    command.add_argument("--out", type=Path, required=True, help="输出目录")
    command.add_argument("--model", help="LLM 模型，默认读取 PAPER2OBS_MODEL")
    _render_options(command)
    _budgets(command)
    _json_option(command)
    command = s.add_parser("css", help="导出或安装 Obsidian 左右对照的 CSS 片段",
                           description="默认输出 CSS 到标准输出；安装时同时指定 --install 和 --vault。")
    command.add_argument("--install", action="store_true", help="安装片段，不修改 Obsidian 设置")
    command.add_argument("--vault", type=Path, help="已初始化的 Obsidian Vault 根目录（含 .obsidian）")
    command.set_defaults(json=False)
    return p


def _emit(data, as_json, human):
    print(json.dumps(data, ensure_ascii=False, indent=2) if as_json else human)


def _workspace(input_value, path, resume=False):
    source = source_locator(input_value)
    path = path or Path(".paper2obs") / slug_for(source)
    if resume and path.expanduser().exists():
        work = load(path)
        actual = work.meta["source"]
        if (actual["kind"], actual["locator"]) != source:
            raise PaperError(f"工作目录属于另一篇论文：{work.path}。请指定新的 --work。")
        if source[0] == "pdf" and actual.get("sha256") and file_sha256(Path(source[1])) != actual["sha256"]:
            raise PaperError(f"原 PDF 内容已改变：{source[1]}。请指定新的 --work。")
        return work
    return prepare(source, path)


def _pending(work, args, report: Status | None = None):
    if report is None:
        report = status(work)
    if report.errors:
        raise PaperError("工作目录的译文校验失败，请先运行 check。\n" + "\n".join(report.errors[:8]))
    return plan_batches(work, set(report.values), args.target_chars, args.read_chars)


def _render(work, args):
    note, assets = render(work, args.out, name=args.name, method=args.method, include_backmatter=args.include_backmatter)
    warnings = work.meta["warnings"]
    _emit({"note": str(note), "assets": str(assets) if assets else None, "warnings": warnings}, args.json,
          f"笔记：{note}" + (f"\n附件：{assets}" if assets else "") + "".join(f"\n提示：{w}" for w in warnings))


def _css(args):
    if args.install != (args.vault is not None):
        raise PaperError("安装 CSS 请同时指定 --install 和 --vault VAULT；仅导出请用 paper2obs css。")
    css = files("paper2obs").joinpath("paper2obs-columns.css")
    if not args.install:
        sys.stdout.write(css.read_text(encoding="utf-8"))
        return

    vault = args.vault.expanduser().resolve()
    settings = vault / ".obsidian"
    if not settings.is_dir():
        raise PaperError(f"请指定已在 Obsidian 中打开过的 Vault 根目录（含 .obsidian）：{vault}")
    snippets = settings / "snippets"
    if settings.is_symlink() or snippets.is_symlink():
        raise PaperError(f".obsidian 和 snippets 不能是符号链接：{snippets}")
    snippets.mkdir(exist_ok=True)
    target = snippets / css.name
    contents = css.read_bytes()
    try:
        stream = target.open("xb")
    except FileExistsError:
        if target.is_symlink() or not target.is_file() or target.read_bytes() != contents:
            raise PaperError(f"CSS 片段路径已存在，未覆盖：{target}。如需安装内置版本，请先备份并移走原片段。") from None
        result = "CSS 片段已存在且内容一致"
    else:
        try:
            with stream:
                stream.write(contents)
        except BaseException:
            target.unlink(missing_ok=True)
            raise
        result = "已安装 CSS 片段"
    print(f"{result}：{target}")
    print("若尚未启用，请在 Obsidian「设置 → 外观 → CSS 代码片段」启用 paper2obs-columns，再切换到阅读视图。")


def _run(args):
    command = args.command
    if command == "css":
        _css(args)
        return 0
    if command == "prepare":
        work = _workspace(args.input, args.work)
        data = {"work": str(work.path), "source_md": str(work.path / "source.md"), "source": work.meta["source"],
                "title": work.meta["title"], "blocks": len(work.blocks), "warnings": work.meta["warnings"]}
        title = data["title"] or "论文（未识别题名）"
        _emit(data, args.json, f"已提取 {title}，{data['blocks']} 个可翻译块：{work.path}"
              + "".join(f"\n提示：{warning}" for warning in data["warnings"]))
        return 0
    if command == "translate":
        work = _workspace(args.input, args.work, resume=True)
        with checkpoint_writer(work) as save:
            report = status(work)
            groups = _pending(work, args, report)
            for path in preflight(work, args.out, name=args.name, method=args.method, values=report.values,
                                  include_backmatter=args.include_backmatter):
                print(f"提示：按未翻译题名预测的输出已存在；翻译后若同名，render 会拒绝写入：{path}", file=sys.stderr)
            if groups:
                config = ApiSettings.from_env(args.model)
                for i, group in enumerate(groups, 1):
                    payload = batch_payload(work, group, args.read_chars)
                    print(f"[{i}/{len(groups)}] 翻译 {len(group)} 块；读取 {payload['read_context']['scope']}", file=sys.stderr)
                    feedback = ""
                    expected = {b.id for b in group}
                    for attempt in range(2):
                        raw = complete(config, payload, feedback)
                        try:
                            save(raw, expected)
                        except BatchRejected as exc:
                            if attempt == 1:
                                raise PaperError(f"批次未通过校验；已通过的批次可续跑。{exc}") from exc
                            feedback = str(exc)[:2000]
                        else:
                            break
            _render(work, args)
        return 0

    work = load(args.work)
    if command == "batches":
        groups = _pending(work, args)
        rows = []
        for i, group in enumerate(groups, 1):
            context = reading_context(work, group, args.read_chars, include_markdown=False)
            offsets = work.document.offsets
            chars = offsets[context["to_line"]] - offsets[context["from_line"] - 1]
            rows.append({"index": i, "ids": [b.id for b in group], "target_chars": sum(len(b.text) for b in group),
                         **context, "read_chars": chars})
        human = "\n".join(f"{r['index']}: {', '.join(r['ids'])}｜读取 {r['scope']} 第 {r['from_line']}–{r['to_line']} 行" for r in rows)
        _emit({"source_md": str(work.path / "source.md"), "batches": rows}, args.json, human or "没有待翻译的块。")
    elif command == "batch":
        if args.ids:
            targets = select_blocks(work, args.ids)
        else:
            groups = _pending(work, args)
            index = args.index if args.index is not None else 1
            if not groups:
                raise PaperError("没有待翻译的块；返修请用 --ids。")
            if not 1 <= index <= len(groups):
                raise PaperError(f"批次序号必须在 1–{len(groups)} 之间。")
            targets = groups[index - 1]
        payload = batch_payload(work, targets, args.read_chars, include_markdown=not args.targets_only)
        data = {"source_md": str(work.path / "source.md"), "targets": payload["targets"],
                "global_context": payload["global_context"], "read_context": payload["read_context"]}
        _emit(data, True, "")
    elif command == "submit":
        raw = sys.stdin.read() if args.file == "-" else Path(args.file).expanduser().read_text(encoding="utf-8")
        count = submit(work, raw, set(args.expect) if args.expect else None)
        _emit({"submitted": count}, args.json, f"已保存 {count} 块译文。")
    elif command == "check":
        report = status(work)
        lines = [f"已通过 {len(report.values)}/{len(work.blocks)} 块。"]
        if report.missing:
            lines.append("缺译：" + ", ".join(report.missing))
        lines.extend(report.errors)
        _emit(report.summary(), args.json, "\n".join(lines))
        return 0 if report.ok else 1
    elif command == "render":
        _render(work, args)
    return 0


def main(argv=None) -> int:
    args = parser().parse_args(argv)
    try:
        return _run(args)
    except (PaperError, ValueError, OSError) as exc:
        error = str(exc)
        print(json.dumps({"error": error}, ensure_ascii=False) if args.json else f"错误：{error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        message = "已中断。" if args.command == "css" else "已中断；通过校验的译文保存在工作目录，可续跑。"
        print(message, file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
