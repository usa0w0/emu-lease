#!/bin/sh
# emu-lease のコマンドとスキルを、ホームディレクトリにリンクする。何度実行してもよい。
set -eu

root=$(cd "$(dirname "$0")" && pwd -P)

link() {
    target=$1
    path=$2
    if [ -e "$path" ] && [ ! -L "$path" ]; then
        echo "すでに別のものがあるため、中止しました: $path" >&2
        exit 1
    fi
    mkdir -p "$(dirname "$path")"
    ln -sfn "$target" "$path"
    echo "リンクしました: $path"
}

link "$root/bin/emu-lease" "$HOME/.local/bin/emu-lease"
link "$root/skills/emu-lease" "$HOME/.claude/skills/emu-lease"
link "$root/skills/emu-lease" "$HOME/.copilot/skills/emu-lease"

case ":$PATH:" in
*":$HOME/.local/bin:"*) ;;
*) echo "PATH に $HOME/.local/bin を追加してください" ;;
esac
