"""文件去重：按内容 hash 找出重复文件。

算法（尽量少读盘，适配 FUSE/NTFS 慢盘）：
  1. 递归遍历指定根目录，收集文件大小（size > 0，跳过系统 / 缓存目录）；
  2. 先按 size 分组 —— 大小不同的文件绝不重复，只有「同 size 的组」才需要算 hash；
  3. 对候选文件分块计算 SHA-256，结果持久化到 file_hash 表；
     缓存命中（size + mtime 一致）直接复用，不重复读盘；
     mtime 变化（复制/同步导致）但 size 一致时，用首尾各 2MB 抽样 hash 再校验，
     抽样仍一致就复用完整 hash，只读 4MB 而不是整个大文件；
  4. 按 hash 分组，组内 >= 2 个文件即为重复；每组按「保留策略」标记建议保留项。

后台扫描是内存任务（token + 轮询），与 index.py 的搜索任务同构，进程重启即失效，
不影响正确性（结果来自缓存表）。删除复用 /api/delete 进回收站，可恢复。
"""
import hashlib
import os
import threading
import time
import uuid

from ...log import get_logger
from .store_db import store_conn, store_tx

_log = get_logger()

# 跳过的目录名（不区分大小写）：与索引器口径一致，避免扫 node_modules 之类产生海量小文件
_SKIP_DIRS = {
    "node_modules", ".git", ".svn", ".hg", "dist", "build", "__pycache__",
    ".venv", "venv", ".idea", ".vscode", ".cache", "site-packages",
    "$recycle.bin", "system volume information", ".file_manager_trash",
}
_CHUNK = 1024 * 1024             # 分块读取大小
_SAMPLE_HEAD = 2 * 1024 * 1024   # 抽样校验：开头 2MB
_SAMPLE_TAIL = 2 * 1024 * 1024   # 抽样校验：结尾 2MB
_MIN_SIZE = 1                    # 忽略空文件（0 字节的重复没有意义）
_SCAN_TTL = 900.0                 # 扫描结果保留 15 分钟
_CACHE_MAX = 200000              # hash 缓存行数上限（超出清理最旧的）
_HASH_RECHECK = 0.5              # 分组阶段二次确认读盘的阈值（保留字段，暂不启用）

# 任务注册表：token -> {status, phase, ...}
_TASKS = {}
_LOCK = threading.Lock()
_CURRENT_TOKEN = {"id": None}     # 同时只允许一个扫描任务，新的会取消旧的
_STOP = {"flag": False}


# --------------------------------------------------------------------------- 工具
def _now():
    return time.time()


def _should_skip_dir(name: str) -> bool:
    return name.lower() in _SKIP_DIRS


def _hash_sample(size: int, head: bytes, tail: bytes) -> str:
    """首尾抽样 hash：带上 size，避免同前缀/后缀的不同大小文件误判。"""
    q = hashlib.sha256()
    q.update(("size:%d|" % size).encode("ascii"))
    q.update(head)
    q.update(tail)
    return q.hexdigest()


def file_hashes(path: str, size: int) -> tuple[str, str]:
    """一次读盘同时算完整 SHA-256 和首尾抽样 hash。异常返回 ("", "")。"""
    full = hashlib.sha256()
    head = bytearray()
    tail = bytearray()
    try:
        with open(path, "rb") as f:
            while True:
                chunk = f.read(_CHUNK)
                if not chunk:
                    break
                full.update(chunk)
                if len(head) < _SAMPLE_HEAD:
                    head.extend(chunk[:_SAMPLE_HEAD - len(head)])
                tail.extend(chunk)
                if len(tail) > _SAMPLE_TAIL:
                    del tail[:-_SAMPLE_TAIL]
    except OSError:
        return "", ""
    return full.hexdigest(), _hash_sample(size, bytes(head), bytes(tail))


def file_hash(path: str, size: int, mtime: float) -> str:
    """兼容旧调用：只返回完整 SHA-256。"""
    return file_hashes(path, size)[0]


def quick_hash(path: str, size: int) -> str:
    """只读首尾各 2MB 的抽样 hash，用于 mtime 变化后的缓存复用。"""
    q = hashlib.sha256()
    q.update(("size:%d|" % size).encode("ascii"))
    try:
        with open(path, "rb") as f:
            head = f.read(_SAMPLE_HEAD)
            q.update(head)
            if size <= _SAMPLE_HEAD:
                # 小文件：file_hashes 里 head / tail 都是整个文件，这里保持一致
                q.update(head)
            else:
                f.seek(max(0, size - _SAMPLE_TAIL))
                q.update(f.read(_SAMPLE_TAIL))
    except OSError:
        return ""
    return q.hexdigest()


# --------------------------------------------------------------------------- 缓存
def _cache_get(path: str, size: int, mtime: float) -> str:
    """命中缓存返回完整 hash：
    1) size + mtime 一致 → 直接复用；
    2) size 一致但 mtime 变了 → 读首尾 2MB 抽样比对，一致仍复用（复制/同步场景）。
    """
    conn = store_conn()
    try:
        row = conn.execute(
            "SELECT size, mtime, hash, quick_hash FROM file_hash WHERE abs_path=?", (path,)
        ).fetchone()
    finally:
        conn.close()
    if not row or row["size"] != size or not row["hash"]:
        return ""
    if abs(row["mtime"] - mtime) < 1e-6:
        return row["hash"]
    # mtime 变了不代表内容变了（复制、同步、解压都会刷新 mtime）
    if row["quick_hash"]:
        q = quick_hash(path, size)
        if q and q == row["quick_hash"]:
            return row["hash"]
    return ""


def _cache_put_batch(items):
    """批量 upsert 缓存。items: [(abs_path, size, mtime, hash, quick_hash?)]。"""
    if not items:
        return
    now = _now()
    rows = []
    for it in items:
        p, s, m, h = it[:4]
        q = it[4] if len(it) > 4 else ""
        rows.append((p, s, m, h, q, now))
    with store_tx() as conn:
        conn.executemany(
            "INSERT INTO file_hash (abs_path, size, mtime, hash, quick_hash, computed_at) "
            "VALUES (?,?,?,?,?,?) "
            "ON CONFLICT(abs_path) DO UPDATE SET size=excluded.size, mtime=excluded.mtime, "
            "hash=excluded.hash, "
            "quick_hash=CASE WHEN excluded.quick_hash<>'' THEN excluded.quick_hash "
            "ELSE file_hash.quick_hash END, "
            "computed_at=excluded.computed_at",
            rows,
        )


def cache_stats() -> dict:
    conn = store_conn()
    try:
        total = conn.execute("SELECT COUNT(*) FROM file_hash").fetchone()[0]
        dup_rows = conn.execute(
            "SELECT COUNT(*) FROM (SELECT hash FROM file_hash WHERE hash<>'' "
            "GROUP BY hash HAVING COUNT(*)>1) AS _dups"
        ).fetchone()[0]
    finally:
        conn.close()
    return {"cached_files": total, "hashed_groups": dup_rows}


def clear_cache(older_than_days: int = 0):
    """清空 hash 缓存；older_than_days>0 时只清理 N 天前计算的。"""
    with store_tx() as conn:
        if older_than_days > 0:
            cutoff = _now() - older_than_days * 86400
            cur = conn.execute("DELETE FROM file_hash WHERE computed_at < ?", (cutoff,))
        else:
            cur = conn.execute("DELETE FROM file_hash")
        return cur.rowcount


def _trim_cache():
    """缓存超过上限时，删除最旧的一批。"""
    conn = store_conn()
    try:
        n = conn.execute("SELECT COUNT(*) FROM file_hash").fetchone()[0]
    finally:
        conn.close()
    if n <= _CACHE_MAX:
        return
    with store_tx() as conn:
        conn.execute(
            "DELETE FROM file_hash WHERE abs_path IN "
            "(SELECT abs_path FROM "
            "(SELECT abs_path FROM file_hash ORDER BY computed_at ASC LIMIT ?) AS _old)",
            (n - _CACHE_MAX + 20000,),
        )


# --------------------------------------------------------------------------- 任务
def _new_task(root: str, min_size: int) -> str:
    token = uuid.uuid4().hex[:16]
    now = _now()
    with _LOCK:
        # 清理过期任务，避免无界增长
        for k in [k for k, v in _TASKS.items() if now - v.get("created", 0) > _SCAN_TTL]:
            _TASKS.pop(k, None)
        _TASKS[token] = {
            "token": token, "root": root, "min_size": min_size,
            "status": "running", "phase": "准备扫描", "created": now,
            "files_found": 0, "files_hashed": 0, "files_total": 0, "cache_hits": 0,
            "groups": [], "error": None, "elapsed": 0,
        }
        _CURRENT_TOKEN["id"] = token
        _STOP["flag"] = False
    return token


def get_task(token: str) -> dict | None:
    with _LOCK:
        t = _TASKS.get(token)
        return dict(t) if t else None


def _update(token: str, **kw):
    with _LOCK:
        t = _TASKS.get(token)
        if t is not None:
            t.update(kw)


def cancel_scan(token: str = None) -> bool:
    """取消扫描（不传 token 则取消当前任务）。"""
    with _LOCK:
        tid = token or _CURRENT_TOKEN.get("id")
        if not tid or tid not in _TASKS:
            return False
        _STOP["flag"] = True
        t = _TASKS[tid]
        if t["status"] == "running":
            t["status"] = "cancelled"
            t["phase"] = "已取消"
        return True


# --------------------------------------------------------------------------- 扫描核心
def _walk_files(root: str, min_size: int, token: str):
    """遍历收集文件，按 size 分组，仅对同 size 组算 hash。生成器产出进度。"""
    by_size = {}
    scanned = 0
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        if _STOP["flag"]:
            return
        # 原地过滤跳过目录
        dirnames[:] = [d for d in dirnames if not _should_skip_dir(d)]
        for fn in filenames:
            if _STOP["flag"]:
                return
            fp = os.path.join(dirpath, fn)
            try:
                st = os.stat(fp, follow_symlinks=False)
            except OSError:
                continue
            if not os.path.isfile(fp) or st.st_size < max(min_size, _MIN_SIZE):
                continue
            by_size.setdefault(st.st_size, []).append((fp, st.st_mtime))
            scanned += 1
            if scanned % 500 == 0:
                _update(token, files_found=scanned, phase="正在扫描文件（%d）" % scanned)

    _update(token, files_found=scanned, phase="正在计算内容指纹（%d 组同尺寸）" % len(by_size))

    # 只对「同 size 且数量>=2」的组算 hash —— 不同大小不可能重复
    candidates = [(sz, lst) for sz, lst in by_size.items() if len(lst) >= 2]
    total_candidates = sum(len(lst) for _, lst in candidates)
    _update(token, files_total=total_candidates)
    done = 0
    cache_hits = 0
    by_hash = {}
    pending = []  # 待写缓存的批次

    for sz, lst in candidates:
        if _STOP["flag"]:
            return
        for fp, mtime in lst:
            if _STOP["flag"]:
                return
            h = _cache_get(fp, sz, mtime)
            if h:
                cache_hits += 1
            else:
                h, qh = file_hashes(fp, sz)
                if h:
                    pending.append((fp, sz, mtime, h, qh))
            if h:
                by_hash.setdefault(h, []).append({"path": fp, "size": sz, "mtime": mtime})
            done += 1
            if done % 100 == 0:
                _update(token, files_hashed=done, phase="正在计算指纹（%d/%d）" % (done, total_candidates))
            if len(pending) >= 500:
                try:
                    _cache_put_batch(pending)
                except Exception:
                    pass
                pending.clear()

    if pending:
        try:
            _cache_put_batch(pending)
        except Exception:
            pass
    _update(token, files_hashed=done, files_found=scanned, cache_hits=cache_hits)

    # 按 hash 分组，只保留 >=2 的重复组，每组按路径排序保证稳定
    groups = []
    for h, items in by_hash.items():
        if len(items) < 2:
            continue
        items.sort(key=lambda x: x["path"])
        # 建议保留：路径最短的（通常层级浅、命名规整）
        keep = min(range(len(items)), key=lambda i: (len(items[i]["path"]), items[i]["path"]))
        groups.append({
            "hash": h, "size": items[0]["size"], "count": len(items),
            "items": items, "suggest_keep": keep,
        })
    # 可省空间大的排前面（(份数-1) * 单份大小）
    groups.sort(key=lambda g: g["size"] * (g["count"] - 1), reverse=True)
    return groups


def start_scan(root: str, min_size: int = 1) -> str:
    """启动后台扫描，返回 token。同时只允许一个任务。"""
    root = os.path.abspath(root or "")
    if not root or not os.path.isdir(root):
        raise ValueError("扫描目录不存在：%s" % root)
    try:
        min_size = int(min_size)
    except (TypeError, ValueError):
        min_size = _MIN_SIZE
    min_size = max(min_size, _MIN_SIZE)

    token = _new_task(root, min_size)
    t0 = _now()

    def _run():
        try:
            groups = _walk_files(root, min_size, token)
            _trim_cache()
            elapsed = _now() - t0
            _update(token, status="done", phase="完成", groups=groups or [], elapsed=elapsed)
            _log.info("文件去重扫描完成: root=%s groups=%d elapsed=%.1fs",
                      root, len(groups or []), elapsed)
        except Exception as e:
            _log.warning("文件去重扫描失败: %s", e)
            _update(token, status="failed", phase="失败", error=str(e)[:300])
        finally:
            with _LOCK:
                if _CURRENT_TOKEN.get("id") == token:
                    _CURRENT_TOKEN["id"] = None

    threading.Thread(target=_run, daemon=True, name="dedup-scan").start()
    return token


def get_groups(token: str) -> list:
    t = get_task(token)
    return (t or {}).get("groups", []) or []
