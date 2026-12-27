#!/usr/bin/env bash
# ==============================================================================
# File_Flask 一键启动脚本（Linux / macOS，不重装依赖、不更新代码）
#
# 用法：
#   bash scripts/start.sh                    # 启动（已在运行则提示，不重复启动）
#   bash scripts/start.sh restart            # 先停止再启动
#   bash scripts/start.sh stop               # 停止服务
#   bash scripts/start.sh --help             # 查看帮助
#   INSTALL_DIR=/opt/file_flask bash scripts/start.sh
#
# 远程服务器一键启动：
#   curl -fsSL --connect-timeout 10 --max-time 60 https://raw.githubusercontent.com/modefa888/File_Flask/main/scripts/start.sh \
#     | INSTALL_DIR=/opt/file_flask bash
#
# 环境变量：
#   INSTALL_DIR   项目目录，默认脚本所在目录
#   RUN_MODE      auto(默认) | systemd | nohup | foreground
#   SERVICE_NAME  systemd 服务名 / PID 文件名，默认 file_flask
#   OPEN_BROWSER  设为 1 时前台启动自动打开浏览器（默认关闭）
#   FORCE         设为 1 时相当于 restart
#   PYTHON_BIN    指定 Python 解释器路径（默认优先 .venv/bin/python）
# ==============================================================================
set -uo pipefail

log()  { printf '\033[1;34m[start]\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m[warn]\033[0m %s\n' "$*"; }
die()  { printf '\033[1;31m[error]\033[0m %s\n' "$*" >&2; exit 1; }

show_help() {
    cat <<'EOF'
File_Flask 一键启动（仅启动服务，不安装依赖、不更新代码）

用法:
  bash scripts/start.sh [start|restart|stop|--help]

环境变量:
  INSTALL_DIR   项目目录，默认脚本所在目录
  RUN_MODE      auto(默认) | systemd | nohup | foreground
                auto: 有 systemd 权限时用 systemd，否则 nohup 后台运行
                foreground: 前台运行，Ctrl+C 停止
  SERVICE_NAME  systemd 服务名 / PID 文件名，默认 file_flask
  OPEN_BROWSER  设为 1 时前台模式自动打开浏览器，默认关闭
  FORCE         设为 1 时相当于 restart
  PYTHON_BIN    指定 Python 解释器（默认优先 .venv/bin/python）

说明:
  读取 .env 中的 HOST/PORT，日志写在 <INSTALL_DIR>/logs/run.log。
  与 install_*.sh / status.sh 共用同一套 PID 文件与 systemd 服务名。
EOF
}

# ---------- 定位项目目录 ----------
if [ -n "${INSTALL_DIR:-}" ]; then
    PROJECT_DIR="$INSTALL_DIR"
elif [ -n "${BASH_SOURCE[0]:-}" ] && [ -f "${BASH_SOURCE[0]}" ]; then
    PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
    # 脚本位于 scripts/ 子目录时，项目根目录是上一级
    [ -f "$PROJECT_DIR/run.py" ] || PROJECT_DIR="$(cd "$PROJECT_DIR/.." && pwd)"
else
    PROJECT_DIR="$PWD"
fi
PROJECT_DIR="$(cd "$PROJECT_DIR" 2>/dev/null && pwd)" || die "项目目录不存在: $PROJECT_DIR"
[ -f "$PROJECT_DIR/run.py" ] || die "未找到 $PROJECT_DIR/run.py，请用 INSTALL_DIR 指定项目目录"

SERVICE_NAME="${SERVICE_NAME:-file_flask}"
RUN_MODE="${RUN_MODE:-auto}"
OPEN_BROWSER="${OPEN_BROWSER:-0}"
FORCE="${FORCE:-0}"
ACTION="${1:-start}"

case "$ACTION" in
    start|restart|stop) ;;
    -h|--help) show_help; exit 0 ;;
    *) die "未知参数: $ACTION（可选 start|restart|stop|--help）" ;;
esac
[ "$FORCE" = "1" ] && [ "$ACTION" = "start" ] && ACTION=restart

# ---------- 选择 Python ----------
VENV_PYTHON="$PROJECT_DIR/.venv/bin/python"
if [ -n "${PYTHON_BIN:-}" ]; then
    PY="$PYTHON_BIN"
    [ -x "$PY" ] || PY="$(command -v "$PY" || true)"
    [ -n "$PY" ] || die "指定的 PYTHON_BIN 不可用: $PYTHON_BIN"
    "$PY" -c 'import flask' >/dev/null 2>&1 \
        || die "PYTHON_BIN 缺少 flask 等依赖: $PY"
elif [ -x "$VENV_PYTHON" ] && "$VENV_PYTHON" -c 'import flask' >/dev/null 2>&1; then
    PY="$VENV_PYTHON"
else
    PY="$(command -v python3 || true)"
    [ -n "$PY" ] || die "未找到 python3"
    "$PY" -c 'import flask' >/dev/null 2>&1 \
        || die "Python 缺少 flask 等依赖，请先运行安装脚本（install_sqlite.sh / install_mysql.sh）"
    warn "未使用 .venv，改用系统 Python: $("$PY" --version 2>&1)"
fi

# ---------- 读取 .env 的 HOST / PORT ----------
ENV_FILE="$PROJECT_DIR/.env"
read_env() {
    "$PY" - "$ENV_FILE" "$1" "$2" <<'PY' 2>/dev/null || printf '%s' "$2"
import re, sys
path, key, default = sys.argv[1], sys.argv[2], sys.argv[3]
val = default
try:
    for line in open(path, encoding='utf-8'):
        m = re.match(r'^\s*' + re.escape(key) + r'\s*=\s*(.*)$', line)
        if m:
            raw = m.group(1).strip()
            if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] == '"':
                raw = re.sub(r'\\(["\\])', r'\1', raw[1:-1])
            elif len(raw) >= 2 and raw[0] == raw[-1] and raw[0] == "'":
                raw = raw[1:-1]
            val = raw
            break
except OSError:
    pass
print(val, end='')
PY
}
HOST="$(read_env HOST '0.0.0.0')"
PORT="$(read_env PORT '5001')"
case "$PORT" in
    ''|*[!0-9]*) die ".env 中的 PORT 无效: $PORT" ;;
esac

mkdir -p "$PROJECT_DIR/logs" "$PROJECT_DIR/data"
PID_FILE="$PROJECT_DIR/logs/${SERVICE_NAME}.pid"
RUN_LOG="$PROJECT_DIR/logs/run.log"
UNIT_FILE="/etc/systemd/system/${SERVICE_NAME}.service"

# ---------- 探测函数 ----------
run_root() {
    if [ "$(id -u)" = "0" ]; then
        "$@"
    else
        sudo "$@"
    fi
}

has_systemd() {
    command -v systemctl >/dev/null 2>&1 && [ -d /run/systemd/system ] \
        && run_root true >/dev/null 2>&1
}

systemd_active() {
    command -v systemctl >/dev/null 2>&1 && [ -d /run/systemd/system ] \
        && [ "$(systemctl is-active "$SERVICE_NAME" 2>/dev/null || true)" = "active" ]
}

# 判断 PID 是否属于本项目的 run.py（兼容相对路径 cwd 与绝对路径两种启动方式）
is_our_proc() {
    local pid="$1" cmdline cwd
    [ -d "/proc/$pid" ] 2>/dev/null || return 1
    cmdline="$(tr '\0' ' ' < "/proc/$pid/cmdline" 2>/dev/null || true)"
    case "$cmdline" in *run.py*) ;; *) return 1 ;; esac
    cwd="$(readlink -f "/proc/$pid/cwd" 2>/dev/null || true)"
    [ "$cwd" = "$PROJECT_DIR" ] && return 0
    case "$cmdline" in *"$PROJECT_DIR/run.py"*) return 0 ;; esac
    return 1
}

pid_running() {
    local pid
    [ -f "$PID_FILE" ] || return 1
    pid="$(cat "$PID_FILE" 2>/dev/null || true)"
    [[ "$pid" =~ ^[0-9]+$ ]] && kill -0 "$pid" 2>/dev/null && is_our_proc "$pid"
}

port_open() {
    "$PY" - "$PORT" <<'PY' >/dev/null 2>&1
import socket, sys
s = socket.socket()
s.settimeout(0.5)
sys.exit(0 if s.connect_ex(('127.0.0.1', int(sys.argv[1]))) == 0 else 1)
PY
}

wait_ready() {
    local i
    for i in $(seq 1 30); do
        port_open && return 0
        sleep 1
    done
    return 1
}

# ---------- 停止服务 ----------
stop_service() {
    local stopped=0 pid
    if systemd_active; then
        run_root systemctl stop "$SERVICE_NAME" >/dev/null 2>&1 && {
            log "已停止 systemd 服务: $SERVICE_NAME"
            stopped=1
        }
    fi
    if pid_running; then
        pid="$(cat "$PID_FILE")"
        kill "$pid" >/dev/null 2>&1 && {
            log "已停止后台进程: PID $pid"
            stopped=1
        }
        for i in $(seq 1 10); do
            kill -0 "$pid" 2>/dev/null || break
            sleep 0.3
        done
        kill -9 "$pid" 2>/dev/null || true
    fi
    rm -f "$PID_FILE"
    if [ "$stopped" = "0" ]; then
        warn "未发现由本脚本启动的运行中服务"
    fi
    return 0
}

# ---------- 启动方式 ----------
start_foreground() {
    log "前台启动（Ctrl+C 停止）..."
    cd "$PROJECT_DIR"
    local args=(run.py --no-browser)
    [ "$OPEN_BROWSER" = "1" ] && args=(run.py)
    exec "$PY" "${args[@]}"
}

start_nohup() {
    log "后台启动（nohup）..."
    cd "$PROJECT_DIR"
    nohup "$PY" run.py --no-browser >> "$RUN_LOG" 2>&1 &
    echo $! > "$PID_FILE"
}

start_systemd() {
    log "配置并启动 systemd 服务: $SERVICE_NAME"
    run_root tee "$UNIT_FILE" >/dev/null <<EOF
[Unit]
Description=File_Flask Web File Manager
After=network.target mariadb.service mysql.service

[Service]
Type=simple
User=$(id -un)
WorkingDirectory=$PROJECT_DIR
Environment=PYTHONUNBUFFERED=1
ExecStart=$PY $PROJECT_DIR/run.py --no-browser
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF
    run_root systemctl daemon-reload || return 1
    run_root systemctl enable --now "$SERVICE_NAME" || return 1
    rm -f "$PID_FILE"
}

# ---------- 主流程 ----------
if [ "$ACTION" = "stop" ]; then
    stop_service
    exit 0
fi

if [ "$ACTION" = "restart" ]; then
    stop_service
fi

# 已运行则直接提示，避免重复启动
if systemd_active || pid_running; then
    log "服务已经在运行，无需重复启动"
    if systemd_active; then
        echo "   管理方式: systemctl status $SERVICE_NAME"
    else
        echo "   进程 PID: $(cat "$PID_FILE")"
    fi
    echo "   访问地址: http://${HOST}:${PORT}"
    echo "   如需重启: bash scripts/start.sh restart"
    exit 0
fi
if port_open; then
    warn "端口 $PORT 已被占用（服务可能由其他方式启动），本次不再重复启动"
    echo "   访问地址: http://${HOST}:${PORT}"
    echo "   如需强制重启: bash scripts/start.sh restart"
    exit 0
fi

log "项目目录: $PROJECT_DIR"
log "Python: $("$PY" --version 2>&1)"
log "监听地址: $HOST:$PORT"

case "$RUN_MODE" in
    foreground) start_foreground ;;
    nohup)      start_nohup ;;
    systemd|auto)
        if has_systemd && [[ "$PROJECT_DIR" != *" "* ]]; then
            start_systemd || { warn "systemd 启动失败，降级为 nohup"; start_nohup; }
        else
            [ "$RUN_MODE" = "auto" ] && log "未检测到可用 systemd 权限，改用 nohup 后台运行"
            [ "$RUN_MODE" = "systemd" ] && warn "systemd 不可用或目录含空格，改用 nohup"
            start_nohup
        fi
        ;;
    *) die "未知 RUN_MODE: $RUN_MODE（可选 auto|systemd|nohup|foreground）" ;;
esac

log "等待服务就绪（端口 $PORT）..."
if ! wait_ready; then
    warn "服务未在 30 秒内监听端口 $PORT，请查看日志: $RUN_LOG"
    [ -f "$RUN_LOG" ] && tail -n 30 "$RUN_LOG" >&2
    exit 1
fi

SERVER_IP="$(hostname -I 2>/dev/null | awk '{print $1}' || true)"
[ -z "$SERVER_IP" ] && SERVER_IP="$(curl -fsS --max-time 2 https://api.ipify.org 2>/dev/null || echo '<服务器IP>')"

echo ""
log "✅ 启动成功！"
echo "   访问地址: http://${SERVER_IP}:${PORT}"
echo "   控制台日志: $RUN_LOG"
echo "   业务日志: $PROJECT_DIR/logs/app.log（全量）/ $PROJECT_DIR/logs/error.log（仅错误）"
if systemd_active; then
    echo "   常用命令: systemctl status $SERVICE_NAME | restart $SERVICE_NAME | stop $SERVICE_NAME"
else
    echo "   停止服务: bash scripts/start.sh stop"
fi
echo ""
