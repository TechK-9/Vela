#!/usr/bin/env bash
# 从 PyInstaller 产物生成 Debian 安装包（.deb）。
# 用法：packaging/build_deb.sh <版本号> [产物目录]
# 产物目录默认为项目下的 dist/，其中需包含可执行文件 Vela。

set -euo pipefail

VERSION="${1:?请提供版本号，例如 1.1.1}"
PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DIST_DIR="${2:-$PROJECT_DIR/dist}"
PKG="vela"
ARCH="amd64"
OUT="$PROJECT_DIR/Vela-${VERSION}-linux-${ARCH}.deb"

if [ ! -x "$DIST_DIR/Vela" ]; then
  echo "未找到可执行文件：$DIST_DIR/Vela" >&2
  exit 1
fi

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

install -d "$WORK/DEBIAN" \
  "$WORK/opt/vela" \
  "$WORK/usr/bin" \
  "$WORK/usr/share/applications" \
  "$WORK/usr/share/icons/hicolor/256x256/apps" \
  "$WORK/usr/share/doc/$PKG"

# 程序本体放在 /opt/vela，避免与系统目录混放
cp -a "$DIST_DIR"/. "$WORK/opt/vela/"
chmod 755 "$WORK/opt/vela/Vela"

# 命令行入口
cat > "$WORK/usr/bin/$PKG" <<'LAUNCH'
#!/bin/sh
exec /opt/vela/Vela "$@"
LAUNCH
chmod 755 "$WORK/usr/bin/$PKG"

# 桌面菜单入口
cat > "$WORK/usr/share/applications/$PKG.desktop" <<'DESKTOP'
[Desktop Entry]
Type=Application
Name=Vela 词帆
GenericName=英语词汇学习
Comment=词义选择、看义选词、拼写、听音与语境辨义练习，支持间隔复习
Exec=/opt/vela/Vela
Icon=vela
Terminal=false
Categories=Education;Languages;
Keywords=English;vocabulary;word;英语;单词;
StartupWMClass=Vela
DESKTOP

if [ -f "$PROJECT_DIR/assets/icon.png" ]; then
  cp "$PROJECT_DIR/assets/icon.png" \
    "$WORK/usr/share/icons/hicolor/256x256/apps/$PKG.png"
fi

INSTALLED_SIZE="$(du -sk "$WORK/opt" | cut -f1)"
mkdir -p "$WORK/usr/share/doc/$PKG"
cat > "$WORK/usr/share/doc/$PKG/copyright" <<'COPYRIGHT'
Vela 词帆

本软件按原样提供，仅用于个人英语学习。词库与句子内容仅供学习参考。
COPYRIGHT

cat > "$WORK/DEBIAN/control" <<CONTROL
Package: $PKG
Version: $VERSION
Section: education
Priority: optional
Architecture: $ARCH
Maintainer: TechK-9 <TechK-9@users.noreply.github.com>
Installed-Size: $INSTALLED_SIZE
Depends: libgtk-3-0 | libgtk-3-0t64, libsecret-1-0 | libsecret-1-0t64, libgstreamer1.0-0
Description: Vela 词帆 - 英语词汇记忆与间隔复习桌面应用
 提供词义选择、看义选词、拼写、听音选词、语境辨义等题型，
 多词库与分组管理，艾宾浩斯间隔复习与错题本统计，
 并附带情景填空、背单词与高考拓展专项练习。
CONTROL

dpkg-deb --root-owner-group --build "$WORK" "$OUT" >/dev/null
ls -lh "$OUT"
echo "已生成 Debian 安装包：$OUT"
