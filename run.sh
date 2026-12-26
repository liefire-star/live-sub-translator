#!/usr/bin/env bash
# 实时字幕翻译器 启动脚本
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"
# 界面使用 GTK3；在 KDE Wayland 下通过 XWayland（x11 后端）运行，才能自由定位悬浮窗
if [ -n "${DISPLAY:-}" ]; then
    export GDK_BACKEND="${GDK_BACKEND:-x11}"
fi
export NO_AT_BRIDGE="${NO_AT_BRIDGE:-1}"
exec ./.venv/bin/python main.py "$@"
