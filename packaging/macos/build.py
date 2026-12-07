"""Build a standalone CLI archive and its checksum on Apple Silicon."""

import argparse
from hashlib import file_digest
from importlib.metadata import version
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory

PACKAGING = Path(__file__).resolve().parent
REPO = PACKAGING.parents[1]


def build(out: Path) -> tuple[Path, Path]:
    if (platform.system(), platform.machine()) != ("Darwin", "arm64") or sys.version_info[:2] != (3, 13):
        raise SystemExit("需要 macOS arm64 和 Python 3.13 构建此版本。")
    release_version = version("paper2obs")
    name = f"paper2obs-{release_version}-macos-arm64"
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

        executable = release / "app/paper2obs"
        home = work / "home"
        home.mkdir()
        isolated = {"HOME": str(home), "PATH": "", "TMPDIR": str(work)}
        if subprocess.check_output([executable, "--version"], env=isolated, cwd=home).strip().decode() != f"paper2obs {release_version}":
            raise SystemExit("发布包的 CLI 版本不匹配。")
        if subprocess.check_output([executable, "css"], env=isolated, cwd=home) != css.read_bytes():
            raise SystemExit("发布包的 CSS 不匹配。")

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
    for output in build(parser.parse_args().out):
        print(output)
