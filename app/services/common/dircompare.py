"""目录对比：按相对路径对齐两个目录，找出差异。

四类产品：
  only_left   仅左目录有
  only_right  仅右目录有
  different   两边都有但内容不同
  same        两边都有且内容相同（只计数，不返回明细）

对齐口径是「相对根目录的路径」（Windows 统一成 /），所以子目录结构也会被比较。
内容判定复用 dedup 的指纹缓存（file_hash 表）：
  - 大小不同直接判不同，不读盘；
  - 大小相同才查缓存，未命中才算分块 SHA-256 并写回缓存；
  - 复制/同步导致 mtime 变化时，dedup._cache_get 会用首尾抽样 hash 复用旧指纹。
后台任务（token + 轮询 + 取消）与 dedup 同构，结果只在内存里保留 15 分钟。
"""
import os
import threading
import time
import uuid

from ...log import get_logger
from . import dedup

_log = get_logger()

_TASKS = {}
_LOCK = threading.Lock()
_STOP = {"flag": False}
_CURRENT_TOKEN = {"id": None}

_SCAN_TTL = 900.0       # 任务保留 15 分钟
_MAX_LIST = 5000        # 每类结果最多返回条数（超出只计数）
_FLUSH_EVERY = 500      # 缓存批量写入阈值


def _now():
    return time.time()


def _new_task(left: str, right: str, min_size: int) -> str:
    token = uuid.uuid4().hex[:16]
    now = _now()
    with _LOCK:
        for k in [k for k, v in _TASKS.items() if now - v.get("created", 0) > _SCAN_TTL]:
            _TASKS.pop(k, None)
        _TASKS[token] = {
            "token": token, "left": left, "right": right, "min_size": min_size,
            "status": "running", "phase": "准备扫描", "created": now,
            "scan_left": 0, "scan_right": 0, "files_total": 0, "files_compared": 0,
            "same_count": 0, "cache_hits": 0, "elapsed": 0,
            "result": None, "error": None,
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


# --------------------------------------------------------------------------- 扫描
def _walk(root: str, side: str, min_size: int, token: str):
    """收集 {相对路径: {path, size, mtime}}；取消时返回 None。"""
    files = {}
    n = 0
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        if _STOP["flag"]:
            return None
        dirnames[:] = [d for d in dirnames if not dedup._should_skip_dir(d)]
        for fn in filenames:
            if _STOP["flag"]:
                return None
            fp = os.path.join(dirpath, fn)
            try:
                st = os.stat(fp, follow_symlinks=False)
            except OSError:
                continue
            if not os.path.isfile(fp) or st.st_size < min_size:
                continue
            rel = os.path.relpath(fp, root).replace(os.sep, "/")
            files[rel] = {"path": fp, "size": st.st_size, "mtime": st.st_mtime}
            n += 1
            if n % 500 == 0:
                _update(token, phase="正在扫描%s侧文件（%d）" % (side, n))
    _update(token, **{"scan_" + side: n,
                      "phase": "已扫描%s侧 %d 个文件" % (side, n)})
    return files


def _hash_of(item: dict, pending: list):
    """取指纹：优先缓存，未命中则读盘并追加到待写批次。"""
    h = dedup._cache_get(item["path"], item["size"], item["mtime"])
    if h:
        return h, True
    h, qh = dedup.file_hashes(item["path"], item["size"])
    if h:
        pending.append((item["path"], item["size"], item["mtime"], h, qh))
    return h, False


def _clip(items: list) -> list:
    """按文件大小降序、相对路径升序排序，只保留前 _MAX_LIST 条。"""
    def size_of(x):
        return (x.get("left") or x.get("right") or {}).get("size", 0)

    items.sort(key=lambda x: (-size_of(x), x["rel"]))
    return items[:_MAX_LIST]


def compare_dirs(left: str, right: str, min_size: int = 0, token: str = "") -> dict:
    """同步执行对比；token 用于更新进度。取消时返回 None。"""
    left_files = _walk(left, "left", min_size, token)
    if left_files is None:
        return None
    right_files = _walk(right, "right", min_size, token)
    if right_files is None:
        return None

    left_keys = set(left_files)
    right_keys = set(right_files)
    only_left = [{"rel": r, "left": left_files[r]} for r in (left_keys - right_keys)]
    only_right = [{"rel": r, "right": right_files[r]} for r in (right_keys - left_keys)]
    common = left_keys & right_keys
    _update(token, files_total=len(common), phase="正在对比 %d 个同名文件" % len(common))

    different = []
    same = 0
    hits = 0
    pending = []
    for i, rel in enumerate(sorted(common)):
        if _STOP["flag"]:
            return None
        lf, rf = left_files[rel], right_files[rel]
        if lf["size"] != rf["size"]:
            different.append({"rel": rel, "left": lf, "right": rf})
        else:
            h1, hit1 = _hash_of(lf, pending)
            hits += 1 if hit1 else 0
            h2, hit2 = _hash_of(rf, pending)
            hits += 1 if hit2 else 0
            # 指纹读失败时保守地判为「内容不同」，不误报相同
            if h1 and h2 and h1 == h2:
                same += 1
            else:
                different.append({"rel": rel, "left": lf, "right": rf})
        done = i + 1
        if done % 50 == 0:
            _update(token, files_compared=done, cache_hits=hits,
                    phase="正在对比（%d/%d）" % (done, len(common)))
        if len(pending) >= _FLUSH_EVERY:
            try:
                dedup._cache_put_batch(pending)
            except Exception:
                pass
            pending.clear()

    if pending:
        try:
            dedup._cache_put_batch(pending)
        except Exception:
            pass

    res = {
        "only_left": _clip(only_left),
        "only_right": _clip(only_right),
        "different": _clip(different),
        "same_count": same,
        "counts": {
            "only_left": len(only_left), "only_right": len(only_right),
            "different": len(different), "same": same,
        },
        "truncated": any(len(x) > _MAX_LIST for x in (only_left, only_right, different)),
    }
    _update(token, files_compared=len(common), same_count=same, cache_hits=hits,
            phase="完成")
    return res


def start_scan(left: str, right: str, min_size: int = 0) -> str:
    """启动后台对比，返回 token。同时只允许一个任务。"""
    left = os.path.abspath(left or "")
    right = os.path.abspath(right or "")
    if not left or not os.path.isdir(left):
        raise ValueError("左侧目录不存在：%s" % left)
    if not right or not os.path.isdir(right):
        raise ValueError("右侧目录不存在：%s" % right)
    try:
        min_size = int(min_size)
    except (TypeError, ValueError):
        min_size = 0
    min_size = max(min_size, 0)

    token = _new_task(left, right, min_size)
    t0 = _now()

    def _run():
        try:
            result = compare_dirs(left, right, min_size, token)
            if result is None:
                _update(token, status="cancelled", phase="已取消")
            else:
                elapsed = _now() - t0
                _update(token, status="done", phase="完成", result=result, elapsed=elapsed)
                _log.info("目录对比完成: left=%s right=%s diffs=%d elapsed=%.1fs",
                          left, right, result["counts"]["different"], elapsed)
        except Exception as e:
            _log.warning("目录对比失败: %s", e)
            _update(token, status="failed", phase="失败", error=str(e)[:300])
        finally:
            with _LOCK:
                if _CURRENT_TOKEN.get("id") == token:
                    _CURRENT_TOKEN["id"] = None

    threading.Thread(target=_run, daemon=True, name="dircompare-scan").start()
    return token


def get_result(token: str) -> dict | None:
    t = get_task(token)
    return (t or {}).get("result")
