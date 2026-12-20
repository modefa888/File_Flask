"""索引 SQLite 数据库连接层。"""
import os
import sqlite3
import threading

from ...config import _INDEX_DB_FILE


_INDEX_SCHEMA = """
    CREATE TABLE IF NOT EXISTS index_files (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        abs_path TEXT UNIQUE NOT NULL,
        name TEXT NOT NULL,
        ext TEXT DEFAULT '',
        size INTEGER DEFAULT 0,
        mtime REAL DEFAULT 0,
        is_dir INTEGER DEFAULT 0,
        parent_dir TEXT DEFAULT ''
    );
    CREATE INDEX IF NOT EXISTS idx_name ON index_files(name);
    CREATE INDEX IF NOT EXISTS idx_ext ON index_files(ext);
    -- 媒体集合按大小倒序分页：让 (ext, size) 有序可读，避免每次对几十万行建临时排序表
    CREATE INDEX IF NOT EXISTS idx_ext_size ON index_files(ext, size DESC);
    CREATE INDEX IF NOT EXISTS idx_parent ON index_files(parent_dir);
    CREATE TABLE IF NOT EXISTS index_meta (
        key TEXT PRIMARY KEY,
        value TEXT
    );
"""

# 索引库「代次」：清空或重建成功后递增，让线程本地缓存的旧连接自动失效重开
_INDEX_DB_GENERATION = 0
_INDEX_GEN_LOCK = threading.Lock()


# 重建专用：先建一张不带索引 / 唯一约束的普通表，扫完再一次性建索引。
# 逐行 INSERT 时同时维护 4 棵 B 树是重建慢的主因之一；批量建索引快很多。
_BULK_SCHEMA = """
    CREATE TABLE IF NOT EXISTS index_files (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        abs_path TEXT NOT NULL,
        name TEXT NOT NULL,
        ext TEXT DEFAULT '',
        size INTEGER DEFAULT 0,
        mtime REAL DEFAULT 0,
        is_dir INTEGER DEFAULT 0,
        parent_dir TEXT DEFAULT ''
    );
    CREATE TABLE IF NOT EXISTS index_meta (
        key TEXT PRIMARY KEY,
        value TEXT
    );
"""


def _init_bulk_index_db(db_path):
    """创建重建用的临时库：无索引 + 关闭同步落盘（重建完即丢弃，不怕断电）。

    仍然保留 WAL：扫描期间「索引详情」面板要并发读这个临时库做统计，
    换成 journal_mode=OFF 的话写事务会把读连接全锁掉（界面会一直「暂无数据」）。
    """
    conn = sqlite3.connect(db_path, timeout=30)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=OFF")
        conn.execute("PRAGMA cache_size=-131072")      # 128MB
        conn.executescript(_BULK_SCHEMA)
        conn.commit()
    except sqlite3.OperationalError:
        # 极端文件系统不支持 WAL：退回普通日志模式
        conn.execute("PRAGMA journal_mode=DELETE")
        conn.executescript(_BULK_SCHEMA)
        conn.commit()
    finally:
        conn.close()


def _create_index_files_indexes(conn, on_step=None):
    """扫描完成后一次性建索引（含 abs_path 唯一索引，保持 INSERT OR REPLACE 语义）。

    顺序按「便宜 → 昂贵」排：短的 ext 先建，长路径的 parent_dir / abs_path 放最后，
    这样 90% 这一步也能逐步看到 1/4、2/4 的进度，而不是长时间停在同一个百分比。
    on_step(i, total, label)：每开始建一个索引回调一次（用于更新进度文案）。
    """
    steps = (
        ("idx_ext", "ext"),
        ("idx_ext_size", "ext + size"),
        ("idx_name", "name"),
        ("idx_parent", "parent_dir"),
        ("idx_abs_path", "abs_path（唯一）"),
    )
    for i, (name, label) in enumerate(steps, 1):
        if on_step:
            try:
                on_step(i, len(steps), label)
            except Exception:
                pass
        if name == "idx_abs_path":
            conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_abs_path ON index_files(abs_path)")
        elif name == "idx_ext":
            conn.execute("CREATE INDEX IF NOT EXISTS idx_ext ON index_files(ext)")
        elif name == "idx_ext_size":
            conn.execute("CREATE INDEX IF NOT EXISTS idx_ext_size ON index_files(ext, size DESC)")
        elif name == "idx_name":
            conn.execute("CREATE INDEX IF NOT EXISTS idx_name ON index_files(name)")
        else:
            conn.execute("CREATE INDEX IF NOT EXISTS idx_parent ON index_files(parent_dir)")


def _index_db_exists():
    """磁盘上是否存在主索引库（清空后为 False）。"""
    return os.path.exists(_INDEX_DB_FILE)


def _index_db_generation():
    return _INDEX_DB_GENERATION


def _bump_index_db_generation():
    global _INDEX_DB_GENERATION
    with _INDEX_GEN_LOCK:
        _INDEX_DB_GENERATION += 1
        return _INDEX_DB_GENERATION


def _open_empty_index_conn():
    """索引库被清空时返回内存空库。

    sqlite3.connect(路径) 会在文件不存在时隐式创建一个空 db，因此清空后必须拦截：
    内存空库让所有读接口照常返回空结果，且绝不在磁盘上重新生成 .db；
    只有用户手动「重建索引」生成临时库并原子替换后主库文件才会重新出现。
    """
    conn = sqlite3.connect(":memory:", timeout=30)
    conn.execute("PRAGMA case_sensitive_like=ON")
    conn.executescript(_INDEX_SCHEMA)
    return conn





def _get_index_conn(db_path=None):
    """打开索引 DB 连接。只读文件系统自动降级到 immutable 模式。

    主库文件不存在（已清空 / 尚未创建）时返回内存空库：sqlite3.connect(路径) 会
    隐式创建空文件，这里必须拦截，否则清空后随便一次查询就会把索引库又建回来。
    显式传入 db_path（重建用的 .new 临时库）时照常创建磁盘文件。
    """
    path = db_path or _INDEX_DB_FILE
    if db_path is None and not _index_db_exists():
        return _open_empty_index_conn()
    try:
        conn = sqlite3.connect(path, timeout=30)
    except sqlite3.OperationalError:
        conn = None
    if conn is not None:
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            # 大小写敏感的 LIKE 才能让 abs_path LIKE '前缀%' 走索引（默认 OFF 时是全表扫描，
            # 百万行索引库单次查询可达数秒，目录列表会被拖到超时）
            conn.execute("PRAGMA case_sensitive_like=ON")
            return conn
        except sqlite3.OperationalError:
            # PRAGMA 失败（如只读文件系统）：必须先关掉这条连接再回退，否则每次
            # 查询都泄漏一个连接 / 文件描述符。
            try:
                conn.close()
            except Exception:                           # noqa: BLE001
                pass
    # 只读文件系统：用 immutable 模式只读打开
    conn = sqlite3.connect(f"file:{path}?mode=ro&immutable=1", uri=True, timeout=30)
    try:
        conn.execute("PRAGMA case_sensitive_like=ON")
    except Exception:                                   # noqa: BLE001
        conn.close()
        raise
    return conn


def _init_index_db(db_path=None):
    # 主库已被清空时这里只会初始化一个内存空库，不会在磁盘重建任何 db 文件
    conn = _get_index_conn(db_path)
    try:
        conn.executescript(_INDEX_SCHEMA)
        conn.commit()
    finally:
        conn.close()


def _index_has_data(db_path=None):
    """检查索引 DB 是否已有数据"""
    try:
        conn = _get_index_conn(db_path)
        try:
            row = conn.execute("SELECT COUNT(*) FROM index_files WHERE is_dir=0").fetchone()
            return row and row[0] > 0
        finally:
            conn.close()
    except Exception:
        return False
