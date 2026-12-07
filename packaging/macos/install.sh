#!/bin/sh
set -eu

fail() { printf '%s\n' "$*" >&2; exit 1; }
[ "$(uname -s):$(uname -m)" = Darwin:arm64 ] || fail "此发布包仅支持 Apple Silicon macOS（arm64）。"
case "${HOME:-}" in /*) ;; *) fail "需要绝对路径的 HOME。" ;; esac
bundle=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)
version=""
IFS= read -r version < "$bundle/VERSION" || true
[ -n "$version" ] || fail "发布包缺少可用的 VERSION。"
case "$version" in ''|.|..|*[!0-9A-Za-z.+_-]*) fail "发布包版本无效。" ;; esac

root="$HOME/.local/share/paper2obs"
bin="$HOME/.local/bin"
dest="$root/$version"
command="$bin/paper2obs"
program="$dest/app/paper2obs"

if [ -L "$command" ] && [ "$(readlink "$command")" = "$program" ] && [ -x "$program" ]; then
    printf 'paper2obs %s 已安装：%s\n' "$version" "$command"
    exit 0
fi
if [ -e "$command" ] || [ -L "$command" ]; then
    fail "命令入口已存在，不会覆盖：$command。可直接运行 $bundle/app/paper2obs。"
fi
if [ -e "$dest" ] || [ -L "$dest" ]; then
    fail "安装目录已存在，不会覆盖：$dest"
fi
[ "$("$bundle/app/paper2obs" --version)" = "paper2obs $version" ] || fail "发布包内 CLI 无法运行或版本不匹配。"

mkdir -p "$root" "$bin"
mkdir "$dest"
cleanup() {
    if [ ! -L "$command" ] || [ "$(readlink "$command")" != "$program" ]; then
        rm -rf -- "$dest"
    fi
}
trap cleanup EXIT
trap 'exit 1' HUP INT TERM
cp -RPp "$bundle/app" "$bundle/skills" "$bundle/paper2obs-columns.css" "$bundle/README.md" "$bundle/VERSION" \
    "$bundle/LICENSE" "$bundle/THIRD_PARTY_NOTICES.md" "$bundle/THIRD_PARTY_LICENSES" "$dest/"
ln -s "$program" "$bin/"

printf '已安装：%s -> %s\n' "$command" "$program"
case ":${PATH:-}:" in
    *":$bin:"*) ;;
    *) printf '将 %s 加入 PATH 后重启 Agent，或使用上面的完整命令路径。\n' "$bin" ;;
esac
