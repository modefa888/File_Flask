"""每 Bot 独立 SQLite 数据文件（data/tgbot/<bot_id>.db）。

存储 Bot 的运行期数据：tgbot_logs（消息列表 + 运行日志）、tgbot_saved（保存记录）、
tgbot_users（用户列表）。Bot 注册表 tgbot_bots 仍留在主 store.db（管理元数据）。

- 每创建一个 Bot，首次使用其数据时即生成对应的独立 .db 文件；
- 文件首次创建时，会把主 store.db 里该 bot 的遗留数据自动迁移过来；
- 删除 Bot 时同步删除对应的数据文件；
- 与主库后端无关：主库（sqlite / mysql）只存 Bot 注册表 tgbot_bots，
  Bot 运行数据一律进独立 sqlite 文件。
"""
import contextlib
import os
import sqlite3
import threading

from app.config import DATA_ROOT

# Bot 数据文件目录：data/tgbot/
BOT_DATA_DIR = os.path.join(DATA_ROOT, "tgbot")
os.makedirs(BOT_DATA_DIR, exist_ok=True)

SCHEMA = """
-- 消息列表 + 运行日志（direction: in 收 / out 发 / err 错误 / info 系统留痕）
CREATE TABLE IF NOT EXISTS tgbot_logs (
    id         TEXT PRIMARY KEY,
    bot_id     TEXT NOT NULL,
    bot_name   TEXT NOT NULL DEFAULT '',
    direction  TEXT NOT NULL DEFAULT 'info',
    chat_id    TEXT NOT NULL DEFAULT '',
    text       TEXT NOT NULL DEFAULT '',
    detail     TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_tgbot_logs_bot_time ON tgbot_logs(bot_id, created_at DESC);

-- 保存记录：保存用户消息 / 自定义信息 / 数据库写入留痕
CREATE TABLE IF NOT EXISTS tgbot_saved (
    id         TEXT PRIMARY KEY,
    bot_id     TEXT NOT NULL DEFAULT '',
    bot_name   TEXT NOT NULL DEFAULT '',
    kind       TEXT NOT NULL DEFAULT 'custom',
    tag        TEXT NOT NULL DEFAULT '',
    chat_id    TEXT NOT NULL DEFAULT '',
    first_name TEXT NOT NULL DEFAULT '',
    username   TEXT NOT NULL DEFAULT '',
    content    TEXT NOT NULL DEFAULT '',
    extra      TEXT NOT NULL DEFAULT '',
    target     TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_tgbot_saved_bot_time ON tgbot_saved(bot_id, created_at DESC);

-- 用户列表：真实使用过机器人的 Telegram 用户
CREATE TABLE IF NOT EXISTS tgbot_users (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    bot_id      TEXT NOT NULL,
    user_id     TEXT NOT NULL,
    first_name  TEXT NOT NULL DEFAULT '',
    username    TEXT NOT NULL DEFAULT '',
    chat_id     TEXT NOT NULL DEFAULT '',
    chat_type   TEXT NOT NULL DEFAULT '',
    msg_count   INTEGER NOT NULL DEFAULT 0,
    last_action TEXT NOT NULL DEFAULT '',
    last_text   TEXT NOT NULL DEFAULT '',
    first_seen  REAL NOT NULL DEFAULT 0,
    last_seen   REAL NOT NULL DEFAULT 0,
    UNIQUE(bot_id, user_id)
);
CREATE INDEX IF NOT EXISTS idx_tgbot_users_bot ON tgbot_users(bot_id, last_seen DESC);

-- 自定义管理员：通过「用户管理」卡片设置，参与「仅管理员」权限判定
CREATE TABLE IF NOT EXISTS tgbot_admins (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    bot_id      TEXT NOT NULL,
    user_id     TEXT NOT NULL,
    first_name  TEXT NOT NULL DEFAULT '',
    username    TEXT NOT NULL DEFAULT '',
    added_at    REAL NOT NULL DEFAULT 0,
    UNIQUE(bot_id, user_id)
);
CREATE INDEX IF NOT EXISTS idx_tgbot_admins_bot ON tgbot_admins(bot_id);

-- 黑名单：拉黑后不再执行该 Bot 的任何流程
CREATE TABLE IF NOT EXISTS tgbot_blocks (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    bot_id      TEXT NOT NULL,
    user_id     TEXT NOT NULL,
    first_name  TEXT NOT NULL DEFAULT '',
    username    TEXT NOT NULL DEFAULT '',
    reason      TEXT NOT NULL DEFAULT '',
    added_at    REAL NOT NULL DEFAULT 0,
    UNIQUE(bot_id, user_id)
);
CREATE INDEX IF NOT EXISTS idx_tgbot_blocks_bot ON tgbot_blocks(bot_id);
"""

_locks = {}
_locks_guard = threading.Lock()


def _lock_for(bot_id: str) -> threading.RLock:
    with _locks_guard:
        lk = _locks.get(bot_id)
        if lk is None:
            lk = _locks[bot_id] = threading.RLock()
        return lk


def bot_db_path(bot_id: str) -> str:
    return os.path.join(BOT_DATA_DIR, str(bot_id or "") + ".db")


def _connect_raw(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(path, timeout=15)
    conn.row_factory = sqlite3.Row
    # NTFS / 网络挂载盘可能不支持 WAL，失败则回退默认回滚日志模式
    try:
        conn.execute("PRAGMA journal_mode=WAL")
    except sqlite3.Error:
        pass
    return conn


def ensure_bot_db(bot_id: str) -> bool:
    """确保 Bot 独立数据文件与表结构存在；返回是否本次新建文件。"""
    if not bot_id:
        return False
    path = bot_db_path(bot_id)
    fresh = not os.path.exists(path)
    conn = _connect_raw(path)
    try:
        conn.executescript(SCHEMA)
        conn.commit()
    finally:
        conn.close()
    return fresh


def bot_conn(bot_id: str) -> sqlite3.Connection:
    """打开 Bot 独立数据文件的读连接（调用方负责关闭），自动补建表结构。"""
    ensure_bot_db(bot_id)
    return _connect_raw(bot_db_path(bot_id))


@contextlib.contextmanager
def bot_tx(bot_id: str):
    """Bot 数据文件的写事务：按 bot 加锁 + 自动 commit / rollback。"""
    with _lock_for(bot_id):
        conn = bot_conn(bot_id)
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()


def remove_bot_db(bot_id: str) -> bool:
    """删除 Bot 的独立数据文件（含 WAL / SHM 附属文件）。"""
    if not bot_id:
        return False
    path = bot_db_path(bot_id)
    removed = False
    for suffix in ("", "-wal", "-shm"):
        p = path + suffix
        if os.path.exists(p):
            try:
                os.remove(p)
                removed = True
            except OSError:
                pass
    return removed


def list_bot_db_ids() -> list:
    """列出已有独立数据文件的 bot_id。"""
    try:
        return sorted(f[:-3] for f in os.listdir(BOT_DATA_DIR) if f.endswith(".db"))
    except OSError:
        return []


_MIGRATE_TABLES = (
    ("tgbot_logs",
     "id, bot_id, bot_name, direction, chat_id, text, detail, created_at"),
    ("tgbot_saved",
     "id, bot_id, bot_name, kind, tag, chat_id, first_name, username, content, extra, target, created_at"),
    ("tgbot_users",
     "bot_id, user_id, first_name, username, chat_id, chat_type, msg_count, last_action, last_text, first_seen, last_seen"),
)


def migrate_bot_data(bot_id: str) -> int:
    """把主 store.db 里该 bot 的遗留数据搬到独立文件（幂等，搬完从主库删除）。
    返回迁移的行数。"""
    from . import store_db
    moved = 0
    with store_db.store_tx() as sc:
        for tbl, cols in _MIGRATE_TABLES:
            rows = sc.execute(
                "SELECT %s FROM %s WHERE bot_id=?" % (cols, tbl), (bot_id,)).fetchall()
            if not rows:
                continue
            with bot_tx(bot_id) as bc:
                ph = ",".join("?" * len(cols.split(",")))
                for r in rows:
                    bc.execute("INSERT OR REPLACE INTO %s (%s) VALUES (%s)" % (tbl, cols, ph),
                               tuple(r))
            sc.execute("DELETE FROM %s WHERE bot_id=?" % tbl, (bot_id,))
            moved += len(rows)
        sc.commit()
    return moved
