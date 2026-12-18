"""存储数据源切换模块（SQLite / MySQL 运行期切换 + .env 持久化）。

对外能力
--------
- get_state()：当前数据源、已配置 MySQL（密码只返回是否已设置）、SQLite 文件信息；
- test_sqlite() / test_mysql(overrides)：探测目标数据源可连通性（不切换、不写业务表）；
- switch_backend(backend, mysql=None, migrate=False, mode="merge",
                 skip_cache=False, persist=True)：
    校验目标 → 在目标不可用时回滚 → 运行期切换并建表 → 可选把原数据源快照迁移到新库
    → 写入项目根 .env（重启后保持）。

设计要点
--------
- 运行期切换由 store_db.activate_backend() 原子完成（更新 config + 模块级后端标识 +
  重置 SQLite WAL / MySQL 探测缓存 + 初始化目标表结构），并调用业务模块切换钩子；
- 迁移复用 services/adm/store_sync.py：先给旧数据源导出 SQLite 快照（MySQL 导出也是
  SQLite 文件），切换后按表逐行写入新库；默认 merge（保留目标已有），可选 replace /
  overwrite；
- .env 更新保留原有注释与其它配置项，只改写对应键；环境变量在进程启动时优先于 .env。
"""
import os
import re
import shutil
import sqlite3
import tempfile
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote

from ... import config
from ...log import get_logger
from ..common import store_db

_log = get_logger()

_BACKENDS = ("sqlite", "mysql")
_MIGRATION_MODES = ("merge", "replace", "overwrite")
_MYSQL_FIELDS = ("host", "port", "user", "password", "database", "charset",
                 "unix_socket", "auto_create_db")
_MYSQL_ALIASES = {"db": "database"}
MYSQL_INPUT_FIELDS = _MYSQL_FIELDS + tuple(_MYSQL_ALIASES)
_MYSQL_ENV_KEYS = {
    "host": "STORE_MYSQL_HOST",
    "port": "STORE_MYSQL_PORT",
    "user": "STORE_MYSQL_USER",
    "password": "STORE_MYSQL_PASSWORD",
    "database": "STORE_MYSQL_DB",
    "charset": "STORE_MYSQL_CHARSET",
    "unix_socket": "STORE_MYSQL_UNIX_SOCKET",
    "auto_create_db": "STORE_MYSQL_AUTO_CREATE_DB",
}
_CFG_ATTRS = {
    "STORE_BACKEND": "STORE_BACKEND",
    "host": "STORE_MYSQL_HOST",
    "port": "STORE_MYSQL_PORT",
    "user": "STORE_MYSQL_USER",
    "password": "STORE_MYSQL_PASSWORD",
    "database": "STORE_MYSQL_DB",
    "charset": "STORE_MYSQL_CHARSET",
    "unix_socket": "STORE_MYSQL_UNIX_SOCKET",
    "auto_create_db": "STORE_MYSQL_AUTO_CREATE_DB",
}

_switch_lock = threading.RLock()
_progress_lock = threading.Lock()
_progress_state = {}


class DatasourceError(Exception):
    """数据源配置 / 切换失败（消息可直接展示给管理员，不含密码）。"""


# --------------------------------------------------------------------------- 配置读取
def _env_path():
    return str(getattr(config, "ENV_FILE", "") or
               os.path.join(os.path.dirname(config.BASE_DIR), ".env"))


def _mysql_current_raw():
    try:
        port = int(getattr(config, "STORE_MYSQL_PORT", 3306) or 3306)
    except (TypeError, ValueError):
        port = 3306
    return {
        "host": str(getattr(config, "STORE_MYSQL_HOST", "127.0.0.1") or "127.0.0.1"),
        "port": port,
        "user": str(getattr(config, "STORE_MYSQL_USER", "root") or "root"),
        "password": str(getattr(config, "STORE_MYSQL_PASSWORD", "") or ""),
        "database": str(getattr(config, "STORE_MYSQL_DB", "file_flask") or "file_flask"),
        "charset": str(getattr(config, "STORE_MYSQL_CHARSET", "utf8mb4") or "utf8mb4"),
        "unix_socket": str(getattr(config, "STORE_MYSQL_UNIX_SOCKET", "") or ""),
        "auto_create_db": bool(getattr(config, "STORE_MYSQL_AUTO_CREATE_DB", True)),
    }


def _capture_config():
    return {attr: getattr(config, attr, None) for attr in _CFG_ATTRS.values()}


def _to_bool(value, field="参数"):
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    if isinstance(value, (int, float)):
        return bool(value)
    s = str(value).strip().lower()
    if s in ("1", "true", "yes", "on", "y"):
        return True
    if s in ("0", "false", "no", "off", "n", ""):
        return False
    raise DatasourceError("%s 不是有效的布尔值：%r" % (field, value))


def _clean_text(value, field, *, strip=True, allow_empty=True, secret=False):
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise DatasourceError("%s 必须是字符串" % field)
    s = value.strip() if strip else value
    if any(ch in s for ch in ("\r", "\n", "\x00")):
        raise DatasourceError("%s 不能包含换行或空字符" % field)
    if not allow_empty and not s:
        raise DatasourceError("%s 不能为空" % field)
    return s


def _normalize_mysql(raw):
    """把原始字段规范化成 MySQL 配置字典（含校验错误定位，不打印密码）。"""
    if not isinstance(raw, dict):
        raise DatasourceError("MySQL 配置必须是对象")
    port_raw = raw.get("port")
    if isinstance(port_raw, bool):
        raise DatasourceError("port 必须是 1-65535 的整数")
    try:
        port = int(str(port_raw).strip()) if not isinstance(port_raw, int) else port_raw
    except (TypeError, ValueError):
        raise DatasourceError("port 必须是 1-65535 的整数") from None
    if not 1 <= port <= 65535:
        raise DatasourceError("port 必须是 1-65535 的整数")

    host = _clean_text(raw.get("host"), "host", allow_empty=False)
    user = _clean_text(raw.get("user"), "user", allow_empty=False)
    password = _clean_text(raw.get("password"), "password", strip=False)
    database = _clean_text(raw.get("database"), "database", allow_empty=False)
    charset = _clean_text(raw.get("charset"), "charset", allow_empty=False)
    if not re.fullmatch(r"[A-Za-z0-9_]+", charset):
        raise DatasourceError("charset 只允许字母、数字和下划线")
    unix_socket = _clean_text(raw.get("unix_socket"), "unix_socket")
    auto_create = _to_bool(raw.get("auto_create_db"), "auto_create_db")
    return {
        "host": host, "port": port, "user": user, "password": password,
        "database": database, "charset": charset, "unix_socket": unix_socket,
        "auto_create_db": auto_create,
    }


def _merge_mysql(overrides):
    """当前生效配置 + 请求覆盖项（未出现的字段保持原值；password 传入 "" 表示清空）。"""
    current = _mysql_current_raw()
    if overrides is None:
        return current
    if not isinstance(overrides, dict):
        raise DatasourceError("mysql 配置必须是对象")
    for key, value in overrides.items():
        k = _MYSQL_ALIASES.get(str(key), str(key))
        if k not in _MYSQL_FIELDS:
            raise DatasourceError("未知的 MySQL 配置项：%s" % key)
        if value is None:
            continue
        current[k] = value
    return current


def _mysql_store_cfg(cfg):
    """业务模块 / store_db_mysql 使用的配置键（与配置字典字段一致）。"""
    return {k: cfg[k] for k in _MYSQL_FIELDS}


def _mysql_config_attrs(cfg):
    return {_CFG_ATTRS[k]: cfg[k] for k in _MYSQL_FIELDS}


# --------------------------------------------------------------------------- 探测
def _sqlite_file_info():
    path = str(getattr(store_db, "_STORE_DB_FILE", "") or config._STORE_DB_FILE)
    try:
        st = os.stat(path)
        exists, size = True, st.st_size
    except OSError:
        exists, size = False, 0
    return {"path": path, "exists": exists, "size": size}


def test_sqlite():
    """检查 SQLite 目标文件可用（存在则校验头部并只读打开；不存在则检查目录可写）。"""
    info = _sqlite_file_info()
    path = info["path"]
    if info["exists"]:
        if info["size"] > 0:
            try:
                with open(path, "rb") as f:
                    head = f.read(16)
            except OSError as e:
                raise DatasourceError("无法读取 SQLite 数据库：%s" % e) from e
            if head != b"SQLite format 3\x00":
                raise DatasourceError("store.db 不是有效的 SQLite 数据库文件")
            try:
                conn = sqlite3.connect("file:%s?mode=ro" % quote(path), uri=True, timeout=5)
                try:
                    conn.execute("SELECT 1").fetchone()
                finally:
                    conn.close()
            except sqlite3.Error as e:
                raise DatasourceError("SQLite 数据库无法打开：%s" % e) from e
    else:
        parent = os.path.dirname(path) or "."
        if not os.path.isdir(parent):
            try:
                os.makedirs(parent, exist_ok=True)
            except OSError as e:
                raise DatasourceError("无法创建 SQLite 数据目录：%s" % e) from e
        if not os.access(parent, os.W_OK):
            raise DatasourceError("SQLite 数据目录不可写：%s" % parent)
    return {"ok": True, "backend": "sqlite", "reachable": True, **info}


def test_mysql(overrides=None):
    """探测候选 MySQL 配置连通性（密码缺失沿用当前配置；不改当前连接状态）。"""
    try:
        from ..common import store_db_mysql
    except Exception as e:                              # noqa: BLE001
        raise DatasourceError("MySQL 适配层不可用：%s" % e) from e
    cfg = _normalize_mysql(_merge_mysql(overrides))
    try:
        info = store_db_mysql.probe(_mysql_store_cfg(cfg))
    except Exception as e:                              # noqa: BLE001
        raise DatasourceError(str(e)) from e
    out = {"ok": True, "backend": "mysql", "password_set": bool(cfg["password"])}
    out.update(info)
    return out


# --------------------------------------------------------------------------- .env 持久化
def _env_quote(value):
    s = str(value)
    if s == "":
        return ""
    if re.fullmatch(r"[A-Za-z0-9_./:@+-]+", s):
        return s
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _write_env_file(path, updates):
    """只更新指定键所在行，保留原注释 / 其它配置；无原文件则新建，原子替换写入。"""
    if not path:
        raise DatasourceError("未找到 .env 路径")
    lines = []
    if os.path.isfile(path):
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                lines = f.read().splitlines()
        except OSError as e:
            raise DatasourceError("读取 .env 失败：%s" % e) from e

    for key, value in updates.items():
        new_line = "%s=%s" % (key, _env_quote(value))
        pat = re.compile(r"^(\s*(?:export\s+)?)%s\s*=" % re.escape(key))
        replaced = False
        new_lines = []
        for line in lines:
            m = pat.match(line)
            if m:
                if not replaced:
                    new_lines.append(m.group(1) + new_line)
                    replaced = True
                continue                            # 同一键重复定义时只保留第一条
            new_lines.append(line)
        if not replaced:
            new_lines.append(new_line)
        lines = new_lines

    text = ("\n".join(lines) + "\n") if lines else ""
    parent = os.path.dirname(os.path.abspath(path)) or "."
    if not os.path.isdir(parent):
        try:
            os.makedirs(parent, exist_ok=True)
        except OSError as e:
            raise DatasourceError("无法创建 .env 所在目录：%s" % e) from e
    tmp = "%s.tmp.%s" % (path, uuid.uuid4().hex[:8])
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        try:
            os.chmod(tmp, os.stat(path).st_mode & 0o777)
        except OSError:
            pass
        os.replace(tmp, path)
    except OSError as e:
        try:
            if os.path.isfile(tmp):
                os.remove(tmp)
        except OSError:
            pass
        raise DatasourceError("写入 .env 失败：%s" % e) from e


# --------------------------------------------------------------------------- 状态
def get_state():
    """当前数据源状态（不含密码明文）。"""
    mysql_cfg = _mysql_current_raw()
    sqlite_info = _sqlite_file_info()
    active = store_db.STORE_BACKEND
    return {
        "ok": True,
        "backend": active,
        "available": list(_BACKENDS),
        "runtime_switch": True,
        "env_file": _env_path(),
        "active_info": store_db.backend_info(),
        "sqlite": {
            **sqlite_info,
            "active": active == "sqlite",
        },
        "mysql": {
            "host": mysql_cfg["host"], "port": mysql_cfg["port"],
            "user": mysql_cfg["user"], "database": mysql_cfg["database"],
            "charset": mysql_cfg["charset"], "unix_socket": mysql_cfg["unix_socket"],
            "auto_create_db": mysql_cfg["auto_create_db"],
            "password_set": bool(mysql_cfg["password"]),
            "active": active == "mysql",
        },
        "migration_modes": list(_MIGRATION_MODES),
    }


# --------------------------------------------------------------------------- 双数据源表统计
def _sqlite_ident(name):
    return '"' + str(name).replace('"', '""') + '"'


def _mysql_ident(name):
    return "`" + str(name).replace("`", "``") + "`"


def _sqlite_tables_stats():
    """只读统计本地 SQLite 文件里每张表的行数（不创建、不修改数据库）。"""
    info = _sqlite_file_info()
    out = {
        "backend": "sqlite", "label": "SQLite", "ok": True,
        "exists": bool(info.get("exists")), "path": info.get("path") or "",
        "size": int(info.get("size") or 0), "tables": [],
        "table_count": 0, "row_count": 0, "error": "",
    }
    if not info.get("exists"):
        out["error"] = "SQLite 数据库文件尚未创建"
        return out
    path = info.get("path") or ""
    try:
        conn = sqlite3.connect("file:%s?mode=ro" % quote(path), uri=True, timeout=15)
        try:
            conn.execute("SELECT 1").fetchone()
            names = [str(r[0]) for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' "
                "AND name NOT LIKE 'sqlite_%' ORDER BY name").fetchall()]
            tables = []
            rows_total = 0
            for name in names:
                rows = int(conn.execute(
                    "SELECT COUNT(*) FROM %s" % _sqlite_ident(name)).fetchone()[0] or 0)
                tables.append({"name": name, "rows": rows})
                rows_total += rows
        finally:
            conn.close()
    except Exception as e:                              # noqa: BLE001
        out["ok"] = False
        out["error"] = "读取 SQLite 表统计失败：%s" % e
        return out
    out["tables"] = tables
    out["table_count"] = len(tables)
    out["row_count"] = rows_total
    return out


def _mysql_tables_stats():
    """只读统计配置中的 MySQL 数据库每张表的行数（不自动建库、不修改数据）。"""
    try:
        cfg = _normalize_mysql(_mysql_current_raw())
    except Exception as e:                              # noqa: BLE001
        return {
            "backend": "mysql", "label": "MySQL", "ok": False, "exists": False,
            "host": "", "port": 0, "database": "", "user": "", "tables": [],
            "table_count": 0, "row_count": 0, "database_exists": False,
            "error": "MySQL 配置无效：%s" % e,
        }
    out = {
        "backend": "mysql", "label": "MySQL", "ok": True, "exists": False,
        "host": cfg["host"], "port": cfg["port"], "database": cfg["database"],
        "user": cfg["user"], "tables": [], "table_count": 0, "row_count": 0,
        "database_exists": False, "error": "",
    }
    try:
        from ..common import store_db_mysql
        pymysql = store_db_mysql._pymysql()
    except Exception as e:                              # noqa: BLE001
        out["ok"] = False
        out["error"] = "MySQL 驱动不可用：%s" % e
        return out

    params = {
        "host": cfg["host"], "port": int(cfg["port"]),
        "user": cfg["user"], "password": cfg["password"],
        "database": cfg["database"], "charset": cfg["charset"],
        "connect_timeout": 5, "read_timeout": 60, "write_timeout": 60,
        "autocommit": True,
    }
    if cfg.get("unix_socket"):
        params.pop("host", None)
        params.pop("port", None)
        params["unix_socket"] = cfg["unix_socket"]
    try:
        conn = pymysql.connect(**params)
    except Exception as e:                              # noqa: BLE001
        code = e.args[0] if getattr(e, "args", None) else None
        out["ok"] = False
        if code == 1049:
            out["error"] = "MySQL 数据库 %s 不存在（尚未创建）" % cfg["database"]
        else:
            out["error"] = "连接 MySQL 失败（%s:%s）：%s" % (
                cfg["host"], cfg["port"], e)
        return out
    try:
        out["exists"] = True
        out["database_exists"] = True
        tables = []
        rows_total = 0
        with conn.cursor() as cur:
            cur.execute(
                "SELECT TABLE_NAME FROM information_schema.TABLES "
                "WHERE TABLE_SCHEMA=%s AND TABLE_TYPE='BASE TABLE' ORDER BY TABLE_NAME",
                (cfg["database"],))
            names = [str(r[0]) for r in cur.fetchall()]
            for name in names:
                cur.execute("SELECT COUNT(*) FROM %s" % _mysql_ident(name))
                rows = int((cur.fetchone() or (0,))[0] or 0)
                tables.append({"name": name, "rows": rows})
                rows_total += rows
    except Exception as e:                              # noqa: BLE001
        out["ok"] = False
        out["error"] = "读取 MySQL 表统计失败：%s" % e
        return out
    finally:
        try:
            conn.close()
        except Exception:                              # noqa: BLE001
            pass
    out["tables"] = tables
    out["table_count"] = len(tables)
    out["row_count"] = rows_total
    return out


def _compare_table_stats(sqlite, mysql):
    s_map = {t["name"]: t["rows"] for t in (sqlite.get("tables") or [])}
    m_map = {t["name"]: t["rows"] for t in (mysql.get("tables") or [])}
    rows = []
    summary = {"common": 0, "same": 0, "diff": 0,
               "sqlite_only": 0, "mysql_only": 0}
    for name in sorted(set(s_map) | set(m_map)):
        sr, mr = s_map.get(name), m_map.get(name)
        if sr is not None and mr is not None:
            summary["common"] += 1
            diff = sr - mr
            if diff:
                summary["diff"] += 1
                status = "diff"
            else:
                summary["same"] += 1
                status = "same"
        elif sr is not None:
            summary["sqlite_only"] += 1
            diff, status = None, "sqlite_only"
        else:
            summary["mysql_only"] += 1
            diff, status = None, "mysql_only"
        rows.append({
            "name": name, "sqlite_rows": sr, "mysql_rows": mr,
            "diff": diff, "status": status,
        })
    return rows, summary


def get_tables_stats():
    """同时读取 SQLite 与 MySQL 两个数据源的表清单及行数（只读，不改配置）。"""
    with _progress_lock:
        if _progress_state.get("status") == "running":
            raise DatasourceError("数据源切换任务正在执行，请等待全部完成后再刷新表数据统计")
    with ThreadPoolExecutor(max_workers=2) as pool:
        f_sqlite = pool.submit(_sqlite_tables_stats)
        f_mysql = pool.submit(_mysql_tables_stats)
        sqlite = f_sqlite.result()
        mysql = f_mysql.result()
    tables, summary = _compare_table_stats(sqlite, mysql)
    return {
        "ok": True,
        "sqlite": sqlite,
        "mysql": mysql,
        "tables": tables,
        "summary": summary,
        "generated_at": time.time(),
    }


# --------------------------------------------------------------------------- 切换
def _seed_admin_after_switch():
    try:
        from ..common import users
        users._seed_admin()
    except Exception as e:                              # noqa: BLE001
        _log.warning("数据源切换后播种管理员失败（不影响切换）：%s", e)


def _normalize_switch_args(backend, mysql=None, migrate=False, mode="merge",
                           skip_cache=False, persist=True):
    b = str(backend or "").strip().lower()
    if b not in _BACKENDS:
        raise DatasourceError("不支持的数据源：%r（可选 sqlite / mysql）" % (backend,))
    mode = str(mode or "merge").strip().lower()
    if mode not in _MIGRATION_MODES:
        raise DatasourceError("不支持的迁移模式：%r" % (mode,))
    migrate = _to_bool(migrate, "migrate")
    skip_cache = _to_bool(skip_cache, "skip_cache")
    persist = _to_bool(persist, "persist")
    mysql_provided = mysql is not None
    mysql_cfg = _normalize_mysql(_merge_mysql(mysql)) if (b == "mysql" or mysql_provided) else None
    return b, mysql_cfg, migrate, mode, skip_cache, persist


# --------------------------------------------------------------------------- 进度
def _progress_begin(run_id, backend, from_backend, migrate, mode, skip_cache):
    now = time.time()
    with _progress_lock:
        _progress_state.clear()
        _progress_state.update({
            "run_id": run_id,
            "status": "running",
            "phase": "prepare",
            "percent": 1,
            "message": "正在准备切换数据源…",
            "from": from_backend,
            "to": backend,
            "migrate": bool(migrate),
            "mode": mode,
            "skip_cache": bool(skip_cache),
            "tables_total": 0,
            "tables_done": 0,
            "table": "",
            "table_rows": 0,
            "table_rows_total": 0,
            "rows": 0,
            "rows_changed": 0,
            "started_at": now,
            "finished_at": 0,
            "events": [{
                "t": now,
                "text": "开始切换数据源：%s → %s%s" % (
                    from_backend, backend, "（含数据迁移）" if migrate else "（不迁移数据）"),
                "level": "info",
            }],
            "result": None,
            "error": "",
        })


def _progress_update(run_id=None, event=None, level="info", **fields):
    if "percent" in fields:
        try:
            fields["percent"] = max(0, min(100, int(fields["percent"])))
        except (TypeError, ValueError):
            fields.pop("percent", None)
    with _progress_lock:
        if run_id and _progress_state.get("run_id") not in ("", run_id):
            return False
        if run_id and not _progress_state.get("run_id"):
            _progress_state["run_id"] = run_id
        _progress_state.update(fields)
        if event:
            evs = _progress_state.setdefault("events", [])
            evs.append({"t": time.time(), "text": event, "level": level})
            if len(evs) > 150:
                del evs[:len(evs) - 150]
        return True


def _progress_is_running(run_id):
    with _progress_lock:
        return (_progress_state.get("run_id") == run_id and
                _progress_state.get("status") == "running")


def _progress_fail(run_id, err, rolled_back=False):
    msg = str(err) or err.__class__.__name__
    suffix = "（已回滚到原数据源）" if rolled_back else ""
    _progress_update(
        run_id, event="切换失败：%s%s" % (msg, suffix), level="error",
        status="error", phase="error",
        message="切换失败：%s%s" % (msg, suffix),
        error=msg, finished_at=time.time(), table="",
    )


def get_progress(run_id=None):
    """读取当前 / 最近一次切换任务进度快照（不含密码）。"""
    with _progress_lock:
        if not _progress_state:
            return None
        if run_id and _progress_state.get("run_id") != run_id:
            return None
        snap = dict(_progress_state)
        snap["events"] = [dict(e) for e in _progress_state.get("events", [])]
        return snap


def _migration_progress_cb(run_id):
    state = {"last_ts": 0.0, "last_pct": -1, "last_event_ts": 0.0}

    def cb(ev):
        kind = ev.get("kind") or ""
        table = str(ev.get("table") or "")
        total_t = int(ev.get("tables_total") or 0)
        seq = int(ev.get("table_index") or 0)
        table_rows = int(ev.get("table_rows") or 0)
        table_total = int(ev.get("table_rows_total") or 0)
        rows = int(ev.get("rows") or 0)
        rows_changed = int(ev.get("rows_changed") or 0)
        done = int(ev.get("tables_done") or 0)
        if kind == "skip":
            msg = "跳过 %s：%s" % (table, ev.get("reason") or "")
            _progress_update(run_id, event=msg, level="warn", message=msg,
                             table=table, rows=rows, rows_changed=rows_changed)
            return
        if total_t <= 0:
            pct = 35
        elif kind == "table_done":
            pct = 35 + int(60 * min(1.0, float(done) / total_t))
        else:
            frac = 0.0
            if table_total > 0:
                frac = min(1.0, max(0.0, float(table_rows) / table_total))
            overall = ((max(1, seq) - 1) + frac) / total_t
            pct = 35 + int(60 * min(1.0, max(0.0, overall)))
        now = time.time()
        fields = {
            "phase": "migrate", "percent": pct,
            "tables_total": total_t, "tables_done": done,
            "table": table, "rows": rows, "rows_changed": rows_changed,
            "table_rows": table_rows, "table_rows_total": table_total,
        }
        if kind == "table_start":
            msg = "正在复制第 %d/%d 张表：%s…" % (seq, total_t, table)
            _progress_update(run_id, event=msg, message=msg, **fields)
            state["last_ts"], state["last_pct"] = now, pct
        elif kind == "table_done":
            msg = "%s 完成：处理 %d 行，新写入 %d 行" % (
                table, table_rows, int(ev.get("table_changed") or 0))
            _progress_update(run_id, event=msg, message=msg, **fields)
            state["last_ts"], state["last_pct"] = now, pct
        else:
            # 分块进度：状态约每 0.18 秒刷新一次，日志避免逐块刷屏
            if pct == state["last_pct"] and now - state["last_ts"] < 0.18:
                return
            msg = "正在复制 %s：%d / %d 行（新写入 %d 行）" % (
                table, table_rows, table_total, rows_changed)
            event = None
            if now - state["last_event_ts"] >= 2.0 and table:
                event = msg
                state["last_event_ts"] = now
            _progress_update(run_id, event=event, message=msg, **fields)
            state["last_ts"], state["last_pct"] = now, pct

    return cb


def _merge_snapshot(snap_path, mode, skip_cache, progress=None):
    from . import store_sync
    src_tables = store_sync._source_tables(snap_path)
    task = {"events": []}
    return store_sync._merge(
        snap_path, {"mode": mode, "skip_cache": bool(skip_cache)}, task, src_tables,
        progress=progress)


def _restore_runtime(old_backend, old_cfg):
    settings = {k: v for k, v in old_cfg.items() if k in store_db._MYSQL_CONFIG_ATTRS}
    try:
        store_db.activate_backend(old_backend, settings=settings)
        return True
    except Exception as e:                              # noqa: BLE001
        _log.error("回滚数据源到 %s 失败：%s", old_backend, e)
        return False


def switch_backend(backend, mysql=None, migrate=False, mode="merge",
                   skip_cache=False, persist=True, _run_id=None):
    """切换当前存储数据源并返回最新状态。

    backend: "sqlite" / "mysql"
    mysql:   可选 MySQL 配置覆盖（未提供字段沿用当前配置；password 传 "" 可清空）
    migrate: 是否把当前数据源数据迁移到目标库；默认 False（纯切换，保留目标已有数据）
    mode:    migrate=True 时的写入模式：merge（保留目标已有）/ replace / overwrite
    skip_cache: migrate=True 时是否跳过缓存 / 日志表（默认 False = 全量迁移）
    persist: 是否写回 .env（默认 True）

    切换过程中的阶段 / 表 / 行进度通过 get_progress() 读取。
    """
    b, mysql_cfg, migrate, mode, skip_cache, persist = _normalize_switch_args(
        backend, mysql=mysql, migrate=migrate, mode=mode,
        skip_cache=skip_cache, persist=persist)

    with _switch_lock:
        old_backend = store_db.STORE_BACKEND
        old_cfg = _capture_config()
        if _run_id and _progress_is_running(_run_id):
            run_id = _run_id
        else:
            run_id = _run_id or uuid.uuid4().hex
            _progress_begin(run_id, b, old_backend, migrate, mode, skip_cache)

        new_settings = _mysql_config_attrs(mysql_cfg) if mysql_cfg else None
        changed = old_backend != b
        if new_settings:
            changed = changed or any(
                getattr(config, k, None) != v for k, v in new_settings.items())

        snap_dir = ""
        snap_path = ""
        activated = False
        try:
            # 确保带私有表建表钩子的业务模块已导入（迁移前旧库与切换后新库都要有这些表）
            store_db.ensure_schema_modules_loaded()

            # 1) 先探测目标，探测失败不动当前配置
            _progress_update(run_id, phase="probe", percent=5,
                             message="正在检查目标数据源 %s 的连通性…" % b,
                             event="正在检查目标数据源 %s 的连通性…" % b)
            if b == "sqlite":
                test_sqlite()
            else:
                test_mysql(_mysql_store_cfg(mysql_cfg))

            # 2) 若需要迁移，先在旧数据源上导出快照（此时仍是旧后端）
            if migrate:
                _progress_update(run_id, phase="snapshot", percent=9,
                                 message="正在导出当前数据源快照…",
                                 event="正在导出当前 %s 数据快照…" % old_backend)
                from . import store_sync
                snap_dir = tempfile.mkdtemp(prefix="store_switch_")
                snap_path = os.path.join(snap_dir, "source.db")
                try:
                    store_sync.snapshot(snap_path)
                except Exception as e:                  # noqa: BLE001
                    raise DatasourceError("导出当前数据源快照失败：%s" % e) from e
                _progress_update(run_id, percent=18,
                                 message="当前数据快照导出完成，准备激活目标数据源…",
                                 event="快照导出完成，准备激活目标 %s…" % b)

            # 3) 运行期切换并初始化目标表结构
            _progress_update(run_id, phase="activate", percent=22,
                             message="正在切换到 %s 并初始化表结构…" % b,
                             event="正在切换到 %s 并初始化表结构…" % b)
            store_db.activate_backend(b, settings=new_settings)
            activated = True
            _progress_update(
                run_id, percent=32, phase="migrate" if migrate else "activate",
                message="目标数据源 %s 已激活%s" % (
                    b, "，准备迁移数据…" if migrate else "，正在收尾…"),
                event="目标数据源 %s 已激活%s" % (
                    b, "，开始迁移数据…" if migrate else ""))

            # 4) 可选数据迁移（逐表上报进度）
            migration_result = None
            if migrate:
                _progress_update(
                    run_id, phase="migrate", percent=34,
                    tables_total=0, tables_done=0, table="",
                    table_rows=0, table_rows_total=0, rows=0, rows_changed=0,
                    message="开始迁移数据（%s）…" % mode,
                    event="开始迁移数据（模式：%s）…" % mode)
                try:
                    migration_result = _merge_snapshot(
                        snap_path, mode, skip_cache,
                        progress=_migration_progress_cb(run_id))
                except Exception as e:                  # noqa: BLE001
                    raise DatasourceError("迁移数据到 %s 失败：%s" % (b, e)) from e
                _progress_update(
                    run_id, percent=95, phase="seed", table="",
                    message="数据迁移完成，正在初始化管理员账号…",
                    event="数据迁移完成：%d 张表，新写入 %d 行%s" % (
                        int(migration_result.get("tables") or 0),
                        int(migration_result.get("rows") or 0),
                        "（跳过 %d 张缓存表）" % migration_result["skipped"]
                        if migration_result.get("skipped") else ""))
            else:
                _progress_update(run_id, percent=95, phase="seed",
                                 message="正在初始化管理员账号…",
                                 event="未选择数据迁移，正在初始化管理员账号…")

            _seed_admin_after_switch()

            # 5) 写回 .env
            _progress_update(run_id, phase="persist", percent=98,
                             message="正在保存配置到 .env…",
                             event="正在写入项目根 .env…")
            if persist:
                updates = {"STORE_BACKEND": b}
                if mysql_cfg:
                    for field, env_key in _MYSQL_ENV_KEYS.items():
                        val = mysql_cfg[field]
                        if field == "auto_create_db":
                            val = "1" if val else "0"
                        updates[env_key] = str(val)
                _write_env_file(_env_path(), updates)

            out = get_state()
            out.update({
                "switched": True,
                "from": old_backend,
                "to": b,
                "changed": bool(changed),
                "persisted": bool(persist),
                "migration": migration_result,
                "run_id": run_id,
            })
            _progress_update(
                run_id, event="数据源切换完成，已生效%s" % ("并写回 .env" if persist else ""),
                level="ok", status="done", phase="done", percent=100,
                message="切换完成：%s → %s" % (old_backend, b),
                finished_at=time.time(), result=out, table="",
                tables_done=(migration_result.get("tables")
                             if migration_result else 0))
            _log.info("数据源已切换：%s → %s（迁移=%s，持久化=%s）",
                      old_backend, b, migrate, persist)
            return out
        except Exception as e:
            rolled_back = False
            if activated:
                _progress_update(
                    run_id, phase="rollback",
                    message="切换失败，正在回滚到 %s…" % old_backend,
                    event="切换失败，正在回滚到 %s…" % old_backend,
                    level="warn")
                rolled_back = _restore_runtime(old_backend, old_cfg)
            _progress_fail(run_id, e, rolled_back=rolled_back)
            raise
        finally:
            if snap_dir:
                shutil.rmtree(snap_dir, ignore_errors=True)


def start_switch(backend, mysql=None, migrate=False, mode="merge",
                 skip_cache=False, persist=True):
    """启动后台数据源切换任务，立即返回 run_id；进度通过 get_progress(run_id) 查询。"""
    b, mysql_cfg, migrate, mode, skip_cache, persist = _normalize_switch_args(
        backend, mysql=mysql, migrate=migrate, mode=mode,
        skip_cache=skip_cache, persist=persist)
    with _switch_lock:
        with _progress_lock:
            if _progress_state.get("status") == "running":
                raise DatasourceError("已有数据源切换任务正在执行，请等待全部完成后再试")
            old_backend = store_db.STORE_BACKEND
            run_id = uuid.uuid4().hex
        _progress_begin(run_id, b, old_backend, migrate, mode, skip_cache)

        def _runner():
            try:
                switch_backend(
                    b, mysql=mysql_cfg, migrate=migrate, mode=mode,
                    skip_cache=skip_cache, persist=persist, _run_id=run_id)
            except Exception as e:                      # noqa: BLE001
                if _progress_is_running(run_id):
                    _progress_fail(run_id, e)
                _log.warning("后台切换数据源失败：%s", e)

        threading.Thread(target=_runner, name="datasource-switch", daemon=True).start()
    return {"ok": True, "run_id": run_id, "status": "running",
            "from": old_backend, "to": b,
            "progress": get_progress(run_id)}
