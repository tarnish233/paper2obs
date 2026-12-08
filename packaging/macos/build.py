"""Build a standalone CLI archive and its checksum on Apple Silicon."""

import argparse
import json
from importlib.metadata import version
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory

PACKAGING = Path(__file__).resolve().parent
REPO = PACKAGING.parents[1]


def release_name(release_version: str, tag: str | None) -> str:
    if tag is not None and (not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", release_version)
                            or tag != f"v{release_version}"):
        raise SystemExit(f"发布标签 {tag} 与包版本 {release_version} 不一致（需稳定版 vX.Y.Z）。")
    return f"paper2obs-{release_version}-macos-arm64"


def smoke_test(executable: Path, work: Path, css: Path, release_version: str) -> None:
    import pymupdf

    home = work / "home"
    home.mkdir()
    isolated = {"HOME": str(home), "PATH": "", "TMPDIR": str(work)}

    def run(*args, data=None):
        return subprocess.check_output([executable, *args], env=isolated, cwd=home, input=data, timeout=60)

    if run("--version").strip().decode() != f"paper2obs {release_version}":
        raise SystemExit("发布包的 CLI 版本不匹配。")
    contents = css.read_bytes()
    if run("css") != contents:
        raise SystemExit("发布包的 CSS 不匹配。")
    vault = home / "Smoke Vault"
    settings = vault / ".obsidian"
    settings.mkdir(parents=True)
    run("css", "--install", "--vault", vault)
    snippet = settings / "snippets" / css.name
    if not snippet.is_file() or snippet.read_bytes() != contents:
        raise SystemExit("发布包未正确安装 Obsidian CSS。")

    pdf = home / "sample.pdf"
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text((60, 60), "We train a 7B model in this offline sample.")
        page.draw_rect(pymupdf.Rect(60, 90, 180, 146), fill=(0, 0, 1))
        page.insert_text((60, 169), "Figure 1: A color sample.")
        doc.set_metadata({"title": "Offline Smoke Test"})
        doc.save(pdf)
    workspace = home / "work"
    run("prepare", pdf, "--work", workspace, "--json")
    groups = json.loads(run("batches", workspace, "--json"))["batches"]
    ids = [block_id for group in groups for block_id in group["ids"]]
    targets = json.loads(run("batch", workspace, "--ids", *ids, "--targets-only"))["targets"]
    records = [{"id": target["id"], "zh": "冒烟译文。" + " ".join(target["protected"])} for target in targets]
    run("submit", workspace, "-", "--expect", *ids, "--json", data=json.dumps(records).encode("utf-8"))
    run("check", workspace, "--json")
    result = json.loads(run("render", workspace, "--out", home / "out", "--method", "Smoke", "--json"))
    note = Path(result["note"]).read_text(encoding="utf-8")
    if "冒烟译文" not in note or "./Smoke.assets/figure-001.png" not in note or not Path(result["assets"], "figure-001.png").is_file():
        raise SystemExit("发布包无法完整生成双语笔记和截图附件。")


def build(out: Path, *, tag: str | None = None) -> tuple[Path, Path]:
    release_version = version("paper2obs")
    name = release_name(release_version, tag)
    if (platform.system(), platform.machine()) != ("Darwin", "arm64") or sys.version_info[:2] != (3, 13):
        raise SystemExit("需要 macOS arm64 和 Python 3.13 构建此版本。")
    from hashlib import file_digest

    out = out.expanduser().resolve()
    out.mkdir(parents=True, exist_ok=True)
    archive = out / f"{name}.tar.gz"
    checksum = out / f"{archive.name}.sha256"
    for path in (archive, checksum):
        if path.exists() or path.is_symlink():
            raise SystemExit(f"发布文件已存在，不会覆盖：{path}（可指定 --out）")

    with TemporaryDirectory(prefix=".paper2obs-build-", dir=out) as temp:
        work = Path(temp)
        release = work / name
        release.mkdir()
        print(f"构建 {name}…", flush=True)
        subprocess.run([
            sys.executable, "-m", "PyInstaller", "--onedir", "--name", "paper2obs",
            "--target-arch", "arm64", "--clean", "--noconfirm", "--log-level", "WARN",
            "--distpath", str(work / "frozen"), "--workpath", str(work / "work"), "--specpath", str(work),
            "--collect-data", "paper2obs", "--recursive-copy-metadata", "paper2obs", "--copy-metadata", "certifi",
            str(PACKAGING / "launcher.py"),
        ], check=True, cwd=REPO)
        (work / "frozen/paper2obs").rename(release / "app")
        shutil.copytree(REPO / ".agents/skills/paper2obs", release / "skills/paper2obs")
        css = REPO / "src/paper2obs/paper2obs-columns.css"
        shutil.copy2(css, release / css.name)
        shutil.copy2(PACKAGING / "README.md", release / "README.md")
        shutil.copy2(PACKAGING / "install.sh", release / "install.sh").chmod(0o755)
        shutil.copy2(REPO / "LICENSE", release / "LICENSE")
        shutil.copy2(REPO / "THIRD_PARTY_NOTICES.md", release / "THIRD_PARTY_NOTICES.md")
        shutil.copytree(PACKAGING / "legal/licenses", release / "THIRD_PARTY_LICENSES")
        required = [
            release / "LICENSE", release / "THIRD_PARTY_NOTICES.md",
            release / "THIRD_PARTY_LICENSES/python/LICENSE",
            release / "THIRD_PARTY_LICENSES/openssl/LICENSE.txt",
            release / "THIRD_PARTY_LICENSES/mupdf/COPYING",
            release / "THIRD_PARTY_LICENSES/pymupdf4llm/LICENSE",
        ]
        if missing := [str(path.relative_to(release)) for path in required
                       if not path.is_file() or path.stat().st_size == 0]:
            raise SystemExit(f"发布包缺少许可文件：{missing}")
        (release / "VERSION").write_text(release_version + "\n", encoding="utf-8")

        print("验证冻结包的离线 PDF → 双语笔记流程…", flush=True)
        smoke_test(release / "app/paper2obs", work, css, release_version)

        staged_archive = work / archive.name
        with tarfile.open(staged_archive, "x:gz", dereference=False) as tar:
            tar.add(release, arcname=name)
        with staged_archive.open("rb") as file:
            digest = file_digest(file, "sha256").hexdigest()
        staged_checksum = work / checksum.name
        staged_checksum.write_text(f"{digest}  {archive.name}\n", encoding="ascii")
        os.link(staged_archive, archive)
        try:
            os.link(staged_checksum, checksum)
        except OSError:
            archive.unlink()
            raise
    return archive, checksum


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=REPO / "dist", help="发布目录（默认 dist/）")
    parser.add_argument("--tag", help="发布标签，须与包版本完全一致")
    args = parser.parse_args()
    for output in build(args.out, tag=args.tag):
        print(output)
