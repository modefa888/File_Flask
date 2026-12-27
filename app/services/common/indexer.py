"""全盘索引引擎：SQLite 索引、构建/扫描、检索、详情统计。"""
import os
import sys
import glob
import json
import sqlite3
import stat
import time
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

from ...config import _INDEX_DB_FILE, _INDEX_DB_NEW
from ...log import get_logger
from .db import (
    _get_index_conn, _init_index_db, _init_bulk_index_db,
    _create_index_files_indexes, _index_has_data,
    _index_db_exists, _bump_index_db_generation,
)
from .filecore import (
    format_size, get_file_info, _DIR_SIZE_CACHE, _INDEX_SIZE_CACHE, _in_pseudo_fs,
)


_log = get_logger()

# 索引全局状态
_INDEX_META = {
    "total_files": 0, "total_dirs": 0, "total_size": 0,
    "last_scan": None, "status": "idle", "progress": 0, "status_detail": "",
    "scanned_files": 0,   # 本轮扫描实时已扫描文件数
    "scanned_dirs": 0,    # 本轮扫描实时已扫描目录数
    "scanned_size": 0,    # 本轮扫描实时累计文件大小
}
_INDEX_LOCK = threading.Lock()
_SCAN_EVENT = threading.Event()          # 触发重新扫描的信号
_CANCEL_EVENT = threading.Event()        # 取消当前扫描的信号（与触发信号分开，避免被调度器清掉）
_INDEX_BUILD_LOCK = threading.Lock()
_SCHEDULER_STARTED = False               # 调度线程幂等守卫（create_app 可能被重复调用）
_INDEX_CREATING = threading.Event()      # 正在为临时库建索引：此阶段暂停「扫描中统计」的后台读库

# 全盘搜索运行态
_SEARCH_RESULTS = {}
_SEARCH_LOCK = threading.Lock()

# 索引详情统计缓存
_INDEX_DETAIL_MEMORY_CACHE = {}
_INDEX_DETAIL_CACHE_LOCK = threading.Lock()
_INDEX_DETAIL_CACHE_EXPIRY = 600         # 10 分钟过期

# 扫描期间实时详情缓存（从临时库聚合开销大，节流 20 秒一次）
_INDEX_SCANNING_DETAIL = {"time": 0.0, "data": None}
_INDEX_SCANNING_DETAIL_LOCK = threading.Lock()

# 可视化图表统计缓存（扫描中 20 秒 / 空闲 120 秒）
_INDEX_CHART_CACHE = {"time": 0.0, "data": None}
_INDEX_CHART_LOCK = threading.Lock()

# 媒体集合查询结果缓存：面板反复打开 / 切分类 / 翻页都是同样查询，
# 3.8GB 索引库上每次 COUNT + ORDER BY 代价高，这里用短 TTL 挡住重复查询。
_MEDIA_COLLECTION_CACHE = {}
_MEDIA_COLLECTION_LOCK = threading.Lock()
_MEDIA_COLLECTION_EXPIRY = 30
_MEDIA_COLLECTION_MAX = 64





def _load_index_meta():
    """从已有索引 DB 加载元信息"""
    conn = _get_index_conn()
    try:
        rows = conn.execute("SELECT key, value FROM index_meta").fetchall()
        meta = dict(rows)
        _INDEX_META["total_files"] = int(meta.get("total_files", 0))
        _INDEX_META["total_dirs"] = int(meta.get("total_dirs", 0))
        _INDEX_META["total_size"] = int(meta.get("total_size", 0))
        cleared = not _index_db_exists()
        _INDEX_META["last_scan"] = "已清空（待重建）" if cleared else meta.get("last_scan", "从未扫描")
        _INDEX_META["status"] = "cleared" if cleared else "idle"
        _INDEX_META["progress"] = 0 if cleared else 100
        _INDEX_META["scanned_files"] = 0
        _INDEX_META["scanned_dirs"] = 0
        _INDEX_META["scanned_size"] = 0
        has_data = _INDEX_META["total_files"] > 0
        conn.close()
        return has_data
    except Exception:
        conn.close()
        return False


# ---- 扫描调优参数 -----------------------------------------------------------
_SCAN_WORKERS = 8            # 并发扫目录的线程数：stat 是 I/O 等待，多线程可以重叠
_SCAN_DIR_BATCH = 512        # 每批提交多少个目录给线程池
_SCAN_ROW_BATCH = 20000      # 攒够多少行写一次库（临时库 synchronous=OFF，提交很快）
_VIRT_FS_PREFIXES = ("/proc", "/sys", "/dev", "/run", "/snap", "/boot", "/dev/shm")
_MAX_FILE_SIZE = 256 * 1024 * 1024 * 1024     # 超过 256GB 视为虚拟文件


def _is_virtual_path(p):
    return any(p == v or p.startswith(v + "/") for v in _VIRT_FS_PREFIXES)


def _scan_one_dir(dirpath, stop_event):
    """扫描单个目录，返回 (子目录列表, 待入库行列表, 错误数)。

    用 os.scandir + DirEntry.stat()：每个条目只 stat 一次。
    旧实现用 os.walk，随后又对每个文件 os.stat，在 FUSE/NTFS 上等于双倍元数据往返。
    """
    dirs, rows, errors = [], [], 0
    if stop_event.is_set():
        return dirs, rows, errors
    try:
        with os.scandir(dirpath) as it:
            for e in it:
                if stop_event.is_set():
                    break
                name = e.name
                try:
                    st = e.stat(follow_symlinks=False)
                except OSError:
                    errors += 1
                    continue
                is_link = stat.S_ISLNK(st.st_mode)
                if is_link:
                    # 符号链接文件：跟到目标取真实大小 / 时间（与旧实现 os.stat 一致）
                    try:
                        st = e.stat(follow_symlinks=True)
                    except OSError:
                        errors += 1
                        continue
                p = os.path.normpath(e.path).replace("\\", "/")
                parent = os.path.dirname(p)
                if stat.S_ISDIR(st.st_mode):
                    # 目录符号链接不跟随：否则 /bin -> /usr/bin 这类会重复统计，
                    # 甚至形成环路（os.walk 默认也不跟随，保持一致）
                    if is_link:
                        continue
                    # 跳过隐藏目录与伪文件系统（与旧逻辑一致；隐藏文件仍然入库）
                    if name.startswith(".") or _in_pseudo_fs(e.path) or _is_virtual_path(p):
                        continue
                    dirs.append(e.path)
                    rows.append((p, name, "", 0, st.st_mtime, 1, parent))
                elif stat.S_ISREG(st.st_mode):
                    if st.st_size > _MAX_FILE_SIZE:
                        continue
                    ext = os.path.splitext(name)[1].lower().lstrip(".")
                    rows.append((p, name, ext, st.st_size, st.st_mtime, 0, parent))
    except OSError:
        errors += 1
    except Exception:
        errors += 1
    return dirs, rows, errors


def _scan_root(root, stop_event, conn, max_results=2000000):
    """并发遍历根目录，批量写入索引。返回 (count, err)。

    进度写入 _INDEX_META["progress"]（0-90 段，扫描阶段），由 _build_index 追加 90-100。
    并发 + 批量提交：600 万级目录树在 FUSE/NTFS 上原本要几十分钟，主要耗在逐个
    stat 的等待和逐行维护索引；这里一次 stat 拿全信息、8 线程重叠 I/O、2 万行一次提交。
    """
    insert_sql = ("INSERT OR REPLACE INTO index_files "
                  "(abs_path, name, ext, size, mtime, is_dir, parent_dir) "
                  "VALUES (?, ?, ?, ?, ?, ?, ?)")
    count = 0          # 总项数（含目录），用于进度
    file_count = 0     # 已扫描文件数
    dir_count = 0      # 已扫描目录数
    size_sum = 0       # 已扫描文件总大小
    errors = 0
    rows_buf = []

    def _flush():
        if not rows_buf:
            return
        conn.executemany(insert_sql, rows_buf)
        rows_buf.clear()
        conn.commit()
        # 每 50K 项 ≈ 1% 进度；约 5M 项时到 90%（典型全盘最大）
        _INDEX_META["progress"] = min(90, count // 50000)
        _INDEX_META["scanned_files"] = file_count
        _INDEX_META["scanned_dirs"] = dir_count
        _INDEX_META["scanned_size"] = size_sum

    try:
        conn.execute("BEGIN")
        root_norm = os.path.normpath(root).replace("\\", "/")
        try:
            st = os.stat(root)
            rows_buf.append((root_norm, os.path.basename(root_norm) or root_norm,
                             "", 0, st.st_mtime, 1, os.path.dirname(root_norm)))
            count += 1
            dir_count += 1
        except OSError:
            errors += 1

        level = [root]
        workers = max(1, min(_SCAN_WORKERS, os.cpu_count() or 4))
        with ThreadPoolExecutor(max_workers=workers) as ex:
            while level and not stop_event.is_set():
                nxt = []
                for i in range(0, len(level), _SCAN_DIR_BATCH):
                    if stop_event.is_set():
                        break
                    chunk = level[i:i + _SCAN_DIR_BATCH]
                    for dirs, rows, err in ex.map(lambda d: _scan_one_dir(d, stop_event), chunk):
                        errors += err
                        if dirs:
                            nxt.extend(dirs)
                        if not rows:
                            continue
                        rows_buf.extend(rows)
                        count += len(rows)
                        for r in rows:
                            if r[5]:
                                dir_count += 1
                            else:
                                file_count += 1
                                size_sum += r[3] or 0
                        if len(rows_buf) >= _SCAN_ROW_BATCH:
                            _flush()
                level = nxt
        _flush()
        _INDEX_META["scanned_files"] = file_count
        _INDEX_META["scanned_dirs"] = dir_count
        _INDEX_META["scanned_size"] = size_sum
    except Exception as e:
        try:
            conn.rollback()
        except Exception:
            pass
        return count, f"error: {str(e)}"
    return count, None


def _like_escape(value):
    """转义 LIKE 通配符（配合 ESCAPE '!'）：目录名里的 _ / % 不能当通配符。"""
    return str(value).replace("!", "!!").replace("%", "!%").replace("_", "!_")


def _query_index(keyword, ext_filter, type_filter, limit=5000, min_size=0, max_size=0,
                 root=None, timeout=None, on_progress=None, on_tick=None, vault_hidden=None):
    """从索引中查询，返回 (items, timed_out)。

    min_size / max_size 为字节数，0 表示该侧不限（目录不参与大小过滤）。
    root：限定搜索目录时下推到 SQL（abs_path 上有唯一索引，前缀条件能走索引），
          不再把全盘几百万行取回 Python 逐个 startswith。
    timeout：秒；超时用 SQLite progress handler 中断扫描，已取到的部分结果照常返回。
    on_progress(n)：已扫描条数（仅在取到匹配批次时回调）。
    on_tick()：扫描期间的「心跳」（progress handler 里调用），用于刷新耗时 / 进度，
               没有匹配项时也能让前端看到搜索还在进行。
    vault_hidden：保险箱锁定时需隐藏的路径集合（由请求线程传入；None 时按当前会话取）。
    """
    if vault_hidden is None:
        from ...routes.common.vault import hidden_paths as _vault_hidden_paths
        vault_hidden = _vault_hidden_paths()
    conn = _get_index_conn()
    try:
        # 索引库很大（600 万条 ≈ 4GB），加大页缓存能明显减少重复页读取
        try:
            conn.execute("PRAGMA cache_size=-65536")      # 64MB
        except Exception:
            pass
        keyword_l = keyword.lower()
        ext_l = ext_filter.lower().lstrip(".") if ext_filter else ""

        where_clauses = []
        params = []

        # 关键字匹配文件名（显式 LOWER 保持大小写不敏感：
        # 连接层已开启 case_sensitive_like=ON 以优化前缀查询，不能依赖 LIKE 默认行为）
        # 关键字里的 % / _ / ! 必须转义，否则搜 "%" 会把全部文件命中、搜 "a_b" 会命中 "axb"
        if keyword:
            where_clauses.append("(LOWER(name) LIKE ? ESCAPE '!')")
            params.append("%" + _like_escape(keyword_l) + "%")

        # 扩展名过滤
        if ext_l:
            where_clauses.append("(ext = ?)")
            params.append(ext_l)

        # 类型过滤
        if type_filter == "文件":
            where_clauses.append("(is_dir = 0)")
        elif type_filter == "目录":
            where_clauses.append("(is_dir = 1)")

        # 大小过滤（只在文件上生效：目录 size 无意义）
        if min_size and int(min_size) > 0:
            where_clauses.append("(is_dir = 0 AND size >= ?)")
            params.append(int(min_size))
        if max_size and int(max_size) > 0:
            where_clauses.append("(is_dir = 0 AND size <= ?)")
            params.append(int(max_size))

        # 搜索根目录下推：根为 /（或空）时等于不限，不加条件
        root_all = True
        if root:
            root_abs = os.path.abspath(os.path.normpath(root))
            if root_abs not in (os.sep, "", os.altsep):
                root_all = False
                prefix = _like_escape(root_abs.rstrip("/\\") + os.sep) + "%"
                where_clauses.append("(abs_path = ? OR abs_path LIKE ? ESCAPE '!')")
                params.extend([root_abs, prefix])

        # 保险箱保护中（锁定时）的路径及其子项不参与搜索
        if vault_hidden:
            from ...routes.common.vault import hidden_sql_filter
            clause, hparams = hidden_sql_filter(vault_hidden)
            where_clauses.append(clause)
            params.extend(hparams)

        where_sql = " AND ".join(where_clauses) if where_clauses else "1=1"
        params.append(limit)

        timed_out = False
        deadline = None
        if timeout and float(timeout) > 0:
            deadline = time.monotonic() + float(timeout)

            def _tick():
                if time.monotonic() > deadline:
                    return 1                 # 非 0 = 中止查询，已取到的行保留
                if on_tick is not None:
                    try:
                        on_tick()
                    except Exception:
                        pass
                return 0

            # 每 1 万条 VM 指令检查一次：既是超时哨兵，也是搜索心跳
            try:
                conn.set_progress_handler(_tick, 10000)
            except Exception:
                deadline = None

        # 只按关键字搜（无根目录 / 扩展名 / 类型 / 大小筛选）时走两段式查询：
        #   1) 只取 rowid —— 命中 idx_name 覆盖索引，不用读整张表；
        #   2) 用 rowid 回表取完整字段 —— 只取真正命中的少量行。
        # 600 万行的库上，这比「整表扫描 + 每行读全字段」快一个数量级。
        # 注意：前端「全盘」会把 root 传成 "/"，它等价于不限根目录，
        # 这里必须用 root_all 判断，否则全盘搜索会退化成读 4GB 主表的慢查询。
        keyword_only = (bool(keyword) and root_all and not ext_l
                        and type_filter not in ("文件", "目录")
                        and not (min_size and int(min_size) > 0)
                        and not (max_size and int(max_size) > 0)
                        and not vault_hidden)
        cols = "abs_path, name, ext, size, mtime, is_dir"
        rows = []
        scanned = 0
        ids = []
        try:
            if keyword_only:
                cur = conn.execute(
                    "SELECT rowid FROM index_files WHERE LOWER(name) LIKE ? LIMIT ?",
                    [params[0], limit])
                while True:
                    batch = cur.fetchmany(2000)
                    if not batch:
                        break
                    ids.extend(r[0] for r in batch)
                    scanned += len(batch)
                    if on_progress:
                        try:
                            on_progress(scanned)
                        except Exception:
                            pass
            else:
                # 不加 ORDER BY：几百万行时排序会把所有命中项排一遍；前端拿到结果后本来就会排序
                cur = conn.execute(
                    "SELECT %s FROM index_files WHERE %s LIMIT ?" % (cols, where_sql), params)
                while True:
                    batch = cur.fetchmany(256)
                    if not batch:
                        break
                    rows.extend(batch)
                    scanned += len(batch)
                    if on_progress:
                        try:
                            on_progress(scanned)
                        except Exception:
                            pass
        except sqlite3.OperationalError as e:
            # 超时中断：已取出的行保留，返回部分结果
            if "interrupt" not in str(e).lower():
                raise
            timed_out = True
        finally:
            if deadline:
                try:
                    conn.set_progress_handler(None, 0)
                except Exception:
                    pass

        # 两段式的第二段放在中断处理之后：即使上一段被超时打断，
        # 已经拿到 rowid 的命中项也能正常回表，不会「扫到一半却一条都不给」。
        if keyword_only and ids:
            for i in range(0, len(ids), 400):
                part = ids[i:i + 400]
                rows.extend(conn.execute(
                    "SELECT %s FROM index_files WHERE rowid IN (%s)"
                    % (cols, ",".join("?" * len(part))), part).fetchall())

        results = []
        for row in rows:
            abs_path, name, ext, size, mtime, is_dir = row
            info = {
                "name": name,
                "path": abs_path,
                "abs_path": abs_path,
                "rel_path": abs_path,
                "is_dir": bool(is_dir),
                "size": size or 0,
                "size_str": format_size(size or 0),
                "type": "目录" if is_dir else (ext.upper() if ext else "未知"),
                "mtime": datetime.fromtimestamp(mtime).strftime("%Y-%m-%d %H:%M:%S") if mtime else "-",
                "ext": ext or "",
            }
            results.append(info)
        return results, timed_out
    finally:
        conn.close()


def _get_index_meta():
    """获取索引元信息"""
    status = _INDEX_META.get("status", "idle")
    progress = _INDEX_META.get("progress", 0)
    status_detail = _INDEX_META.get("status_detail", "")

    if status == "scanning":
        # 扫描期间展示实时累计统计（动态更新），total_files 等旧索引字段保持不动，
        # 新索引构建完成并替换后才整体切换为最终值
        sf = _INDEX_META.get("scanned_files", 0)
        sd = _INDEX_META.get("scanned_dirs", 0)
        ss = _INDEX_META.get("scanned_size", 0)
        return {
            "total_files": sf,
            "total_dirs": sd,
            "total_size": ss,
            "total_size_str": format_size(ss),
            "last_scan": "扫描中...",
            "scanned_files": sf,
            "status": "scanning",
            "progress": progress,
            "status_detail": status_detail,
        }

    # 主库文件不存在 = 已被清空。连接层此时返回内存空库，不会在磁盘重建 db
    cleared = not _index_db_exists()
    if cleared:
        status = "cleared"
    elif status == "cleared":
        status = "idle"          # 库文件已重新出现（重建完成）但状态尚未同步
    conn = _get_index_conn()
    try:
        rows = conn.execute("SELECT key, value FROM index_meta").fetchall()
        meta = dict(rows)
        last_scan = meta.get("last_scan", "从未扫描")
        total_files = int(meta.get("total_files", 0))
        total_dirs = int(meta.get("total_dirs", 0))
        total_size = int(meta.get("total_size", 0))

        if cleared:
            last_scan = "已清空（待重建）"
        elif total_files == 0 and last_scan == "从未扫描":
            last_scan = "等待中..."

        return {
            "index_exists": not cleared,
            "total_files": total_files,
            "total_dirs": total_dirs,
            "total_size": total_size,
            "total_size_str": format_size(total_size),
            "last_scan": last_scan,
            "status": status,
            "progress": progress,
            "status_detail": status_detail,
        }
    finally:
        conn.close()


def _build_index(roots):
    """构建索引（写入临时 DB，完成后原子替换主 DB，不删除旧索引）
    进度分段：
      0-90%：文件扫描（由 _scan_root 更新）
      90%：扫描完成，准备统计
      92%：正在统计文件总数和大小
      95%：正在计算类型分布
      98%：正在替换索引 DB
      100%：完成
    status_detail 字段说明当前阶段，UI 可显示文字提示
    """
    if not _INDEX_BUILD_LOCK.acquire(timeout=1):
        return {"status": "busy", "message": "索引构建中..."}

    try:
        if os.path.exists(_INDEX_DB_NEW):
            try:
                os.remove(_INDEX_DB_NEW)
            except Exception:
                pass

        # 重建专用：普通表（无索引 / 唯一约束），扫完再一次性建索引
        _init_bulk_index_db(_INDEX_DB_NEW)
        _CANCEL_EVENT.clear()    # 清掉上一轮可能残留的取消信号
    except Exception as e:
        # 锁本打算在 _worker 的 finally 里释放；若初始化阶段就失败、worker 根本没启动，
        # 必须在这里释放，否则这把锁永久泄漏，之后所有重建 / 清空都会卡死。
        _INDEX_CREATING.clear()
        _INDEX_BUILD_LOCK.release()
        _INDEX_META["status"] = "idle"
        _INDEX_META["status_detail"] = f"初始化索引失败: {e}"
        raise
    stop_event = _CANCEL_EVENT   # 与 /api/index/cancel 共用同一个信号，否则「取消扫描」不会生效

    def _worker():
        try:
            _INDEX_META["status"] = "scanning"
            _INDEX_META["progress"] = 0
            _INDEX_META["scanned_files"] = 0
            _INDEX_META["scanned_dirs"] = 0
            _INDEX_META["scanned_size"] = 0
            _INDEX_SCANNING_DETAIL["data"] = None
            _INDEX_META["status_detail"] = "正在扫描文件..."
            total_count = 0
            all_errors = []
            roots_list = [r.strip() for r in roots.split(";") if r.strip()]
            if not roots_list:
                if sys.platform.startswith("win"):
                    roots_list = [os.environ.get("SystemDrive", "C:") + "\\"]
                else:
                    roots_list = ["/"]

            # 临时库是「重建完可丢弃」的：关掉同步落盘 + 加大页缓存，写 600 万行会快很多
            # （保留 WAL，扫描期间「索引详情」面板还要并发读）
            tconn = sqlite3.connect(_INDEX_DB_NEW, timeout=30)
            try:
                tconn.execute("PRAGMA synchronous=OFF")
                tconn.execute("PRAGMA cache_size=-131072")      # 128MB
            except Exception:
                pass
            for root in roots_list:
                if stop_event.is_set():
                    break
                root = os.path.abspath(os.path.normpath(root))
                if not os.path.isdir(root):
                    all_errors.append(f"{root}: 目录不存在")
                    continue
                _scan_name = os.path.basename(root.rstrip('/\\\\'))
                _INDEX_META["status_detail"] = f"正在扫描 {_scan_name}..."
                count, err = _scan_root(root, stop_event, tconn)
                total_count += count
                if err:
                    all_errors.append(f"{root}: {err}")
                if stop_event.is_set():
                    all_errors.append("扫描已取消")
                    break

            tconn.close()

            if stop_event.is_set():
                # 用户取消：丢弃半成品临时库、保留原有索引，避免用不完整数据覆盖旧索引
                try:
                    if os.path.exists(_INDEX_DB_NEW):
                        os.remove(_INDEX_DB_NEW)
                    if os.path.exists(_INDEX_DB_NEW + ".wal"):
                        os.remove(_INDEX_DB_NEW + ".wal")
                except Exception:
                    pass
                _INDEX_META["status"] = "idle"
                _INDEX_META["progress"] = 0
                _INDEX_META["scanned_files"] = 0
                _INDEX_META["scanned_dirs"] = 0
                _INDEX_META["scanned_size"] = 0
                _INDEX_META["status_detail"] = "已取消扫描"
                return

            _INDEX_META["progress"] = 90
            _INDEX_META["status_detail"] = "正在建立索引..."

            nconn = sqlite3.connect(_INDEX_DB_NEW, timeout=30)
            try:
                nconn.execute("PRAGMA synchronous=OFF")
                nconn.execute("PRAGMA cache_size=-131072")
                nconn.execute("PRAGMA temp_store=MEMORY")
                # 重建的临时库不会再有人写：切到 OFF，索引页直接落主文件，
                # 省掉「先写 WAL、最后再 checkpoint 一遍」的双份 I/O。
                _INDEX_CREATING.set()
                try:
                    nconn.execute("PRAGMA busy_timeout=2000")
                    nconn.execute("PRAGMA journal_mode=OFF")
                except Exception:
                    pass                      # 切不过去就继续用 WAL，不影响正确性

                def _idx_step(i, total, label):
                    _INDEX_META["progress"] = min(96, 90 + i * 2)
                    _INDEX_META["status_detail"] = "正在建立索引 %d/%d：%s" % (i, total, label)

                try:
                    _create_index_files_indexes(nconn, _idx_step)
                except sqlite3.IntegrityError:
                    # 多个根目录相互包含时可能产生重复路径：去重后再建唯一索引
                    _log.warning("索引中存在重复路径，去重后重建唯一索引")
                    nconn.execute(
                        "DELETE FROM index_files WHERE id NOT IN "
                        "(SELECT MIN(id) FROM index_files GROUP BY abs_path)")
                    _create_index_files_indexes(nconn, _idx_step)
                nconn.commit()
                _INDEX_META["status_detail"] = "正在统计文件总数..."
                total_files = nconn.execute("SELECT COUNT(*) FROM index_files WHERE is_dir=0").fetchone()[0]
                total_dirs = nconn.execute("SELECT COUNT(*) FROM index_files WHERE is_dir=1").fetchone()[0]
                _INDEX_META["progress"] = 96
                _INDEX_META["status_detail"] = "正在计算大小统计..."
                total_size = nconn.execute("SELECT COALESCE(SUM(size), 0) FROM index_files WHERE is_dir=0").fetchone()[0]
                nconn.execute("INSERT OR REPLACE INTO index_meta VALUES ('total_files', ?)", (str(total_files),))
                nconn.execute("INSERT OR REPLACE INTO index_meta VALUES ('total_dirs', ?)", (str(total_dirs),))
                nconn.execute("INSERT OR REPLACE INTO index_meta VALUES ('total_size', ?)", (str(total_size),))
                nconn.execute("INSERT OR REPLACE INTO index_meta VALUES ('last_scan', ?)", (datetime.now().strftime("%Y-%m-%d %H:%M:%S"),))
                nconn.commit()

                _INDEX_META["progress"] = 97
                _INDEX_META["status_detail"] = "正在计算文件分布..."
                _compute_detail_stats(nconn)

                _INDEX_META["progress"] = 98
                _INDEX_META["status_detail"] = "正在更新索引..."
            finally:
                nconn.close()

            if total_files == 0 and not all_errors:
                _log.warning("索引扫描完成但无文件（可能是权限不足）")
            elif all_errors:
                _log.warning("索引扫描完成，共 %d 条错误: %s", len(all_errors), all_errors[0])

            if total_files > 0:
                try:
                    _DIR_SIZE_CACHE.clear()
                    _INDEX_META["status_detail"] = "正在替换索引 DB..."
                    # 清掉旧库残留的 WAL，避免替换后把旧 WAL 应用到新库
                    try:
                        if os.path.exists(_INDEX_DB_FILE + ".wal"):
                            os.remove(_INDEX_DB_FILE + ".wal")
                    except Exception:
                        pass
                    # 确保临时库的 WAL 已合并进主文件（连接关闭时通常已自动 checkpoint，这里兜底）
                    try:
                        if os.path.exists(_INDEX_DB_NEW + ".wal"):
                            _wconn = _get_index_conn(_INDEX_DB_NEW)
                            _wconn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                            _wconn.close()
                    except Exception:
                        pass
                    # 原子替换：新库一次性顶替旧库（POSIX rename 原子生效）。
                    # 替换完成前旧索引始终完整可查；替换失败旧索引原封不动。
                    os.replace(_INDEX_DB_NEW, _INDEX_DB_FILE)
                    # 主库已重新生成：让线程本地缓存的内存空库/旧库连接失效
                    _bump_index_db_generation()
                    _log.info("索引构建完成，已替换主索引: %d 文件, %d 目录", total_files, total_dirs)
                except Exception as e:
                    _log.error("索引替换失败: %s", e)
                    try:
                        if os.path.exists(_INDEX_DB_NEW):
                            os.remove(_INDEX_DB_NEW)
                    except Exception:
                        pass
                    _INDEX_META["status"] = "error"
                    _INDEX_META["status_detail"] = "索引替换失败"
                    return

                _INDEX_META["total_files"] = total_files
                _INDEX_META["total_dirs"] = total_dirs
                _INDEX_META["total_size"] = total_size
                _INDEX_META["scanned_files"] = 0
                _INDEX_META["scanned_dirs"] = 0
                _INDEX_META["scanned_size"] = 0
                _INDEX_META["status"] = "idle"
                _INDEX_META["progress"] = 100
                _INDEX_META["status_detail"] = "索引构建完成"
                _INDEX_META["last_scan"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                _invalidate_detail_cache()
            else:
                try:
                    if os.path.exists(_INDEX_DB_NEW):
                        os.remove(_INDEX_DB_NEW)
                except Exception:
                    pass
                _INDEX_META["status"] = "error"
                _INDEX_META["progress"] = 0
                _INDEX_META["status_detail"] = "扫描完成但无有效数据"

        except Exception as e:
            _log.error("索引扫描异常: %s", e)
            _INDEX_META["status"] = "error"
            _INDEX_META["progress"] = 0
            _INDEX_META["status_detail"] = f"扫描异常: {e}"
            try:
                if os.path.exists(_INDEX_DB_NEW):
                    os.remove(_INDEX_DB_NEW)
            except Exception:
                pass
        finally:
            _INDEX_CREATING.clear()
            _INDEX_BUILD_LOCK.release()

    t = threading.Thread(target=_worker, daemon=True)
    t.start()
    return {"status": "started"}


def _cancel_index_scan():
    """取消正在进行的扫描"""
    _CANCEL_EVENT.set()


def _clear_index():
    """清空索引数据库：删除主库、临时库以及它们的 WAL/SHM 等全部附属文件。

    清空后主库文件不存在，连接层改用内存空库响应查询（不会再隐式创建 .db），
    启动初始化和后台调度器也不会自动重建索引；只有用户再次手动「重建索引」
    并完成扫描后，临时库才会原子替换成主库，磁盘上才重新出现索引 db。
    """
    if _INDEX_META.get("status") == "scanning":
        _cancel_index_scan()
    # 与构建线程互斥：必须等它退出（含 os.replace / 临时库清理）后再删文件，
    # 否则扫描线程会在清空之后又把 .new 替换成主库
    if not _INDEX_BUILD_LOCK.acquire(timeout=15):
        return {"success": False, "error": "索引正在构建中，请取消扫描后再清空"}
    try:
        _CANCEL_EVENT.set()
        removed, errors, freed = [], [], 0
        # 以主库路径为前缀，覆盖 .db / .db-wal / .db-shm / .db.new / .db.new-wal ... 全部索引库文件
        for path in sorted(glob.glob(glob.escape(_INDEX_DB_FILE) + "*")):
            try:
                freed += os.path.getsize(path)
                os.remove(path)
                removed.append(os.path.basename(path))
            except OSError as e:
                errors.append(f"{os.path.basename(path)}: {e}")

        _INDEX_META.update({
            "total_files": 0, "total_dirs": 0, "total_size": 0,
            "last_scan": "已清空（待重建）", "status": "cleared", "progress": 0,
            "status_detail": "索引数据库已清空，等待手动重建",
            "scanned_files": 0, "scanned_dirs": 0, "scanned_size": 0,
        })
        _invalidate_detail_cache()
        _DIR_SIZE_CACHE.clear()
        _INDEX_SIZE_CACHE.clear()
        # 让各线程缓存的旧索引连接失效，改为使用内存空库
        _bump_index_db_generation()
        _log.info("索引数据库已清空：删除 %d 个文件，释放 %s", len(removed), format_size(freed))
        # 主库文件消失即视为清空成功；WAL/SHM 等附属文件删除失败只作为警告返回，
        # 它们不影响「索引库不存在」这一状态，也不阻碍重新重建
        return {
            "success": not os.path.exists(_INDEX_DB_FILE),
            "removed": removed,
            "freed_bytes": freed,
            "freed_str": format_size(freed),
            "errors": errors,
            "status": "cleared",
        }
    finally:
        _INDEX_BUILD_LOCK.release()


def _schedule_index_scan():
    """后台扫描调度器：仅在收到 _SCAN_EVENT 信号（手动触发 / API 触发）时才执行扫描；
    不做定时自动扫描，避免重启后或每隔一段时间自动全盘索引——索引完全由用户在界面手动「重建索引」启动。"""
    global _SCHEDULER_STARTED
    if _SCHEDULER_STARTED:
        return None                       # 调度线程常驻且无退出条件，重复启动会永久累积
    _SCHEDULER_STARTED = True

    def _scheduler():
        if sys.platform.startswith("win"):
            roots = os.environ.get("SystemDrive", "C:") + "\\"
        else:
            roots = "/"
        while True:
            _SCAN_EVENT.wait()            # 永久等待手动信号，不超时；没有信号则不扫描
            _SCAN_EVENT.clear()
            if _INDEX_META.get("status") == "scanning":
                continue
            try:
                _build_index(roots)
            except Exception:
                pass

    t = threading.Thread(target=_scheduler, daemon=True)
    t.start()
    return t


def _search_walk(root, keyword, ext_filter, type_filter, timeout, stop_event, max_results,
                 skip_dirs=(), case_sensitive=False, min_size=0, max_size=0, vault_hidden=None):
    """在 root 下遍历，收集匹配项。stop_event 可中断，超时由调用方控制。

    skip_dirs: 需要跳过的目录名（不区分大小写），如 node_modules / dist，
               用于按需排除依赖与构建目录，默认不过滤（保持原有行为）。
    case_sensitive: 关键字是否区分大小写，默认 False（如输入 rea 可命中 README.md）；
                    匹配规则为「名称包含关键字」，因此部分关键字与全名都能命中。
    min_size / max_size: 文件大小区间（字节，0 = 该侧不限），只作用于文件、不影响目录。
    vault_hidden：保险箱锁定时需隐藏的路径集合（由请求线程传入；None 时按当前会话取）。
    """
    if vault_hidden is None:
        from ...routes.common.vault import hidden_paths as _vault_hidden_paths
        vault_hidden = _vault_hidden_paths()
    from ...routes.common.vault import is_hidden_path as _is_vault_hidden
    items = []
    keyword_l = keyword if case_sensitive else keyword.lower()
    ext_l = ext_filter.lower().lstrip(".") if ext_filter else ""
    skip_l = {d.strip().lower() for d in (skip_dirs or ()) if d and d.strip()}

    def _hit(name):
        return keyword_l in (name if case_sensitive else name.lower())
    # type_filter: "目录" / "文件" / ""
    try:
        for dirpath, dirnames, filenames in os.walk(root):
            if stop_event.is_set():
                return items, "search_cancelled"
            # 跳过隐藏目录、伪文件系统与保险箱保护目录（避免走死循环、权限错误或收录私密文件）
            dirnames[:] = [
                d for d in dirnames
                if not d.startswith(".") and not _in_pseudo_fs(os.path.join(dirpath, d))
                and not _is_vault_hidden(os.path.join(dirpath, d), vault_hidden)
            ]
            if skip_l:
                dirnames[:] = [d for d in dirnames if d.lower() not in skip_l]
            # 匹配目录
            for d in list(dirnames):
                dp = os.path.join(dirpath, d)
                if _is_vault_hidden(dp, vault_hidden):
                    continue
                if type_filter != "文件":
                    if not keyword or _hit(d):
                        try:
                            info = get_file_info(dp, root)
                            if info:
                                info["abs_path"] = dp.replace("\\", "/")
                                items.append(info)
                        except Exception:
                            pass
            for f in filenames:
                if stop_event.is_set():
                    return items, "search_cancelled"
                fp = os.path.join(dirpath, f)
                if _is_vault_hidden(fp, vault_hidden):
                    continue
                if type_filter != "目录":
                    # 扩展名过滤
                    if ext_l:
                        fext = os.path.splitext(f)[1].lower().lstrip(".")
                        if fext != ext_l:
                            continue
                    # 关键字过滤
                    if keyword and not _hit(f):
                        continue
                    try:
                        info = get_file_info(fp, root)
                        if info:
                            sz = int(info.get("size") or 0)
                            if (min_size and int(min_size) > 0 and sz < int(min_size)) or \
                               (max_size and int(max_size) > 0 and sz > int(max_size)):
                                continue        # 命中关键字但不在大小区间内
                            info["abs_path"] = fp.replace("\\", "/")
                            items.append(info)
                    except Exception:
                        pass
            if len(items) >= max_results:
                return items, "search_limit"
    except (OSError, PermissionError) as e:
        return items, f"error: {str(e)}"
    return items, "ok"


def _compute_detail_stats_in_memory(db_path=None):
    """实时计算索引详情统计，返回结果字典（不写入 DB）。用于内存缓存。
    db_path 可传入临时库路径，用于扫描期间的实时统计。"""
    result = {"top_dirs": [], "type_distribution": [], "top_files": [], "size_buckets": []}
    # 虚拟文件系统前缀，统计时排除
    _VIRT_PREFIXES = "('/proc', '/sys', '/dev', '/run', '/snap', '/boot')"
    conn = _get_index_conn(db_path)
    try:
        top_dirs = conn.execute(
            f"""SELECT parent_dir, COUNT(*) as file_count, SUM(size) as dir_size
               FROM index_files WHERE is_dir=0 AND parent_dir != ''
               AND parent_dir NOT IN { _VIRT_PREFIXES }
               AND parent_dir NOT LIKE '/proc/%' AND parent_dir NOT LIKE '/sys/%'
               AND parent_dir NOT LIKE '/dev/%' AND parent_dir NOT LIKE '/run/%'
               GROUP BY parent_dir ORDER BY dir_size DESC LIMIT 15"""
        ).fetchall()
        result["top_dirs"] = [
            {"path": r[0], "name": r[0].rsplit('/', 1)[-1] or r[0], "file_count": r[1], "size": r[2]}
            for r in top_dirs
        ]

        type_rows = conn.execute(
            f"""SELECT COALESCE(ext, '(无后缀)'), COUNT(*) as cnt, SUM(size) as total_size
               FROM index_files WHERE is_dir=0
               AND abs_path NOT LIKE '/proc/%' AND abs_path NOT LIKE '/sys/%'
               AND abs_path NOT LIKE '/dev/%' AND abs_path NOT LIKE '/run/%'
               GROUP BY ext ORDER BY cnt DESC LIMIT 20"""
        ).fetchall()
        result["type_distribution"] = [
            {"ext": r[0], "count": r[1], "size": r[2]}
            for r in type_rows
        ]

        top_files = conn.execute(
            f"""SELECT name, ext, size, parent_dir
               FROM index_files WHERE is_dir=0
               AND abs_path NOT LIKE '/proc/%' AND abs_path NOT LIKE '/sys/%'
               AND abs_path NOT LIKE '/dev/%' AND abs_path NOT LIKE '/run/%'
               ORDER BY size DESC LIMIT 10"""
        ).fetchall()
        result["top_files"] = [
            {"name": r[0], "ext": r[1], "size": r[2], "parent": r[3]}
            for r in top_files
        ]

        # 体积分布只在主库（重建完成 / 老索引首次加载）时算；
        # 扫描期间传了 db_path 就不再多扫一遍，避免和正在写入的临时库抢 I/O。
        if db_path is None:
            result["size_buckets"] = _size_bucket_stats(
                conn, "AND abs_path NOT LIKE '/proc/%' AND abs_path NOT LIKE '/sys/%' "
                      "AND abs_path NOT LIKE '/dev/%' AND abs_path NOT LIKE '/run/%'")
    except Exception as e:
        _log.error("实时计算索引详情失败: %s", e)
    finally:
        conn.close()
    return result


# 文件体积分布区间（用于「文件大小分布」卡片）
_SIZE_BUCKETS = (
    ("< 1 MB", 0, 1024 * 1024),
    ("1 - 10 MB", 1024 * 1024, 10 * 1024 * 1024),
    ("10 - 100 MB", 10 * 1024 * 1024, 100 * 1024 * 1024),
    ("100 MB - 1 GB", 100 * 1024 * 1024, 1024 * 1024 * 1024),
    ("> 1 GB", 1024 * 1024 * 1024, None),
)


def _size_bucket_stats(conn, where_extra=""):
    """一次扫描统计各体积区间的文件数 / 总大小。"""
    parts = []
    for _label, lo, hi in _SIZE_BUCKETS:
        cond = "size >= %d" % lo
        if hi is not None:
            cond += " AND size < %d" % hi
        parts.append("SUM(CASE WHEN %s THEN 1 ELSE 0 END)" % cond)
        parts.append("SUM(CASE WHEN %s THEN size ELSE 0 END)" % cond)
    row = conn.execute(
        "SELECT %s FROM index_files WHERE is_dir=0 %s" % (", ".join(parts), where_extra)
    ).fetchone()
    out = []
    for i, (label, _lo, _hi) in enumerate(_SIZE_BUCKETS):
        out.append({
            "label": label,
            "count": int(row[i * 2] or 0),
            "size": int(row[i * 2 + 1] or 0),
        })
    return out


def _compute_detail_stats(conn):
    """预计算索引详情统计并写入 index_meta 表，供 API 快速读取"""
    # 虚拟文件系统过滤条件（排除旧索引中残留的 /proc 等数据）
    _VFILT = "AND abs_path NOT LIKE '/proc/%' AND abs_path NOT LIKE '/sys/%' AND abs_path NOT LIKE '/dev/%' AND abs_path NOT LIKE '/run/%'"
    try:
        top_dirs = conn.execute(
            f"""SELECT parent_dir, COUNT(*) as file_count, SUM(size) as dir_size
               FROM index_files WHERE is_dir=0 AND parent_dir != ''
               AND parent_dir NOT LIKE '/proc/%' AND parent_dir NOT LIKE '/sys/%'
               AND parent_dir NOT LIKE '/dev/%' AND parent_dir NOT LIKE '/run/%'
               GROUP BY parent_dir ORDER BY dir_size DESC LIMIT 15"""
        ).fetchall()
        top_dirs_data = [
            {"path": r[0], "name": r[0].rsplit('/', 1)[-1] or r[0], "file_count": r[1], "size": r[2]}
            for r in top_dirs
        ]

        type_rows = conn.execute(
            f"""SELECT COALESCE(ext, '(无后缀)'), COUNT(*) as cnt, SUM(size) as total_size
               FROM index_files WHERE is_dir=0 {_VFILT}
               GROUP BY ext ORDER BY cnt DESC LIMIT 20"""
        ).fetchall()
        type_dist_data = [
            {"ext": r[0], "count": r[1], "size": r[2]}
            for r in type_rows
        ]

        top_files = conn.execute(
            f"""SELECT name, ext, size, parent_dir
               FROM index_files WHERE is_dir=0 {_VFILT}
               ORDER BY size DESC LIMIT 10"""
        ).fetchall()
        top_files_data = [
            {"name": r[0], "ext": r[1], "size": r[2], "parent": r[3]}
            for r in top_files
        ]

        size_buckets = _size_bucket_stats(conn, _VFILT)

        conn.execute("INSERT OR REPLACE INTO index_meta VALUES (?, ?)", ('top_dirs', json.dumps(top_dirs_data, ensure_ascii=False)))
        conn.execute("INSERT OR REPLACE INTO index_meta VALUES (?, ?)", ('type_distribution', json.dumps(type_dist_data, ensure_ascii=False)))
        conn.execute("INSERT OR REPLACE INTO index_meta VALUES (?, ?)", ('top_files', json.dumps(top_files_data, ensure_ascii=False)))
        conn.execute("INSERT OR REPLACE INTO index_meta VALUES (?, ?)", ('size_buckets', json.dumps(size_buckets, ensure_ascii=False)))
        conn.commit()
        _log.info("索引详情统计已更新")
        return True
    except Exception as e:
        _log.error("计算索引详情统计失败: %s", e)
        return False


_DETAIL_BACKFILL = {"running": False}


def _schedule_bucket_backfill():
    """老索引没有「文件大小分布」：后台补算一次并写回 index_meta。

    不在请求线程里算（600 万行要几十秒），补算完成后下次刷新即可看到；
    进程内只跑一次，避免反复全表扫描。
    """
    with _INDEX_DETAIL_CACHE_LOCK:
        if _DETAIL_BACKFILL["running"]:
            return
        _DETAIL_BACKFILL["running"] = True

    def _run():
        try:
            data = _compute_detail_stats_in_memory()
            if not data.get("size_buckets"):
                return
            with _INDEX_DETAIL_CACHE_LOCK:
                _INDEX_DETAIL_MEMORY_CACHE["data"] = data
                _INDEX_DETAIL_MEMORY_CACHE["time"] = time.time()
            conn = _get_index_conn()
            try:
                for key in ("top_dirs", "type_distribution", "top_files", "size_buckets"):
                    conn.execute("INSERT OR REPLACE INTO index_meta VALUES (?, ?)",
                                 (key, json.dumps(data.get(key, []), ensure_ascii=False)))
                conn.commit()
            finally:
                conn.close()
            _log.info("已补算文件大小分布")
        except Exception as e:
            _log.warning("补算文件大小分布失败: %s", e)
        finally:
            with _INDEX_DETAIL_CACHE_LOCK:
                _DETAIL_BACKFILL["running"] = False

    threading.Thread(target=_run, daemon=True).start()


def _load_detail_stats():
    """加载索引详情统计。优先读进程内存缓存，其次读 DB 预计算数据。"""
    now = time.time()

    # 1. 进程内存缓存
    with _INDEX_DETAIL_CACHE_LOCK:
        cached = _INDEX_DETAIL_MEMORY_CACHE.get("data")
        cached_time = _INDEX_DETAIL_MEMORY_CACHE.get("time", 0)
        if cached and (now - cached_time) < _INDEX_DETAIL_CACHE_EXPIRY:
            return cached

    # 2. DB 预计算数据（检查是否含旧的虚拟filesystem条目）
    result = {"top_dirs": [], "type_distribution": [], "top_files": [], "size_buckets": []}
    conn = _get_index_conn()
    try:
        rows = conn.execute("SELECT key, value FROM index_meta").fetchall()
        meta = dict(rows)
        for key in ("top_dirs", "type_distribution", "top_files", "size_buckets"):
            raw = meta.get(key)
            if raw:
                try:
                    result[key] = json.loads(raw)
                except (json.JSONDecodeError, TypeError):
                    result[key] = []
    finally:
        conn.close()

    # 3. 检查是否有旧的虚拟文件系统数据需要清理
    _HAS_OLD_VIRT_DATA = False
    for item in result.get("top_dirs", []):
        p = item.get("path", "")
        if p.startswith("/proc") or p.startswith("/sys") or p.startswith("/dev") or p.startswith("/run"):
            _HAS_OLD_VIRT_DATA = True
            break
    for item in result.get("top_files", []):
        p = item.get("parent", "")
        if p.startswith("/proc") or p.startswith("/sys") or p.startswith("/dev") or p.startswith("/run"):
            _HAS_OLD_VIRT_DATA = True
            break

    if not _HAS_OLD_VIRT_DATA and (result["top_dirs"] or result["type_distribution"] or result["top_files"]):
        if not result.get("size_buckets"):
            _schedule_bucket_backfill()
        with _INDEX_DETAIL_CACHE_LOCK:
            _INDEX_DETAIL_MEMORY_CACHE["data"] = result
            _INDEX_DETAIL_MEMORY_CACHE["time"] = now
        return result

    # 4. 缓存为空或含旧数据：用过滤后的查询重新计算
    if _HAS_OLD_VIRT_DATA:
        _log.info("检测到旧索引含虚拟文件系统数据，已自动过滤")

    result = _compute_detail_stats_in_memory()

    if result["top_dirs"] or result["type_distribution"] or result["top_files"]:
        with _INDEX_DETAIL_CACHE_LOCK:
            _INDEX_DETAIL_MEMORY_CACHE["data"] = result
            _INDEX_DETAIL_MEMORY_CACHE["time"] = now
        # 尝试持久化到 DB（只读文件系统会失败，忽略）
        try:
            conn = _get_index_conn()
            _compute_detail_stats(conn)
            conn.close()
        except Exception:
            pass

    return result


def _load_scanning_detail_stats():
    """扫描期间的详情统计：旧索引有数据则用旧索引统计；
    无旧索引（首次构建）时由后台线程从临时库计算实时统计。

    几百万行时全量聚合（GROUP BY / ORDER BY）一次要数十秒，绝不能在请求
    线程里同步算，否则每次轮询都挂起几十秒，前端面板会一直显示空。
    这里只立即返回上次算好的缓存；还没有就返回空（带 detail_computing 标记，
    前端据此显示「统计计算中」），并把计算任务丢给后台线程。"""
    # 正在给临时库建索引：此时读库会拖慢建索引，也可能和 journal_mode 切换打架，直接返回缓存
    if _INDEX_CREATING.is_set():
        with _INDEX_SCANNING_DETAIL_LOCK:
            cached = _INDEX_SCANNING_DETAIL["data"] or {
                "top_dirs": [], "type_distribution": [], "top_files": [], "size_buckets": []}
        data = dict(cached)
        data["detail_computing"] = True
        return data

    now = time.time()
    with _INDEX_SCANNING_DETAIL_LOCK:
        cached = _INDEX_SCANNING_DETAIL["data"]
        cached_time = _INDEX_SCANNING_DETAIL.get("time", 0.0)
        fresh = cached is not None and (now - cached_time) < 60
        computing = _INDEX_SCANNING_DETAIL.get("computing", False)
        if not fresh and not computing:
            _INDEX_SCANNING_DETAIL["computing"] = True
            threading.Thread(target=_scanning_detail_worker, daemon=True).start()
    if fresh:
        return cached
    data = {"top_dirs": [], "type_distribution": [], "top_files": []}
    data["detail_computing"] = True
    return data


def _scanning_detail_worker():
    """后台计算扫描期间的实时统计（耗时可达数十秒），结果写入节流缓存。"""
    data = {"top_dirs": [], "type_distribution": [], "top_files": []}
    try:
        if os.path.exists(_INDEX_DB_NEW):
            try:
                data = _compute_detail_stats_in_memory(_INDEX_DB_NEW)
            except Exception as e:
                _log.warning("扫描期间实时统计失败: %s", e)
        with _INDEX_SCANNING_DETAIL_LOCK:
            _INDEX_SCANNING_DETAIL["time"] = time.time()
            _INDEX_SCANNING_DETAIL["data"] = data
    finally:
        with _INDEX_SCANNING_DETAIL_LOCK:
            _INDEX_SCANNING_DETAIL["computing"] = False


def _compute_chart_stats(conn):
    """计算可视化图表数据（不写 DB）。conn 可为主库或临时库。"""
    result = {
        "type_distribution": [], "size_buckets": [], "mtime_buckets": [],
        "top_dirs": [], "top_files": [],
    }
    _VFILT = "AND abs_path NOT LIKE '/proc/%' AND abs_path NOT LIKE '/sys/%' AND abs_path NOT LIKE '/dev/%' AND abs_path NOT LIKE '/run/%'"
    try:
        # 1. 文件类型分布（按总大小 Top 12，其余合并为"其他"）
        rows = conn.execute(
            f"""SELECT COALESCE(NULLIF(ext, ''), '(无后缀)') AS e, COUNT(*) cnt, SUM(size) sz
               FROM index_files WHERE is_dir=0 {_VFILT}
               GROUP BY e ORDER BY sz DESC"""
        ).fetchall()
        total_size = sum(r[2] or 0 for r in rows)
        shown_size = 0
        for r in rows[:12]:
            result["type_distribution"].append({"ext": r[0], "count": r[1], "size": r[2] or 0})
            shown_size += r[2] or 0
        if len(rows) > 12:
            result["type_distribution"].append({
                "ext": "其他", "count": sum(r[1] for r in rows[12:]),
                "size": max(0, total_size - shown_size),
            })

        # 2. 文件大小分布（5 个区间：数量 + 总大小）
        row = conn.execute(
            f"""SELECT
               COALESCE(SUM(CASE WHEN size < 1048576 THEN 1 ELSE 0 END), 0),
               COALESCE(SUM(CASE WHEN size < 1048576 THEN size ELSE 0 END), 0),
               COALESCE(SUM(CASE WHEN size >= 1048576 AND size < 10485760 THEN 1 ELSE 0 END), 0),
               COALESCE(SUM(CASE WHEN size >= 1048576 AND size < 10485760 THEN size ELSE 0 END), 0),
               COALESCE(SUM(CASE WHEN size >= 10485760 AND size < 104857600 THEN 1 ELSE 0 END), 0),
               COALESCE(SUM(CASE WHEN size >= 10485760 AND size < 104857600 THEN size ELSE 0 END), 0),
               COALESCE(SUM(CASE WHEN size >= 104857600 AND size < 1073741824 THEN 1 ELSE 0 END), 0),
               COALESCE(SUM(CASE WHEN size >= 104857600 AND size < 1073741824 THEN size ELSE 0 END), 0),
               COALESCE(SUM(CASE WHEN size >= 1073741824 THEN 1 ELSE 0 END), 0),
               COALESCE(SUM(CASE WHEN size >= 1073741824 THEN size ELSE 0 END), 0)
               FROM index_files WHERE is_dir=0 {_VFILT}"""
        ).fetchone()
        if row:
            labels = ["< 1 MB", "1-10 MB", "10-100 MB", "100 MB-1 GB", "≥ 1 GB"]
            for i, label in enumerate(labels):
                result["size_buckets"].append({"label": label, "count": row[i * 2], "size": row[i * 2 + 1]})

        # 3. 修改时间分布
        now_ts = time.time()
        day = 86400.0
        t_day, t_week, t_month, t_year = now_ts - day, now_ts - 7 * day, now_ts - 30 * day, now_ts - 365 * day
        row = conn.execute(
            f"""SELECT
               COALESCE(SUM(CASE WHEN mtime >= ? THEN 1 ELSE 0 END), 0),
               COALESCE(SUM(CASE WHEN mtime >= ? AND mtime < ? THEN 1 ELSE 0 END), 0),
               COALESCE(SUM(CASE WHEN mtime >= ? AND mtime < ? THEN 1 ELSE 0 END), 0),
               COALESCE(SUM(CASE WHEN mtime >= ? AND mtime < ? THEN 1 ELSE 0 END), 0),
               COALESCE(SUM(CASE WHEN mtime < ? OR mtime IS NULL THEN 1 ELSE 0 END), 0)
               FROM index_files WHERE is_dir=0 {_VFILT}""",
            (t_day, t_week, t_day, t_month, t_week, t_year, t_month, t_year)
        ).fetchone()
        if row:
            labels = ["今天", "最近 7 天", "最近 30 天", "最近一年", "更早"]
            for i, label in enumerate(labels):
                result["mtime_buckets"].append({"label": label, "count": row[i]})

        # 4. 占用空间 Top 15 目录
        rows = conn.execute(
            f"""SELECT parent_dir, COUNT(*) as file_count, SUM(size) as dir_size
               FROM index_files WHERE is_dir=0 AND parent_dir != ''
               {_VFILT}
               GROUP BY parent_dir ORDER BY dir_size DESC LIMIT 15"""
        ).fetchall()
        result["top_dirs"] = [
            {"path": r[0], "name": r[0].rsplit('/', 1)[-1] or r[0], "file_count": r[1], "size": r[2] or 0}
            for r in rows
        ]

        # 5. 最大文件 Top 10
        rows = conn.execute(
            f"""SELECT name, ext, size, parent_dir
               FROM index_files WHERE is_dir=0 {_VFILT}
               ORDER BY size DESC LIMIT 10"""
        ).fetchall()
        result["top_files"] = [
            {"name": r[0], "ext": r[1], "size": r[2] or 0, "parent": r[3]}
            for r in rows
        ]
    except Exception as e:
        _log.warning("计算图表统计失败: %s", e)
    return result


def _get_chart_stats():
    """获取可视化图表数据（带缓存：扫描中 20 秒 / 空闲 120 秒）"""
    now = time.time()
    scanning = _INDEX_META.get("status") == "scanning"
    with _INDEX_CHART_LOCK:
        if _INDEX_CHART_CACHE["data"] is not None and (now - _INDEX_CHART_CACHE["time"]) < (20 if scanning else 120):
            return _INDEX_CHART_CACHE["data"]

    db_path = None
    # 无旧索引且正在扫描：从临时库实时计算
    try:
        conn = _get_index_conn()
        try:
            row = conn.execute("SELECT value FROM index_meta WHERE key='total_files'").fetchone()
        finally:
            conn.close()
        if not (row and int(row[0] or 0) > 0) and scanning and os.path.exists(_INDEX_DB_NEW):
            db_path = _INDEX_DB_NEW
    except Exception:
        pass

    data = {"type_distribution": [], "size_buckets": [], "mtime_buckets": [], "top_dirs": [], "top_files": []}
    try:
        conn = _get_index_conn(db_path)
        try:
            data = _compute_chart_stats(conn)
        finally:
            conn.close()
    except Exception as e:
        _log.warning("图表统计失败: %s", e)

    data["meta"] = {"status": "scanning" if scanning else "idle", "from_temp": db_path is not None}
    with _INDEX_CHART_LOCK:
        _INDEX_CHART_CACHE["time"] = time.time()
        _INDEX_CHART_CACHE["data"] = data
    return data


# 媒体集合：按类别归类的扩展名（注意避开与源码冲突的 ext，如 ts/ts 的 TypeScript）
_MEDIA_EXTS = {
    "video": ("mp4", "mkv", "avi", "mov", "wmv", "flv", "webm", "m4v", "rmvb", "mpg", "mpeg", "3gp"),
    "audio": ("mp3", "flac", "wav", "aac", "ogg", "m4a", "wma", "ape", "opus", "mp2"),
    "image": ("jpg", "jpeg", "png", "gif", "webp", "bmp", "heic", "svg", "tiff", "tif", "ico"),
}
_MEDIA_EXT_CAT = {e: cat for cat, exts in _MEDIA_EXTS.items() for e in exts}


def _query_media_collection(media_type="all", keyword="", page=1, page_size=48,
                            min_size=0, max_size=0, cat_filters=None, ext_filter=None,
                            vault_hidden=None):
    """按类型聚合索引中的媒体文件（视频/音频/图片），按大小倒序分页返回。
    标准分页：page 从 1 开始，返回 items / total / page / page_size / total_pages / has_more。
    min_size / max_size 为字节数，0 表示该侧不限，用于手动过滤掉过小/过大的文件。
    cat_filters: {类别: (min, max)}，分类各自的大小区间（0 表示该侧不限）。
    ext_filter: 扩展名列表/逗号分隔字符串，如 ['webm','mp4'] 或 'webm,mp4'，用于在分类内按具体格式过滤。
    用于「全部」视图：视频只看 ≥1MB、图片只看 ≥0.1MB 等，各分类按自己的规则过滤后合并统计；
    没设置区间的类别保持全部保留。
    vault_hidden：保险箱锁定时需隐藏的路径集合（由请求线程传入；None 时按当前会话取）。
    SQL 始终使用 LIMIT ? OFFSET ?，绝不会一次性返回全部数据。
    """
    if vault_hidden is None:
        from ...routes.common.vault import hidden_paths as _vault_hidden_paths
        vault_hidden = _vault_hidden_paths()
    exts = []
    for cat in ("video", "audio", "image"):
        if media_type in ("all", cat):
            exts.extend(_MEDIA_EXTS[cat])
    if not exts:
        return {"items": [], "total": 0, "page": page, "page_size": page_size,
                "total_pages": 0, "has_more": False}

    # 如果指定了具体格式，先把候选扩展名限制到这些格式（确保安全性）
    if ext_filter:
        if isinstance(ext_filter, str):
            efs = [e.strip().lstrip(".").lower() for e in ext_filter.split(",") if e.strip()]
        else:
            efs = [str(e).strip().lstrip(".").lower() for e in ext_filter if str(e).strip()]
        efs = [e for e in efs if e in exts]
        if efs:
            exts = efs

    # 同一组条件的重复请求直接走短 TTL 缓存（打开面板 / 切分类 / 翻页很常见）
    try:
        cache_key = (
            media_type, (keyword or "").strip().lower(), int(page), int(page_size),
            int(min_size or 0), int(max_size or 0),
            tuple(sorted((str(k), int((v[0] or 0)), int((v[1] or 0)))
                         for k, v in (cat_filters or {}).items())),
            tuple(sorted(exts)),
            tuple(sorted(vault_hidden or ())),
        )
    except (TypeError, ValueError):
        cache_key = None
    if cache_key is not None:
        with _MEDIA_COLLECTION_LOCK:
            hit = _MEDIA_COLLECTION_CACHE.get(cache_key)
            if hit and time.time() - hit[0] < _MEDIA_COLLECTION_EXPIRY:
                return hit[1]

    placeholders = ",".join("?" * len(exts))
    where = f"ext IN ({placeholders})"
    params = list(exts)
    if keyword:
        where += " AND LOWER(name) LIKE ?"
        params.append(f"%{keyword.lower()}%")
    if min_size and int(min_size) > 0:
        where += " AND size >= ?"
        params.append(int(min_size))
    if max_size and int(max_size) > 0:
        where += " AND size <= ?"
        params.append(int(max_size))

    # 分类级区间：每个类别只受自己那套区间约束，未设置的类别不受限
    if cat_filters:
        groups = []
        for cat in ("video", "audio", "image"):
            if media_type not in ("all", cat):
                continue
            cexts = _MEDIA_EXTS.get(cat) or []
            if not cexts:
                continue
            cond = f"ext IN ({','.join('?' * len(cexts))})"
            cparams = list(cexts)
            rng = cat_filters.get(cat)
            if rng:
                cmn, cmx = int(rng[0] or 0), int(rng[1] or 0)
                if cmn > 0:
                    cond += " AND size >= ?"
                    cparams.append(cmn)
                if cmx > 0:
                    cond += " AND size <= ?"
                    cparams.append(cmx)
            groups.append((cond, cparams))
        if groups:
            where += " AND (" + " OR ".join(g[0] for g in groups) + ")"
            for _, cp in groups:
                params.extend(cp)

    # 保险箱保护中（锁定时）的文件以及受保护文件夹内的文件都不出现在媒体集合
    if vault_hidden:
        from ...routes.common.vault import hidden_sql_filter
        clause, hparams = hidden_sql_filter(vault_hidden)
        where += " AND " + clause
        params.extend(hparams)

    conn = _get_index_conn()
    try:
        total = conn.execute(f"SELECT COUNT(*) FROM index_files WHERE {where}", params).fetchone()[0]
        offset = (page - 1) * page_size
        # 仅取本页数据，硬上限防止异常参数拖垮服务。
        # 强制走 (ext, size DESC) 索引：否则 SQLite 会先按 idx_ext 捞出几十万行
        # 再建临时 B 树排序，冷盘上就是几十秒。旧库未建该索引时回退普通查询。
        page_params = params + [min(page_size, 200), offset]
        page_sql = (f"""SELECT abs_path, name, ext, size, mtime FROM index_files INDEXED BY idx_ext_size
                        WHERE {where} ORDER BY size DESC LIMIT ? OFFSET ?""")
        try:
            rows = conn.execute(page_sql, page_params).fetchall()
        except sqlite3.OperationalError as e:
            if "idx_ext_size" not in str(e):
                raise
            rows = conn.execute(
                f"""SELECT abs_path, name, ext, size, mtime FROM index_files
                    WHERE {where} ORDER BY size DESC LIMIT ? OFFSET ?""",
                page_params
            ).fetchall()
    finally:
        conn.close()

    items = []
    for abs_path, name, ext, size, mtime in rows:
        e = (ext or "").lower()
        items.append({
            "path": abs_path,
            "name": name,
            "ext": ext or "",
            "size": size or 0,
            "size_str": format_size(size or 0),
            "mtime": datetime.fromtimestamp(mtime).strftime("%Y-%m-%d %H:%M") if mtime else "-",
            "category": _MEDIA_EXT_CAT.get(e, "other"),
            "parent": os.path.dirname(abs_path),
        })
    total_pages = (total + page_size - 1) // page_size if total else 0
    result = {
        "items": items,
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": total_pages,
        "has_more": page < total_pages,
    }
    if cache_key is not None:
        with _MEDIA_COLLECTION_LOCK:
            if len(_MEDIA_COLLECTION_CACHE) >= _MEDIA_COLLECTION_MAX:
                # 简单淘汰最早插入的一项，避免长期运行内存无限增长
                _MEDIA_COLLECTION_CACHE.pop(next(iter(_MEDIA_COLLECTION_CACHE)), None)
            _MEDIA_COLLECTION_CACHE[cache_key] = (time.time(), result)
    return result


def _invalidate_detail_cache():
    """索引重建后清空详情缓存"""
    with _INDEX_DETAIL_CACHE_LOCK:
        _INDEX_DETAIL_MEMORY_CACHE.clear()
    with _INDEX_SCANNING_DETAIL_LOCK:
        _INDEX_SCANNING_DETAIL["data"] = None
    with _INDEX_CHART_LOCK:
        _INDEX_CHART_CACHE["data"] = None
    with _MEDIA_COLLECTION_LOCK:
        _MEDIA_COLLECTION_CACHE.clear()
