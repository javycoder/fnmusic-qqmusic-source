#!/usr/bin/env bash
# fnmusic-qqmusic-source 安装命令：把本仓库交给 fnmusic-ext 的 sourcectl.sh install。
#
# 用法（需要 sudo，因为要写 fnmusic-ext 的安装目录/数据卷）：
#   sudo ./install.sh                 # 安装当前仓库目录
#   sudo ./install.sh <目录 | zip | URL>
#   sudo ./install.sh --prefix /vol1/1000/fnmusic_ext   # 显式指定 fnmusic-ext 部署目录
#   sudo ./install.sh --native        # 原生形态部署（用 .venv-sources）
#   sudo ./install.sh --base /tmp/x   # 隔离目录（测试用）
#
# 定位宿主：优先 --prefix / 环境变量 FNMUSIC_BASE / /var/lib/fnmusic-ext/deployment
# 登记的 base（install.sh 写下的部署记录），都找不到时提示需要 fnmusic-ext 3.5.0+。
# 安装不会自动启用：装完后在管理页「音乐源」里选择「QQ 音乐」并保存。
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PREFIX="${FNMUSIC_BASE:-}"
NATIVE=0
BASE_ARG=""
SOURCE=""
DEPLOYMENT_FILE="${FNMUSIC_DEPLOYMENT_FILE:-/var/lib/fnmusic-ext/deployment}"

usage() {
    sed -n '2,13p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
}

while [ $# -gt 0 ]; do
    case "$1" in
        --prefix)
            [ $# -ge 2 ] || { echo "[qqmusic-install] --prefix 需要一个目录参数" >&2; exit 2; }
            PREFIX="$2"; shift 2 ;;
        --base)
            [ $# -ge 2 ] || { echo "[qqmusic-install] --base 需要一个目录参数" >&2; exit 2; }
            BASE_ARG="$2"; shift 2 ;;
        --native) NATIVE=1; shift ;;
        -h|--help) usage; exit 0 ;;
        -*) echo "[qqmusic-install] 未知参数：$1" >&2; exit 2 ;;
        *) SOURCE="$1"; shift ;;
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
    echo "[qqmusic-install] 找不到 fnmusic-ext 部署目录（需要 3.5.0 及以上，含 sourcectl.sh）。" >&2
    echo "  请用 --prefix <fnmusic-ext 安装目录> 指定，或确认 /var/lib/fnmusic-ext/deployment 已登记。" >&2
    exit 1
fi

SOURCE="${SOURCE:-$SCRIPT_DIR}"
ARGS=()
[ -n "$BASE_ARG" ] && ARGS+=(--base "$BASE_ARG")
[ "$NATIVE" -eq 1 ] && ARGS+=(--native)

echo "[qqmusic-install] 使用 fnmusic-ext：${PREFIX}"
echo "[qqmusic-install] 安装源：${SOURCE}"
exec bash "${PREFIX}/sourcectl.sh" "${ARGS[@]}" install "$SOURCE"
