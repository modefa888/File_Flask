"""删除 / 撤销删除 / 删除历史路由。

端点一览
--------
POST /api/delete          删除文件 / 目录到回收站（同步，返回 task_id 可查进度）{paths[]}
POST /api/delete/start    启动异步删除任务 {paths[]}
GET  /api/delete/progress 查询删除任务进度 ?task_id=
POST /api/undo-delete     从回收站恢复到原路径 {trash_id}
GET  /api/delete-history  删除历史记录（关键字搜索 + 分页）
GET  /api/trash/list      回收站条目内容清单（查看被删文件夹内部）
GET  /api/trash/raw       回收站条目的原始内容（查看用，带 MIME）
GET  /api/trash/thumb     回收站条目的缩略图（图片 Pillow / 视频 ffmpeg 抽帧）
GET  /api/trash/archive   回收站压缩包的内容清单"""
import hashlib
import mimetypes
import os
import shutil
import threading
import time
import uuid

from flask import Blueprint, request, jsonify, Response, send_file

from ...config import _IMAGE_EXTS, _VIDEO_EXTS
from ...log import get_logger
from ...services.common.trash import (
    _load_delete_history, _save_delete_history, _get_trash_item_path, _safe_filename,
    _update_index_after_delete, _invalidate_all_dir_sizes, _DELETE_HISTORY_LOCK,
)
from ...services.common.thumbnail import _generate_image_thumb, _extract_video_frame
from ...services.common.filecore import (
    _invalidate_list_cache, _DIR_SIZE_CACHE, _dir_size_cache_hit,
)
from ...services.common.db import _get_index_conn
from .fileops import _guard_protected_path
from .progress_stream import TaskCanceled, task_checkpoint


_log = get_logger()
bp = Blueprint("delete", __name__)


# ---------- 实时删除进度（任务制） ----------
_DELETE_TASKS = {}
_TASKS_LOCK = threading.Lock()


def _count_tree(path):
    """统计待删除的文件数与总字节数（用于进度计算）"""
    if os.path.islink(path) or os.path.isfile(path):
        try:
            return 1, os.path.getsize(path)
        except OSError:
            return 1, 0
    total_files, total_bytes = 0, 0
    for root, _dirs, files in os.walk(path, onerror=lambda e: None):
        for f in files:
            total_files += 1
            try:
                total_bytes += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    return total_files, total_bytes


def _task_bump(task, files=0, bytes_=0):
    with _TASKS_LOCK:
        task["done_files"] += files
        task["done_bytes"] += bytes_


def _size_hint(path):
    """取一个体积参考值（只读缓存，绝不触发 du），用于统计阶段估算剩余时间。"""
    try:
        if os.path.isfile(path) or os.path.islink(path):
            return os.path.getsize(path)
        entry = _DIR_SIZE_CACHE.get(path) or _DIR_SIZE_CACHE.get(path.replace("\\", "/"))
        if not entry or not entry.get("size"):
            return 0
        try:
            mtime = os.stat(path).st_mtime
        except OSError:
            return 0
        if not _dir_size_cache_hit(entry, mtime):
            return 0
        return int(entry.get("size") or 0)
    except OSError:
        return 0


def _scan_tree(task, path):
    """统计文件数与字节数（可暂停 / 停止），并把已扫描量写进任务供前端估算剩余时间。"""
    if os.path.islink(path) or os.path.isfile(path):
        try:
            size = os.path.getsize(path)
        except OSError:
            size = 0
        with _TASKS_LOCK:
            task["scan_done"] = (task.get("scan_done") or 0) + 1
            task["scan_bytes"] = (task.get("scan_bytes") or 0) + size
            task["current"] = os.path.basename(path)
        return 1, size
    total_files, total_bytes = 0, 0
    for root, _dirs, files in os.walk(path, onerror=lambda e: None):
        task_checkpoint(task, _TASKS_LOCK)      # 暂停 / 停止检查点
        dir_bytes = 0
        for f in files:
            try:
                dir_bytes += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
        n = len(files)
        total_files += n
        total_bytes += dir_bytes
        with _TASKS_LOCK:
            task["current"] = root
            task["scan_done"] = (task.get("scan_done") or 0) + n
            task["scan_bytes"] = (task.get("scan_bytes") or 0) + dir_bytes
    return total_files, total_bytes


# 文件数不超过这个值时逐文件搬进回收站（能给出实时进度表），超过则整体秒移
_PER_FILE_LIMIT = 20000


def _record(task, rel):
    """记下正在处理的条目，并追加到「最近删除」进度表（前端悬浮框展示）"""
    with _TASKS_LOCK:
        task["current"] = rel
        recent = task.setdefault("recent", [])
        recent.append(rel)
        if len(recent) > 200:
            del recent[:-200]


def _copy_file_progress(src, dst, task, rel=""):
    """跨设备复制单个文件，按字节实时上报进度"""
    try:
        size = os.path.getsize(src)
    except OSError:
        size = 0
    with _TASKS_LOCK:
        base_bytes = task["done_bytes"]
    _record(task, rel or os.path.basename(src))
    copied = 0
    with open(src, "rb") as fsrc, open(dst, "wb") as fdst:
        while True:
            task_checkpoint(task, _TASKS_LOCK)      # 暂停 / 停止检查点
            chunk = fsrc.read(256 * 1024)
            if not chunk:
                break
            fdst.write(chunk)
            copied += len(chunk)
            with _TASKS_LOCK:
                task["done_bytes"] = base_bytes + copied
    try:
        shutil.copystat(src, dst)
    except OSError:
        pass
    try:
        os.remove(src)
    except OSError:
        pass
    with _TASKS_LOCK:
        task["done_files"] += 1
        task["done_bytes"] = base_bytes + size


def _truncate_utf8(s, max_bytes):
    """按字节数安全截断字符串（不切坏多字节字符）"""
    b = s.encode("utf-8", "surrogateescape")
    if len(b) <= max_bytes:
        return s
    return b[:max_bytes].decode("utf-8", "ignore")


def _fit_dst_path(dst_dir, name):
    """目标名过长时截断（保留扩展名 + 短哈希防重名），避免 Errno 36 文件名过长"""
    dname = os.path.basename(name) or name
    if len(dname.encode("utf-8", "surrogateescape")) <= 200:
        return os.path.join(dst_dir, dname)
    root, ext = os.path.splitext(dname)
    ext = _truncate_utf8(ext, 24)
    keep = max(200 - len(ext.encode("utf-8", "surrogateescape")) - 9, 10)
    short = _truncate_utf8(root, keep)
    tag = hashlib.md5(dname.encode("utf-8", "surrogateescape")).hexdigest()[:8]
    return os.path.join(dst_dir, f"{short}-{tag}{ext}")


def _move_tree_progress(src, dst, task, rel=""):
    """递归移动目录/文件到回收站，逐文件上报进度（同盘 rename 秒移，跨盘复制计时）"""
    name = rel or os.path.basename(src)
    if os.path.isdir(src) and not os.path.islink(src):
        os.makedirs(dst, exist_ok=True)
        for child in os.listdir(src):
            task_checkpoint(task, _TASKS_LOCK)      # 暂停 / 停止检查点
            try:
                _move_tree_progress(os.path.join(src, child), _fit_dst_path(dst, child), task,
                                    (name + "/" + child) if name else child)
            except TaskCanceled:
                raise
            except Exception as e:
                # 单个条目失败不中断整个目录的删除
                with _TASKS_LOCK:
                    if len(task["errors"]) < 20:
                        task["errors"].append(f"{child}: {e}")
        try:
            os.rmdir(src)
        except OSError:
            pass
        return
    try:
        size = os.path.getsize(src)
    except OSError:
        size = 0
    _record(task, name)
    try:
        os.rename(src, dst)
        _task_bump(task, 1, size)
        return
    except OSError:
        pass
    if os.path.islink(src):
        try:
            os.symlink(os.readlink(src), dst)
            os.remove(src)
            _task_bump(task, 1, size)
            return
        except OSError:
            pass
    _copy_file_progress(src, dst, task, name)


def _persist_delete_result(deleted_abs, trash_items):
    """删除任务收尾：更新索引体积、把已进回收站的条目写入历史（正常结束 / 停止都要做）"""
    if deleted_abs:
        try:
            _update_index_after_delete(deleted_abs)
            _invalidate_all_dir_sizes(deleted_abs)
        except Exception:
            pass
    if trash_items:
        try:
            with _DELETE_HISTORY_LOCK:
                history = _load_delete_history()
                history.extend(trash_items)
                if len(history) > 500:
                    history = history[-500:]
                _save_delete_history(history)
        except Exception:
            pass


def _delete_worker(task_id, valid_paths):
    task = _DELETE_TASKS[task_id]
    deleted, errors, deleted_abs, trash_items = [], [], [], []
    counts = {}
    try:
        # ---- 阶段一：统计文件数 / 总大小 ----
        # 大目录这一步要几秒到几十秒，先报「统计中 + 已扫描量」，
        # 前端用目录大小缓存里的参考值估算剩余时间，避免弹窗一直停在「准备中…」。
        for rel_path in valid_paths:
            task_checkpoint(task, _TASKS_LOCK)
            target_path = os.path.abspath(os.path.normpath(rel_path))
            try:
                counts[target_path] = _scan_tree(task, target_path)
            except OSError:
                counts[target_path] = (0, 0)
        with _TASKS_LOCK:
            scanned_files = sum(c[0] for c in counts.values())
            task["total_files"] = scanned_files
            task["total_bytes"] = sum(c[1] for c in counts.values())
            task["done_files"] = 0
            task["done_bytes"] = 0
            task["scan_done"] = scanned_files
            task["phase"] = "deleting"
            task["current"] = ""

        # ---- 阶段二：搬进回收站 ----
        for rel_path in valid_paths:
            task_checkpoint(task, _TASKS_LOCK)      # 暂停 / 停止检查点
            target_path = os.path.abspath(os.path.normpath(rel_path))
            if not os.path.exists(target_path):
                errors.append(f"{rel_path}: 文件不存在")
                continue
            if target_path == os.path.abspath(__file__):
                errors.append(f"{rel_path}: 不能删除脚本自身")
                continue
            try:
                with _TASKS_LOCK:
                    task["current"] = os.path.basename(target_path) or target_path
                trash_id = str(int(time.time() * 1000)) + "_" + str(abs(hash(target_path)) % 100000)
                trash_path = _get_trash_item_path(trash_id)
                is_dir = os.path.isdir(target_path)
                try:
                    file_size = 0 if is_dir else os.path.getsize(target_path)
                except OSError:
                    file_size = 0
                pf, pb = counts.get(target_path) or _count_tree(target_path)
                top = os.path.basename(target_path) or target_path
                if is_dir and pf <= _PER_FILE_LIMIT:
                    # 逐文件搬进回收站：让前端能显示实时删除进度表
                    # （同盘每个文件都只是一次 rename，几万个文件也很快）
                    _move_tree_progress(target_path, trash_path, task, top)
                else:
                    try:
                        os.rename(target_path, trash_path)  # 同盘整体秒移
                        _task_bump(task, pf, pb)
                        _record(task, top)
                    except OSError:
                        # 跨设备或整体移动失败：逐文件移动并上报进度
                        _move_tree_progress(target_path, trash_path, task, top)
                deleted.append(rel_path)
                deleted_abs.append(target_path)
                _invalidate_list_cache(os.path.dirname(target_path))
                trash_items.append({
                    "id": trash_id,
                    "original_path": target_path,
                    "trash_path": trash_path,
                    "name": os.path.basename(target_path),
                    "is_dir": is_dir,
                    "size": file_size,
                    "deleted_at": int(time.time()),
                })
            except TaskCanceled:
                raise
            except Exception as e:
                errors.append(f"{rel_path}: {str(e)}")
                with _TASKS_LOCK:
                    task["errors"] = list(errors)

        _persist_delete_result(deleted_abs, trash_items)
        with _TASKS_LOCK:
            task["status"] = "done_with_errors" if errors else "done"
            task["result"] = {
                "deleted": [os.path.basename(p) for p in deleted_abs],
                "errors": errors,
                "trash_items": trash_items,
            }
    except TaskCanceled:
        # 已搬进回收站的条目必须落库，否则回收站里看不到、也无法还原
        _persist_delete_result(deleted_abs, trash_items)
        with _TASKS_LOCK:
            task["status"] = "canceled"
            task["paused"] = False
            task["canceled"] = True
            task["result"] = {"deleted": [os.path.basename(p) for p in deleted_abs],
                              "errors": errors,
                              "trash_items": trash_items}
    except Exception as e:
        with _TASKS_LOCK:
            task["status"] = "error"
            task["result"] = {"deleted": [os.path.basename(p) for p in deleted_abs],
                              "errors": errors + [str(e)],
                              "trash_items": trash_items}


@bp.route("/api/delete/start", methods=["POST"])
def api_delete_start():
    """启动异步删除任务，返回 task_id 供前端轮询实时进度"""
    _log.info("POST /api/delete/start")
    data = request.get_json()
    if not data:
        return jsonify({"error": "无效请求"}), 400
    paths = data.get("paths", [])
    if not paths:
        return jsonify({"error": "未指定文件"}), 400
    valid = []
    for rel in paths:
        p = os.path.abspath(os.path.normpath(rel))
        if not os.path.exists(p):
            continue
        try:
            _guard_protected_path(p)
        except PermissionError:
            return jsonify({"error": f"禁止删除服务运行目录及其上级目录: {rel}"}), 403
        valid.append(rel)
    if not valid:
        return jsonify({"error": "没有可删除的文件"}), 400
    # 体积参考值：只读目录大小缓存（列表里已经算过），不在这里做耗时扫描，
    # 让接口立刻返回 task_id，统计放到 worker 里做，前端马上能看到进度与估算。
    hint_bytes = 0
    for rel in valid:
        hint_bytes += _size_hint(os.path.abspath(os.path.normpath(rel)))
    task_id = uuid.uuid4().hex[:16]
    task = {
        "status": "running",
        "phase": "scanning",       # scanning -> deleting
        "total_files": 0,
        "total_bytes": hint_bytes,
        "done_files": 0,
        "done_bytes": 0,
        "scan_done": 0,            # 统计阶段已扫描文件数
        "scan_bytes": 0,           # 统计阶段已扫描字节数
        "current": "",
        "recent": [],
        "errors": [],
        "started_at": time.time(),
    }
    with _TASKS_LOCK:
        now = time.time()
        for k in [k for k, v in _DELETE_TASKS.items() if now - v.get("started_at", 0) > 1800]:
            _DELETE_TASKS.pop(k, None)
        _DELETE_TASKS[task_id] = task
    threading.Thread(target=_delete_worker, args=(task_id, valid), daemon=True).start()
    return jsonify({"success": True, "task_id": task_id,
                    "total_files": 0, "total_bytes": hint_bytes})


@bp.route("/api/delete/progress")
def api_delete_progress():
    """查询删除任务实时进度"""
    task_id = request.args.get("task_id", "")
    with _TASKS_LOCK:
        task = _DELETE_TASKS.get(task_id)
        if not task:
            return jsonify({"error": "任务不存在或已过期"}), 404
        snap = dict(task)
    total_bytes = snap.get("total_bytes") or 0
    done_bytes = min(snap.get("done_bytes") or 0, total_bytes)
    total_files = snap.get("total_files") or 0
    done_files = min(snap.get("done_files") or 0, total_files)
    if total_bytes > 0:
        percent = done_bytes / total_bytes * 100
    elif total_files > 0:
        percent = done_files / total_files * 100
    else:
        percent = 100 if snap["status"] != "running" else 0
    phase = snap.get("phase") or "running"
    return jsonify({
        "status": snap["status"],
        "phase": phase,
        "current": snap.get("current", ""),
        # 最近删除的条目（最新的在后），前端悬浮框里当进度表显示
        "recent": snap.get("recent", [])[-40:],
        "done_files": done_files,
        "total_files": total_files,
        "done_bytes": done_bytes,
        "total_bytes": total_bytes,
        # 统计阶段用「已扫描字节」估算剩余时间，删除阶段用「已删除字节」
        "scan_done": snap.get("scan_done", 0),
        "processed_bytes": (snap.get("scan_bytes") or 0) if phase == "scanning" else done_bytes,
        "percent": round(percent, 1),
        "paused": bool(snap.get("paused")),
        "errors": snap.get("errors", []),
        "result": snap.get("result"),
    })





@bp.route("/api/delete", methods=["POST"])
def api_delete():
    _log.info("POST /api/delete")
    data = request.get_json()
    if not data:
        return jsonify({"error": "无效请求"}), 400
    paths = data.get("paths", [])
    if not paths:
        return jsonify({"error": "未指定文件"}), 400
    deleted = []
    errors = []
    deleted_abs = []
    trash_items = []
    for rel_path in paths:
        target_path = os.path.abspath(os.path.normpath(rel_path))
        if not os.path.exists(target_path):
            errors.append(f"{rel_path}: 文件不存在")
            continue
        try:
            _guard_protected_path(target_path)
        except PermissionError:
            errors.append(f"{rel_path}: 禁止删除服务运行目录及其上级目录")
            continue
        script_path = os.path.abspath(__file__)
        if target_path == script_path:
            errors.append(f"{rel_path}: 不能删除脚本自身")
            continue
        try:
            # 生成唯一 trash id
            trash_id = str(int(time.time() * 1000)) + "_" + str(abs(hash(target_path)) % 100000)
            trash_path = _get_trash_item_path(trash_id)
            is_dir = os.path.isdir(target_path)
            file_size = os.path.getsize(target_path) if not is_dir else 0

            # 移动到回收站（跨设备时回退为复制+删除）
            moved = False
            try:
                if is_dir:
                    shutil.move(target_path, trash_path)
                else:
                    os.rename(target_path, trash_path)
                moved = True
            except OSError as e:
                if e.errno == 18 or 'cross-device' in str(e).lower():
                    # 跨文件系统：复制后删除原文件
                    try:
                        if is_dir:
                            shutil.copytree(target_path, trash_path)
                        else:
                            shutil.copy2(target_path, trash_path)
                        # 删除原文件
                        if is_dir:
                            shutil.rmtree(target_path, ignore_errors=True)
                        else:
                            os.remove(target_path)
                        moved = True
                    except Exception as e2:
                        raise e2  # 重新抛出，走下面的错误处理
                else:
                    raise  # 非跨设备错误，直接抛出

            deleted.append(rel_path)
            deleted_abs.append(target_path)
            _invalidate_list_cache(os.path.dirname(target_path))

            # 记录删除历史
            trash_items.append({
                "id": trash_id,
                "original_path": target_path,
                "trash_path": trash_path,
                "name": os.path.basename(target_path),
                "is_dir": is_dir,
                "size": file_size,
                "deleted_at": int(time.time()),
            })
        except Exception as e:
            errors.append(f"{rel_path}: {str(e)}")

    # 更新索引：删除对应记录，重新计算祖先目录大小
    if deleted_abs:
        _update_index_after_delete(deleted_abs)
        _invalidate_all_dir_sizes(deleted_abs)

    # 保存删除历史
    if trash_items:
        with _DELETE_HISTORY_LOCK:
            history = _load_delete_history()
            history.extend(trash_items)
            # 保留最近 500 条
            if len(history) > 500:
                history = history[-500:]
            _save_delete_history(history)

    return jsonify({"success": True, "deleted": deleted, "errors": errors, "trash_items": trash_items})


@bp.route("/api/undo-delete", methods=["POST"])
def api_undo_delete():
    """从回收站恢复文件或目录到原路径（5秒回退功能）"""
    _log.info("POST /api/undo-delete")
    data = request.get_json()
    if not data:
        return jsonify({"error": "无效请求"}), 400
    trash_id = data.get("trash_id", "")
    if not trash_id:
        return jsonify({"error": "未指定 trash_id"}), 400

    trash_path = _get_trash_item_path(trash_id)
    if not os.path.exists(trash_path):
        return jsonify({"error": f"回收站中找不到该项目: {trash_id}"}), 400

    with _DELETE_HISTORY_LOCK:
        history = _load_delete_history()

    record = None
    for i, item in enumerate(history):
        if item.get("id") == trash_id:
            record = item
            history.pop(i)
            break

    if record is None:
        # 回收站文件存在但历史记录丢失，尝试通过路径恢复
        record = {"original_path": trash_path, "trash_path": trash_path}

    original_path = record.get("original_path", "")
    try:
        # 确保父目录存在
        parent_dir = os.path.dirname(original_path)
        os.makedirs(parent_dir, exist_ok=True)

        # 检查原路径是否已存在（防止冲突）
        if os.path.exists(original_path):
            # 原路径被占用，移动到回收站的原始位置
            safe_name = _safe_filename(os.path.basename(original_path))
            fallback = os.path.join(parent_dir, safe_name + "_恢复冲突_" + str(int(time.time())))
            if os.path.isdir(trash_path):
                shutil.move(trash_path, fallback)
            else:
                os.rename(trash_path, fallback)
            return jsonify({"success": False, "error": "原路径已被占用，已恢复为: " + fallback})

        # 恢复文件到原位置
        if os.path.isdir(trash_path):
            shutil.move(trash_path, original_path)
        else:
            os.rename(trash_path, original_path)

        _invalidate_list_cache(parent_dir)

        # 更新索引：重新插入恢复的文件
        try:
            conn = _get_index_conn()
            st = os.stat(original_path)
            is_dir = os.path.isdir(trash_path)
            ext = os.path.splitext(os.path.basename(original_path))[1].lower().lstrip(".")
            conn.execute(
                "INSERT OR REPLACE INTO index_files (abs_path, name, ext, size, mtime, is_dir, parent_dir) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (original_path, os.path.basename(original_path), ext if not is_dir else '',
                 0 if is_dir else st.st_size, st.st_mtime, is_dir, os.path.dirname(original_path))
            )
            conn.commit()
            conn.close()
        except Exception:
            pass

        # 持久化更新后的历史记录
        with _DELETE_HISTORY_LOCK:
            _save_delete_history(history)

        return jsonify({"success": True, "message": "已恢复: " + original_path})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


def _find_trash_record(trash_id):
    """按 trash_id 在删除历史里查记录"""
    if not trash_id:
        return None
    with _DELETE_HISTORY_LOCK:
        history = _load_delete_history()
    for item in history:
        if item.get("id") == trash_id:
            return item
    return None


@bp.route("/api/trash/thumb")
def api_trash_thumb():
    """回收站条目的缩略图：图片走 Pillow 缩略，视频走 ffmpeg 抽帧。

    回收站内的文件以 trash_id 命名（没有扩展名），所以类型按记录里的原始文件名判断。
    """
    _log.info("GET /api/trash/thumb")
    rec = _find_trash_record(request.args.get("id", ""))
    if not rec:
        return jsonify({"error": "回收站中找不到该项目"}), 404
    path = rec.get("trash_path", "")
    if not os.path.isfile(path):
        return jsonify({"error": "文件已丢失"}), 404
    name = rec.get("name", "")
    ext = os.path.splitext(name)[1].lower().lstrip(".")
    if ext in _IMAGE_EXTS:
        data = _generate_image_thumb(path)
        if not data:
            try:
                with open(path, "rb") as f:
                    data = f.read()
            except OSError:
                return jsonify({"error": "读取失败"}), 500
        ctype = mimetypes.guess_type(name)[0] or "image/jpeg"
        resp = Response(data, mimetype=ctype)
        resp.headers["Cache-Control"] = "no-store"
        return resp
    if ext in _VIDEO_EXTS:
        data, ctype = _extract_video_frame(path)
        if not data:
            return jsonify({"error": "无法生成缩略图"}), 404
        resp = Response(data, mimetype=ctype or "image/jpeg")
        resp.headers["Cache-Control"] = "no-store"
        return resp
    return jsonify({"error": "该类型没有缩略图"}), 404


@bp.route("/api/trash/raw")
def api_trash_raw():
    """回收站条目的原始内容（供「查看」使用），带正确的 MIME 类型。"""
    _log.info("GET /api/trash/raw")
    rec = _find_trash_record(request.args.get("id", ""))
    if not rec:
        return jsonify({"error": "回收站中找不到该项目"}), 404
    path = rec.get("trash_path", "")
    if not os.path.exists(path):
        return jsonify({"error": "文件已丢失"}), 404
    # 子路径支持：查看被删文件夹内部的文件（rel 相对 trash_path，防目录穿越）
    rel = (request.args.get("rel") or "").replace("\\", "/").strip("/")
    if rel:
        base = os.path.realpath(path)
        full = os.path.realpath(os.path.join(path, rel))
        if full != base and not full.startswith(base + os.sep):
            return jsonify({"error": "非法路径"}), 400
        path = full
    if not os.path.isfile(path):
        return jsonify({"error": "文件已丢失"}), 404
    # MIME 按实际文件名判断：根条目在回收站里没有扩展名，用记录里的原始名；
    # 子路径文件则用自身文件名
    guess_name = os.path.basename(path) if rel else rec.get("name", "")
    mime, _ = mimetypes.guess_type(guess_name)
    if not mime:
        mime = "application/octet-stream"
    try:
        resp = send_file(path, mimetype=mime, as_attachment=False, conditional=True)
        resp.headers["Cache-Control"] = "no-store"
        return resp
    except (OSError, PermissionError) as e:
        return jsonify({"error": f"无法读取文件: {str(e)}"}), 500


@bp.route("/api/trash/list")
def api_trash_list():
    """回收站文件夹的内容清单（供「删除历史 → 查看」列出被删文件夹里的文件）。"""
    _log.info("GET /api/trash/list")
    rec = _find_trash_record(request.args.get("id", ""))
    if not rec:
        return jsonify({"error": "回收站中找不到该项目"}), 404
    path = rec.get("trash_path", "")
    if not os.path.exists(path):
        return jsonify({"error": "文件夹已丢失"}), 404
    # 子路径支持：列出被删文件夹里某个子文件夹的内容（防目录穿越）
    rel = (request.args.get("rel") or "").replace("\\", "/").strip("/")
    if rel:
        base = os.path.realpath(path)
        full = os.path.realpath(os.path.join(path, rel))
        if full != base and not full.startswith(base + os.sep):
            return jsonify({"error": "非法路径"}), 400
        path = full
    if not os.path.isdir(path):
        return jsonify({"error": "该条目不是文件夹"}), 400
    try:
        limit = max(1, min(2000, int(request.args.get("limit", 500))))
    except (TypeError, ValueError):
        limit = 500
    files = []
    total = 0
    for root, dirs, fnames in os.walk(path, onerror=lambda e: None):
        dirs.sort()
        for d in sorted(dirs):
            total += 1
            if len(files) >= limit:
                continue
            full = os.path.join(root, d)
            try:
                st = os.stat(full)
                mtime = int(st.st_mtime)
            except OSError:
                mtime = 0
            files.append({"name": d, "rel": os.path.relpath(full, path),
                          "is_dir": True, "size": 0, "mtime": mtime})
        for f in sorted(fnames):
            total += 1
            if len(files) >= limit:
                continue
            full = os.path.join(root, f)
            try:
                st = os.stat(full)
                size, mtime = st.st_size, int(st.st_mtime)
            except OSError:
                size, mtime = 0, 0
            files.append({"name": f, "rel": os.path.relpath(full, path),
                          "is_dir": False, "size": size, "mtime": mtime})
    return jsonify({
        "name": rec.get("name", ""),
        "total": total,
        "count": len(files),
        "truncated": total > len(files),
        "files": files,
    })


_ZIP_ARCHIVE_EXTS = ("zip", "jar", "war", "apk")
_TAR_NAME_SUFFIXES = (".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tbz2", ".tar.xz", ".txz")


@bp.route("/api/trash/archive")
def api_trash_archive():
    """回收站压缩包的内容清单（zip / tar 系，供「删除历史 → 查看」使用）。"""
    _log.info("GET /api/trash/archive")
    rec = _find_trash_record(request.args.get("id", ""))
    if not rec:
        return jsonify({"error": "回收站中找不到该项目"}), 404
    path = rec.get("trash_path", "")
    if not os.path.exists(path):
        return jsonify({"error": "文件已丢失"}), 404
    rel = (request.args.get("rel") or "").replace("\\", "/").strip("/")
    if rel:
        base = os.path.realpath(path)
        full = os.path.realpath(os.path.join(path, rel))
        if full != base and not full.startswith(base + os.sep):
            return jsonify({"error": "非法路径"}), 400
        path = full
    if not os.path.isfile(path):
        return jsonify({"error": "文件已丢失"}), 404
    try:
        limit = max(1, min(2000, int(request.args.get("limit", 500))))
    except (TypeError, ValueError):
        limit = 500

    real_name = os.path.basename(path) if rel else rec.get("name", "")
    lower = real_name.lower()
    ext = os.path.splitext(lower)[1].lstrip(".")

    entries = []
    total = 0
    try:
        if ext in _ZIP_ARCHIVE_EXTS:
            import zipfile
            from .zip import _decode_zip_name
            with zipfile.ZipFile(path) as zf:
                infos = zf.infolist()
                total = len(infos)
                for info in infos[:limit]:
                    n = _decode_zip_name(info).replace("\\", "/").rstrip("/")
                    if not n:
                        continue
                    entries.append({"name": os.path.basename(n) or n, "path": n,
                                    "is_dir": info.is_dir(),
                                    "size": 0 if info.is_dir() else info.file_size})
        elif lower.endswith(_TAR_NAME_SUFFIXES) or ext == "tar":
            import tarfile
            with tarfile.open(path, "r:*") as tf:
                members = tf.getmembers()
                total = len(members)
                for m in members[:limit]:
                    n = m.name.replace("\\", "/").rstrip("/")
                    if not n:
                        continue
                    entries.append({"name": os.path.basename(n) or n, "path": n,
                                    "is_dir": m.isdir(),
                                    "size": 0 if m.isdir() else m.size})
        else:
            return jsonify({"error": "该压缩包格式暂不支持在线查看（支持 zip / tar 系），可先恢复再打开"}), 400
    except Exception as e:
        return jsonify({"error": "无法读取压缩包内容: " + str(e)}), 500

    entries.sort(key=lambda x: (not x["is_dir"], x["path"].lower()))
    return jsonify({
        "name": real_name,
        "total": total,
        "count": len(entries),
        "truncated": total > len(entries),
        "files": entries,
    })


def _row_match(row, q):
    """不区分大小写地在所有基础类型字段中做子串匹配（用于关键字搜索）。"""
    if not q:
        return True
    for v in row.values():
        if isinstance(v, (str, int, float, bool)):
            if q in str(v).lower():
                return True
    return False


@bp.route("/api/delete-history")
def api_delete_history():
    """获取删除历史记录（支持关键字搜索与分页）。"""
    _log.info("GET /api/delete-history")
    q = (request.args.get("q") or "").strip().lower()
    try:
        page = max(1, int(request.args.get("page", 1)))
        size = max(1, min(200, int(request.args.get("page_size", 10))))
    except (TypeError, ValueError):
        page, size = 1, 10
    with _DELETE_HISTORY_LOCK:
        history = _load_delete_history()
    # 反转：最新的在前
    history.reverse()
    # 检查回收站文件是否仍存在
    for item in history:
        item["exists"] = os.path.exists(item.get("trash_path", ""))
    if q:
        history = [i for i in history if _row_match(i, q)]
    total = len(history)
    start = (page - 1) * size
    return jsonify({"items": history[start:start + size], "total": total, "count": total})


@bp.route("/api/delete-history/clear", methods=["POST"])
def api_clear_delete_history():
    """清空回收站和删除历史"""
    _log.info("POST /api/delete-history/clear")
    with _DELETE_HISTORY_LOCK:
        history = _load_delete_history()

    removed = 0
    errors = 0
    for item in history:
        trash_path = item.get("trash_path", "")
        if os.path.exists(trash_path):
            try:
                if os.path.isdir(trash_path):
                    shutil.rmtree(trash_path, ignore_errors=True)
                else:
                    os.remove(trash_path)
                removed += 1
            except Exception:
                errors += 1

    with _DELETE_HISTORY_LOCK:
        _save_delete_history([])

    return jsonify({"success": True, "removed": removed, "errors": errors})


@bp.route("/api/delete-history/one", methods=["DELETE"])
def api_delete_history_one():
    """永久删除回收站中的单个项目"""
    _log.info("DELETE /api/delete-history/one")
    data = request.get_json()
    if not data:
        return jsonify({"error": "无效请求"}), 400
    trash_id = data.get("trash_id", "")
    if not trash_id:
        return jsonify({"error": "未指定 trash_id"}), 400

    trash_path = _get_trash_item_path(trash_id)

    with _DELETE_HISTORY_LOCK:
        history = _load_delete_history()

    record = None
    for i, item in enumerate(history):
        if item.get("id") == trash_id:
            record = item
            history.pop(i)
            break

    if record is None:
        return jsonify({"error": "历史记录中找不到该项目"}), 404

    try:
        if os.path.exists(trash_path):
            if os.path.isdir(trash_path):
                shutil.rmtree(trash_path, ignore_errors=True)
            else:
                os.remove(trash_path)

        with _DELETE_HISTORY_LOCK:
            _save_delete_history(history)

        return jsonify({"success": True, "removed": record.get("name", trash_id)})
    except Exception as e:
        return jsonify({"error": str(e)}), 500
