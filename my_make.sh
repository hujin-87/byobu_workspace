#!/usr/bin/env bash
# my_make.sh —— Autotools 一键编译 + deb 打包 + 安装
#
# 可选环境变量：
#   JOBS=8                 并行编译数，默认 24
#   SKIP_INSTALL=1         只构建打包，不安装
#   OPEN_OUTPUT=0          构建后不打开 output 目录
#   OPEN_INSTALL_DIR=0     安装完成后不打开安装目录
#   INSTALL_DIR            指定安装后要打开的目录
#   PKG_NAME / VERSION / ARCH / EXTRA_DEPENDS / CONFIGURE_ARGS
#   BYOBU_OWNER / BYOBU_GROUP  指定安装用户和组
#   ./my_make.sh clean     清理 build/dist/output

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BUILD_DIR="$ROOT/build/autotools"
DIST_DIR="$ROOT/dist"
OUTPUT_DIR="$ROOT/output"
JOBS="${JOBS:-24}"

APP_NAME="${APP_NAME:-byobu}"
PKG_NAME="${PKG_NAME:-byobu}"
ARCH="${ARCH:-all}"
VERSION="${VERSION:-}"
BIN="${BIN:-$ROOT/usr/bin/byobu}"
EXTRA_DEPENDS="${EXTRA_DEPENDS:-}"
read -r -a CONFIGURE_ARGS <<< "${CONFIGURE_ARGS:---prefix=/usr --sysconfdir=/etc --localstatedir=/var}"

DATADIR_NAME="${DATADIR_NAME:-$PKG_NAME}"
OWNER_VAR="${PKG_NAME^^}_OWNER"
OWNER_VAR="${OWNER_VAR//-/_}"
GROUP_VAR="${PKG_NAME^^}_GROUP"
GROUP_VAR="${GROUP_VAR//-/_}"
log() { printf '\n\033[1;34m==> %s\033[0m\n' "$*"; }
warn() { printf '\033[1;33m[警告] %s\033[0m\n' "$*" >&2; }

if [[ "${1:-}" == "clean" ]]; then
    rm -rf "$ROOT/build" "$DIST_DIR" "$OUTPUT_DIR"
    echo "已清理 build、dist、output"
    exit 0
fi

if [[ -z "$VERSION" ]]; then
    VERSION="$(sed -n 's/^AC_INIT(\[byobu\], \[\([^]]*\)\].*/\1/p' "$ROOT/configure.ac" | head -1)"
    VERSION="${VERSION:-1.0.0}"
fi

for tool in autoreconf automake autoconf make dpkg-deb sudo python3; do
    command -v "$tool" >/dev/null 2>&1 || {
        echo "缺少工具：$tool" >&2
        exit 1
    }
done

# ---------------------------------------------------------------- 1. 终止进程
kill_project_processes() {
    local root_real
    root_real="$(readlink -f "$ROOT")"
    local -a targets=()
    local exe path pid
    local self=$$

    for exe in /proc/[0-9]*/exe; do
        path="$(readlink -f "$exe" 2>/dev/null || true)"
        [[ -z "$path" ]] && continue
        pid="${exe#/proc/}"; pid="${pid%/exe}"
        [[ "$pid" == "$self" ]] && continue
        if [[ "$path" == "$root_real"/* ]]; then
            targets+=("$pid")
        fi
    done

    while read -r pid; do
        [[ -z "$pid" || "$pid" == "$self" ]] && continue
        targets+=("$pid")
    done < <(pgrep -x "$APP_NAME" 2>/dev/null || true)

    if (( ${#targets[@]} == 0 )); then
        echo "$APP_NAME 未在运行"
        return 0
    fi

    mapfile -t targets < <(printf '%s\n' "${targets[@]}" | sort -u)
    echo "正在结束 ${#targets[@]} 个进程: ${targets[*]}"
    kill -TERM "${targets[@]}" 2>/dev/null || true

    local i alive
    for i in $(seq 1 30); do
        alive=0
        for pid in "${targets[@]}"; do
            kill -0 "$pid" 2>/dev/null && alive=1
        done
        (( alive == 0 )) && break
        sleep 0.1
    done
    for pid in "${targets[@]}"; do
        if kill -0 "$pid" 2>/dev/null; then
            warn "进程 $pid 未响应 TERM，强制结束"
            kill -9 "$pid" 2>/dev/null || true
        fi
    done
    sleep 0.2
    echo "进程已结束"
}

# ---------------------------------------------------------------- 2. 编译
build_project() {
    log "生成 Autotools 构建文件"
    ( cd "$ROOT" && ./autogen.sh )

    log "配置构建目录：$BUILD_DIR"
    mkdir -p "$BUILD_DIR"
    if [[ ! -f "$BUILD_DIR/Makefile" ]] || [[ "$ROOT/configure.ac" -nt "$BUILD_DIR/Makefile" ]]; then
        ( cd "$BUILD_DIR" && "$ROOT/configure" "${CONFIGURE_ARGS[@]}" )
    fi

    log "编译（-j$JOBS）"
    make -C "$BUILD_DIR" -j"$JOBS"

    if grep -q '^check-local:' "$BUILD_DIR/Makefile" || grep -q '^check-am:' "$BUILD_DIR/Makefile"; then
        log "运行测试"
        make -C "$BUILD_DIR" check -j"$JOBS"
    fi

    BIN="$BUILD_DIR/usr/bin/byobu"
    [[ -f "$BIN" ]] || {
        echo "构建失败：找不到脚本 $BIN" >&2
        exit 1
    }
    echo "构建脚本: $BIN"
}

detect_depends() {
    local -a deps=(bash python3 tmux screen)
    local script shebang recommends=""

    while IFS= read -r -d '' script; do
        IFS= read -r shebang < "$script" || true
        case "$shebang" in
            *python3*) deps+=(python3); break ;;
        esac
    done < <(find "$PKG_ROOT/usr" -type f -print0 2>/dev/null)

    if find "$PKG_ROOT/usr" -type f -name '*.py' -print -quit 2>/dev/null | grep -q .; then
        deps+=(python3)
    fi
    if [[ -d "$PKG_ROOT/usr/share/trustmux" ]]; then
        deps+=(python3-tornado python3-cryptography)
    fi
    if find "$PKG_ROOT/usr" -type f -print0 2>/dev/null \
        | xargs -0 grep -l 'import newt\|from newt\|import snack' 2>/dev/null | grep -q .; then
        recommends="python3-newt"
    fi

    local dep
    local -a unique=()
    for dep in "${deps[@]}" $EXTRA_DEPENDS; do
        [[ " ${unique[*]} " == *" $dep "* ]] || unique+=("$dep")
    done
    local IFS=', '
    printf '%s\n%s' "${unique[*]}" "$recommends"
}

open_directory() {
    local dir="$1"
    [[ -d "$dir" ]] || {
        warn "目录不存在，跳过打开: $dir"
        return 0
    }
    if command -v xdg-open >/dev/null 2>&1; then
        xdg-open "$dir" >/dev/null 2>&1 &
    elif command -v nautilus >/dev/null 2>&1; then
        nautilus "$dir" >/dev/null 2>&1 &
    elif command -v dolphin >/dev/null 2>&1; then
        dolphin "$dir" >/dev/null 2>&1 &
    else
        warn "没有可用的文件管理器，请手动打开: $dir"
    fi
}

# ---------------------------------------------------------------- 主流程
kill_project_processes
build_project

# ---------------------------------------------------------------- 3. 打包 deb
log "安装到临时目录并打包 deb"
PKG_ROOT="$DIST_DIR/${PKG_NAME}_${VERSION}_${ARCH}"
rm -rf "$PKG_ROOT"
mkdir -p "$PKG_ROOT/DEBIAN" "$PKG_ROOT"

make -C "$BUILD_DIR" install DESTDIR="$PKG_ROOT"

[[ -x "$PKG_ROOT/usr/bin/$APP_NAME" ]] || {
    echo "打包失败：install 未生成 /usr/bin/$APP_NAME" >&2
    exit 1
}
BIN="$PKG_ROOT/usr/bin/$APP_NAME"
echo "可执行文件: $BIN"

mapfile -t DEP_INFO < <(detect_depends)
DEPENDS="${DEP_INFO[0]:-}"
RECOMMENDS="${DEP_INFO[1]:-}"

cat > "$PKG_ROOT/DEBIAN/control" <<EOF
Package: $PKG_NAME
Version: $VERSION
Section: utils
Priority: optional
Architecture: $ARCH
Maintainer: $PKG_NAME <$PKG_NAME@localhost>
Depends: $DEPENDS
Recommends: $RECOMMENDS
Description: text-based window manager and terminal multiplexer
 Byobu provides enhanced profiles, keybindings, status notifications,
 and the Trustmux mobile companion daemon.
EOF

cat > "$PKG_ROOT/DEBIAN/postinst" <<'POSTINST_EOF'
#!/bin/sh
set -e

TARGET_USER="${BYOBU_OWNER:-${SUDO_USER:-}}"
TARGET_GROUP="${BYOBU_GROUP:-}"

if [ -z "$TARGET_USER" ] && [ -n "${PKEXEC_UID:-}" ]; then
    TARGET_USER="$(getent passwd "$PKEXEC_UID" | cut -d: -f1)"
fi
if [ -z "$TARGET_USER" ] && [ -n "${LOGNAME:-}" ] && [ "$LOGNAME" != "root" ]; then
    TARGET_USER="$LOGNAME"
fi
if [ -z "$TARGET_USER" ] && command -v logname >/dev/null 2>&1; then
    CANDIDATE="$(logname 2>/dev/null || true)"
    if [ -n "$CANDIDATE" ] && [ "$CANDIDATE" != "root" ]; then
        TARGET_USER="$CANDIDATE"
    fi
fi
if [ -z "$TARGET_USER" ]; then
    TARGET_USER="$(getent passwd | awk -F: '$3 >= 1000 && $3 < 60000 && $7 !~ /(nologin|false)$/ {print $1; exit}')"
fi
if [ -z "$TARGET_USER" ] || ! id "$TARGET_USER" >/dev/null 2>&1; then
    echo "byobu: 未识别出安装用户，数据目录保持 root 所有" >&2
    exit 0
fi
if [ -z "$TARGET_GROUP" ]; then
    TARGET_GROUP="$(id -gn "$TARGET_USER")"
fi

for DATA_DIR in /usr/share/byobu /usr/share/trustmux; do
    if [ -d "$DATA_DIR" ]; then
        chown -R "$TARGET_USER:$TARGET_GROUP" "$DATA_DIR"
        find "$DATA_DIR" -type d -exec chmod u+rwx,go+rx {} + 2>/dev/null || true
        find "$DATA_DIR" -type f -exec chmod u+rw,go+r {} + 2>/dev/null || true
        echo "byobu: $DATA_DIR 已归属 $TARGET_USER:$TARGET_GROUP"
    fi
done
POSTINST_EOF
chmod 0755 "$PKG_ROOT/DEBIAN/postinst"

DEB_FILE="$DIST_DIR/${PKG_NAME}_${VERSION}_${ARCH}.deb"
if dpkg-deb --help 2>&1 | grep -q 'root-owner-group'; then
    dpkg-deb --root-owner-group --build "$PKG_ROOT" "$DEB_FILE"
else
    dpkg-deb --build "$PKG_ROOT" "$DEB_FILE"
fi

mkdir -p "$OUTPUT_DIR"
OUTPUT_DEB="$OUTPUT_DIR/$(basename "$DEB_FILE")"
mv -f "$DEB_FILE" "$OUTPUT_DEB"

printf '\n构建完成：\n  可执行文件: %s\n  安装包:     %s\n' "$BIN" "$OUTPUT_DEB"

if [[ "${OPEN_OUTPUT:-1}" == "1" ]]; then
    open_directory "$OUTPUT_DIR"
fi

# ---------------------------------------------------------------- 4. 安装
if [[ "${SKIP_INSTALL:-0}" == "1" ]]; then
    echo "已跳过安装（SKIP_INSTALL=1）"
    exit 0
fi

INSTALL_OWNER="${!OWNER_VAR:-${INSTALL_OWNER:-$(id -un)}}"
if [[ "$INSTALL_OWNER" == "root" && -n "${SUDO_USER:-}" ]]; then
    INSTALL_OWNER="$SUDO_USER"
fi
INSTALL_GROUP="${!GROUP_VAR:-${INSTALL_GROUP:-$(id -gn "$INSTALL_OWNER" 2>/dev/null || id -gn)}}"
INSTALL_DIR="${INSTALL_DIR:-/usr/share/$DATADIR_NAME}"

log "安装：sudo dpkg -i $OUTPUT_DEB"
if sudo env "${OWNER_VAR}=$INSTALL_OWNER" "${GROUP_VAR}=$INSTALL_GROUP" dpkg -i "$OUTPUT_DEB"; then
    echo "安装完成: $PKG_NAME $VERSION"
else
    warn "dpkg 安装失败，尝试补齐依赖：sudo apt-get -f install -y"
    sudo apt-get -f install -y
    sudo env "${OWNER_VAR}=$INSTALL_OWNER" "${GROUP_VAR}=$INSTALL_GROUP" dpkg -i "$OUTPUT_DEB"
    echo "安装完成: $PKG_NAME $VERSION"
fi

if [[ "$(dpkg-query -W -f='${Status} ${Version}' "$PKG_NAME" 2>/dev/null || true)" \
    != "install ok installed $VERSION" ]]; then
    echo "安装校验失败：$PKG_NAME $VERSION" >&2
    exit 1
fi

echo "安装目录: $INSTALL_DIR"
if [[ "${OPEN_INSTALL_DIR:-1}" == "1" ]]; then
    open_directory "$INSTALL_DIR"
fi
