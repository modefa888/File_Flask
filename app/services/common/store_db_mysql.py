"""store.db 的 MySQL / MariaDB 存储后端。

与 SQLite 版本（data/storage/store.db）共存，由 `STORE_BACKEND=mysql` 切换启用；
启用后所有业务模块仍调用 `store_db.store_conn()` / `store_tx()` 等统一接口，
无需感知底层是 SQLite 还是 MySQL。

设计要点
--------
- 复用现有业务 SQL（SQLite 方言）：连接包装器在发送前做最小改写 ——
    `INSERT OR REPLACE/IGNORE` → `REPLACE/INSERT IGNORE`
    `ON CONFLICT(...) DO UPDATE SET ... excluded.x` → `ON DUPLICATE KEY UPDATE ... VALUES(x)`
    `?` 占位符 → `%s`（并转义 SQL 中的字面 `%`）
    `PRAGMA table_info(t)` → 查 information_schema.COLUMNS（返回与 SQLite 相同列序）
    保留字列名（key / before / trigger / rows / blob）自动加反引号
- 表结构（含模块自带的 CREATE TABLE / CREATE INDEX / ALTER TABLE ADD COLUMN）
  在 `executescript()` / `execute()` 中自动从 SQLite DDL 转为 MySQL DDL：
    TEXT → VARCHAR(255)（主键 / 唯一 / 索引列）或 LONGTEXT（普通内容列）
    INTEGER PRIMARY KEY [AUTOINCREMENT] → BIGINT PRIMARY KEY AUTO_INCREMENT
    REAL → DOUBLE、BLOB → LONGBLOB，统一 InnoDB + utf8mb4_bin（大小写敏感，贴近 SQLite）
- 会话 sql_mode 固定为 ANSI_QUOTES（双引号可作标识符）+ PIPES_AS_CONCAT（`||` 拼接）
  + STRICT_TRANS_TABLES；连接开启 FOUND_ROWS，UPDATE 的 rowcount 与 SQLite 一样是匹配行数。
- 模块级缓存：服务端版本 / 建库只做一次；pymysql 在函数内导入，SQLite 模式不依赖驱动。
"""
import re
import threading
import time
from decimal import Decimal

_SCHEMA_CACHE_LOCK = threading.Lock()
_STATE = {"db_ready": False, "flavor": "mysql", "version": 0, "version_text": ""}
_CONNECT_LOCK = threading.Lock()


class StoreError(Exception):
    """MySQL 存储后端统一错误类型（store_db.STORE_ERRORS 会捕获它）。"""


# 与 MySQL 保留字冲突、且会以不加引号形式出现在业务 SQL 里的列名（desc 单独在 SQL 中改用双引号）
_QUOTE_WORDS = {"key", "rows", "before", "blob", "trigger"}

# 运行时才建的索引列：建表时需直接定为 VARCHAR(255)，否则后续 CREATE INDEX 会因 TEXT 无前缀失败
_KNOWN_INDEX_COLS = {
    ("ai_conversations", "user_id"),
    ("ai_conversations", "root"),
}


# ============================================================================
# 基础工具
# ============================================================================
def _server_version_tuple(text: str):
    m = re.search(r"(\d+)\.(\d+)\.(\d+)", text or "")
    if not m:
        return (0, 0, 0)
    return tuple(int(x) for x in m.groups())


def _text_default_clause(literal: str) -> str:
    """TEXT/LONGTEXT 列的 DEFAULT：MariaDB 支持字面量默认值；MySQL 8.0.13+ 需写成表达式。"""
    if _STATE.get("flavor") == "mariadb":
        return "DEFAULT %s" % literal
    ver = _STATE.get("version") or (0, 0, 0)
    if ver >= (8, 0, 13):
        return "DEFAULT (%s)" % literal
    return ""                        # 5.7 及更早不支持 TEXT 默认值：交由调用方显式提供


def _q(name: str) -> str:
    return "`" + str(name).replace("`", "``") + "`"


def _unquote_ident(name: str) -> str:
    name = (name or "").strip()
    if len(name) >= 2 and name[0] == name[-1] and name[0] in "`\"'":
        name = name[1:-1]
    return name.replace("``", "`").replace('""', '"')


def _norm_value(v):
    """把 pymysql 返回的 Decimal（SUM/AVG 等）转为 int/float，方便直接 JSON 序列化。"""
    if isinstance(v, Decimal):
        try:
            if v == v.to_integral_value():
                return int(v)
        except Exception:                                  # noqa: BLE001
            pass
        return float(v)
    return v


class StoreRow:
    """与 sqlite3.Row 行为接近的结果行：支持行号、列名、dict(row)、迭代值、keys()。"""

    __slots__ = ("_keys", "_vals", "_idx")

    def __init__(self, keys, vals):
        object.__setattr__(self, "_keys", tuple(keys))
        object.__setattr__(self, "_vals", tuple(vals))
        idx = {}
        for i, k in enumerate(keys):
            idx.setdefault(k, i)
        object.__setattr__(self, "_idx", idx)

    def __getitem__(self, key):
        if isinstance(key, (int, slice)):
            return self._vals[key]
        try:
            return self._vals[self._idx[key]]
        except KeyError:
            raise IndexError("No item with that key") from None

    def __iter__(self):
        return iter(self._vals)

    def __len__(self):
        return len(self._vals)

    def keys(self):
        return list(self._keys)

    def __repr__(self):
        return "StoreRow(%r)" % (dict(zip(self._keys, self._vals)),)


def _make_row(keys, raw):
    if raw is None:
        return None
    return StoreRow(keys, [_norm_value(v) for v in raw])


class _PrefilledCursor:
    """预填充结果游标（PRAGMA / 空结果等场景）。"""

    def __init__(self, keys=None, rows=None):
        self._keys = tuple(keys or ())
        self._rows = [StoreRow(self._keys, r) for r in (rows or [])]
        self._i = 0
        self.lastrowid = 0
        self.rowcount = 0
        self.description = tuple((k, None, None, None, None, None, None) for k in self._keys) or None

    def fetchone(self):
        if self._i >= len(self._rows):
            return None
        r = self._rows[self._i]
        self._i += 1
        return r

    def fetchall(self):
        out = self._rows[self._i:]
        self._i = len(self._rows)
        return out

    def fetchmany(self, size=1):
        out = self._rows[self._i:self._i + max(int(size), 0)]
        self._i += len(out)
        return out

    def __iter__(self):
        while True:
            r = self.fetchone()
            if r is None:
                break
            yield r

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


# ============================================================================
# SQL 改写（SQLite 方言 → MySQL）
# ============================================================================
def _translate_placeholders_and_idents(sql: str, has_params: bool) -> str:
    """扫描 SQL：跳过字符串/注释，仅在代码部分替换 `?`、转义 `%`、给保留字列名加反引号。"""
    out = []
    i, n = 0, len(sql)
    while i < n:
        ch = sql[i]
        # 单引号字符串：整体复制（内部 % 在参数化查询时需转义）
        if ch == "'":
            j = i + 1
            while j < n:
                if sql[j] == "'":
                    if j + 1 < n and sql[j + 1] == "'":
                        j += 2
                        continue
                    j += 1
                    break
                if sql[j] == "\\" and j + 1 < n:
                    j += 2
                    continue
                j += 1
            seg = sql[i:j]
            out.append(seg.replace("%", "%%") if has_params else seg)
            i = j
            continue
        # 双引号 / 反引号标识符：整体复制
        if ch in ('"', "`"):
            q = ch
            j = i + 1
            while j < n:
                if sql[j] == q:
                    if j + 1 < n and sql[j + 1] == q:
                        j += 2
                        continue
                    j += 1
                    break
                j += 1
            seg = sql[i:j]
            out.append(seg.replace("%", "%%") if has_params else seg)
            i = j
            continue
        # 行注释 -- 到行尾
        if ch == "-" and i + 1 < n and sql[i + 1] == "-":
            j = sql.find("\n", i)
            if j < 0:
                j = n
            seg = sql[i:j]
            out.append(seg.replace("%", "%%") if has_params else seg)
            i = j
            continue
        # 块注释 /* ... */
        if ch == "/" and i + 1 < n and sql[i + 1] == "*":
            j = sql.find("*/", i + 2)
            j = n if j < 0 else j + 2
            seg = sql[i:j]
            out.append(seg.replace("%", "%%") if has_params else seg)
            i = j
            continue
        # 占位符
        if ch == "?":
            out.append("%s" if has_params else "?")
            i += 1
            continue
        # 标识符 / 关键字
        if ch.isalpha() or ch == "_":
            j = i + 1
            while j < n and (sql[j].isalnum() or sql[j] in "_$"):
                j += 1
            word = sql[i:j]
            if word.lower() in _QUOTE_WORDS:
                out.append("`" + word + "`")
            else:
                out.append(word)
            i = j
            continue
        if ch == "%":
            out.append("%%" if has_params else "%")
            i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _translate_sql(sql: str, params=None) -> tuple:
    """把业务里的 SQLite 风格 SQL 转成 MySQL 可执行语句，返回 (sql, params)。"""
    if isinstance(params, dict):
        # 当前业务未使用命名占位符；保留 dict 传参能力
        p = params
        has_params = bool(p)
    elif params is None:
        p = None
        has_params = False
    else:
        p = tuple(params)
        has_params = bool(len(p))

    # 1) INSERT OR REPLACE / IGNORE（语句开头）
    s = re.sub(r"^\s*INSERT\s+OR\s+REPLACE\s+INTO\b", "REPLACE INTO", sql,
               count=1, flags=re.I)
    s = re.sub(r"^\s*INSERT\s+OR\s+IGNORE\s+INTO\b", "INSERT IGNORE INTO", s,
               count=1, flags=re.I)

    # 2) 占位符 / 百分号 / 保留字列名
    s = _translate_placeholders_and_idents(s, has_params)

    # 3) ON CONFLICT(cols) DO UPDATE SET ... excluded.x -> ON DUPLICATE KEY UPDATE ... VALUES(x)
    s = re.sub(r"\s+ON\s+CONFLICT\s*\([^)]*\)\s+DO\s+UPDATE\s+SET\s+",
               " ON DUPLICATE KEY UPDATE ", s, flags=re.I)
    s = re.sub(r"\bexcluded\.((?:`[^`]+`|\"[^\"]+\"|\w+))",
               lambda m: "VALUES(%s)" % m.group(1), s, flags=re.I)
    # ON CONFLICT(...) DO NOTHING（以防后续代码使用）
    s = re.sub(r"\s+ON\s+CONFLICT\s*\([^)]*\)\s+DO\s+NOTHING",
               " ON DUPLICATE KEY UPDATE id=id", s, flags=re.I)
    return s, p


# ============================================================================
# DDL 转换（SQLite CREATE TABLE / INDEX / ALTER → MySQL）
# ============================================================================
def _strip_sql_comments(sql: str) -> str:
    out, i, n = [], 0, len(sql)
    while i < n:
        ch = sql[i]
        if ch in ("'", '"', "`"):
            q = ch
            j = i + 1
            while j < n:
                if sql[j] == q:
                    if j + 1 < n and sql[j + 1] == q:
                        j += 2
                        continue
                    j += 1
                    break
                j += 1
            out.append(sql[i:j])
            i = j
            continue
        if ch == "-" and i + 1 < n and sql[i + 1] == "-":
            j = sql.find("\n", i)
            i = n if j < 0 else j + 1
            out.append("\n")
            continue
        if ch == "/" and i + 1 < n and sql[i + 1] == "*":
            j = sql.find("*/", i + 2)
            i = n if j < 0 else j + 2
            out.append(" ")
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _split_sql_statements(script: str) -> list:
    """按顶层分号拆分 SQL 脚本（忽略字符串里的分号）；先去掉注释。"""
    text = _strip_sql_comments(script)
    out, buf, i, n = [], [], 0, len(text)
    while i < n:
        ch = text[i]
        if ch in ("'", '"', "`"):
            q = ch
            j = i + 1
            while j < n:
                if text[j] == q:
                    if j + 1 < n and text[j + 1] == q:
                        j += 2
                        continue
                    j += 1
                    break
                j += 1
            buf.append(text[i:j])
            i = j
            continue
        if ch == ";":
            stmt = "".join(buf).strip()
            if stmt:
                out.append(stmt)
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    stmt = "".join(buf).strip()
    if stmt:
        out.append(stmt)
    return out


def _split_top_level(text: str, sep=",") -> list:
    """按顶层分隔符拆分（忽略括号内 / 引号内）。"""
    parts, buf, depth, i, n = [], [], 0, 0, len(text)
    while i < n:
        ch = text[i]
        if ch in ("'", '"', "`"):
            q = ch
            j = i + 1
            while j < n:
                if text[j] == q:
                    if j + 1 < n and text[j + 1] == q:
                        j += 2
                        continue
                    j += 1
                    break
                j += 1
            buf.append(text[i:j])
            i = j
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        if ch == sep and depth == 0:
            parts.append("".join(buf))
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    tail = "".join(buf)
    if tail.strip() or parts:
        parts.append(tail)
    return parts


def _index_cols_from_script(statements: list) -> dict:
    """预扫描脚本中的 CREATE INDEX，返回 {表名小写: {列名小写}}。"""
    out = {}
    pat = re.compile(
        r"^CREATE\s+(?:UNIQUE\s+)?INDEX\s+(?:IF\s+NOT\s+EXISTS\s+)?[`\"\w]+\s+"
        r"ON\s+[`\"]?(\w+)[`\"]?\s*\(([^)]*)\)", re.I | re.S)
    for stmt in statements:
        m = pat.match(stmt.strip())
        if not m:
            continue
        table = m.group(1).lower()
        cols = set()
        for part in _split_top_level(m.group(2)):
            part = part.strip()
            if not part:
                continue
            # 去掉 ASC/DESC、COLLATE、前缀长度，取首列名
            cm = re.match(r"[`\"]?(\w+)[`\"]?(?:\s*\(\s*\d+\s*\))?", part)
            if cm:
                cols.add(cm.group(1).lower())
        out.setdefault(table, set()).update(cols)
    for table, col in _KNOWN_INDEX_COLS:
        out.setdefault(table, set()).add(col)
    return out


def _convert_column_def(def_text: str, table: str, indexed_cols: dict) -> str:
    d = def_text.strip()
    if not d:
        return ""
    m = re.match(r"^[`\"]?(\w+)[`\"]?\s+(.+)$", d, re.S)
    if not m:
        return d
    name, rest = m.group(1), m.group(2).strip()
    key_cols = indexed_cols.get(table.lower(), set())
    inline_key = bool(re.search(r"\bPRIMARY\s+KEY\b|\bUNIQUE\b", rest, re.I))
    is_key = name.lower() in key_cols or inline_key

    tm = re.match(r"^([A-Za-z]+)\s*(?:\(([^)]*)\))?\s*(.*)$", rest, re.S)
    if not tm:
        return "%s %s" % (_q(name), rest)
    base_type = tm.group(1).upper()
    type_args = tm.group(2)
    attrs = tm.group(3).strip()

    if base_type in ("INTEGER", "INT", "BIGINT", "SMALLINT", "TINYINT", "MEDIUMINT"):
        mtype = "BIGINT"
    elif base_type in ("REAL", "FLOAT", "DOUBLE"):
        mtype = "DOUBLE"
    elif base_type in ("TEXT", "CLOB", "STRING"):
        mtype = "VARCHAR(255)" if is_key else "LONGTEXT"
    elif base_type in ("BLOB",):
        mtype = "LONGBLOB"
    elif base_type in ("VARCHAR", "CHAR", "DECIMAL", "NUMERIC", "BOOL", "BOOLEAN", "DATE"):
        mtype = base_type + ("(%s)" % type_args if type_args else "")
    else:
        mtype = "LONGTEXT" if not is_key else "VARCHAR(255)"

    is_int_pk = (base_type in ("INTEGER", "INT", "BIGINT")
                 and re.search(r"\bPRIMARY\s+KEY\b", attrs, re.I)
                 and not re.search(r"\bCHECK\b", attrs, re.I))
    if re.search(r"\bAUTOINCREMENT\b", attrs, re.I):
        attrs = re.sub(r"\bAUTOINCREMENT\b", "", attrs, flags=re.I).strip()
        if is_int_pk:
            attrs = re.sub(r"\bPRIMARY\s+KEY\b", "PRIMARY KEY AUTO_INCREMENT", attrs,
                           count=1, flags=re.I)
    elif is_int_pk and not re.search(r"\bAUTO_INCREMENT\b", attrs, re.I):
        attrs = re.sub(r"\bPRIMARY\s+KEY\b", "PRIMARY KEY AUTO_INCREMENT", attrs,
                       count=1, flags=re.I)
    attrs = re.sub(r"\bAUTO_INCREMENT\b", "AUTO_INCREMENT", attrs, flags=re.I)

    if mtype in ("LONGTEXT", "LONGBLOB"):
        def _fix_default(mm):
            lit = mm.group(1)
            clause = _text_default_clause(lit)
            return clause if clause else ""
        attrs = re.sub(r"\bDEFAULT\s+('(?:''|[^'])*')", _fix_default, attrs)
        attrs = re.sub(r"\s{2,}", " ", attrs).strip()

    out = "%s %s" % (_q(name), mtype)
    if attrs:
        out += " " + attrs
    return out


def _quote_pk_cols(cols_text: str) -> str:
    parts = []
    for part in _split_top_level(cols_text):
        part = part.strip()
        if not part:
            continue
        cm = re.match(r"^[`\"]?(\w+)[`\"]?\s*(\b(?:ASC|DESC)\b)?\s*$", part, re.I)
        if cm:
            parts.append(_q(cm.group(1)) + ((" " + cm.group(2).upper()) if cm.group(2) else ""))
        else:
            parts.append(part)
    return ", ".join(parts)


def _translate_create_table(stmt: str, indexed_cols: dict) -> str:
    m = re.match(r"^\s*CREATE\s+TABLE\s+(IF\s+NOT\s+EXISTS\s+)?([`\"]?\w+[`\"]?)\s*\(",
                 stmt, re.I | re.S)
    if not m:
        return stmt
    head_end = m.end()
    table_raw = _unquote_ident(m.group(2))
    table = table_raw.lower()
    # 找配对的右括号
    depth, i, n = 1, head_end, len(stmt)
    quote = None
    while i < n and depth > 0:
        ch = stmt[i]
        if quote:
            if ch == quote:
                if i + 1 < n and stmt[i + 1] == quote:
                    i += 2
                    continue
                quote = None
            i += 1
            continue
        if ch in ("'", '"', "`"):
            quote = ch
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        i += 1
    body = stmt[head_end:i - 1]
    defs = _split_top_level(body)
    key_cols = set(indexed_cols.get(table, set()))

    constraints = []
    col_defs = []
    for d in defs:
        d = d.strip()
        if not d:
            continue
        if re.match(r"^(PRIMARY\s+KEY|UNIQUE|CHECK|FOREIGN\s+KEY|CONSTRAINT)\b", d, re.I):
            if re.match(r"^(PRIMARY\s+KEY|UNIQUE)\b", d, re.I):
                cm = re.search(r"\(([^)]*)\)", d)
                if cm:
                    for part in _split_top_level(cm.group(1)):
                        pm = re.match(r"^\s*[`\"]?(\w+)[`\"]?", part)
                        if pm:
                            key_cols.add(pm.group(1).lower())
                    # 重写列名为反引号
                    pre = d[:cm.start(1)]
                    post = d[cm.end(1):]
                    d = pre + _quote_pk_cols(cm.group(1)) + post
            constraints.append(d)
        else:
            col_defs.append(d)

    indexed_cols[table] = key_cols
    converted = []
    for d in col_defs:
        cd = _convert_column_def(d, table, indexed_cols)
        if cd:
            converted.append("    " + cd)
    for c in constraints:
        converted.append("    " + c)
    head = "CREATE TABLE %s%s" % ("IF NOT EXISTS " if m.group(1) else "", _q(table_raw))
    return "%s (\n%s\n) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin" % (
        head, ",\n".join(converted))


def _translate_create_index(stmt: str) -> tuple:
    """返回 (MySQL 语句, ignore_duplicate)。"""
    m = re.match(
        r"^\s*CREATE\s+(UNIQUE\s+)?INDEX\s+(IF\s+NOT\s+EXISTS\s+)?([`\"]?\w+[`\"]?)\s+"
        r"ON\s+([`\"]?\w+[`\"]?)\s*\((.+)\)\s*$", stmt, re.I | re.S)
    if not m:
        return stmt, False
    unique = "UNIQUE " if m.group(1) else ""
    ignore_dup = bool(m.group(2))
    idx_name = _unquote_ident(m.group(3))
    table = _unquote_ident(m.group(4))
    cols = _quote_pk_cols(m.group(5))
    return "CREATE %sINDEX %s ON %s (%s)" % (unique, _q(idx_name), _q(table), cols), ignore_dup


def _translate_alter_table(stmt: str, indexed_cols: dict) -> str:
    m = re.match(r"^\s*ALTER\s+TABLE\s+([`\"]?\w+[`\"]?)\s+ADD\s+(?:COLUMN\s+)?(.+)$",
                 stmt, re.I | re.S)
    if not m:
        return stmt
    table_raw = _unquote_ident(m.group(1))
    coldef = _convert_column_def(m.group(2).strip(), table_raw, indexed_cols)
    return "ALTER TABLE %s ADD COLUMN %s" % (_q(table_raw), coldef)


def _is_ddl(sql: str) -> bool:
    s = sql.lstrip()
    return bool(re.match(r"^(CREATE\s+(TABLE|(UNIQUE\s+)?INDEX)|ALTER\s+TABLE|DROP\s+(TABLE|INDEX))",
                         s, re.I))


def translate_ddl(stmt: str, indexed_cols: dict = None) -> tuple:
    """转换单条 DDL，返回 (mysql_sql, ignore_duplicate_error)。"""
    indexed_cols = indexed_cols if indexed_cols is not None else {}
    s = _strip_sql_comments(stmt).strip().rstrip(";").strip()
    if re.match(r"^CREATE\s+TABLE\b", s, re.I):
        return _translate_create_table(s, indexed_cols), False
    if re.match(r"^CREATE\s+(UNIQUE\s+)?INDEX\b", s, re.I):
        return _translate_create_index(s)
    if re.match(r"^ALTER\s+TABLE\b.*\bADD\s+(COLUMN\s+)?", s, re.I | re.S):
        return _translate_alter_table(s, indexed_cols), False
    return s, False


# ============================================================================
# 连接与游标包装
# ============================================================================
def _cfg():
    from ... import config
    return {
        "host": getattr(config, "STORE_MYSQL_HOST", "127.0.0.1") or "127.0.0.1",
        "port": int(getattr(config, "STORE_MYSQL_PORT", 3306) or 3306),
        "user": getattr(config, "STORE_MYSQL_USER", "root") or "root",
        "password": getattr(config, "STORE_MYSQL_PASSWORD", "") or "",
        "database": getattr(config, "STORE_MYSQL_DB", "file_flask") or "file_flask",
        "charset": getattr(config, "STORE_MYSQL_CHARSET", "utf8mb4") or "utf8mb4",
        "unix_socket": getattr(config, "STORE_MYSQL_UNIX_SOCKET", "") or "",
        "auto_create_db": bool(getattr(config, "STORE_MYSQL_AUTO_CREATE_DB", True)),
    }


_SQL_MODE = "ANSI_QUOTES,PIPES_AS_CONCAT,STRICT_TRANS_TABLES,NO_ENGINE_SUBSTITUTION"


def _pymysql():
    try:
        import pymysql
        return pymysql
    except Exception as e:                             # noqa: BLE001
        raise StoreError("未安装 pymysql，无法使用 MySQL 存储后端（pip install pymysql）：%s" % e) from e


def _connect_params(cfg, with_db=True):
    p = {
        "user": cfg["user"],
        "password": cfg["password"],
        "charset": cfg["charset"],
        "autocommit": False,
        "connect_timeout": 10,
        "read_timeout": 60,
        "write_timeout": 60,
        "init_command": "SET SESSION sql_mode='%s'" % _SQL_MODE,
    }
    if cfg.get("unix_socket"):
        p["unix_socket"] = cfg["unix_socket"]
    else:
        p["host"] = cfg["host"]
        p["port"] = cfg["port"]
    if with_db:
        p["database"] = cfg["database"]
    return p


def _ensure_database_once():
    """首次连接时确认服务端版本并（可选）自动建库；只执行一次。"""
    global _STATE
    if _STATE["db_ready"]:
        return
    with _CONNECT_LOCK:
        if _STATE["db_ready"]:
            return
        pymysql = _pymysql()
        cfg = _cfg()
        try:
            conn = pymysql.connect(**_connect_params(cfg, with_db=False))
        except Exception as e:                         # noqa: BLE001
            raise StoreError(
                "连接 MySQL 失败（%s:%s，用户 %s）：%s；请检查 STORE_MYSQL_HOST/PORT/USER/PASSWORD 配置"
                % (cfg["host"], cfg["port"], cfg["user"], e)) from e
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT VERSION()")
                ver_text = str((cur.fetchone() or [""])[0] or "")
                _STATE["version_text"] = ver_text
                _STATE["flavor"] = "mariadb" if "mariadb" in ver_text.lower() else "mysql"
                _STATE["version"] = _server_version_tuple(ver_text)
                if cfg["auto_create_db"]:
                    cur.execute(
                        "CREATE DATABASE IF NOT EXISTS %s CHARACTER SET utf8mb4 COLLATE utf8mb4_bin"
                        % _q(cfg["database"]))
            conn.commit()
        finally:
            try:
                conn.close()
            except Exception:                          # noqa: BLE001
                pass
        _STATE["db_ready"] = True


class MySQLCursor:
    def __init__(self, real, conn):
        self._cur = real
        self._conn = conn
        self._keys = ()
        self._closed = False

    def _refresh_keys(self):
        desc = self._cur.description
        self._keys = tuple(d[0] for d in desc) if desc else ()
        return desc

    def _after_exec(self, sql):
        try:
            rc = int(self._cur.rowcount or 0)
        except Exception:                              # noqa: BLE001
            rc = 0
        head = (sql or "").lstrip().split(None, 1)
        if head and head[0].upper() in ("INSERT", "UPDATE", "DELETE", "REPLACE") and rc > 0:
            self._conn._total_changes += rc

    def execute(self, sql, args=None):
        try:
            q, p = _translate_sql(sql, args)
            if p is None:
                self._cur.execute(q)
            else:
                self._cur.execute(q, p)
            self._refresh_keys()
            self._after_exec(q)
            return self._cur.rowcount
        except StoreError:
            raise
        except Exception as e:                         # noqa: BLE001
            raise StoreError(_fmt_db_error(e, sql)) from e

    def executemany(self, sql, seq_of_params):
        seq = list(seq_of_params or [])
        if not seq:
            return 0
        try:
            q, _ = _translate_sql(sql, _sample_params(seq[0]))
            # pymysql 的 executemany 需要 args 列表；每个元素仍是原始值（未转义）
            self._cur.executemany(q, seq)
            self._refresh_keys()
            rc = int(self._cur.rowcount or 0)
            head = (sql or "").lstrip().split(None, 1)
            if head and head[0].upper() in ("INSERT", "UPDATE", "DELETE", "REPLACE") and rc > 0:
                self._conn._total_changes += rc
            return rc
        except StoreError:
            raise
        except Exception as e:                         # noqa: BLE001
            raise StoreError(_fmt_db_error(e, sql)) from e

    def fetchone(self):
        raw = self._cur.fetchone()
        return _make_row(self._keys, raw) if raw is not None else None

    def fetchall(self):
        return [_make_row(self._keys, r) for r in self._cur.fetchall()]

    def fetchmany(self, size=1):
        return [_make_row(self._keys, r) for r in self._cur.fetchmany(size)]

    def __iter__(self):
        for r in self._cur:
            yield _make_row(self._keys, r)

    @property
    def lastrowid(self):
        try:
            return self._cur.lastrowid
        except Exception:                              # noqa: BLE001
            return 0

    @property
    def rowcount(self):
        try:
            return self._cur.rowcount
        except Exception:                              # noqa: BLE001
            return -1

    @property
    def description(self):
        return self._cur.description

    def close(self):
        if not self._closed:
            self._closed = True
            try:
                self._cur.close()
            except Exception:                          # noqa: BLE001
                pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


def _sample_params(row):
    return row


def _fmt_db_error(e, sql=""):
    msg = str(e)
    if sql:
        short = " ".join(str(sql).split())
        if len(short) > 200:
            short = short[:200] + "…"
        return "%s [SQL: %s]" % (msg, short)
    return msg


_PRAGMA_TABLE_INFO_RE = re.compile(
    r"^\s*PRAGMA\s+(?:\w+\.)?table_info\s*\(\s*[`\"']?(\w+)[`\"']?\s*\)\s*;?\s*$", re.I)
_PRAGMA_ANY_RE = re.compile(r"^\s*PRAGMA\b", re.I)


class MySQLConnection:
    """对 pymysql 连接的薄包装：补齐 SQLite 风格的 execute/executemany/executescript。"""

    def __init__(self, pconn, dbname=""):
        self._pcon = pconn
        self._dbname = dbname
        self._total_changes = 0
        self._closed = False

    @property
    def total_changes(self):
        return self._total_changes

    def cursor(self):
        return MySQLCursor(self._pcon.cursor(), self)

    def _pragma_table_info(self, table):
        sql = (
            "SELECT (ORDINAL_POSITION - 1) AS cid, COLUMN_NAME AS name, DATA_TYPE AS type, "
            "CASE WHEN IS_NULLABLE = 'NO' THEN 1 ELSE 0 END AS notnull, "
            "COLUMN_DEFAULT AS dflt_value, "
            "CASE WHEN COLUMN_KEY = 'PRI' THEN 1 ELSE 0 END AS pk "
            "FROM information_schema.COLUMNS "
            "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s "
            "ORDER BY ORDINAL_POSITION")
        try:
            real = self._pcon.cursor()
            real.execute(sql, (table,))
            rows = [_make_row([d[0] for d in real.description], r) for r in real.fetchall()]
            real.close()
            return _PrefilledCursor(["cid", "name", "type", "notnull", "dflt_value", "pk"],
                                    [tuple(r) for r in rows])
        except Exception as e:                         # noqa: BLE001
            raise StoreError(_fmt_db_error(e, sql)) from e

    def execute(self, sql, args=None):
        s = (sql or "").lstrip()
        m = _PRAGMA_TABLE_INFO_RE.match(sql or "")
        if m:
            return self._pragma_table_info(m.group(1))
        if _PRAGMA_ANY_RE.match(s):
            return _PrefilledCursor([], [])
        if _is_ddl(sql):
            cur = self.cursor()
            try:
                q, ignore_dup = translate_ddl(sql)
                try:
                    cur._cur.execute(q)
                except Exception as e:                 # noqa: BLE001
                    if ignore_dup and _is_duplicate_error(e):
                        return cur
                    raise
                cur._refresh_keys()
                if ignore_dup:
                    cur._cur.rowcount = 0
                return cur
            except StoreError:
                raise
            except Exception as e:                     # noqa: BLE001
                raise StoreError(_fmt_db_error(e, sql)) from e
        cur = self.cursor()
        cur.execute(sql, args)
        return cur

    def executemany(self, sql, seq):
        return self.cursor().executemany(sql, seq)

    def executescript(self, script):
        statements = _split_sql_statements(script)
        indexed_cols = _index_cols_from_script(statements)
        for stmt in statements:
            if re.match(r"^CREATE\s+TABLE\b", stmt, re.I):
                q, _ = translate_ddl(stmt, indexed_cols)
                self._raw_ddl(q, stmt, False)
            elif re.match(r"^CREATE\s+(UNIQUE\s+)?INDEX\b", stmt, re.I):
                q, ignore_dup = translate_ddl(stmt, indexed_cols)
                self._raw_ddl(q, stmt, ignore_dup)
            elif re.match(r"^ALTER\s+TABLE\b", stmt, re.I):
                q, _ = translate_ddl(stmt, indexed_cols)
                self._raw_ddl(q, stmt, False)
            else:
                self.execute(stmt)
        try:
            self._pcon.commit()
        except Exception:                              # noqa: BLE001
            pass

    def _raw_ddl(self, q, orig, ignore_dup):
        try:
            cur = self._pcon.cursor()
            try:
                cur.execute(q)
            finally:
                cur.close()
        except Exception as e:                         # noqa: BLE001
            if ignore_dup and _is_duplicate_error(e):
                return
            raise StoreError(_fmt_db_error(e, q or orig)) from e

    def commit(self):
        try:
            self._pcon.commit()
        except Exception as e:                         # noqa: BLE001
            raise StoreError(str(e)) from e

    def rollback(self):
        try:
            self._pcon.rollback()
        except Exception as e:                         # noqa: BLE001
            raise StoreError(str(e)) from e

    def close(self):
        if not self._closed:
            self._closed = True
            try:
                self._pcon.close()
            except Exception:                          # noqa: BLE001
                pass

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type:
            try:
                self.rollback()
            except Exception:                          # noqa: BLE001
                pass
        else:
            try:
                self.commit()
            except Exception:                          # noqa: BLE001
                pass
        self.close()
        return False


def _is_duplicate_error(e) -> bool:
    code = None
    try:
        code = e.args[0] if getattr(e, "args", None) else None
    except Exception:                                  # noqa: BLE001
        code = None
    msg = str(e).lower()
    return code in (1061, 1060, 1050) or "duplicate key name" in msg or "duplicate column" in msg


def reset_state():
    """清除运行期探测缓存（后台切换 MySQL 参数 / 数据源时调用，下次连接重新建库并探测版本）。"""
    with _CONNECT_LOCK:
        _STATE.update({"db_ready": False, "flavor": "mysql", "version": 0, "version_text": ""})


def probe(cfg=None) -> dict:
    """探测候选 MySQL 参数是否可连接（不修改当前连接缓存，不写业务表）。

    cfg 可覆盖 _cfg() 的任意字段（host/port/user/password/database/charset/
    unix_socket/auto_create_db）；密码等敏感字段不会出现在返回结果中。
    """
    c = _cfg()
    if cfg:
        c = dict(c)
        c.update({k: v for k, v in cfg.items() if v is not None})
    pymysql = _pymysql()
    try:
        conn = pymysql.connect(**_connect_params(c, with_db=False))
    except Exception as e:                             # noqa: BLE001
        raise StoreError(
            "连接 MySQL 失败（%s:%s，用户 %s）：%s"
            % (c["host"], c["port"], c["user"], e)) from e
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT VERSION()")
            ver_text = str((cur.fetchone() or [""])[0] or "")
            cur.execute(
                "SELECT SCHEMA_NAME FROM information_schema.SCHEMATA WHERE SCHEMA_NAME=%s",
                (c["database"],))
            exists = cur.fetchone() is not None
            if exists:
                try:
                    conn.select_db(c["database"])
                except Exception as e:                 # noqa: BLE001
                    raise StoreError("无法切换到数据库 %s：%s" % (c["database"], e)) from e
                cur.execute("SELECT 1")
                cur.fetchone()
            elif not c.get("auto_create_db"):
                raise StoreError(
                    "数据库 %s 不存在，且未开启 STORE_MYSQL_AUTO_CREATE_DB 自动建库"
                    % c["database"])
        return {
            "ok": True, "reachable": True,
            "host": c["host"], "port": c["port"], "user": c["user"],
            "database": c["database"], "charset": c["charset"],
            "unix_socket": c.get("unix_socket") or "",
            "database_exists": exists,
            "will_create": not exists,
            "version": ver_text,
            "flavor": "mariadb" if "mariadb" in ver_text.lower() else "mysql",
        }
    except StoreError:
        raise
    except Exception as e:                             # noqa: BLE001
        raise StoreError("测试 MySQL 连接失败：%s" % e) from e
    finally:
        try:
            conn.close()
        except Exception:                              # noqa: BLE001
            pass


def connect():
    """打开一条新的 MySQL store 连接（调用方负责 close）。"""
    _ensure_database_once()
    pymysql = _pymysql()
    cfg = _cfg()
    try:
        pconn = pymysql.connect(
            **_connect_params(cfg, with_db=True),
            cursorclass=pymysql.cursors.Cursor,
            client_flag=pymysql.constants.CLIENT.FOUND_ROWS,
        )
    except Exception as e:                             # noqa: BLE001
        raise StoreError(
            "连接 MySQL 数据库失败（%s:%s/%s，用户 %s）：%s"
            % (cfg["host"], cfg["port"], cfg["database"], cfg["user"], e)) from e
    return MySQLConnection(pconn, cfg["database"])


def server_info() -> dict:
    """供后台 / 状态接口展示当前 MySQL 后端信息（不含密码）。"""
    _ensure_database_once()
    cfg = _cfg()
    return {
        "host": cfg["host"], "port": cfg["port"], "database": cfg["database"],
        "user": cfg["user"], "unix_socket": cfg["unix_socket"],
        "version": _STATE.get("version_text") or "",
        "flavor": _STATE.get("flavor") or "mysql",
    }
