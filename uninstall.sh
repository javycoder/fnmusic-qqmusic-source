#!/usr/bin/env bash
# fnmusic-qqmusic-source 卸载命令：转调 fnmusic-ext 的 sourcectl.sh uninstall qqmusic。
#
# 用法（需要 sudo）：
#   sudo ./uninstall.sh              # 卸载，保留状态目录（登录态，重装可沿用）
#   sudo ./uninstall.sh --purge      # 同时删除状态目录（登录凭据等）
#   sudo ./uninstall.sh --prefix /vol1/1000/fnmusic_ext
#   sudo ./uninstall.sh --native     # 原生形态部署
#   sudo ./uninstall.sh --base /tmp/x
#
# 若 QQ 音乐正是当前音源，卸载会先自动置空 FNMUSIC_SOURCE 并停用插件进程；
# 卸载后管理页「音乐源」里不再出现「QQ 音乐」。
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PREFIX="${FNMUSIC_BASE:-}"
NATIVE=0
PURGE=0
BASE_ARG=""
DEPLOYMENT_FILE="${FNMUSIC_DEPLOYMENT_FILE:-/var/lib/fnmusic-ext/deployment}"
SOURCE_ID="qqmusic"

usage() {
    sed -n '2,13p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
}

while [ $# -gt 0 ]; do
    case "$1" in
        --prefix)
            [ $# -ge 2 ] || { echo "[qqmusic-uninstall] --prefix 需要一个目录参数" >&2; exit 2; }
            PREFIX="$2"; shift 2 ;;
        --base)
            [ $# -ge 2 ] || { echo "[qqmusic-uninstall] --base 需要一个目录参数" >&2; exit 2; }
            BASE_ARG="$2"; shift 2 ;;
        --native) NATIVE=1; shift ;;
        --purge) PURGE=1; shift ;;
        -h|--help) usage; exit 0 ;;
        -*) echo "[qqmusic-uninstall] 未知参数：$1" >&2; exit 2 ;;
        *) SOURCE_ID="$1"; shift ;;
    esac
done

if [ -z "$PREFIX" ] && [ -f "$DEPLOYMENT_FILE" ]; then
    # 读取部署登记 JSON（{"base": "/path"}）：先试 python3 / python，都没有时用 sed 兜底。
    _json_base() {
        local py=""
        for candidate in python3 python; do
            if command -v "$candidate" >/dev/null 2>&1; then
                if "$candidate" -c 'import json,sys; print(str(json.load(open(sys.argv[1], encoding="utf-8")).get("base") or ""))' "$1" 2>/dev/null; then
                    return 0
                fi
            fi
        done
        sed -n 's/.*"base"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' "$1" 2>/dev/null | head -n1
    }
    PREFIX="$(_json_base "$DEPLOYMENT_FILE" || true)"
fi

if [ -z "$PREFIX" ] || [ ! -f "${PREFIX}/sourcectl.sh" ]; then
    echo "[qqmusic-uninstall] 找不到 fnmusic-ext 部署目录（需要 3.5.0 及以上，含 sourcectl.sh）。" >&2
    echo "  请用 --prefix <fnmusic-ext 安装目录> 指定，或确认 /var/lib/fnmusic-ext/deployment 已登记。" >&2
    exit 1
fi

ARGS=()
[ -n "$BASE_ARG" ] && ARGS+=(--base "$BASE_ARG")
[ "$NATIVE" -eq 1 ] && ARGS+=(--native)

echo "[qqmusic-uninstall] 使用 fnmusic-ext：${PREFIX}"
CMD=(bash "${PREFIX}/sourcectl.sh" "${ARGS[@]}" uninstall "$SOURCE_ID")
[ "$PURGE" -eq 1 ] && CMD+=(--purge)
exec "${CMD[@]}"
