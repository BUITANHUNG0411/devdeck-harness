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

echo "Sao chép bộ giám sát systemd..."
mkdir -p "$HOME/.config/systemd/user"
cp "$ROOT/systemd/devdeck-harness-watchdog.service" \
   "$ROOT/systemd/devdeck-harness-watchdog.timer" \
   "$HOME/.config/systemd/user/"

echo "Tải lại cấu hình systemd..."
systemctl --user daemon-reload

echo "Bật bộ giám sát tự động..."
systemctl --user enable --now devdeck-harness-watchdog.timer

echo "Kiểm tra bộ giám sát một lần..."
(cd "$ROOT" && dh watchdog --once)

echo "Xong."
