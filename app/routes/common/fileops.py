"""文件操作路由：创建 / 保存 / 重命名 / 移动 / 复制 / 新建文件夹 / 属性 / 上传。

端点一览
--------
POST /api/move/start           启动异步移动任务 {paths[], dest_dir}
POST /api/copy/start           启动异步复制任务 {paths[], dest_dir}
GET  /api/move/progress        查询移动任务进度 ?task_id=
GET  /api/copy/progress        查询复制任务进度 ?task_id=
POST /api/move                 同步移动单个文件 / 目录（立即完成）{path, dest_dir}
POST /api/copy                 同步复制单个文件 / 目录（立即完成）{path, dest_dir}
POST /api/rename               重命名 {path, new_name}
POST /api/new-folder           新建文件夹 {parent, name}
POST /api/files/create         新建文件（或目录）{path, name, is_dir}
POST /api/files/save           保存文件内容 {path, content}
GET  /api/properties           文件 / 目录属性（大小 / 时间 / MIME / 子项统计）?path=&light=
POST /api/files/upload         普通上传（multipart: dir, files[], keep_structure?）
POST /api/files/upload_check   上传前同名检测：返回会被覆盖的文件 {dir, paths[]}
POST /api/files/upload_status  查询分块续传已收到的分块 {rel, size, mtime}
POST /api/files/upload_chunk   上传单个分块（multipart: rel, size, mtime, index, total, file）
POST /api/files/upload_merge   合并所有分块落盘 {rel, size, mtime, keep_structure?, overwrite?}
GET  /api/files/upload_records       上传记录列表（分页 / 搜索）
POST /api/files/upload_records/clear 清空上传记录
POST /api/files/upload_records/missing 标记上传记录里的文件已丢失
GET  /api/files/exists         批量判断文件是否存在 ?paths=
POST /api/files/upload_record_fail   上报一次上传失败记录"""
import os
import json
import shutil
import mimetypes
import stat as statmod
import threading
import time
import uuid
import hashlib
from datetime import datetime

from flask import Blueprint, request, jsonify, session

from ...log import get_logger
from ...services.common.filecore import (
    safe_path, _invalidate_list_cache, _invalidate_dir_size, _human_size,
    _in_pseudo_fs,
)
from ...services.common.uploadlog import (
    add_record, list_records, stats as upload_stats, clear_records, mark_missing,
)
from ...services.ide.collab import preshare_for, COLLAB_BACKUP_DIR
from .progress_stream import TaskCanceled, task_checkpoint


_log = get_logger()
bp = Blueprint("fileops", __name__)


# ---------- 实时移动/复制进度（任务制，SSE 聚合） ----------
_MOVE_COPY_TASKS = {}
_MOVE_COPY_LOCK = threading.Lock()


def _mc_count_tree(path):
    """统计文件数与总字节数（用于进度计算）"""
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


_MC_DETAIL_MAX = 800       # 详情列表最多展开的文件数（再多只记总数，避免几万行塞满弹窗）


def _mc_scan_tree(path, budget=0):
    """统计文件数 / 总字节数，并按 budget 顺便收集前若干个文件（相对路径 + 大小）。

    详情列表需要「每个文件一行」，但几十万个文件不可能全塞进前端；
    这里只在预算内收集名称，超出预算仍然照常统计总数，前端会提示「其余 N 个未展开」。
    """
    if os.path.islink(path) or os.path.isfile(path):
        try:
            size = os.path.getsize(path)
        except OSError:
            size = 0
        names = [(os.path.basename(path), size)] if budget > 0 else []
        return 1, size, names
    total_files, total_bytes = 0, 0
    names = []
    for root, _dirs, files in os.walk(path, onerror=lambda e: None):
        for f in files:
            total_files += 1
            fp = os.path.join(root, f)
            try:
                size = os.path.getsize(fp)
            except OSError:
                size = 0
            total_bytes += size
            if len(names) < budget:
                rel = os.path.relpath(fp, path).replace(os.sep, "/")
                names.append((rel, size))
    return total_files, total_bytes, names


def _mc_rec(task, key):
    """按「顶层条目|相对路径」取详情行记录；没收集到（超出预算）返回 None。"""
    m = task.get("_file_map")
    return m.get(key) if (m and key) else None


def _mc_item(task, idx):
    """取任务里第 idx 个顶层条目（用于逐条进度）；越界返回 None。"""
    items = task.get("items") or []
    return items[idx] if 0 <= idx < len(items) else None


def _mc_copy_file_progress(src, dst, task, idx=-1, delete_src=False, key=None):
    """复制单个文件，按字节实时上报进度（同时更新所属顶层条目与详情行）。"""
    try:
        size = os.path.getsize(src)
    except OSError:
        size = 0
    item = _mc_item(task, idx)
    rec = _mc_rec(task, key)
    with _MOVE_COPY_LOCK:
        base = task["done_bytes"]
        item_base = item["done_bytes"] if item else 0
        task["current"] = os.path.basename(src)
        if item:
            item["current"] = os.path.basename(src)
        if rec:
            rec["status"] = "running"
    copied = 0
    ok = True
    try:
        with open(src, "rb") as fsrc, open(dst, "wb") as fdst:
            while True:
                task_checkpoint(task, _MOVE_COPY_LOCK)      # 暂停 / 停止检查点
                chunk = fsrc.read(256 * 1024)
                if not chunk:
                    break
                fdst.write(chunk)
                copied += len(chunk)
                with _MOVE_COPY_LOCK:
                    task["done_bytes"] = base + copied
                    if item:
                        item["done_bytes"] = item_base + copied
                    if rec:
                        rec["done"] = copied
        try:
            shutil.copystat(src, dst)
        except OSError:
            pass
    except TaskCanceled:
        # 停止：删掉写了一半的目标文件，源文件保持原样
        try:
            os.remove(dst)
        except OSError:
            pass
        raise
    except Exception:
        ok = False
    with _MOVE_COPY_LOCK:
        task["done_files"] += 1
        task["done_bytes"] = base + size
        if item:
            item["done_files"] += 1
            item["done_bytes"] = item_base + size
        if rec:
            rec["done"] = size if ok else copied
            rec["status"] = "done" if ok else "error"
            if not ok:
                rec["error"] = "复制失败"
    if delete_src and ok:
        try:
            os.remove(src)
        except OSError:
            pass


def _mc_copy_tree_progress(src, dst, task, idx=-1, delete_src=False, base_name=None):
    """递归复制目录，逐文件上报进度（可选复制完删除源文件，用于跨盘移动）。"""
    os.makedirs(dst, exist_ok=True)
    base = base_name or os.path.basename(src)
    try:
        for root, _dirs, files in os.walk(src, onerror=lambda e: None):
            rel_dir = os.path.relpath(root, src)
            target_dir = dst if rel_dir == "." else os.path.join(dst, rel_dir)
            os.makedirs(target_dir, exist_ok=True)
            for fn in files:
                task_checkpoint(task, _MOVE_COPY_LOCK)      # 暂停 / 停止检查点
                fp = os.path.join(root, fn)
                rel = os.path.relpath(fp, src).replace(os.sep, "/")
                _mc_copy_file_progress(fp, os.path.join(target_dir, fn), task, idx, delete_src,
                                       key=base + "|" + rel)
        if delete_src:
            shutil.rmtree(src, ignore_errors=True)
        else:
            try:
                shutil.copystat(src, dst)
            except OSError:
                pass
    except TaskCanceled:
        # 停止：清掉本次复制出的半成品目录（源目录未删除）
        shutil.rmtree(dst, ignore_errors=True)
        raise


def _mc_worker(task_id, mode, paths, dest_dir):
    task = _MOVE_COPY_TASKS.get(task_id)
    if not task:
        return
    errors = []

    def _item_set(idx, **kw):
        with _MOVE_COPY_LOCK:
            it = _mc_item(task, idx)
            if it:
                it.update(kw)

    def _bump(idx, files, bytes_):
        with _MOVE_COPY_LOCK:
            task["done_files"] += files
            task["done_bytes"] += bytes_
            it = _mc_item(task, idx)
            if it:
                it["done_files"] += files
                it["done_bytes"] += bytes_

    try:
        for idx, src in enumerate(paths):
            task_checkpoint(task, _MOVE_COPY_LOCK)      # 暂停 / 停止检查点
            s = os.path.abspath(os.path.normpath(src))
            it = _mc_item(task, idx) or {}
            f, b = int(it.get("files") or 0), int(it.get("size") or 0)
            try:
                _guard_protected_path(s)
            except PermissionError as e:
                errors.append(f"{os.path.basename(s)}: {e}")
                _item_set(idx, status="error", error=str(e))
                continue
            dest = os.path.join(dest_dir, os.path.basename(s))
            if os.path.exists(dest):
                errors.append(f"{os.path.basename(s)}: 目标已存在")
                _item_set(idx, status="error", error="目标已存在")
                continue
            _item_set(idx, status="running")
            with _MOVE_COPY_LOCK:
                task["current"] = os.path.basename(s)
            base_name = os.path.basename(s)
            try:
                if mode == "copy":
                    if os.path.isdir(s) and not os.path.islink(s):
                        _mc_copy_tree_progress(s, dest, task, idx, base_name=base_name)
                    else:
                        _mc_copy_file_progress(s, dest, task, idx,
                                               key=base_name + "|" + base_name)
                else:
                    # 同盘 move 只是一次 rename：直接按条目大小记满进度
                    try:
                        os.rename(s, dest)
                        _bump(idx, f, b)
                        # 详情列表里属于这个条目的文件一并标成完成
                        with _MOVE_COPY_LOCK:
                            for rec in task.get("files") or []:
                                if rec.get("item") == idx and rec.get("status") != "error":
                                    rec["status"] = "done"
                                    rec["done"] = rec.get("size") or 0
                    except OSError:
                        # 跨盘：逐文件复制并删除源，顺便上报进度
                        if os.path.isdir(s) and not os.path.islink(s):
                            _mc_copy_tree_progress(s, dest, task, idx, delete_src=True,
                                                   base_name=base_name)
                        else:
                            _mc_copy_file_progress(s, dest, task, idx, delete_src=True,
                                                   key=base_name + "|" + base_name)
                _invalidate_list_cache(os.path.dirname(s))
                _invalidate_list_cache(dest_dir)
            except TaskCanceled:
                raise
            except Exception as e:
                errors.append(f"{os.path.basename(s)}: {e}")
                _item_set(idx, status="error", error=str(e))
                continue
            _item_set(idx, status="done")
        with _MOVE_COPY_LOCK:
            task["status"] = "done_with_errors" if errors else "done"
            task["errors"] = errors
            task["result"] = {"done": max(len(paths) - len(errors), 0), "errors": errors}
    except TaskCanceled:
        with _MOVE_COPY_LOCK:
            task["status"] = "canceled"
            task["paused"] = False
            task["canceled"] = True
            task["errors"] = errors
            task["result"] = {"done": 0, "errors": errors, "canceled": True}
    except Exception as e:
        with _MOVE_COPY_LOCK:
            task["status"] = "error"
            task["errors"] = errors + [str(e)]
            task["result"] = {"done": 0, "errors": errors + [str(e)]}


def _mc_start(mode):
    _log.info("POST /api/%s/start" % mode)
    data = request.get_json()
    if not data:
        return jsonify({"error": "无效请求"}), 400
    paths = data.get("paths", [])
    dest_dir = os.path.abspath(os.path.normpath(data.get("dest_dir", "")))
    if not paths:
        return jsonify({"error": "未指定文件"}), 400
    if not os.path.isdir(dest_dir):
        return jsonify({"error": "目标目录不存在"}), 400
    valid, total_files, total_bytes = [], 0, 0
    items_meta = []          # 每个顶层条目的文件数 / 总大小，供弹窗「详情」展示与逐条进度
    detail = []              # 详情列表：每个文件一行（受 _MC_DETAIL_MAX 限制）
    budget = _MC_DETAIL_MAX
    for rel in paths:
        p = os.path.abspath(os.path.normpath(rel))
        if not os.path.exists(p):
            continue
        try:
            _guard_protected_path(p)
        except PermissionError:
            return jsonify({"error": f"禁止对服务运行目录及其上级目录执行{mode == 'move' and '移动' or '复制'}: {rel}"}), 403
        is_dir = os.path.isdir(p)
        base_name = os.path.basename(p.rstrip(os.sep)) or p
        f, b, names = _mc_scan_tree(p, budget)
        budget = max(0, budget - len(names))
        total_files += f
        total_bytes += b
        valid.append(p)
        idx = len(items_meta)
        items_meta.append({"name": base_name, "files": f, "size": b,
                           "done_files": 0, "done_bytes": 0,
                           "status": "pending", "current": "", "error": ""})
        for nm, sz in names:
            detail.append({
                "key": base_name + "|" + nm, "item": idx,
                "name": (base_name + "/" + nm) if is_dir else base_name,
                "size": sz, "done": 0, "status": "pending", "error": "",
            })
    if not valid:
        return jsonify({"error": "没有可处理的文件"}), 400
    task_id = uuid.uuid4().hex[:16]
    task = {"status": "running", "total_files": total_files, "total_bytes": total_bytes,
            "done_files": 0, "done_bytes": 0, "current": "", "errors": [],
            "items": items_meta, "files": detail, "detail_total": total_files,
            "_file_map": {r["key"]: r for r in detail},
            "started_at": time.time()}
    with _MOVE_COPY_LOCK:
        now = time.time()
        for k in [k for k, v in _MOVE_COPY_TASKS.items() if now - v.get("started_at", 0) > 1800]:
            _MOVE_COPY_TASKS.pop(k, None)
        _MOVE_COPY_TASKS[task_id] = task
    threading.Thread(target=_mc_worker, args=(task_id, mode, valid, dest_dir), daemon=True).start()
    return jsonify({"success": True, "task_id": task_id, "total_files": total_files, "total_bytes": total_bytes})


def _mc_progress():
    task_id = request.args.get("task_id", "")
    with _MOVE_COPY_LOCK:
        task = _MOVE_COPY_TASKS.get(task_id)
        if not task:
            return jsonify({"error": "任务不存在或已过期"}), 404
        snap = dict(task)
        # 详情列表在这里复制一份，避免序列化时正被 worker 改写
        files_snap = [dict(f) for f in (task.get("files") or [])]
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
    errors = snap.get("errors") or []
    items = [{
        "name": it.get("name", ""), "files": it.get("files", 0), "size": it.get("size", 0),
        "done_files": it.get("done_files", 0), "done_bytes": it.get("done_bytes", 0),
        "status": it.get("status", "pending"), "current": it.get("current", ""),
        "error": it.get("error", ""),
    } for it in (snap.get("items") or [])]
    files = [{
        "name": f.get("name", ""), "size": f.get("size", 0), "done": f.get("done", 0),
        "status": f.get("status", "pending"), "error": f.get("error", ""),
    } for f in files_snap]
    return jsonify({
        "status": snap["status"], "current": snap.get("current", ""),
        "done_files": done_files, "total_files": total_files,
        "done_bytes": done_bytes, "total_bytes": total_bytes,
        "percent": round(percent, 1), "paused": bool(snap.get("paused")),
        "errors": errors, "result": snap.get("result"),
        "items": items,
        "files": files,
        "detail_total": snap.get("detail_total", total_files),
    })


@bp.route("/api/move/start", methods=["POST"])
def api_move_start():
    return _mc_start("move")


@bp.route("/api/copy/start", methods=["POST"])
def api_copy_start():
    return _mc_start("copy")


@bp.route("/api/move/progress")
def api_move_progress():
    return _mc_progress()


@bp.route("/api/copy/progress")
def api_copy_progress():
    return _mc_progress()


def _guard_protected_path(p):
    """拒绝把服务进程 CWD（项目根）或其祖先目录作为破坏性操作的目标。

    防御场景：前端/参数异常导致路径为空时，os.path.abspath("") 会解析成
    CWD，若不拦截，重命名/移动/删除会把整个项目目录改名、搬走或删掉。
    """
    p = os.path.normpath(os.path.abspath(p))
    cwd = os.path.normpath(os.getcwd())
    if p == cwd or cwd.startswith(p + os.sep):
        raise PermissionError("禁止对服务运行目录及其上级目录执行此操作")





@bp.route("/api/files/create", methods=["POST"])
def api_files_create():
    _log.info("POST /api/files/create")
    data = request.get_json()
    if not data:
        return jsonify({"error": "无效请求"}), 400
    path = data.get("path", "").strip()
    name = data.get("name", "").strip()
    is_dir = data.get("is_dir", False)
    if not name:
        return jsonify({"error": "名称不能为空"}), 400
    forbidden = ['<', '>', ':', '"', '|', '?', '*']
    for ch in forbidden:
        if ch in name:
            return jsonify({"error": f"名称不能包含 {ch}"}), 400
    if os.path.sep in name:
        return jsonify({"error": "名称不能包含路径分隔符"}), 400

    target_dir = safe_path(path)
    if not os.path.isdir(target_dir):
        return jsonify({"error": f"目录不存在: {target_dir}"}), 400
    full_path = os.path.abspath(os.path.normpath(os.path.join(target_dir, name)))
    if os.path.exists(full_path):
        return jsonify({"error": f"已存在: {name}"}), 400

    try:
        if is_dir:
            os.makedirs(full_path, exist_ok=True)
        else:
            with open(full_path, 'w', encoding='utf-8') as f:
                pass  # 创建空文件
        _invalidate_list_cache(target_dir)
        _invalidate_dir_size(target_dir)
        return jsonify({"success": True, "path": full_path, "name": name, "is_dir": is_dir})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


def _backup_preshare(full_path, new_content):
    """保存「参与过协作的文件」前，把「共享前版本」备份到 data/collab_backups/。

    文件名形如 test_cron.py.20260101-120000.preshare.bak（时间戳=那次共享的起始时间），
    同一次共享只留一份；返回备份路径，无需备份时返回空串。
    """
    snap = preshare_for(full_path)
    if not snap:
        return ""
    text = snap.get("text")
    if not text or text == new_content:      # 没共享过 / 内容没变：不必备份
        return ""
    ts = datetime.fromtimestamp(snap.get("created") or time.time()).strftime("%Y%m%d-%H%M%S")
    bak = os.path.join(COLLAB_BACKUP_DIR,
                       "%s.%s.preshare.bak" % (os.path.basename(full_path), ts))
    if os.path.exists(bak):
        return bak                           # 这一次共享已经备份过了
    os.makedirs(COLLAB_BACKUP_DIR, exist_ok=True)
    with open(bak, "w", encoding="utf-8") as f:
        f.write(text)
    _log.info("保存协作文件：已备份共享前版本 -> %s", bak)
    return bak


@bp.route("/api/files/save", methods=["POST"])
def api_files_save():
    _log.info("POST /api/files/save")
    data = request.get_json()
    if not data:
        return jsonify({"error": "无效请求"}), 400
    path = data.get("path", "").strip()
    content = data.get("content", "")
    if not path:
        return jsonify({"error": "未指定路径"}), 400

    full_path = os.path.abspath(os.path.normpath(path))
    parent_dir = os.path.dirname(full_path)

    # 保护自身
    script_path = os.path.abspath(__file__)
    if full_path == script_path:
        return jsonify({"error": "不能修改脚本自身"}), 400

    try:
        # 确保父目录存在
        if parent_dir and not os.path.isdir(parent_dir):
            os.makedirs(parent_dir, exist_ok=True)
        # 确保不是目录
        if os.path.isdir(full_path):
            return jsonify({"error": "不能写入目录"}), 400
        # 参与过协作的文件：覆盖前先把「共享前版本」备份到文件旁边（失败不影响保存）
        try:
            backup = _backup_preshare(full_path, content)
        except Exception as e:
            backup = ""
            _log.info("共享前版本备份失败（忽略）：%s", e)
        # 通用版本历史：覆盖前给旧内容留一份快照（内容未变/过大自动跳过，失败不影响保存）
        try:
            from ...services.common import file_versions
            file_versions.auto_snapshot(full_path, user=(session.get("username") or ""))
        except Exception as e:
            _log.info("版本快照失败（忽略）：%s", e)
        with open(full_path, 'w', encoding='utf-8') as f:
            f.write(content)
        _invalidate_list_cache(parent_dir)
        _invalidate_dir_size(parent_dir)
        return jsonify({"success": True, "path": full_path,
                        "size": os.path.getsize(full_path), "backup": backup})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


# ---------- 拖拽上传：把本地文件 / 文件夹放进项目目录（带基础检查） ----------
# 单文件上限 25MB（全局 MAX_CONTENT_LENGTH=32MB 请求体上限之内，留出表单开销）
UPLOAD_MAX_SIZE = 25 * 1024 * 1024
_UPLOAD_NAME_FORBIDDEN = ("<", ">", ":", '"', "|", "?", "*", "\\", "/")


def _upload_rel_parts(rel):
    """把前端给来的相对路径拆成安全分段；含 .. / 非法字符 / 盘符等一律返回 None。"""
    rel = (rel or "").replace("\\", "/").strip().strip("/")
    if not rel:
        return None
    parts = [p for p in rel.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        return None
    for seg in parts:
        if any(ch in seg for ch in _UPLOAD_NAME_FORBIDDEN):
            return None
    return parts


def _upload_make_dirs(target_dir, rel):
    """按相对路径建目录（拖入的空文件夹也要落地），返回创建出的相对路径。"""
    parts = _upload_rel_parts(rel)
    if not parts:
        return None
    full = os.path.join(target_dir, *parts)
    # 双保险：解析后必须仍在目标目录内（防 ../ 与符号链接）
    if not os.path.abspath(full).startswith(os.path.abspath(target_dir) + os.sep):
        return None
    os.makedirs(full, exist_ok=True)
    return "/".join(parts)


def _upload_unique_path(target_dir, parts):
    """在 target_dir 下解析 parts；同名文件自动追加 -1 / -2 序号，返回 (绝对路径, 相对路径)。"""
    name = parts[-1]
    base, ext = os.path.splitext(name)
    final, i = list(parts), 1
    while True:
        full = os.path.join(target_dir, *final)
        if not os.path.exists(full):
            return full, "/".join(final)
        final[-1] = "%s-%d%s" % (base, i, ext)
        i += 1


@bp.route("/api/files/upload", methods=["POST"])
def api_files_upload():
    _log.info("POST /api/files/upload")
    target_dir = safe_path(request.form.get("dir", ""))
    if not os.path.isdir(target_dir):
        return jsonify({"error": "目标目录不存在"}), 400
    files = request.files.getlist("files")
    # keep_structure=1：拖入的是文件夹，按 paths 里的相对路径保留目录层级（IDE 的普通上传不带此参数，行为不变）
    keep = request.form.get("keep_structure") == "1"
    dirs = request.form.getlist("dirs") if keep else []
    if not files and not dirs:
        return jsonify({"error": "没有收到文件"}), 400
    uploaded, skipped = [], []
    for d in dirs:
        try:
            if _upload_make_dirs(target_dir, d) is None:
                skipped.append({"name": d, "reason": "目录名非法"})
        except Exception as e:
            skipped.append({"name": d, "reason": str(e)})
    rel_paths = request.form.getlist("paths")
    for idx, fs in enumerate(files):
        raw_name = fs.filename or ""
        rel = rel_paths[idx] if idx < len(rel_paths) else ""
        parts = _upload_rel_parts(rel) if (keep and rel) else None
        if not parts:
            # 回退：只取文件名本身，统一落到一层
            name = os.path.basename(raw_name.replace("\\", "/")).strip()
            if not name or name in (".", ".."):
                skipped.append({"name": raw_name or "?", "reason": "无效文件名"})
                continue
            if any(ch in name for ch in _UPLOAD_NAME_FORBIDDEN):
                skipped.append({"name": name, "reason": "文件名包含非法字符"})
                continue
            parts = [name]
        shown = "/".join(parts)
        try:
            data = fs.read()
        except Exception as e:
            skipped.append({"name": shown, "reason": "读取失败: %s" % e})
            continue
        if len(data) > UPLOAD_MAX_SIZE:
            skipped.append({"name": shown, "reason": "超过 25MB 大小限制"})
            continue
        # 0 字节文件是合法的：照常落盘（原来这里直接跳过，拖入空文件永远传不上去）
        try:
            full, shown = _upload_unique_path(target_dir, parts)
            parent = os.path.dirname(full)
            if parent and not os.path.isdir(parent):
                os.makedirs(parent, exist_ok=True)
            with open(full, "wb") as f:
                f.write(data)
        except Exception as e:
            skipped.append({"name": shown, "reason": str(e)})
            continue
        uploaded.append(shown)
    _invalidate_list_cache(target_dir)
    _invalidate_dir_size(target_dir)
    return jsonify({"success": True, "dir": target_dir,
                    "uploaded": uploaded, "skipped": skipped})


# ---------- 断点续传（分片上传） ----------
# 大文件按固定大小切片，每片独立请求；服务端按 fid 把分片落到临时目录。
# 上传前先查「已接收分片」，只传缺失的；全部到位后再 merge 成最终文件。
# 中途失败 / 刷新页面后重新「开始上传」，都从断点继续，已传分片不重传。
_UPLOAD_TMP = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))), ".upload_tmp")
_UPLOAD_TMP_CLEANED = 0


def _upload_fid(rel, size, mtime):
    """用 (相对路径 + 大小 + 修改时间) 算一个安全的临时目录名，避免路径穿越。"""
    raw = "%s\x00%s\x00%s" % (rel, size, mtime)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


def _maybe_clean_upload_tmp():
    """偶发清理超过 3 天还没合并的孤儿临时目录（续传窗口期内保留，跨重启仍可用）。"""
    global _UPLOAD_TMP_CLEANED
    _UPLOAD_TMP_CLEANED += 1
    if _UPLOAD_TMP_CLEANED % 50 != 0:
        return
    try:
        now = time.time()
        for name in os.listdir(_UPLOAD_TMP):
            p = os.path.join(_UPLOAD_TMP, name)
            if os.path.isdir(p) and now - os.path.getmtime(p) > 3 * 86400:
                shutil.rmtree(p, ignore_errors=True)
    except Exception:
        pass


def _upload_dest_parts(rel, keep):
    """把前端传来的相对路径解析为落地路径片段；非法返回 None。
    keep=True 保留目录层级，否则只取 basename（与一次性上传口径一致）。"""
    if keep:
        parts = _upload_rel_parts(rel)
        if parts:
            return parts
    name = os.path.basename((rel or "").replace("\\", "/")).strip()
    if not name or name in (".", ".."):
        return None
    if any(ch in name for ch in _UPLOAD_NAME_FORBIDDEN):
        return None
    return [name]


@bp.route("/api/files/upload_check", methods=["POST"])
def api_files_upload_check():
    """上传前的同名检测：返回目标目录里已经存在的（会造成覆盖的）文件。"""
    target_dir = safe_path(request.form.get("dir", ""))
    if not os.path.isdir(target_dir):
        return jsonify({"error": "目标目录不存在"}), 400
    keep = request.form.get("keep_structure") == "1"
    try:
        rels = json.loads(request.form.get("rels") or "[]")
    except Exception:
        rels = []
    conflicts = []
    for rel in rels:
        parts = _upload_dest_parts(rel, keep)
        if not parts:
            continue
        full = os.path.join(target_dir, *parts)
        try:
            if not os.path.exists(full) and not os.path.islink(full):
                continue
            conflicts.append({
                "rel": rel,                        # 原样回传，便于前端匹配队列项
                "path": "/".join(parts),           # 实际落地相对路径（展示用）
                "online_size": os.path.getsize(full) if os.path.isfile(full) else 0,
                "is_dir": os.path.isdir(full),
            })
        except OSError:
            continue
    return jsonify({"success": True, "conflicts": conflicts})


@bp.route("/api/files/upload_status", methods=["POST"])
def api_files_upload_status():
    rel = request.form.get("rel", "")
    size = request.form.get("size", "0")
    mtime = request.form.get("mtime", "0")
    fid = _upload_fid(rel, size, mtime)
    tmp = os.path.join(_UPLOAD_TMP, fid)
    received = []
    if os.path.isdir(tmp):
        for n in os.listdir(tmp):
            if n.isdigit():
                received.append(int(n))
    return jsonify({"success": True, "received": received})


@bp.route("/api/files/upload_chunk", methods=["POST"])
def api_files_upload_chunk():
    rel = request.form.get("rel", "")
    size = request.form.get("size", "0")
    mtime = request.form.get("mtime", "0")
    try:
        index = int(request.form.get("index", "0"))
        total = int(request.form.get("total", "1"))
    except Exception:
        return jsonify({"error": "参数错误"}), 400
    chunk = request.files.get("chunk")
    if not chunk:
        return jsonify({"error": "没有收到分片"}), 400
    if index < 0 or index >= total:
        return jsonify({"error": "分片序号越界"}), 400
    fid = _upload_fid(rel, size, mtime)
    tmp = os.path.join(_UPLOAD_TMP, fid)
    try:
        os.makedirs(tmp, exist_ok=True)
    except Exception as e:
        return jsonify({"error": "无法创建临时目录: %s" % e}), 500
    dest = os.path.join(tmp, str(index))
    if os.path.exists(dest):                       # 幂等：该分片已存在则跳过
        return jsonify({"success": True, "index": index, "dup": True})
    try:
        with open(dest, "wb") as f:
            f.write(chunk.read())
    except Exception as e:
        return jsonify({"error": "写入分片失败: %s" % e}), 500
    _maybe_clean_upload_tmp()
    return jsonify({"success": True, "index": index})


@bp.route("/api/files/upload_merge", methods=["POST"])
def api_files_upload_merge():
    rel = request.form.get("rel", "")
    size = request.form.get("size", "0")
    mtime = request.form.get("mtime", "0")
    keep = request.form.get("keep_structure") == "1"
    # overwrite=1：用户在前端确认「覆盖」后，同名文件直接覆盖，不再自动改名 -1
    overwrite = request.form.get("overwrite") == "1"
    dirs = request.form.getlist("dirs") if keep else []
    target_dir = safe_path(request.form.get("dir", ""))
    if not os.path.isdir(target_dir):
        return jsonify({"error": "目标目录不存在"}), 400
    try:
        total = int(request.form.get("total", "1"))
    except Exception:
        total = 1

    # ---- 上传记录（侧边抽屉用；写失败只记日志，不影响上传） ----
    _ip = (request.headers.get("X-Forwarded-For") or request.remote_addr or "").split(",")[0].strip()

    def _rec(ok, err="", full="", shown="", fsize=0):
        try:
            add_record(
                name=os.path.basename(full) or os.path.basename((shown or rel).replace("\\", "/")),
                rel=shown or rel,
                target_dir=target_dir,
                path=full,
                size=fsize or (int(size) if (size or "").isdigit() else 0),
                cost_ms=int(request.form.get("cost_ms") or 0),
                ok=ok, error=err,
                user=(session.get("username") or ""),
                ip=_ip,
            )
        except Exception:
            pass

    for d in dirs:                                 # 建空目录（合并前先落地，方便目录续传）
        try:
            if _upload_make_dirs(target_dir, d) is None:
                pass
        except Exception:
            pass
    fid = _upload_fid(rel, size, mtime)
    tmp = os.path.join(_UPLOAD_TMP, fid)
    parts = []
    for i in range(total):
        p = os.path.join(tmp, str(i))
        if not os.path.exists(p):
            _rec(False, "分片缺失: %d" % i)
            return jsonify({"error": "分片缺失: %d" % i, "missing": i}), 400
        parts.append(p)
    # 校验总大小（最后一片可能小于分片大小）
    if size and size != "0":
        try:
            actual = sum(os.path.getsize(p) for p in parts)
            if actual != int(size):
                _rec(False, "分片大小不符: 期望 %s 实际 %s" % (size, actual))
                return jsonify({"error": "分片大小不符: 期望 %s 实际 %s" % (size, actual)}), 400
        except Exception:
            pass
    # 解析最终路径（与一次性上传保持一致：保留目录层级 / 同名 -1）
    parts_path = _upload_dest_parts(rel, keep)
    if not parts_path:
        _rec(False, "无效文件名")
        return jsonify({"error": "无效文件名"}), 400
    try:
        if overwrite:
            full = os.path.join(target_dir, *parts_path)
            shown = "/".join(parts_path)
        else:
            full, shown = _upload_unique_path(target_dir, parts_path)
        parent = os.path.dirname(full)
        if parent and not os.path.isdir(parent):
            os.makedirs(parent, exist_ok=True)
        with open(full, "wb") as out:
            for p in parts:
                with open(p, "rb") as inp:
                    shutil.copyfileobj(inp, out)
    except Exception as e:
        _rec(False, "合并失败: %s" % e)
        return jsonify({"error": "合并失败: %s" % e}), 500
    # 清理临时分片
    shutil.rmtree(tmp, ignore_errors=True)
    _invalidate_list_cache(target_dir)
    _invalidate_dir_size(target_dir)
    try:
        _rec(True, "", full, shown, os.path.getsize(full))
    except Exception:
        pass
    return jsonify({"success": True, "uploaded": [shown], "skipped": []})


@bp.route("/api/files/upload_records", methods=["GET"])
def api_upload_records():
    """上传记录列表（文件管理侧边抽屉）。"""
    total, items = list_records(
        q=request.args.get("q", ""),
        status=request.args.get("status", ""),
        page=request.args.get("page", 1),
        page_size=request.args.get("page_size", 50),
    )
    return jsonify({"success": True, "total": total, "items": items,
                    "stats": upload_stats()})


@bp.route("/api/files/upload_records/clear", methods=["POST"])
def api_upload_records_clear():
    """清空上传记录。"""
    ok = clear_records()
    return jsonify({"success": bool(ok), "error": "" if ok else "清空失败"})


@bp.route("/api/files/upload_records/missing", methods=["POST"])
def api_upload_records_missing():
    """标记某条记录的文件是否还在原位置（前端点记录跳转后校验，找不到就标「已删除」）。"""
    data = request.get_json(silent=True) or {}
    rec_id = request.form.get("id") or data.get("id") or 0
    flag = request.form.get("missing")
    if flag is None:
        flag = data.get("missing", 1)
    try:
        missing = 1 if int(flag) else 0
    except Exception:
        missing = 1
    ok = mark_missing(rec_id, bool(missing))
    return jsonify({"success": bool(ok)})


@bp.route("/api/files/exists", methods=["GET"])
def api_files_exists():
    """快速判断某个路径是否还存在（点上传记录跳转前先校验，免的跳到空目录）。"""
    raw = (request.args.get("path") or "").strip()
    if not raw:
        return jsonify({"success": True, "exists": False, "is_dir": False})
    target = os.path.abspath(os.path.normpath(raw))
    if not os.path.exists(target):
        return jsonify({"success": True, "exists": False, "is_dir": False})
    return jsonify({"success": True, "exists": True, "is_dir": os.path.isdir(target)})


@bp.route("/api/files/upload_record_fail", methods=["POST"])
def api_upload_record_fail():
    """前端上报一条失败的上传记录（分片中断等，走不到 merge 的情况）。"""
    rel = request.form.get("rel", "")
    try:
        size = int(request.form.get("size") or 0)
    except Exception:
        size = 0
    try:
        cost_ms = int(request.form.get("cost_ms") or 0)
    except Exception:
        cost_ms = 0
    target_dir = safe_path(request.form.get("dir", ""))
    ip = (request.headers.get("X-Forwarded-For") or request.remote_addr or "").split(",")[0].strip()
    add_record(
        name=os.path.basename(rel.replace("\\", "/")),
        rel=rel, target_dir=target_dir, path="", size=size, cost_ms=cost_ms,
        ok=False, error=(request.form.get("error") or "上传失败")[:300],
        user=(session.get("username") or ""), ip=ip,
    )
    return jsonify({"success": True})


@bp.route("/api/rename", methods=["POST"])
def api_rename():
    data = request.get_json()
    if not data:
        return jsonify({"error": "无效请求"}), 400
    old_path = os.path.abspath(os.path.normpath(data.get("path", "")))
    new_name = data.get("new_name", "").strip()
    if not new_name:
        return jsonify({"error": "名称不能为空"}), 400
    forbidden = ['<', '>', ':', '"', '|', '?', '*', '\\', '/']
    for ch in forbidden:
        if ch in new_name:
            return jsonify({"error": f"名称不能包含 {ch}"}), 400
    if os.path.sep in new_name:
        return jsonify({"error": "名称不能包含路径分隔符"}), 400
    if not os.path.exists(old_path):
        return jsonify({"error": "文件不存在"}), 404
    # 安全保护：禁止重命名服务进程工作目录（CWD）及其祖先目录，
    # 防止路径解析异常时把整个项目/磁盘根目录改名
    try:
        _guard_protected_path(old_path)
    except PermissionError as e:
        return jsonify({"error": str(e)}), 403
    parent = os.path.dirname(old_path)
    new_path = os.path.join(parent, new_name)
    if os.path.exists(new_path):
        return jsonify({"error": f"目标名称 '{new_name}' 已存在"}), 400
    try:
        os.rename(old_path, new_path)
    except (OSError, PermissionError) as e:
        return jsonify({"error": f"重命名失败: {str(e)}"}), 500
    _invalidate_list_cache(parent)
    _invalidate_list_cache(os.path.dirname(new_path))
    return jsonify({"success": True, "new_path": new_path})


@bp.route("/api/move", methods=["POST"])
def api_move():
    data = request.get_json()
    if not data:
        return jsonify({"error": "无效请求"}), 400
    src = os.path.abspath(os.path.normpath(data.get("path", "")))
    dest_dir = os.path.abspath(os.path.normpath(data.get("dest_dir", "")))
    if not os.path.exists(src):
        return jsonify({"error": "源文件不存在"}), 404
    if not os.path.isdir(dest_dir):
        return jsonify({"error": "目标目录不存在"}), 400
    try:
        _guard_protected_path(src)
    except PermissionError as e:
        return jsonify({"error": str(e)}), 403
    dest = os.path.join(dest_dir, os.path.basename(src))
    if os.path.exists(dest):
        return jsonify({"error": f"目标 '{os.path.basename(src)}' 已存在"}), 400
    shutil.move(src, dest_dir)
    _invalidate_list_cache(os.path.dirname(src))
    _invalidate_list_cache(dest_dir)
    return jsonify({"success": True})


@bp.route("/api/copy", methods=["POST"])
def api_copy():
    data = request.get_json()
    if not data:
        return jsonify({"error": "无效请求"}), 400
    src = os.path.abspath(os.path.normpath(data.get("path", "")))
    dest_dir = os.path.abspath(os.path.normpath(data.get("dest_dir", "")))
    if not os.path.exists(src):
        return jsonify({"error": "源文件不存在"}), 404
    if not os.path.isdir(dest_dir):
        return jsonify({"error": "目标目录不存在"}), 400
    dest = os.path.join(dest_dir, os.path.basename(src))
    if os.path.exists(dest):
        return jsonify({"error": f"目标 '{os.path.basename(src)}' 已存在"}), 400
    if os.path.isdir(src):
        shutil.copytree(src, dest)
    else:
        shutil.copy2(src, dest)
    _invalidate_list_cache(dest_dir)
    return jsonify({"success": True})


@bp.route("/api/new-folder", methods=["POST"])
def api_new_folder():
    data = request.get_json()
    if not data:
        return jsonify({"error": "无效请求"}), 400
    parent = os.path.abspath(os.path.normpath(data.get("parent", "")))
    name = data.get("name", "").strip()
    if not name:
        return jsonify({"error": "名称不能为空"}), 400
    if not os.path.isdir(parent):
        return jsonify({"error": "父目录不存在"}), 400
    new_dir = os.path.join(parent, name)
    if os.path.exists(new_dir):
        return jsonify({"error": f"'{name}' 已存在"}), 400
    os.makedirs(new_dir, exist_ok=True)
    _invalidate_list_cache(parent)
    return jsonify({"success": True})


_PROP_TEXT_EXTS = {
    "txt", "md", "log", "json", "xml", "yml", "yaml", "csv", "ini", "conf", "toml",
    "py", "js", "ts", "css", "html", "sh", "java", "c", "cpp", "h", "go", "rs",
    "php", "rb", "sql", "m3u", "m3u8", "srt", "vtt", "gitignore",
}
_PROP_IMG_EXTS = {
    "jpg", "jpeg", "png", "gif", "webp", "bmp", "ico", "tiff", "tif", "svg", "avif",
}
_PROP_HASH_MAX = 8 * 1024 * 1024        # 超过这个大小不计算 MD5（避免打开信息面板卡住）
_PROP_TEXT_MAX = 2 * 1024 * 1024        # 超过这个大小不统计行数


def _prop_time(ts):
    """时间戳 → 本地时间字符串（异常值返回 -）。"""
    try:
        return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")
    except (OSError, ValueError, OverflowError, TypeError):
        return "-"


def _prop_birth_ts(st):
    """真·创建时间戳：macOS / BSD 有 st_birthtime，Windows 的 st_ctime 就是创建时间；
    Linux 的 st_ctime 是 inode 状态变更时间（chmod / 重命名都会刷新），拿不到创建时间 → None。"""
    bt = getattr(st, "st_birthtime", None)
    if bt:
        return bt
    return st.st_ctime if os.name == "nt" else None


def _prop_change_ts(st):
    """状态变更时间：Linux / macOS 的 st_ctime；Windows 上它等于创建时间，不重复给出。"""
    return None if os.name == "nt" else st.st_ctime


def _prop_owner_group(st):
    """所有者 / 所属组名字，取不到就退回数字 ID。"""
    owner, group = str(st.st_uid), str(st.st_gid)
    try:
        import pwd
        owner = pwd.getpwuid(st.st_uid).pw_name
    except Exception:
        pass
    try:
        import grp
        group = grp.getgrgid(st.st_gid).gr_name
    except Exception:
        pass
    return owner, group


def _prop_common(target_path, st):
    """文件与文件夹共用的基础信息（权限 / 归属 / 时间 / inode 等）。"""
    owner, group = _prop_owner_group(st)
    try:
        mode_str = statmod.filemode(st.st_mode)
    except Exception:
        mode_str = "-"
    parent = os.path.dirname(target_path)
    birth_ts = _prop_birth_ts(st)
    change_ts = _prop_change_ts(st)
    return {
        "name": os.path.basename(target_path) or target_path,
        "path": target_path,
        "parent": parent,
        "parent_name": os.path.basename(parent) or parent,
        # 三种时间分开给，别再把 ctime（状态变更）当成创建时间：
        # modified=mtime 内容修改 / ctime=状态变更 / created=真创建时间（系统不提供时为空）
        "created": _prop_time(birth_ts) if birth_ts else "",
        "ctime": _prop_time(change_ts) if change_ts else "",
        "modified": _prop_time(st.st_mtime),
        "accessed": _prop_time(st.st_atime),
        "permissions": oct(st.st_mode)[-3:],
        "mode_str": mode_str,
        "owner": owner,
        "group": group,
        "uid": st.st_uid,
        "gid": st.st_gid,
        "inode": getattr(st, "st_ino", 0),
        "links": getattr(st, "st_nlink", 0),
        # 实际占用磁盘空间（稀疏文件 / 小文件对齐后与逻辑大小不同）
        "disk_size": getattr(st, "st_blocks", 0) * 512,
        "disk_size_str": _human_size(getattr(st, "st_blocks", 0) * 512),
        "is_symlink": os.path.islink(target_path),
        "link_target": os.readlink(target_path) if os.path.islink(target_path) else "",
    }


def _prop_file_extras(target_path, ext, size):
    """文件专属的补充信息：图片宽高 / 文本行数 / 小文件 MD5。"""
    extra = {}
    if ext in _PROP_IMG_EXTS:
        try:
            from PIL import Image
            with Image.open(target_path) as im:
                extra["image"] = {"width": im.width, "height": im.height, "mode": im.mode}
        except Exception:
            pass
    if ext in _PROP_TEXT_EXTS and 0 < size <= _PROP_TEXT_MAX:
        try:
            lines = 0
            chars = 0
            with open(target_path, "rb") as f:
                for chunk in iter(lambda: f.read(256 * 1024), b""):
                    lines += chunk.count(b"\n")
                    chars += len(chunk)
            extra["text"] = {"lines": lines + (0 if chars == 0 else 1), "chars": chars}
        except OSError:
            pass
    if 0 < size <= _PROP_HASH_MAX:
        try:
            h = hashlib.md5()
            with open(target_path, "rb") as f:
                for chunk in iter(lambda: f.read(512 * 1024), b""):
                    h.update(chunk)
            extra["md5"] = h.hexdigest()
        except OSError:
            pass
    return extra


@bp.route("/api/properties")
def api_properties():
    rel_path = request.args.get("path", "")
    target_path = os.path.abspath(os.path.normpath(rel_path))
    if not os.path.exists(target_path):
        return jsonify({"error": "路径不存在"}), 404
    st = os.stat(target_path)
    ext = os.path.splitext(target_path)[1].lower().lstrip(".")
    mime_type, _enc = mimetypes.guess_type(target_path)
    is_dir = os.path.isdir(target_path)
    info = _prop_common(target_path, st)

    if is_dir:
        if request.args.get("light"):
            # 轻量模式：不做目录大小统计，用于存在性/基本信息的快速探测
            return jsonify({
                "name": info["name"],
                "path": info["path"],
                "parent": info["parent"],
                "is_dir": True,
            })
        dir_info = _get_dir_info(target_path)
        info.update({
            "size": dir_info["size"],
            "size_str": _human_size(dir_info["size"]),
            "total_files": dir_info["total_files"],
            "total_dirs": dir_info["total_dirs"],
            "sub_dirs": dir_info["sub_dirs"],
            "sub_files": dir_info["sub_files"],
            "is_dir": True,
            "mime_type": "folder",
            # 目录内最新一次改动 / 最大的文件
            "newest": dir_info.get("newest", ""),
            "largest": dir_info.get("largest", ""),
            "largest_size_str": _human_size(dir_info.get("largest_size", 0)),
            "hidden": dir_info.get("hidden", 0),
            "ext": "",
        })
        return jsonify(info)

    info.update({
        "size": st.st_size,
        "size_str": _human_size(st.st_size),
        "ext": ext,
        "is_dir": False,
        "mime_type": mime_type or "unknown",
        "extras": _prop_file_extras(target_path, ext, st.st_size),
    })
    return jsonify(info)


def _get_dir_info(dir_path):
    """获取目录信息：总大小、递归文件数、递归目录数、直接子目录数、直接文件数、
    最新改动时间、最大文件、隐藏条目数。"""
    total_size = 0
    total_files = 0
    total_dirs = 0
    sub_dirs = 0
    sub_files = 0
    hidden = 0
    newest_ts = 0
    newest_path = ""
    largest_size = 0
    largest_path = ""
    try:
        for root, dirs, files in os.walk(dir_path):
            # 跳过 proc/sysfs/tmpfs 等伪文件系统，别把 /proc/kcore 的 128TB 算进总和
            dirs[:] = [d for d in dirs if not _in_pseudo_fs(os.path.join(root, d))]
            for f in files:
                fp = os.path.join(root, f)
                try:
                    fst = os.stat(fp)
                    total_size += fst.st_size
                    total_files += 1
                    if fst.st_mtime > newest_ts:
                        newest_ts = fst.st_mtime
                        newest_path = os.path.relpath(fp, dir_path)
                    if fst.st_size > largest_size:
                        largest_size = fst.st_size
                        largest_path = os.path.relpath(fp, dir_path)
                except (OSError, PermissionError):
                    pass
            for d in dirs:
                total_dirs += 1
                dp = os.path.join(root, d)
                try:
                    dm = os.stat(dp).st_mtime
                    if dm > newest_ts:
                        newest_ts = dm
                        newest_path = os.path.relpath(dp, dir_path) + "/"
                except (OSError, PermissionError):
                    pass
            # 直接子项
            if root == dir_path:
                sub_dirs = len([d for d in dirs if not d.startswith('.')])
                sub_files = len(files)
                hidden = len([x for x in (dirs + files) if x.startswith('.')])
    except (OSError, PermissionError):
        pass
    return {
        "size": total_size,
        "total_files": total_files,
        "total_dirs": total_dirs,
        "sub_dirs": sub_dirs,
        "sub_files": sub_files,
        "hidden": hidden,
        "newest": newest_path,
        "largest": largest_path,
        "largest_size": largest_size,
    }
