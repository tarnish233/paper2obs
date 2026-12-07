"""Update the Homebrew formula only after a stable macOS arm64 release archive is available and verified."""

import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path
from urllib.request import urlopen

REPOSITORY = "tarnish233/paper2obs"
VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")
URL_LINE = re.compile(
    r'^  url "https://github\.com/tarnish233/paper2obs/releases/download/v'
    r'(?P<version>[0-9]+\.[0-9]+\.[0-9]+)/paper2obs-[0-9]+\.[0-9]+\.[0-9]+-macos-arm64\.tar\.gz"$',
    re.MULTILINE,
)
SHA_LINE = re.compile(r'^  sha256 "(?P<digest>[a-f0-9]{64})"$', re.MULTILINE)


def archive_name(version):
    return f"paper2obs-{version}-macos-arm64.tar.gz"


def _numeric(version):
    return tuple(map(int, version.split(".")))


def update_formula(text, release, download_hash):
    if release.get("draft") or release.get("prerelease"):
        return text
    tag = release["tag_name"]
    version = tag.removeprefix("v")
    if tag != f"v{version}" or not VERSION.fullmatch(version):
        raise ValueError(f"Unsupported release tag: {tag}")
    current = URL_LINE.findall(text)
    if len(current) != 1 or not VERSION.fullmatch(current[0]):
        raise ValueError("Expected one formula download URL with a numeric version")
    # Fail before downloading anything when the formula cannot be updated safely.
    if len(SHA_LINE.findall(text)) != 1:
        raise ValueError("Expected one formula SHA-256")
    if _numeric(version) <= _numeric(current[0]):
        return text
    name = archive_name(version)
    assets = release["assets"]
    # The release detail response can lag behind the assets endpoint just after publication.
    if not assets and release.get("id"):
        assets = json.loads(subprocess.check_output(
            ["gh", "api", f"repos/{REPOSITORY}/releases/{release['id']}/assets"], text=True
        ))
    assets = [asset for asset in assets if asset["name"] == name]
    if len(assets) != 1 or assets[0].get("state") != "uploaded" or assets[0].get("size", 0) <= 0:
        raise ValueError(f"Release archive is not ready: {name}")
    asset = assets[0]
    url = f"https://github.com/{REPOSITORY}/releases/download/{tag}/{name}"
    if asset["browser_download_url"] != url:
        raise ValueError("Unexpected release asset URL")
    digest = download_hash(url)
    if not re.fullmatch(r"[a-f0-9]{64}", digest):
        raise ValueError("Invalid downloaded SHA-256")
    if asset.get("digest") and asset["digest"] != f"sha256:{digest}":
        raise ValueError("Downloaded archive does not match GitHub's digest")
    text, count = URL_LINE.subn(lambda _: f'  url "{url}"', text)
    if count != 1:
        raise ValueError("Expected one formula download URL")
    text, count = SHA_LINE.subn(lambda _: f'  sha256 "{digest}"', text)
    if count != 1:
        raise ValueError("Expected one formula SHA-256")
    return text


def download_hash(url):
    digest = hashlib.sha256()
    with urlopen(url, timeout=120) as response:
        for chunk in iter(lambda: response.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def main():
    if len(sys.argv) > 1:
        path = Path(sys.argv[1])
    else:
        path = Path(__file__).resolve().parents[1] / "Formula/paper2obs.rb"
    release = json.loads(subprocess.check_output(
        ["gh", "api", f"repos/{REPOSITORY}/releases/latest"], text=True
    ))
    previous = path.read_text()
    updated = update_formula(previous, release, download_hash)
    if updated == previous:
        print("Formula is already current; no commit needed.")
        return
    path.write_text(updated)
    print(f"Updated formula to {release['tag_name']}")


if __name__ == "__main__":
    main()
