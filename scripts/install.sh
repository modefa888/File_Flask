#!/usr/bin/env bash
# ==============================================================================
# File_Flask 一键安装并运行脚本 —— SQLite 版（Linux / macOS）
#
# 本文件为 install_sqlite.sh 的兼容入口（内容一致），保留旧的一键命令可用。
# 使用 SQLite 内置数据库（data/storage/store.db），无需额外安装数据库服务。
# 需要 MySQL 版本请使用 install_mysql.sh。
#
# 远程服务器一键安装并启动：
#   curl -fsSL --connect-timeout 10 --max-time 60 https://raw.githubusercontent.com/modefa888/File_Flask/main/scripts/install_sqlite.sh | bash
#
# 带参数示例：
#   curl -fsSL --connect-timeout 10 --max-time 60 https://raw.githubusercontent.com/modefa888/File_Flask/main/scripts/install_sqlite.sh \
#     | PORT=8080 AUTH_PASSWORD='你的密码' INSTALL_DIR=/opt/file_flask bash
#
# 本机运行 / 查看帮助：
#   bash scripts/install_sqlite.sh
#   bash scripts/install_sqlite.sh --help
#
# 所有配置均可通过环境变量覆盖，重复执行会更新代码、保留 .env 与 data/ 数据。
# 需要 MySQL 版本请使用 install_mysql.sh。
# ==============================================================================
set -euo pipefail

if [ "${1:-}" = "-h" ] || [ "${1:-}" = "--help" ]; then
    cat <<'EOF'
File_Flask 一键安装并运行 —— SQLite 版（无需数据库服务）

用法:
  curl -fsSL --connect-timeout 10 --max-time 60 https://raw.githubusercontent.com/modefa888/File_Flask/main/scripts/install_sqlite.sh | bash
  curl -fsSL .../install_sqlite.sh | PORT=8080 AUTH_PASSWORD='你的密码' bash
  bash scripts/install_sqlite.sh

环境变量:
  INSTALL_DIR          安装目录，默认 $HOME/file_flask
  REPO_URL             仓库地址，默认 https://github.com/modefa888/File_Flask.git
  GIT_MIRROR           自定义 Git 加速镜像前缀或完整 URL，例如 https://ghproxy.net/
  GIT_AUTO_MIRROR      设为 0 关闭自动镜像探测，直接走 REPO_URL（默认 1，自动探测国内镜像）
  BRANCH               分支，默认 main
  PORT                 服务端口，默认 5001（首次写入 .env，之后仅显式传入时更新）
  HOST                 监听地址，默认 0.0.0.0
  AUTH_USERNAME        登录账号，默认 admin
  AUTH_PASSWORD        登录密码，默认 admin123（建议修改）
  DEFAULT_START_PATH   默认起始目录，默认 /
  ENABLE_EXEC          是否允许在服务器执行命令，默认 true（公网暴露建议 false）
  RUN_MODE             运行方式: auto(默认) | systemd | nohup | foreground
  SERVICE_NAME         systemd 服务名，默认 file_flask
  INSTALL_PLAYWRIGHT   设为 1 时额外安装 Chromium 内核（默认跳过，约 150MB）
  SKIP_START           设为 1 时只安装不启动
  SKIP_DEPS            设为 1 时跳过系统依赖安装
  PYTHON_BIN           指定 python3 路径
  PIP_INDEX_URL        自定义 pip 源，例如 https://pypi.tuna.tsinghua.edu.cn/simple

说明:
  .env 与 data/ 不会随代码更新被覆盖；后台运行日志在 <INSTALL_DIR>/logs/run.log。
EOF
    exit 0
fi

# ---------- 输出辅助 ----------
log()  { printf '\033[1;32m[install]\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m[warn]\033[0m %s\n' "$*" >&2; }
die()  { printf '\033[1;31m[error]\033[0m %s\n' "$*" >&2; exit 1; }

# ---------- 记录用户显式传入的配置（用于幂等更新 .env） ----------
EXPLICIT_KEYS=()
for _k in PORT HOST AUTH_USERNAME AUTH_PASSWORD DEFAULT_START_PATH ENABLE_EXEC DEBUG; do
    if [ -n "${!_k+x}" ]; then
        EXPLICIT_KEYS+=("$_k")
    fi
done
unset _k

# ---------- 默认配置 ----------
REPO_URL="${REPO_URL:-https://github.com/modefa888/File_Flask.git}"
BRANCH="${BRANCH:-main}"
INSTALL_DIR="${INSTALL_DIR:-$HOME/file_flask}"
PORT="${PORT:-5001}"
HOST="${HOST:-0.0.0.0}"
DEFAULT_START_PATH="${DEFAULT_START_PATH:-/}"
AUTH_USERNAME="${AUTH_USERNAME:-admin}"
AUTH_PASSWORD="${AUTH_PASSWORD:-admin123}"
ENABLE_EXEC="${ENABLE_EXEC:-true}"
DEBUG="${DEBUG:-false}"
SERVICE_NAME="${SERVICE_NAME:-file_flask}"
RUN_MODE="${RUN_MODE:-auto}"
INSTALL_PLAYWRIGHT="${INSTALL_PLAYWRIGHT:-0}"
SKIP_START="${SKIP_START:-0}"
SKIP_DEPS="${SKIP_DEPS:-0}"
PYTHON_BIN="${PYTHON_BIN:-}"


# ---------- Git 仓库自动加速（国内镜像探测，clone 与 fetch 均走加速源） ----------
GIT_MIRRORS=(
    "https://ghproxy.net/"
    "https://gh-proxy.com/"
    "https://ghfast.top/"
    "https://hub.gitmirror.com/"
    "https://gitclone.com/"
)
git_mirror_url() {
    local mirror="$1" repo="$2" tail
    tail="${repo#https://github.com/}"
    if [ "$mirror" = "https://gitclone.com/" ]; then
        printf '%sgithub.com/%s' "$mirror" "$tail"
    else
        printf '%s%s' "$mirror" "$repo"
    fi
}
git_probe() {
    if command -v timeout >/dev/null 2>&1; then
        timeout 12 git -c http.lowSpeedLimit=1000 -c http.lowSpeedTime=8             ls-remote --heads "$1" "$BRANCH" >/dev/null 2>&1
    else
        git -c http.lowSpeedLimit=1000 -c http.lowSpeedTime=8             ls-remote --heads "$1" "$BRANCH" >/dev/null 2>&1
    fi
}
GIT_SOURCE="$REPO_URL"
if [ -n "${GIT_MIRROR:-}" ]; then
    case "$GIT_MIRROR" in
        http*) GIT_SOURCE="$GIT_MIRROR" ;;
        *)     GIT_SOURCE="$(git_mirror_url "$GIT_MIRROR" "$REPO_URL")" ;;
    esac
    log "使用指定 Git 镜像: $GIT_SOURCE"
elif [ "${GIT_AUTO_MIRROR:-1}" != "0" ] && [[ "$REPO_URL" == https://github.com/* ]]; then
    log "探测国内 Git 加速镜像..."
    for _gm in "${GIT_MIRRORS[@]}"; do
        _cand="$(git_mirror_url "$_gm" "$REPO_URL")"
        if git_probe "$_cand"; then
            GIT_SOURCE="$_cand"
            log "已选用 Git 加速镜像: $_gm"
            break
        fi
    done
    unset _gm _cand
    [ "$GIT_SOURCE" = "$REPO_URL" ] && warn "加速镜像均不可用，回退官方源（可能较慢）"
fi

log "安装目录: $INSTALL_DIR"
log "仓库地址: $REPO_URL (分支: $BRANCH)"
log "Git 拉取源: $GIT_SOURCE"
log "存储后端: SQLite (data/storage/store.db)"
log "默认端口: $HOST:$PORT（已有 .env 时以 .env 为准，显式传 PORT 可覆盖）"

# ---------- 权限辅助 ----------
run_root() {
    if [ "$(id -u)" -eq 0 ]; then
        "$@"
    else
        if ! command -v sudo >/dev/null 2>&1; then
            die "需要 root 权限安装系统依赖，但当前没有 sudo，请先安装 sudo 或切换 root 执行"
        fi
        sudo "$@"
    fi
}

# ---------- 系统依赖 ----------
install_system_packages() {
    [ "$SKIP_DEPS" = "1" ] && { warn "已跳过系统依赖安装 (SKIP_DEPS=1)"; return 0; }
    local mgr=""
    if command -v apt-get >/dev/null 2>&1; then
        mgr="apt"
    elif command -v dnf >/dev/null 2>&1; then
        mgr="dnf"
    elif command -v yum >/dev/null 2>&1; then
        mgr="yum"
    elif command -v apk >/dev/null 2>&1; then
        mgr="apk"
    elif command -v pacman >/dev/null 2>&1; then
        mgr="pacman"
    elif command -v zypper >/dev/null 2>&1; then
        mgr="zypper"
    elif command -v brew >/dev/null 2>&1; then
        mgr="brew"
    else
        die "未识别的包管理器，请手动安装 python3、python3-pip、python3-venv、git"
    fi

    log "使用包管理器 $mgr 安装依赖: $*"
    case "$mgr" in
        apt)    run_root apt-get update -qq
                run_root env DEBIAN_FRONTEND=noninteractive apt-get install -y -qq "$@" ;;
        dnf)    run_root dnf install -y "$@" ;;
        yum)    run_root yum install -y "$@" ;;
        apk)    run_root apk add --no-cache "$@" ;;
        pacman) run_root pacman -Sy --noconfirm "$@" ;;
        zypper) run_root zypper -n install "$@" ;;
        brew)   brew install "$@" ;;
    esac
}

# 先确保 git 存在（用于拉取/更新代码）
if ! command -v git >/dev/null 2>&1; then
    install_system_packages git
fi
command -v git >/dev/null 2>&1 || die "git 安装失败"

#  python3 检查与安装
if [ -z "$PYTHON_BIN" ]; then
    PYTHON_BIN="$(command -v python3 || true)"
fi
if [ -z "$PYTHON_BIN" ]; then
    install_system_packages python3
    PYTHON_BIN="$(command -v python3 || true)"
fi
[ -n "$PYTHON_BIN" ] || die "python3 不存在，请先安装 Python 3.8+"

if ! "$PYTHON_BIN" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)' 2>/dev/null; then
    die "Python 版本过低（需要 >= 3.8），当前: $("$PYTHON_BIN" --version 2>&1)"
fi
log "Python: $("$PYTHON_BIN" --version 2>&1)"

# venv / pip 可用性探测（真正创建一次临时虚拟环境，避免 --help 误判）
venv_works() {
    local tmp
    tmp="$(mktemp -d)" || return 1
    if "$PYTHON_BIN" -m venv "$tmp/probe" >/dev/null 2>&1 \
        && [ -x "$tmp/probe/bin/python" ] \
        && "$tmp/probe/bin/python" -m pip --version >/dev/null 2>&1; then
        rm -rf "$tmp"
        return 0
    fi
    rm -rf "$tmp"
    return 1
}

PYVER="$("$PYTHON_BIN" -c 'import sys; print("%d.%d" % sys.version_info[:2])')"
if ! venv_works; then
    if [ "$SKIP_DEPS" = "1" ]; then
        die "Python 缺少可用的 venv/ensurepip，且 SKIP_DEPS=1 已跳过依赖安装"
    fi
    log "检测到 Python 缺少 venv/ensurepip，正在安装系统依赖..."
    if command -v apt-get >/dev/null 2>&1; then
        install_system_packages python3-venv python3-pip python3-dev build-essential
        venv_works || install_system_packages "python${PYVER}-venv"
    elif command -v dnf >/dev/null 2>&1 || command -v yum >/dev/null 2>&1; then
        install_system_packages python3-pip python3-devel gcc
    elif command -v apk >/dev/null 2>&1; then
        install_system_packages py3-pip py3-venv python3-dev build-base
    elif command -v pacman >/dev/null 2>&1; then
        install_system_packages python-pip base-devel
    elif command -v zypper >/dev/null 2>&1; then
        install_system_packages python3-pip python3-devel gcc
    elif command -v brew >/dev/null 2>&1; then
        :
    else
        die "当前 Python 缺少可用的 venv/ensurepip，请手动安装后重跑"
    fi
    venv_works || die "venv 仍不可用，请手动执行: apt install python${PYVER}-venv python3-pip 后重跑"
fi

# ---------- 获取代码 ----------
mkdir -p "$(dirname "$INSTALL_DIR")"
if [ -d "$INSTALL_DIR/.git" ]; then
    log "更新已有代码..."
    git -C "$INSTALL_DIR" fetch --depth 1 "$GIT_SOURCE" "$BRANCH" || die "拉取代码失败，请检查网络与仓库地址"
    if ! git -C "$INSTALL_DIR" merge --ff-only FETCH_HEAD 2>/dev/null; then
        if [ -n "$(git -C "$INSTALL_DIR" status --porcelain --untracked-files=no)" ]; then
            warn "本地代码有未提交改动，无法快进合并，保留现有代码"
        else
            # 远端分支被强制更新或历史重写（forced update / unrelated histories）
            # .env、data/、.venv 均在 .gitignore 中，reset 不会删除用户数据
            log "远端分支历史已更新，安全重置代码到最新版本（保留 .env 与 data/）..."
            git -C "$INSTALL_DIR" reset --hard FETCH_HEAD || die "重置代码失败"
        fi
    fi
elif [ -e "$INSTALL_DIR" ]; then
    if [ -z "$(ls -A "$INSTALL_DIR")" ]; then
        log "目录已存在且为空，直接克隆..."
        git clone --depth 1 --branch "$BRANCH" "$GIT_SOURCE" "$INSTALL_DIR" \
            || die "克隆失败，请检查仓库地址与分支: $GIT_SOURCE ($BRANCH)"
        git -C "$INSTALL_DIR" remote set-url origin "$REPO_URL"
    else
        die "目录 $INSTALL_DIR 已存在且不是本项目的 Git 仓库，为避免覆盖数据已中止；请更换 INSTALL_DIR 或手动移走该目录"
    fi
else
    log "克隆仓库..."
    git clone --depth 1 --branch "$BRANCH" "$GIT_SOURCE" "$INSTALL_DIR" \
        || die "克隆失败，请检查仓库地址与分支: $GIT_SOURCE ($BRANCH)"
    git -C "$INSTALL_DIR" remote set-url origin "$REPO_URL"
fi

[ -f "$INSTALL_DIR/run.py" ] && [ -f "$INSTALL_DIR/requirements.txt" ] \
    || die "$INSTALL_DIR 下缺少 run.py / requirements.txt，可能不是 File_Flask 项目"

# ---------- Python 虚拟环境与依赖 ----------
VENV_DIR="$INSTALL_DIR/.venv"
VENV_PYTHON="$VENV_DIR/bin/python"
if [ ! -x "$VENV_PYTHON" ] || ! "$VENV_PYTHON" -m pip --version >/dev/null 2>&1; then
    log "创建虚拟环境..."
    if [ -e "$VENV_DIR" ]; then
        rm -rf "$VENV_DIR"
    fi
    "$PYTHON_BIN" -m venv "$VENV_DIR" \
        || die "创建虚拟环境失败，请安装 python${PYVER}-venv（Debian/Ubuntu: apt install python${PYVER}-venv）后重跑"
fi

# ---------- pip 源自动选择（官方源不通时自动回退国内镜像） ----------
PIP_MIRRORS=(
    "https://pypi.tuna.tsinghua.edu.cn/simple"
    "https://mirrors.aliyun.com/pypi/simple/"
    "https://repo.huaweicloud.com/repository/pypi/simple"
)
url_reachable() {
    "$VENV_PYTHON" - "$1" <<'PY' >/dev/null 2>&1
import sys, urllib.request
try:
    r = urllib.request.urlopen(sys.argv[1], timeout=4)
    r.read(1)
except Exception:
    sys.exit(1)
PY
}
PIP_OPTS=(--timeout 30 --retries 3)
if [ -n "${PIP_INDEX_URL:-}" ]; then
    PIP_OPTS+=(--index-url "$PIP_INDEX_URL")
    log "使用指定 pip 源: $PIP_INDEX_URL"
elif ! url_reachable "https://pypi.org/simple/"; then
    _mirror=""
    for _m in "${PIP_MIRRORS[@]}"; do
        if url_reachable "$_m"; then
            _mirror="$_m"
            break
        fi
    done
    if [ -n "$_mirror" ]; then
        PIP_OPTS+=(--index-url "$_mirror")
        log "PyPI 官方源不可达，自动切换镜像: $_mirror"
    fi
fi

log "安装 Python 依赖..."
"$VENV_PYTHON" -m pip install "${PIP_OPTS[@]}" --upgrade pip -q \
    || warn "pip 升级失败（非必需，继续安装依赖）"
if ! "$VENV_PYTHON" -m pip install "${PIP_OPTS[@]}" -r "$INSTALL_DIR/requirements.txt" -q; then
    warn "当前 pip 源安装失败，尝试备用国内镜像..."
    _ok=0
    for _m in "${PIP_MIRRORS[@]}"; do
        log "尝试镜像: $_m"
        if "$VENV_PYTHON" -m pip install --timeout 30 --retries 3 --index-url "$_m" \
            -r "$INSTALL_DIR/requirements.txt" -q; then
            _ok=1
            break
        fi
    done
    [ "$_ok" = "1" ] || die "依赖安装失败，可手动执行: $VENV_PYTHON -m pip install -r $INSTALL_DIR/requirements.txt"
fi

if [ "$INSTALL_PLAYWRIGHT" = "1" ]; then
    log "安装 Playwright Chromium 内核（首次约 150MB）..."
    "$VENV_PYTHON" -m playwright install chromium || warn "Chromium 安装失败，浏览器渲染模式将不可用"
fi

# ---------- 生成 / 更新 .env ----------
ENV_FILE="$INSTALL_DIR/.env"
gen_secret() {
    if command -v openssl >/dev/null 2>&1; then
        openssl rand -hex 32
    else
        "$VENV_PYTHON" -c 'import secrets; print(secrets.token_hex(32))'
    fi
}

set_env_var() {
    "$VENV_PYTHON" - "$1" "$2" "$3" <<'PY'
import re, sys
path, key, val = sys.argv[1], sys.argv[2], sys.argv[3]
try:
    with open(path, 'r', encoding='utf-8') as f:
        lines = f.read().splitlines()
except FileNotFoundError:
    lines = []
escaped = val.replace('\\', '\\\\').replace('"', '\\"')
new_line = f'{key}="{escaped}"'
for i, line in enumerate(lines):
    if re.match(r'^\s*#?\s*' + re.escape(key) + r'\s*=', line):
        lines[i] = new_line
        break
else:
    lines.append(new_line)
with open(path, 'w', encoding='utf-8') as f:
    f.write('\n'.join(lines) + '\n')
PY
}

if [ ! -f "$ENV_FILE" ]; then
    log "首次安装，生成 .env（随机 SECRET_KEY / SECRET_SALT）..."
    {
        printf 'SECRET_KEY="%s"\n' "$(gen_secret)"
        printf 'SECRET_SALT="%s"\n' "$(gen_secret)"
        printf 'HOST="%s"\n' "$HOST"
        printf 'PORT="%s"\n' "$PORT"
        printf 'DEBUG="%s"\n' "$DEBUG"
        printf 'AUTH_USERNAME="%s"\n' "$AUTH_USERNAME"
        printf 'AUTH_PASSWORD="%s"\n' "$AUTH_PASSWORD"
        printf 'DEFAULT_START_PATH="%s"\n' "$DEFAULT_START_PATH"
        printf 'ENABLE_EXEC="%s"\n' "$ENABLE_EXEC"
        printf 'STORE_BACKEND="sqlite"\n'
    } > "$ENV_FILE"
    chmod 600 "$ENV_FILE"
else
    log "保留已有 .env（不会覆盖密码与密钥）"
    set_env_var "$ENV_FILE" STORE_BACKEND sqlite
    for _k in "${EXPLICIT_KEYS[@]}"; do
        set_env_var "$ENV_FILE" "$_k" "${!_k}"
        log "更新 .env: $_k"
    done
    unset _k
fi

# 读取 .env 中实际生效的端口用于健康检查
EFFECTIVE_PORT="$("$VENV_PYTHON" - "$ENV_FILE" <<'PY'
import re, sys
port = '5001'
try:
    for line in open(sys.argv[1], encoding='utf-8'):
        m = re.match(r'^\s*PORT\s*=\s*"?([0-9]+)"?', line)
        if m:
            port = m.group(1)
except OSError:
    pass
print(port)
PY
)"

mkdir -p "$INSTALL_DIR/logs" "$INSTALL_DIR/data"

if [ "$SKIP_START" = "1" ]; then
    log "安装完成（SKIP_START=1，未启动服务）"
    exit 0
fi

# ---------- 启动服务 ----------
UNIT_FILE="/etc/systemd/system/${SERVICE_NAME}.service"
PID_FILE="$INSTALL_DIR/logs/${SERVICE_NAME}.pid"
RUN_LOG="$INSTALL_DIR/logs/run.log"

start_foreground() {
    log "前台启动（Ctrl+C 停止）..."
    cd "$INSTALL_DIR"
    exec "$VENV_PYTHON" run.py --no-browser
}

start_nohup() {
    log "后台启动（nohup）..."
    # 仅终止本脚本启动的旧进程
    if [ -f "$PID_FILE" ]; then
        local old_pid
        old_pid="$(cat "$PID_FILE" 2>/dev/null || true)"
        if [[ "$old_pid" =~ ^[0-9]+$ ]] && kill -0 "$old_pid" 2>/dev/null \
            && tr '\0' ' ' < "/proc/$old_pid/cmdline" 2>/dev/null | grep -qF "$INSTALL_DIR/run.py"; then
            kill "$old_pid" || true
            sleep 1
        fi
    fi
    cd "$INSTALL_DIR"
    nohup "$VENV_PYTHON" run.py --no-browser >> "$RUN_LOG" 2>&1 &
    echo $! > "$PID_FILE"
}

start_systemd() {
    log "配置 systemd 服务: $SERVICE_NAME"
    run_root tee "$UNIT_FILE" >/dev/null <<EOF
[Unit]
Description=File_Flask Web File Manager
After=network.target

[Service]
Type=simple
User=$(id -un)
WorkingDirectory=$INSTALL_DIR
Environment=PYTHONUNBUFFERED=1
ExecStart=$VENV_PYTHON $INSTALL_DIR/run.py --no-browser
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF
    run_root systemctl daemon-reload
    run_root systemctl enable --now "$SERVICE_NAME"
}

use_systemd=0
if [ "$RUN_MODE" = "systemd" ]; then
    use_systemd=1
elif [ "$RUN_MODE" = "auto" ]; then
    if command -v systemctl >/dev/null 2>&1 && [ -d /run/systemd/system ] \
        && run_root true 2>/dev/null; then
        use_systemd=1
    else
        log "未检测到可用的 systemd 权限，自动改用 nohup 后台运行"
    fi
fi

case "$RUN_MODE" in
    foreground) start_foreground ;;
    nohup)      start_nohup ;;
    systemd|auto)
        if [ "$use_systemd" = "1" ] && [[ "$INSTALL_DIR" != *" "* ]]; then
            start_systemd || { warn "systemd 配置失败，降级为 nohup"; start_nohup; }
        else
            [ "$use_systemd" = "1" ] && warn "安装目录含空格，systemd 不兼容，改用 nohup"
            start_nohup
        fi
        ;;
    *) die "未知 RUN_MODE: $RUN_MODE（可选 auto|systemd|nohup|foreground）" ;;
esac

# ---------- 等待服务就绪 ----------
log "等待服务就绪（端口 $EFFECTIVE_PORT）..."
ready=0
for _ in $(seq 1 30); do
    if "$VENV_PYTHON" - "$EFFECTIVE_PORT" <<'PY'
import socket, sys
s = socket.socket()
s.settimeout(0.5)
sys.exit(0 if s.connect_ex(('127.0.0.1', int(sys.argv[1]))) == 0 else 1)
PY
    then
        ready=1
        break
    fi
    sleep 1
done

if [ "$ready" != "1" ]; then
    warn "服务未在 30 秒内监听端口 $EFFECTIVE_PORT，请查看日志: $RUN_LOG"
    [ -f "$RUN_LOG" ] && tail -n 30 "$RUN_LOG" >&2
    exit 1
fi

SERVER_IP="$(hostname -I 2>/dev/null | awk '{print $1}' || true)"
[ -z "$SERVER_IP" ] && SERVER_IP="$(curl -fsS --max-time 2 https://api.ipify.org 2>/dev/null || echo '<服务器IP>')"

echo ""
log "✅ 安装并启动成功！"
echo "   访问地址: http://${SERVER_IP}:${EFFECTIVE_PORT}"
echo "   安装目录: $INSTALL_DIR"
echo "   登录账号: 见 $ENV_FILE（默认 admin / admin123，建议修改）"
echo "   控制台日志: $RUN_LOG"
echo "   业务日志: $INSTALL_DIR/logs/app.log（全量）/ $INSTALL_DIR/logs/error.log（仅错误）"
if [ "$use_systemd" = "1" ]; then
    echo "   常用命令: systemctl status $SERVICE_NAME | restart $SERVICE_NAME | stop $SERVICE_NAME"
else
    echo "   停止服务: kill \$(cat $PID_FILE)"
fi
echo ""
