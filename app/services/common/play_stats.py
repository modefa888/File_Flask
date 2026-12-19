"""视频播放时长统计的持久化服务（统一存储层 store.db / MySQL 均可）。

两张表：
    video_play_stats   一行一个视频的累计播放秒数、起播次数、最近播放时间
    video_play_reports 前端上报流水 id，用于幂等去重（网络重试不会重复入账）

前端每 2 秒把「这一段实际播放时长」作为一个带随机 id 的增量上报：
    POST /api/video_play_stats/report  { items: [{ id, path, seconds, plays }, ...] }
服务端在同一个事务里「先查 id、再插入流水、再累加聚合表」，并发下也不会重复计入。
"""
import hashlib
import os
import time

from ...log import get_logger
from .store_db import store_conn, store_tx

_log = get_logger()

MAX_BATCH = 200          # 单次最多接收多少条增量
REPORT_KEEP_DAYS = 30    # 幂等流水保留天数（只用于去重，不必永久留）


def _key(path: str) -> str:
    """主键用 sha1(path)：避免超长路径在 MySQL 的 VARCHAR(255) 主键上溢出。"""
    return hashlib.sha1(str(path).encode("utf-8", "ignore")).hexdigest()


def _clean_path(path) -> str:
    p = str(path or "").strip()
    if not p:
        return ""
    return os.path.normpath(p)


def load_all():
    """返回 ({绝对路径: {seconds, plays, lastAt}}, 总秒数)。"""
    files = {}
    conn = store_conn()
    try:
        rows = conn.execute(
            "SELECT path, seconds, plays, last_at FROM video_play_stats"
        ).fetchall()
    finally:
        conn.close()
    for row in rows:
        r = dict(row)
        path = str(r.get("path") or "")
        if not path:
            continue
        files[path] = {
            "seconds": round(max(0.0, float(r.get("seconds") or 0)), 3),
            "plays": max(0, int(r.get("plays") or 0)),
            # 前端历史数据用毫秒时间戳，这里统一换算，避免两套口径
            "lastAt": int(max(0.0, float(r.get("last_at") or 0)) * 1000),
        }
    return files, round(sum(v["seconds"] for v in files.values()), 3)


def report(items):
    """批量入账播放增量，返回 (accepted, skipped, files, total)。"""
    accepted, skipped = 0, 0
    touched = set()
    now = time.time()

    with store_tx() as conn:
        for raw in items:
            if not isinstance(raw, dict):
                skipped += 1
                continue
            rid = str(raw.get("id") or "").strip()[:128]
            path = _clean_path(raw.get("path"))
            try:
                seconds = float(raw.get("seconds") or 0)
                plays = int(raw.get("plays") or 0)
            except (TypeError, ValueError):
                skipped += 1
                continue
            if not rid or not path or (seconds <= 0 and plays <= 0):
                skipped += 1
                continue

            # 同一 id 已入账过：直接跳过（客户端重试安全）
            if conn.execute("SELECT 1 FROM video_play_reports WHERE id=?", (rid,)).fetchone():
                skipped += 1
                continue

            conn.execute(
                "INSERT INTO video_play_reports (id, path, seconds, plays, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (rid, path, seconds, plays, now),
            )
            key = _key(path)
            conn.execute(
                "INSERT INTO video_play_stats "
                "(id, path, name, seconds, plays, first_at, last_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET "
                "seconds = seconds + excluded.seconds, "
                "plays = plays + excluded.plays, "
                "last_at = excluded.last_at, "
                "updated_at = excluded.updated_at",
                (key, path, os.path.basename(path), seconds, plays, now, now, now),
            )
            accepted += 1
            touched.add(path)

        # 幂等流水只服务于短期重试，定期清理，避免无限增长
        conn.execute("DELETE FROM video_play_reports WHERE created_at < ?",
                     (now - REPORT_KEEP_DAYS * 86400,))

    files, total = load_all()
    return accepted, skipped, files, total


def reset(path=None):
    """清零指定视频（传路径）或全部统计；返回删除的行数。"""
    with store_tx() as conn:
        if path:
            path = _clean_path(path)
            cur = conn.execute("DELETE FROM video_play_stats WHERE id=?", (_key(path),))
            removed = cur.rowcount
            # 同时清掉该视频的上报流水：清零之后客户端如果重试旧 id 也不应被误判为重复
            conn.execute("DELETE FROM video_play_reports WHERE path=?", (path,))
        else:
            cur = conn.execute("DELETE FROM video_play_stats")
            removed = cur.rowcount
            conn.execute("DELETE FROM video_play_reports")
    return max(0, int(removed or 0))
