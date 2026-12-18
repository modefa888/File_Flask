"""通用版本历史：不依赖 Git，任何可编辑文件都能留快照、对比、恢复。

存储口径：
  - 快照正文写进 data/versions/<hash前2>/<sha256>.bin（内容寻址）；同样内容只落一份，
    多个版本行可共享同一 blob，删除时按库内引用计数决定是否真删。
  - 元数据在 store.db 的 file_versions 表（ver 按文件自增）。
  - /api/files/save 在覆盖前调 auto_snapshot() 留「保存前」版本；内容未变不重复留。
  - 单文件超过 _MAX_BLOB（默认 32MB）跳过，避免把慢盘撑爆；二进制文件同样可留，
    但内容对比接口只对可解码的文本返回正文。
"""
import hashlib
import os
import shutil
import time
import uuid

from ... import config
from ...log import get_logger
from .store_db import store_conn, store_tx

_log = get_logger()

_VER_ROOT = os.path.join(config.DATA_ROOT, "versions")
_MAX_BLOB = 32 * 1024 * 1024
_MAX_VERS_PER_FILE = 30          # 每文件默认保留最近 N 个版本
_MAX_TEXT = 4 * 1024 * 1024      # 内容对比时最多返回这么大的文本


def _now():
    return time.time()


def _blob_path(h: str) -> str:
    return os.path.join(_VER_ROOT, h[:2], h + ".bin")


def _hash_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _write_blob(h: str, data: bytes):
    p = _blob_path(h)
    if os.path.exists(p) and os.path.getsize(p) == len(data):
        return p
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".%s.tmp" % uuid.uuid4().hex[:8]
    try:
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, p)
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass
    return p


def _read_file(path: str) -> bytes | None:
    try:
        if not os.path.isfile(path) or os.path.getsize(path) > _MAX_BLOB:
            return None
        with open(path, "rb") as f:
            return f.read()
    except OSError:
        return None


def auto_snapshot(path: str, user: str = "", note: str = "") -> dict | None:
    """保存前自动留一份旧内容。文件不存在 / 内容未变 / 过大时返回 None。"""
    data = _read_file(path)
    if data is None:
        return None
    h = _hash_bytes(data)
    conn = store_conn()
    try:
        last = conn.execute(
            "SELECT hash, created_at FROM file_versions WHERE abs_path=? "
            "ORDER BY ver DESC LIMIT 1", (path,)
        ).fetchone()
    finally:
        conn.close()
    # 内容跟最近一个版本完全一致 → 不重复留（连续点保存不会刷屏）
    if last and last["hash"] == h and _now() - last["created_at"] < 3600:
        return None
    return create_version(path, data=data, hash_=h, source="auto", note=note, user=user)


def create_version(path: str, data: bytes = None, hash_: str = "",
                   source: str = "manual", note: str = "", user: str = "") -> dict | None:
    """给文件留一份版本；返回版本元数据 dict，失败返回 None。"""
    if data is None:
        data = _read_file(path)
    if data is None:
        return None
    h = hash_ or _hash_bytes(data)
    blob = _write_blob(h, data)
    vid = uuid.uuid4().hex[:16]
    with store_tx() as conn:
        row = conn.execute(
            "SELECT COALESCE(MAX(ver), 0) + 1 FROM file_versions WHERE abs_path=?", (path,)
        ).fetchone()
        ver = int(row[0]) if row else 1
        conn.execute(
            "INSERT INTO file_versions (id, abs_path, ver, size, hash, blob, note, source, user, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (vid, path, ver, len(data), h, blob, note[:200], source, user[:80], _now()),
        )
    _log.info("版本快照: %s v%d (%d B, %s)", path, ver, len(data), source)
    return {"id": vid, "ver": ver, "size": len(data), "hash": h, "source": source}


def list_versions(path: str, limit: int = 100) -> list:
    conn = store_conn()
    try:
        rows = conn.execute(
            "SELECT id, ver, size, hash, blob, note, source, user, created_at "
            "FROM file_versions WHERE abs_path=? ORDER BY ver DESC LIMIT ?",
            (path, max(1, min(int(limit or 100), 500))),
        ).fetchall()
    finally:
        conn.close()
    return [dict(r) for r in rows]


def get_version(vid: str) -> dict | None:
    conn = store_conn()
    try:
        r = conn.execute("SELECT * FROM file_versions WHERE id=?", (vid,)).fetchone()
    finally:
        conn.close()
    return dict(r) if r else None


def version_text(vid: str) -> tuple[bool, str]:
    """读取版本正文（仅文本且小于上限）。返回 (ok, text/错误信息)。"""
    v = get_version(vid)
    if not v:
        return False, "版本不存在"
    p = v["blob"]
    if not os.path.isfile(p) or os.path.getsize(p) > _MAX_TEXT:
        return False, "快照不是文本或过大，无法在线预览"
    try:
        with open(p, "rb") as f:
            raw = f.read()
        return True, raw.decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return False, "快照内容无法解码为文本"


def restore_version(vid: str, user: str = "") -> tuple[bool, str]:
    """恢复某版本：先把当前内容存成 restore 版本，再覆盖回去。"""
    v = get_version(vid)
    if not v:
        return False, "版本不存在"
    p = v["blob"]
    if not os.path.isfile(p):
        return False, "快照文件丢失（%s）" % p
    path = v["abs_path"]
    # 恢复前先保住当前内容，误操作也能再找回来
    cur = _read_file(path)
    if cur is not None:
        ch = _hash_bytes(cur)
        conn = store_conn()
        try:
            last = conn.execute(
                "SELECT hash FROM file_versions WHERE abs_path=? ORDER BY ver DESC LIMIT 1", (path,)
            ).fetchone()
        finally:
            conn.close()
        if not last or last["hash"] != ch:
            create_version(path, data=cur, hash_=ch, source="restore",
                           note="恢复到 v%d 前的当前内容" % v["ver"], user=user)
    try:
        parent = os.path.dirname(path)
        if parent and not os.path.isdir(parent):
            os.makedirs(parent, exist_ok=True)
        tmp = path + ".%s.vtmp" % uuid.uuid4().hex[:8]
        shutil.copyfile(p, tmp)
        os.replace(tmp, path)
    except OSError as e:
        return False, "恢复失败：%s" % e
    _log.info("版本恢复: %s -> v%d", path, v["ver"])
    return True, path


def delete_version(vid: str) -> bool:
    v = get_version(vid)
    if not v:
        return False
    with store_tx() as conn:
        conn.execute("DELETE FROM file_versions WHERE id=?", (vid,))
        left = conn.execute("SELECT COUNT(*) FROM file_versions WHERE hash=?", (v["hash"],)).fetchone()[0]
    if not left:
        try:
            if os.path.isfile(v["blob"]):
                os.unlink(v["blob"])
        except OSError:
            pass
    return True


def delete_versions_for_path(path: str) -> int:
    """文件被删除时清掉它的版本历史（回收站恢复场景由调用方决定）。"""
    conn = store_conn()
    try:
        rows = conn.execute("SELECT hash FROM file_versions WHERE abs_path=?", (path,)).fetchall()
    finally:
        conn.close()
    n = 0
    for r in rows:
        if delete_versions_by_hash(path, r["hash"]):
            n += 1
    return n


def delete_versions_by_hash(path: str, h: str) -> bool:
    with store_tx() as conn:
        cur = conn.execute("DELETE FROM file_versions WHERE abs_path=? AND hash=?", (path, h))
        left = conn.execute("SELECT COUNT(*) FROM file_versions WHERE hash=?", (h,)).fetchone()[0]
    if not left:
        p = _blob_path(h)
        try:
            if os.path.isfile(p):
                os.unlink(p)
        except OSError:
            pass
    return cur.rowcount > 0


def prune(path: str = "", keep: int = _MAX_VERS_PER_FILE, days: int = 0) -> int:
    """清理旧版本：keep=每文件保留数；days>0 时同时删超过 N 天的。返回删除条数。"""
    conn = store_conn()
    try:
        sql = "SELECT id, abs_path, hash FROM file_versions"
        args = []
        if path:
            sql += " WHERE abs_path=?"
            args.append(path)
        sql += " ORDER BY abs_path, ver DESC"
        rows = conn.execute(sql, args).fetchall()
    finally:
        conn.close()
    cutoff = _now() - days * 86400 if days > 0 else 0
    by_path = {}
    for r in rows:
        by_path.setdefault(r["abs_path"], []).append(r)
    removed = 0
    for items in by_path.values():
        for i, r in enumerate(items):
            if i >= max(1, keep) or (cutoff and r["created_at"] < cutoff):
                if delete_version(r["id"]):
                    removed += 1
    return removed


def stats() -> dict:
    conn = store_conn()
    try:
        n = conn.execute("SELECT COUNT(*) FROM file_versions").fetchone()[0]
        files = conn.execute("SELECT COUNT(DISTINCT abs_path) FROM file_versions").fetchone()[0]
        size = conn.execute("SELECT COALESCE(SUM(size), 0) FROM file_versions").fetchone()[0]
    finally:
        conn.close()
    return {"versions": n, "files": files, "logical_bytes": size}
