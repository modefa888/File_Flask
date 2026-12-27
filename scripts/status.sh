#!/usr/bin/env bash
# ==============================================================================
# File_Flask 项目运行状态检查脚本（Linux / macOS）
#
# 本机运行：
#   bash scripts/status.sh
#   INSTALL_DIR=/opt/file_flask bash scripts/status.sh
#
# 远程服务器一键检查：
#   curl -fsSL --connect-timeout 10 --max-time 60 https://raw.githubusercontent.com/modefa888/File_Flask/main/scripts/status.sh | bash
#   curl -fsSL .../status.sh | INSTALL_DIR=/opt/file_flask bash
#
# 检查内容：Python 环境 / 虚拟环境 / 核心依赖 / .env 配置 / 服务进程 /
#           端口监听 / HTTP 响应 / 存储后端（SQLite 或 MySQL）/ 磁盘与日志。
# 退出码：0 = 全部正常或仅有警告；1 = 存在严重异常。
# ==============================================================================
set -uo pipefail

# ---------- 输出辅助 ----------
OK_N=0; WARN_N=0; FAIL_N=0
c_ok()   { printf '\033[1;32m[ OK ]\033[0m %s\n' "$*"; OK_N=$((OK_N+1)); }
c_warn() { printf '\033[1;33m[WARN]\033[0m %s\n' "$*"; WARN_N=$((WARN_N+1)); }
c_fail() { printf '\033[1;31m[FAIL]\033[0m %s\n' "$*"; FAIL_N=$((FAIL_N+1)); }
title()  { printf '\n\033[1;36m=== %s ===\033[0m\n' "$*"; }

# ---------- 定位项目目录 ----------
# 优先级：INSTALL_DIR > 脚本所在目录（或其上一级 scripts/） > 当前工作目录
if [ -n "${INSTALL_DIR:-}" ]; then
    PROJECT_DIR="$INSTALL_DIR"
elif [ -n "${BASH_SOURCE[0]:-}" ] && [ -f "${BASH_SOURCE[0]}" ]; then
    PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
    # 脚本位于 scripts/ 子目录时，项目根目录是上一级
    [ -f "$PROJECT_DIR/run.py" ] || PROJECT_DIR="$(cd "$PROJECT_DIR/.." && pwd)"
else
    PROJECT_DIR="$PWD"
fi
SERVICE_NAME="${SERVICE_NAME:-file_flask}"

printf '\033[1;34mFile_Flask 运行状态检查\033[0m\n'
printf '项目目录: %s\n' "$PROJECT_DIR"

# ---------- 1. 项目文件 ----------
title "1. 项目文件"
if [ -f "$PROJECT_DIR/run.py" ] && [ -f "$PROJECT_DIR/requirements.txt" ]; then
    c_ok "run.py / requirements.txt 存在"
else
    c_fail "缺少 run.py 或 requirements.txt，可能不是项目目录（可用 INSTALL_DIR 指定）"
fi
if [ -d "$PROJECT_DIR/.git" ]; then
    _branch="$(git -C "$PROJECT_DIR" rev-parse --abbrev-ref HEAD 2>/dev/null || echo '?')"
    _sha="$(git -C "$PROJECT_DIR" rev-parse --short HEAD 2>/dev/null || echo '?')"
    c_ok "Git 仓库: 分支 $_branch / 提交 $_sha"
    if [ -n "$(git -C "$PROJECT_DIR" status --porcelain --untracked-files=no 2>/dev/null)" ]; then
        c_warn "存在未提交的本地代码改动"
    fi
else
    c_warn "不是 Git 仓库（无法检查代码版本）"
fi

# ---------- 2. Python 环境 ----------
title "2. Python 环境"
VENV_DIR="$PROJECT_DIR/.venv"
VENV_PYTHON="$VENV_DIR/bin/python"
SYS_PYTHON="$(command -v python3 || true)"
if [ -x "$VENV_PYTHON" ]; then
    PY="$VENV_PYTHON"
    c_ok "虚拟环境: $("$PY" --version 2>&1)"
else
    PY="$SYS_PYTHON"
    if [ -n "$PY" ]; then
        c_warn "未找到 .venv，将使用系统 Python: $("$PY" --version 2>&1)"
    else
        c_fail "未找到 python3"
    fi
fi

if [ -n "$PY" ]; then
    for mod in flask dotenv PIL qrcode openpyxl psutil paramiko flask_sock requests bs4 pymysql; do
        if "$PY" -c "import $mod" >/dev/null 2>&1; then
            :
        else
            c_warn "缺少 Python 模块: $mod（可执行 pip install -r requirements.txt）"
        fi
    done
    # 汇总依赖检查结果
    if "$PY" -c 'import flask,dotenv,PIL,qrcode,openpyxl,psutil,paramiko,flask_sock,requests,bs4,pymysql' >/dev/null 2>&1; then
        c_ok "核心 Python 依赖齐全"
    fi
fi

# ---------- 3. .env 配置 ----------
title "3. 配置 (.env)"
ENV_FILE="$PROJECT_DIR/.env"
env_value() {
    [ -f "$ENV_FILE" ] || { printf '%s' "$2"; return; }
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

if [ -f "$ENV_FILE" ]; then
    c_ok ".env 存在（权限 $(stat -c '%a' "$ENV_FILE" 2>/dev/null || echo '?')）"
else
    c_warn ".env 不存在，应用将使用默认配置（admin/admin123、端口 5001、SQLite）"
fi
HOST="$(env_value HOST '0.0.0.0')"
PORT="$(env_value PORT '5001')"
BACKEND="$(env_value STORE_BACKEND 'sqlite')"
AUTH_USER="$(env_value AUTH_USERNAME 'admin')"
ENABLE_EXEC="$(env_value ENABLE_EXEC 'true')"
DEBUG="$(env_value DEBUG 'false')"
printf '  监听: %s:%s | 后端: %s | 账号: %s | ENABLE_EXEC: %s | DEBUG: %s\n' \
    "$HOST" "$PORT" "$BACKEND" "$AUTH_USER" "$ENABLE_EXEC" "$DEBUG"
if [ "$AUTH_USER" = "admin" ] && [ "$(env_value AUTH_PASSWORD 'admin123')" = "admin123" ]; then
    c_warn "仍在使用默认登录账号 admin/admin123，建议修改"
fi
if [ "$ENABLE_EXEC" = "true" ] && [ "$HOST" = "0.0.0.0" ]; then
    c_warn "监听 0.0.0.0 且 ENABLE_EXEC=true（允许在服务器执行命令），公网暴露请谨慎"
fi

# ---------- 4. 服务进程 ----------
title "4. 服务进程"
RUNNING=0
PID_FILE="$PROJECT_DIR/logs/${SERVICE_NAME}.pid"
if command -v systemctl >/dev/null 2>&1 && [ -d /run/systemd/system ]; then
    _active="$(systemctl is-active "$SERVICE_NAME" 2>/dev/null || true)"
    _enabled="$(systemctl is-enabled "$SERVICE_NAME" 2>/dev/null || true)"
    if [ "$_active" = "active" ]; then
        c_ok "systemd 服务 $SERVICE_NAME: active（开机自启: $_enabled）"
        RUNNING=1
    else
        c_warn "systemd 服务 $SERVICE_NAME: $_active"
    fi
fi
if [ -f "$PID_FILE" ]; then
    _pid="$(cat "$PID_FILE" 2>/dev/null || true)"
    if [[ "$_pid" =~ ^[0-9]+$ ]] && kill -0 "$_pid" 2>/dev/null; then
        c_ok "nohup 进程运行中: PID $_pid"
        RUNNING=1
    else
        c_warn "PID 文件存在但进程已退出: $PID_FILE (PID=$_pid)"
    fi
fi
if [ "$RUNNING" = "0" ]; then
    _procs="$(ps -eo pid,args 2>/dev/null | grep -F "$PROJECT_DIR/run.py" | grep -v grep || true)"
    if [ -n "$_procs" ]; then
        c_ok "检测到运行中的进程:"
        printf '%s\n' "$_procs" | sed 's/^/    /'
        RUNNING=1
    else
        c_warn "未通过 systemd / PID 文件检测到服务（其他方式启动时会由下方端口与 HTTP 确认）"
    fi
fi

# ---------- 5. 端口与 HTTP ----------
title "5. 端口与 HTTP"
PORT_OPEN=0
if [ -n "$PY" ]; then
    "$PY" - "$PORT" <<'PY' >/dev/null 2>&1 && PORT_OPEN=1
import socket, sys
s = socket.socket()
s.settimeout(1)
sys.exit(0 if s.connect_ex(('127.0.0.1', int(sys.argv[1]))) == 0 else 1)
PY
fi
if [ "$PORT_OPEN" = "1" ]; then
    c_ok "本地端口 $PORT 正在监听"
else
    c_warn "本地端口 $PORT 未监听"
fi

if [ "$PORT_OPEN" = "1" ] && [ -n "$PY" ]; then
    HTTP_INFO="$("$PY" - "$PORT" <<'PY' 2>/dev/null
import sys, urllib.request, urllib.error
url = 'http://127.0.0.1:%s/' % sys.argv[1]
try:
    r = urllib.request.urlopen(url, timeout=5)
    print('OK', r.status, r.geturl())
except urllib.error.HTTPError as e:
    print('OK', e.code, e.geturl())
except Exception as e:
    print('FAIL', type(e).__name__, str(e))
PY
)"
    case "$HTTP_INFO" in
        OK*)  c_ok "HTTP 响应正常（服务在线）: ${HTTP_INFO#OK }" ;;
        FAIL*) c_fail "HTTP 请求失败: ${HTTP_INFO#FAIL }" ;;
    esac
fi

# ---------- 6. 存储后端 ----------
title "6. 存储后端 ($BACKEND)"
if [ "$BACKEND" = "mysql" ]; then
    if [ -n "$PY" ] && "$PY" -c 'import pymysql' >/dev/null 2>&1; then
        MYSQL_HOST="$(env_value STORE_MYSQL_HOST '127.0.0.1')"
        MYSQL_PORT="$(env_value STORE_MYSQL_PORT '3306')"
        MYSQL_USER="$(env_value STORE_MYSQL_USER 'root')"
        MYSQL_DB="$(env_value STORE_MYSQL_DB 'file_flask')"
        MYSQL_CHARSET="$(env_value STORE_MYSQL_CHARSET 'utf8mb4')"
        MYSQL_SOCKET="$(env_value STORE_MYSQL_UNIX_SOCKET '')"
        printf '  目标: %s:%s/%s (用户 %s)\n' "$MYSQL_HOST" "$MYSQL_PORT" "$MYSQL_DB" "$MYSQL_USER"
        MYSQL_RES="$("$PY" - "$ENV_FILE" <<'PY' 2>&1
import re, sys, pymysql
cfg = {}
try:
    for line in open(sys.argv[1], encoding='utf-8'):
        m = re.match(r'^\s*(STORE_MYSQL_\w+)\s*=\s*(.*)$', line)
        if m:
            raw = m.group(2).strip().strip('"').strip("'")
            cfg[m.group(1)] = raw
except OSError:
    pass
kw = {
    'user': cfg.get('STORE_MYSQL_USER', 'root'),
    'password': cfg.get('STORE_MYSQL_PASSWORD', ''),
    'charset': cfg.get('STORE_MYSQL_CHARSET', 'utf8mb4'),
    'connect_timeout': 5,
}
if cfg.get('STORE_MYSQL_UNIX_SOCKET'):
    kw['unix_socket'] = cfg['STORE_MYSQL_UNIX_SOCKET']
else:
    kw['host'] = cfg.get('STORE_MYSQL_HOST', '127.0.0.1')
    kw['port'] = int(cfg.get('STORE_MYSQL_PORT', 3306))
try:
    conn = pymysql.connect(**kw)
    with conn.cursor() as cur:
        cur.execute('SELECT VERSION()')
        ver = cur.fetchone()[0]
        cur.execute('SHOW DATABASES LIKE %s', (cfg.get('STORE_MYSQL_DB', 'file_flask'),))
        exists = bool(cur.fetchone())
    conn.close()
    print('OK MySQL %s | 数据库 %s: %s' % (ver, cfg.get('STORE_MYSQL_DB', 'file_flask'), '存在' if exists else '不存在'))
except Exception as e:
    print('FAIL %s' % e)
PY
)"
        case "$MYSQL_RES" in
            OK*)  c_ok "MySQL ${MYSQL_RES#OK }" ;;
            FAIL*) c_fail "MySQL 连接失败: ${MYSQL_RES#FAIL }" ;;
        esac
    else
        c_warn "无法检查 MySQL（缺少 pymysql 或 python）"
    fi
elif [ "$BACKEND" = "sqlite" ]; then
    STORE_DB="$PROJECT_DIR/data/storage/store.db"
    INDEX_DB="$PROJECT_DIR/data/.file_manager_index.db"
    if [ -f "$STORE_DB" ]; then
        c_ok "SQLite 存储库存在: $STORE_DB ($(du -h "$STORE_DB" 2>/dev/null | cut -f1))"
        if [ -n "$PY" ]; then
            "$PY" - "$STORE_DB" <<'PY' >/dev/null 2>&1 \
                && c_ok "SQLite 数据库可正常读取" \
                || c_fail "SQLite 数据库损坏或无法打开"
import sqlite3, sys
conn = sqlite3.connect('file:%s?mode=ro' % sys.argv[1], uri=True)
conn.execute('SELECT count(*) FROM sqlite_master').fetchone()
conn.close()
PY
        fi
    else
        c_warn "SQLite 存储库尚未创建: $STORE_DB（应用首次启动会自动创建）"
    fi
    if [ -f "$INDEX_DB" ]; then
        printf '  索引库: %s (%s)\n' "$INDEX_DB" "$(du -h "$INDEX_DB" 2>/dev/null | cut -f1)"
    fi
else
    c_warn "未知 STORE_BACKEND: $BACKEND"
fi

# ---------- 7. 磁盘与日志 ----------
title "7. 磁盘与日志"
if [ -d "$PROJECT_DIR" ]; then
    df -h "$PROJECT_DIR" | tail -1 | awk '{printf "  磁盘: 容量 %s | 已用 %s (%s) | 可用 %s\n", $2, $3, $5, $4}'
fi
if [ -d "$PROJECT_DIR/data" ]; then
    printf '  data/ 占用: %s\n' "$(timeout 10 du -sh "$PROJECT_DIR/data" 2>/dev/null | cut -f1 || echo '统计超时')"
fi
RUN_LOG="$PROJECT_DIR/logs/run.log"
APP_LOG="$PROJECT_DIR/logs/app.log"
ERROR_LOG="$PROJECT_DIR/logs/error.log"
for _lf in "$RUN_LOG" "$APP_LOG" "$ERROR_LOG"; do
    if [ -f "$_lf" ]; then
        _mtime="$(stat -c '%y' "$_lf" 2>/dev/null | cut -d. -f1)"
        printf '  日志 %s: 最后写入 %s\n' "$(basename "$_lf")" "$_mtime"
        _errs="$(grep -cE 'Traceback|ERROR|Exception' "$_lf" 2>/dev/null || true)"
        if [ "${_errs:-0}" -gt 0 ]; then
            printf '    历史错误/异常行数: %s，最近 3 条:\n' "$_errs"
            grep -E 'Traceback|ERROR|Exception' "$_lf" 2>/dev/null | tail -3 | sed 's/^/      /'
        fi
    fi
done

# ---------- 汇总 ----------
title "检查汇总"
printf '  正常 %s 项 | 警告 %s 项 | 异常 %s 项\n' "$OK_N" "$WARN_N" "$FAIL_N"
if [ "$FAIL_N" -gt 0 ]; then
    printf '\033[1;31m存在异常，请按上方 [FAIL] 项排查。\033[0m\n'
    exit 1
elif [ "$WARN_N" -gt 0 ]; then
    printf '\033[1;33m基本正常，请留意上方 [WARN] 项。\033[0m\n'
    exit 0
else
    printf '\033[1;32m一切正常！\033[0m\n'
    exit 0
fi
