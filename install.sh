#!/usr/bin/env bash
# 实时字幕翻译器 安装脚本
# 作用：创建 .venv 虚拟环境（复用系统的 GTK3 绑定）→ 安装 Python 依赖 →
#       生成应用菜单和桌面快捷方式。
# 不需要 sudo，也不会改动系统目录（除当前用户的应用菜单与桌面外）。
set -euo pipefail

APP_DIR="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
PY="${PYTHON:-python3}"
VENV="$APP_DIR/.venv"
GTK_PKGS="python3-gi python3-gi-cairo python3-cairo gir1.2-gtk-3.0"

echo "==> 项目目录：$APP_DIR"

if ! command -v "$PY" >/dev/null 2>&1; then
    echo "错误：找不到 $PY，请先安装 Python 3.10 及以上版本。" >&2
    exit 1
fi

# 界面用 GTK3（PyGObject + pycairo）绘制毛玻璃效果，由系统 Python 提供；
# 这些绑定通过 gobject-introspection 加载系统库，装在 venv 里通常无法正常工作。
check_gtk() {
    "$1" - <<'EOF' >/dev/null 2>&1
import cairo, gi
gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GdkPixbuf", "2.0")
gi.require_version("Pango", "1.0")
gi.require_version("PangoCairo", "1.0")
from gi.repository import Gtk, Gdk, GdkPixbuf, GLib, Pango, PangoCairo  # noqa: F401
assert Gtk.get_major_version() == 3
EOF
}

if ! check_gtk "$PY"; then
    echo "错误：当前 Python（$PY）缺少 GTK3 界面所需的系统组件。" >&2
    echo "      在 Debian/Ubuntu 上请让管理员安装：" >&2
    echo "          sudo apt install $GTK_PKGS" >&2
    echo "      （Fedora 等发行版对应 python3-gobject gtk3 等包。）" >&2
    exit 1
fi

if [ ! -x "$VENV/bin/python" ]; then
    echo "==> 创建虚拟环境 .venv（--system-site-packages，以复用系统的 GTK3 绑定）"
    "$PY" -m venv --system-site-packages "$VENV"
fi

# 兼容旧版安装脚本创建的 venv：打开 system-site-packages；仍不行就重建
if ! "$VENV/bin/python" -c "import gi, cairo" >/dev/null 2>&1; then
    echo "==> 让 .venv 复用系统已安装的 GTK3 绑定"
    if [ -f "$VENV/pyvenv.cfg" ] && grep -q "^include-system-site-packages" "$VENV/pyvenv.cfg"; then
        sed -i 's/^include-system-site-packages = false/include-system-site-packages = true/' "$VENV/pyvenv.cfg"
    fi
    if ! "$VENV/bin/python" -c "import gi, cairo" >/dev/null 2>&1; then
        echo "==> 旧虚拟环境无法复用系统组件，重新创建 .venv"
        rm -rf "$VENV"
        "$PY" -m venv --system-site-packages "$VENV"
    fi
fi
if ! check_gtk "$VENV/bin/python"; then
    echo "错误：虚拟环境里的 Python 无法加载 GTK3，请确认已安装：$GTK_PKGS" >&2
    exit 1
fi

echo "==> 安装 Python 依赖（首次运行需要下载约 80 MB）"
"$VENV/bin/python" -m pip install --upgrade pip >/dev/null 2>&1 || true
"$VENV/bin/python" -m pip install -r "$APP_DIR/requirements.txt"

chmod +x "$APP_DIR/run.sh" "$APP_DIR/main.py" 2>/dev/null || true

# ---------------------------------------------------------------- 桌面快捷方式
APP_NAME="实时字幕翻译器"
EXEC_PATH="$APP_DIR/run.sh"
ICON_PATH="$APP_DIR/assets/icon.png"
if [[ "$EXEC_PATH" == *" "* ]]; then
    EXEC_LINE="\"$EXEC_PATH\""
else
    EXEC_LINE="$EXEC_PATH"
fi

APPS_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
mkdir -p "$APPS_DIR"
MENU_FILE="$APPS_DIR/live-sub-translator.desktop"

cat > "$MENU_FILE" <<EOF
[Desktop Entry]
Type=Application
Version=1.0
Name=$APP_NAME
Name[en]=Live Subtitle Translator
GenericName=实时字幕翻译
Comment=框选屏幕区域，实时识别并翻译成悬浮字幕
Exec=$EXEC_LINE
Icon=$ICON_PATH
Terminal=false
Categories=Utility;Accessibility;
Keywords=subtitle;translate;ocr;caption;字幕;翻译;
StartupNotify=true
StartupWMClass=live-sub-translator
EOF
chmod +x "$MENU_FILE"
echo "==> 已写入应用菜单：$MENU_FILE"

DESKTOP_DIR="$(xdg-user-dir DESKTOP 2>/dev/null || true)"
if [ -z "$DESKTOP_DIR" ] || [ ! -d "$DESKTOP_DIR" ]; then
    for cand in "$HOME/桌面" "$HOME/Desktop"; do
        if [ -d "$cand" ]; then DESKTOP_DIR="$cand"; break; fi
    done
fi
if [ -n "$DESKTOP_DIR" ] && [ -d "$DESKTOP_DIR" ]; then
    DESKTOP_FILE="$DESKTOP_DIR/live-sub-translator.desktop"
    cp "$MENU_FILE" "$DESKTOP_FILE"
    chmod +x "$DESKTOP_FILE"
    # 告诉 KDE/Plasma 这是可信的启动器（失败也无妨）
    command -v gio >/dev/null 2>&1 && gio set "$DESKTOP_FILE" metadata::trusted true >/dev/null 2>&1 || true
    echo "==> 已写入桌面快捷方式：$DESKTOP_FILE"
else
    echo "==> 未找到桌面目录，跳过桌面快捷方式（应用菜单中仍可找到）"
fi

command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database "$APPS_DIR" >/dev/null 2>&1 || true

echo
echo "安装完成！"
echo "  · 启动：双击桌面上的「$APP_NAME」，或在应用菜单中搜索，或运行：$APP_DIR/run.sh"
echo "  · 自检：$APP_DIR/run.sh --check"
