"""视频播放时长统计的持久化服务（统一存储层 store.db / MySQL 均可）。

两张表：
    video_play_stats   一行一个视频的累计播放秒数、起播次数、最近播放时间
    video_play_reports 前端上报流水 id，用于幂等去重（网络重试不会重复入账）

前端每 2 秒把「这一段实际播放时长」作为一个带随机 id 的增量上报：
    POST /api/video_play_stats/report  { items: [{ id, path, seconds, plays }, ...] }
服务端在同一个事务里「先查 id、再插入流水、再累加聚合表」，并发下也不会重复计入。
"""
import hashlib
import json
import os
import time

from ...log import get_logger
from .store_db import get_meta, set_meta, store_conn, store_tx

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


# ----------------------------------------------------------------------------
# 播放器流量统计：/api/stream 实际发出的字节数（按文件累计 + 今日分桶）
# ----------------------------------------------------------------------------

def _today_str():
    return time.strftime("%Y-%m-%d", time.localtime())


_COVERAGE_CHUNK = 256 * 1024      # 位图粒度 256KB，足够精确且存储紧凑
_COVERAGE_MAX_BYTES = 8192       # 位图上限 8KB（可覆盖 64GB 文件）


def _bitmap_from_hex(text):
    try:
        return bytearray.fromhex(text or "")
    except ValueError:
        return bytearray()


def _count_new_covered(bitmap, start, end, file_size):
    """统计 [start, end) 中尚未计入的字节数，并把这些区间标记进位图。

    浏览器播放 MP4 时经常对同一段数据发多次重叠的 Range 请求（非 faststart
    文件尤其明显），直接累加实际发出的字节会把 70MB 的视频算成几个 GB。
    按字节区间去重后，单次播放最多只统计一遍文件大小。
    """
    if file_size and file_size > 0:
        end = min(end, file_size)
    if end <= start:
        return 0, bitmap
    first = start // _COVERAGE_CHUNK
    last = (end - 1) // _COVERAGE_CHUNK
    if last >= _COVERAGE_MAX_BYTES * 8:
        return 0, bitmap
    if len(bitmap) <= last:
        bitmap.extend(bytes(last + 1 - len(bitmap)))
    added = 0
    for ci in range(first, last + 1):
        byte_i, bit_i = divmod(ci, 8)
        mask = 1 << bit_i
        if bitmap[byte_i] & mask:
            continue
        cs = ci * _COVERAGE_CHUNK
        ce = min(cs + _COVERAGE_CHUNK, end)
        seg = max(0, ce - max(cs, start))
        if seg > 0:
            added += seg
            bitmap[byte_i] |= mask
    return added, bitmap


def add_traffic(path, nbytes, start=None, file_size=None):
    """累加某视频的播放流量（按字节区间去重，避免重复 Range 请求虚增）。

    start: 本次传输的起始字节偏移；为 0 表示一次新的播放开始，重置去重位图。
    file_size: 视频文件总大小，用于封顶与裁剪越界区间。
    """
    path = _clean_path(path)
    try:
        n = int(nbytes)
    except (TypeError, ValueError):
        return
    if not path or n <= 0:
        return
    try:
        fsize = int(file_size) if file_size is not None else None
    except (TypeError, ValueError):
        fsize = None
    if fsize is not None and fsize <= 0:
        fsize = None
    now = time.time()
    today = _today_str()
    key = _key(path)
    try:
        with store_tx() as conn:
            row = conn.execute(
                "SELECT bytes, today_bytes, today, coverage FROM video_traffic_stats WHERE id=?", (key,)
            ).fetchone()
            if row:
                tb = int(row["today_bytes"] or 0) if row["today"] == today else 0
                total = int(row["bytes"] or 0)
                cov_hex = row["coverage"] or ""
            else:
                tb = 0
                total = 0
                cov_hex = ""

            # 从 0 开始拉取 = 浏览器重新起播，开启新一轮去重位图
            bitmap = _bitmap_from_hex("" if start == 0 else cov_hex)
            if start is not None:
                s = max(0, int(start))
                delta, bitmap = _count_new_covered(bitmap, s, s + n, fsize)
            elif fsize:
                # 实时转码流没有 Range 语义：按「尚未统计的文件大小余量」封顶
                delta = min(n, max(0, fsize - total))
            else:
                delta = n
            delta = max(0, min(delta, n))
            cov_hex = bitmap.hex()[: _COVERAGE_MAX_BYTES * 2]
            if row:
                conn.execute(
                    "UPDATE video_traffic_stats SET name=?, bytes=bytes+?, today_bytes=?, "
                    "today=?, coverage=?, last_at=?, updated_at=? WHERE id=?",
                    (os.path.basename(path), delta, tb + delta, today, cov_hex, now, now, key),
                )
            else:
                conn.execute(
                    "INSERT INTO video_traffic_stats "
                    "(id, path, name, bytes, today_bytes, today, coverage, first_at, last_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (key, path, os.path.basename(path), delta, delta, today, cov_hex, now, now, now),
                )
    except Exception as e:  # noqa: BLE001
        _log.warning("累加播放器流量失败：%s", e)


def traffic():
    """返回 ({path: {bytes, todayBytes, lastAt}}, total, today)。"""
    files = {}
    today = _today_str()
    conn = store_conn()
    try:
        rows = conn.execute(
            "SELECT path, bytes, today_bytes, today, last_at FROM video_traffic_stats"
        ).fetchall()
    finally:
        conn.close()
    for row in rows:
        r = dict(row)
        path = str(r.get("path") or "")
        if not path:
            continue
        files[path] = {
            "bytes": max(0, int(r.get("bytes") or 0)),
            "todayBytes": max(0, int(r.get("today_bytes") or 0)) if r.get("today") == today else 0,
            "lastAt": int(max(0.0, float(r.get("last_at") or 0)) * 1000),
        }
    total = sum(v["bytes"] for v in files.values())
    today_total = sum(v["todayBytes"] for v in files.values())
    return files, total, today_total


def reset_traffic(path=None):
    """清零指定视频（传路径）或全部流量统计；返回删除的行数。"""
    with store_tx() as conn:
        if path:
            path = _clean_path(path)
            cur = conn.execute("DELETE FROM video_traffic_stats WHERE id=?", (_key(path),))
        else:
            cur = conn.execute("DELETE FROM video_traffic_stats")
    return max(0, int(cur.rowcount or 0))


# ----------------------------------------------------------------------------
# 播放流量上限：超限后 /api/stream 拒绝推流，视频无法正常播放
# ----------------------------------------------------------------------------
_TRAFFIC_LIMIT_KEY = "video_traffic_limit_cfg"
_TRAFFIC_LIMIT_DEFAULT = {"enabled": False, "limitMB": 500, "scope": "today"}


def get_traffic_limit():
    """读取流量上限配置：{enabled, limitMB, scope}（scope: today / total）。"""
    cfg = dict(_TRAFFIC_LIMIT_DEFAULT)
    try:
        raw = get_meta(_TRAFFIC_LIMIT_KEY)
        if raw:
            d = json.loads(raw)
            if isinstance(d, dict):
                for k in cfg:
                    if k in d:
                        cfg[k] = d[k]
    except Exception as e:  # noqa: BLE001
        _log.warning("读取播放流量上限配置失败：%s", e)
    cfg["enabled"] = bool(cfg["enabled"])
    try:
        cfg["limitMB"] = max(1, min(1_000_000, int(float(cfg["limitMB"]))))
    except (TypeError, ValueError):
        cfg["limitMB"] = 500
    if cfg["scope"] not in ("today", "total"):
        cfg["scope"] = "today"
    return cfg


def save_traffic_limit(patch):
    """更新并持久化流量上限配置，返回合并后的完整配置。"""
    cfg = get_traffic_limit()
    if not isinstance(patch, dict):
        return cfg
    if "enabled" in patch:
        cfg["enabled"] = bool(patch["enabled"])
    if "limitMB" in patch:
        try:
            cfg["limitMB"] = max(1, min(1_000_000, int(float(patch["limitMB"]))))
        except (TypeError, ValueError):
            pass
    if "scope" in patch and patch["scope"] in ("today", "total"):
        cfg["scope"] = patch["scope"]
    try:
        set_meta(_TRAFFIC_LIMIT_KEY, json.dumps(cfg, ensure_ascii=False))
    except Exception as e:  # noqa: BLE001
        _log.warning("保存播放流量上限配置失败：%s", e)
    return cfg


def traffic_limit_status():
    """返回流量上限状态：{config, usedBytes, limitBytes, blocked, todayBytes, totalBytes}。"""
    cfg = get_traffic_limit()
    files, total, today = traffic()
    used = today if cfg["scope"] == "today" else total
    limit_bytes = cfg["limitMB"] * 1024 * 1024
    return {
        "config": cfg,
        "usedBytes": used,
        "limitBytes": limit_bytes,
        "blocked": bool(cfg["enabled"] and used >= limit_bytes),
        "todayBytes": today,
        "totalBytes": total,
    }
