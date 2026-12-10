#!/usr/bin/env bash
# Cài đặt devdeck-harness cho người dùng hiện tại (không cần quyền quản trị):
# lệnh dh vào ~/.local/bin, đơn vị systemd watchdog vào ~/.config/systemd/user,
# bật bộ giám sát và kiểm tra một lần. Chạy lại nhiều lần vẫn an toàn.
set -euo pipefail

ROOT="$(cd "$(dirname "$(realpath "$0")")/.." && pwd)"
export PATH="$HOME/.local/bin:$PATH"

echo "Cài lệnh dh..."
mkdir -p "$HOME/.local/bin"
ln -sfn "$ROOT/bin/dh" "$HOME/.local/bin/dh"

if [ $# -lt 1 ]; then
    echo "Để bật bộ giám sát cho một dự án, hãy chạy lại:"
    echo "chạy lại: scripts/install.sh <đường dẫn dự án>"
    echo "Dự án phải chứa harness/harness.toml."
    exit 0
fi

DH_REPO="$(realpath -m "$1")"
case "$DH_REPO" in
    *[!A-Za-z0-9\ _./-]*)
        echo "Đường dẫn dự án có ký tự không hỗ trợ" >&2
        exit 64
        ;;
esac
DH_BIN="$ROOT/bin/dh"

if [ ! -f "$DH_REPO/harness/harness.toml" ]; then
    echo "Lỗi: không tìm thấy $DH_REPO/harness/harness.toml. Đây không phải là dự án sản phẩm." >&2
    exit 64
fi

NAME="$(basename "$DH_REPO" | sed 's/[^A-Za-z0-9_-]/-/g')"

echo "Ghi cấu hình cho dự án $NAME..."
mkdir -p "$HOME/.config/devdeck-harness"
ENV_FILE="$HOME/.config/devdeck-harness/$NAME.env"
TMP_ENV="$(mktemp "$HOME/.config/devdeck-harness/.tmp.XXXXXX")"
printf 'DH_REPO=%s\nDH_BIN=%s\n' "$DH_REPO" "$DH_BIN" > "$TMP_ENV"
mv "$TMP_ENV" "$ENV_FILE"

echo "Sao chép bộ giám sát systemd..."
mkdir -p "$HOME/.config/systemd/user"
cp "$ROOT/systemd/devdeck-harness-watchdog@.service" \
   "$ROOT/systemd/devdeck-harness-watchdog@.timer" \
   "$HOME/.config/systemd/user/"

echo "Tải lại cấu hình systemd..."
systemctl --user daemon-reload

echo "Bật bộ giám sát tự động..."
systemctl --user enable --now "devdeck-harness-watchdog@$NAME.timer"

if [ "${DH_SKIP_WATCHDOG_RUN:-0}" != "1" ]; then
    echo "Kiểm tra bộ giám sát một lần..."
    "$DH_BIN" --repo "$DH_REPO" watchdog --once
fi

echo "Xong."
