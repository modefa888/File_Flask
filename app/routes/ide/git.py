"""Git 集成（源代码管理面板），基于本机 git 命令实现。

GET  /api/git/status?path=<任意目录>        仓库状态（分支、已暂存/更改/未跟踪）
GET  /api/git/diff?path=<仓库>&file=<相对路径>&staged=0|1&untracked=0|1   差异文本
POST /api/git/stage      {repo, files[], all}   暂存
POST /api/git/unstage    {repo, files[]}        取消暂存
POST /api/git/discard    {repo, files[]}        放弃更改（仅已跟踪文件）
POST /api/git/delete-untracked {repo, files[], all}  删除未跟踪的新增文件
POST /api/git/commit     {repo, message, all}   提交
POST /api/git/init       {repo}                 初始化仓库
POST /api/git/fetch      {repo, remote?, prune?}   拉取远端引用（不合并工作区）
POST /api/git/pull       {repo, remote?, branch?}  拉取并合并远端变更
POST /api/git/push       {repo, remote?, branch?}  推送本地提交到远端
"""
import fnmatch
import json
import os
import re
import shutil
import socket
import subprocess
import threading
import time
from urllib.parse import quote, urlsplit, urlunsplit

from flask import Blueprint, request, jsonify

from ... import config
from ...log import get_logger
from ...services.common import secret, transport
from ...services.common.store_db import store_conn, store_tx, migrate_legacy_dict


_log = get_logger()
bp = Blueprint("git", __name__)

_TIMEOUT = 20
_MAX_DIFF_BYTES = 512 * 1024

# ---------------------------------------------------------------------------
# 只读命令的短缓存 + 单飞锁
# 页面启动瞬间会同时拉 git status / git log（源代码管理面板还会定时轮询），
# 大仓库 / NTFS 挂载盘上单次 status 可能要十几秒；并发重复执行会把磁盘和线程全占满，
# 表现成「整页加载 10 多秒」。这里让同一仓库的并发请求合并成一次，并允许短时间复用结果。
# 写操作（stage / commit / pull …）执行时立即清空缓存。
# ---------------------------------------------------------------------------
_READ_ONLY_CMDS = {"status", "log", "diff", "show", "rev-parse", "ls-files",
                   "branch", "tag", "remote", "config", "cat-file"}
_STATUS_TTL = 2.0
_LOG_TTL = 4.0
_ROOT_TTL = 30.0
_CACHE_MAX = 32            # 缓存条目上限：超了直接整体清空，避免长期运行积累大对象
_status_cache = {}          # (root, show_all) -> (ts, payload)
_log_cache = {}             # (root, limit, skip, branch) -> (ts, payload)
_root_cache = {}            # path -> (ts, root, err)
_git_locks = {}             # key -> Lock
_git_locks_lock = threading.Lock()


def _key_lock(key):
    with _git_locks_lock:
        lk = _git_locks.get(key)
        if lk is None:
            lk = _git_locks[key] = threading.Lock()
        return lk


def _invalidate_git_cache():
    """任何写操作之后清空只读缓存（同时清掉仓库根缓存，兼容刚刚 git init 的目录）。"""
    with _git_locks_lock:
        _status_cache.clear()
        _log_cache.clear()
        _root_cache.clear()


_SECRET_FIELDS = ("token", "proxy_url")      # 以密文落库的字段（代理地址可能带用户名密码）


def _load_git_creds():
    """Git 认证信息（一行一个字段；敏感字段以密文落库，这里解密后返回）。"""
    out = {}
    try:
        conn = store_conn()
        try:
            for r in conn.execute("SELECT name, value FROM git_creds"):
                out[str(r["name"])] = r["value"]
        finally:
            conn.close()
    except Exception:
        return {}

    need_save = False
    for key in _SECRET_FIELDS:
        raw = out.get(key)
        if not raw:
            continue
        plain, need_rewrite = secret.decrypt_ex(raw)
        out[key] = plain
        need_save = need_save or need_rewrite
    if need_save:
        try:
            _save_git_creds(out)          # 历史明文 / 旧密钥：顺手用当前密钥重写
        except Exception:
            pass
    return out


def _save_git_creds(creds):
    """整表覆盖写入（敏感字段加密后落库，一行一个字段）。"""
    creds = creds if isinstance(creds, dict) else {}
    with store_tx() as conn:
        conn.execute("DELETE FROM git_creds")
        for k, v in creds.items():
            value = str(v)
            if k in _SECRET_FIELDS and value:
                value = secret.encrypt(value)
            conn.execute("INSERT INTO git_creds (name, value) VALUES (?,?)", (str(k), value))


def _import_git_creds(creds) -> None:
    with store_tx() as conn:
        conn.execute("DELETE FROM git_creds")
        for k, v in (creds or {}).items():
            value = str(v)
            if k in _SECRET_FIELDS and value:
                value = secret.encrypt(value)
            conn.execute("INSERT INTO git_creds (name, value) VALUES (?,?)", (str(k), value))


# 旧版 .file_manager_git_credentials.json（或上一版 kv 键）一次性导入
migrate_legacy_dict("table_migrated:git_creds", "git_creds",
                    config.GIT_CREDENTIALS_FILE, _import_git_creds)


def _mask_token(token):
    """脱敏返回前端：只保留前 4 位，其余用 ****** 覆盖。"""
    return secret.mask(token)


def _auth_remote_url(url, creds):
    """如果配置了 HTTPS Token，把 https://host/... 重写为 https://<user>:<token>@host/...。

    注意 token 必须放「密码」位：只写 https://<token>@host/ 时 git 认为用户名是
    token、密码缺失，会提示输入密码（服务端禁了交互提示就直接失败）。
    """
    if not url or not isinstance(url, str):
        return url
    if (creds or {}).get("type") != "https_token":
        return url
    token = (creds.get("token") or "").strip()
    if not token:
        return url
    if not url.startswith("https://"):
        return url
    try:
        u = urlsplit(url)
        if u.scheme != "https":
            return url
        if u.password:                      # 用户已写全 user:pass，尊重原样
            return url
        host_filter = (creds.get("host") or "").strip().lower()
        if host_filter and (u.hostname or "").lower() != host_filter:
            return url
        # URL 已带用户名 → token 补成密码；否则 GitHub PAT 用任意用户名均可（惯用 x-access-token）
        username = u.username or (creds.get("username") or "").strip() or "x-access-token"
        port = ":" + str(u.port) if u.port else ""
        netloc = f"{quote(username, safe='')}:{quote(token, safe='')}@{u.hostname}{port}"
        return urlunsplit((u.scheme, netloc, u.path, u.query, u.fragment))
    except Exception:
        return url


_RE_PROXY = re.compile(r"^(https?|socks5h?|socks4a?)://", re.I)


def _mask_proxy(proxy):
    """代理地址脱敏：带认证时显示 scheme://***@host:port，否则原样返回。"""
    if not proxy:
        return ""
    try:
        u = urlsplit(proxy)
        if u.username is None:
            return proxy
        port = ":" + str(u.port) if u.port else ""
        return "%s://***@%s%s" % (u.scheme, u.hostname or "", port)
    except Exception:
        return "***"


def _normalize_proxy(value):
    """规范化代理地址（不写协议按 http 处理）；非法返回空串。"""
    proxy = (value or "").strip()
    if not proxy:
        return ""
    if not _RE_PROXY.match(proxy):
        if "://" in proxy:              # 写了不支持的协议（如 ftp://）直接拒绝，不要硬拼成 http://ftp://
            return ""
        proxy = "http://" + proxy
    try:
        u = urlsplit(proxy)
        if not u.hostname or u.scheme.lower() not in ("http", "https", "socks5", "socks5h", "socks4a"):
            return ""
    except Exception:
        return ""
    return proxy


def _proxy_cfg(creds):
    """「兜底代理」：开启且地址有效时返回代理 URL，否则空串。

    语义是「先直连，直连不行再用代理」：这里的返回值只用于直连失败后的重试，
    不会让所有请求都强制走代理。
    """
    if not isinstance(creds, dict):
        return ""
    flag = str(creds.get("proxy_fallback") or "").strip().lower()
    if flag not in ("1", "true", "yes", "on"):
        return ""
    return _normalize_proxy(creds.get("proxy_url"))


def _verify_github_token(token, proxy="", timeout=10):
    """用 GitHub API 校验 token 本身是否有效，返回 (ok, 提示)。

    背景：public 仓库的 ls-remote 匿名也能成功，「测试连接」会假成功；
    只有 API 带上 token 能拿到当前用户，才能真正证明 token 没失效。
    """
    import urllib.request
    import urllib.error
    import json as _json
    handlers = []
    if proxy:
        handlers.append(urllib.request.ProxyHandler(
            {"http": proxy, "https": proxy}))
    opener = urllib.request.build_opener(*handlers)
    try:
        r = opener.open(urllib.request.Request(
            "https://api.github.com/user",
            headers={"User-Agent": "flask-ide", "Authorization": "Bearer " + token},
        ), timeout=timeout)
        login = (_json.loads(r.read() or b"{}") or {}).get("login") or "?"
        return True, login
    except urllib.error.HTTPError as e:
        if e.code == 401:
            return False, "token 已失效或被撤销（GitHub 返回 401），请到 GitHub 重新生成并保存"
        return False, f"GitHub 返回 HTTP {e.code}，token 校验未通过"
    except Exception as e:
        # 网络原因校验不了时不阻断流程，只提示未确认
        return True, f"token 未能在线校验（{e}），按原样使用"


def _is_http_remote(url):
    """兜底代理只对 HTTP(S) 远程有意义（SSH 远程要靠 ProxyCommand，http.proxy 管不到）。"""
    u = (url or "").strip().lower()
    return u.startswith("http://") or u.startswith("https://")


def _proxy_public(creds):
    """回传前端的代理配置：带认证的地址脱敏，避免明文密码出现在页面上。"""
    creds = creds if isinstance(creds, dict) else {}
    flag = str(creds.get("proxy_fallback") or "").strip().lower() in ("1", "true", "yes", "on")
    url = (creds.get("proxy_url") or "").strip()
    masked = _mask_proxy(url)
    return {
        "proxy_enabled": flag,
        "proxy_url": masked,
        "proxy_has_auth": bool(url) and masked != url,
    }


def _probe_proxy(proxy, timeout=3.0):
    """探测代理端口是否可连：代理本身都不通时不必再重试，直接报直连的错误。"""
    try:
        u = urlsplit(proxy)
        host = u.hostname
        if u.scheme == "https":
            port = u.port or 443
        elif (u.scheme or "").startswith("socks"):
            port = u.port or 1080
        else:
            port = u.port or 80
    except Exception:
        return False, "代理地址无法解析"
    if not host:
        return False, "代理地址缺少主机名"
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True, ""
    except OSError as e:
        return False, "无法连接代理 %s:%s（%s）" % (host, port, e)


def _git_exe():
    return shutil.which("git")


_RE_INDEX_LOCK = re.compile(r"index\.lock", re.I)


def _git_index_lock_error(proc):
    """识别 git 的 index.lock 冲突（中英文报错都算）"""
    if not proc or proc.returncode == 0:
        return False
    text = ((proc.stderr or "") + (proc.stdout or "")).lower()
    return "index.lock" in text and any(
        k in text for k in ("file exists", "文件已存在", "cannot create", "无法创建", "unable to create"))


def _git_dir(root):
    """取仓库真正的 git 目录（兼容 worktree 以及 .git 是文件的情况）"""
    exe = _git_exe()
    if exe:
        try:
            p = subprocess.run(
                [exe, "-c", "safe.directory=*", "rev-parse", "--absolute-git-dir"],
                cwd=root, capture_output=True, text=True, errors="replace",
                timeout=5, stdin=subprocess.DEVNULL)
            if p.returncode == 0 and p.stdout.strip():
                return p.stdout.strip()
        except Exception:
            pass
    return os.path.join(root, ".git")


def _git_running_for(root):
    """是否有其它 git 进程正在操作该仓库（避免误删正在使用的锁）"""
    try:
        import psutil
        me = os.getpid()
        root_abs = os.path.abspath(root)
        for p in psutil.process_iter():
            if p.pid == me:
                continue
            try:
                if (p.name() or "").lower() not in ("git", "git.exe"):
                    continue
                cwd = os.path.abspath(p.cwd() or "")
                cmd = " ".join(p.cmdline() or [])
            except (psutil.AccessDenied, psutil.NoSuchProcess, OSError):
                continue
            if cwd == root_abs or root_abs in cmd:
                return True
    except Exception:
        pass
    return False


def _clear_stale_index_lock(root, min_age=10):
    """清理上次异常退出遗留的 .git/index.lock；只在没有其它 git 进程占用时动手。"""
    try:
        lock = os.path.join(_git_dir(root), "index.lock")
        if not os.path.isfile(lock):
            return False
        age = time.time() - os.path.getmtime(lock)
        if age < min_age or _git_running_for(root):
            return False
        os.remove(lock)
        _log.warning("已清理残留的 Git 索引锁：%s（已存在 %.0f 秒）", lock, age)
        return True
    except Exception as e:
        _log.warning("清理 Git 索引锁失败：%s", e)
        return False


def _git(cwd, args, timeout=_TIMEOUT, proxy=""):
    """执行 git 命令，返回 (CompletedProcess, error)。

    统一带上 `-c safe.directory=*`：本服务可能以 root 运行，而仓库/工作区属于
    普通用户，Git 会以 "detected dubious ownership" 拒绝读取（表现为
    `git init` 成功、但紧接着 status/log 仍报「不是 Git 仓库」）。
    这里放行，仅作用于本机自身的仓库目录。

    统一带上 `-c core.quotepath=false`：Git 默认把非 ASCII 路径转义成
    `"01_\346\240\207....css"` 形式（并包上引号），导致提交文件列表、
    差异等处中文文件名显示为乱码。关闭后直接输出 UTF-8 原文。

    proxy：临时代理地址（`-c http.proxy=...`），只作用于本次命令，
    不写入 ~/.gitconfig；为空即直连。
    """
    exe = _git_exe()
    if not exe:
        return None, "未找到 git 命令，请先安装 Git"
    env = os.environ.copy()
    # 禁止 Git 弹出交互式用户名/密码提示；在 Web 后端没有终端，hang 住会导致超时
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_ASKPASS"] = "false"
    cmd = (args[0] if args else "").lower()
    if cmd in _READ_ONLY_CMDS:
        # 只读命令不刷新索引 / 不抢可选锁：避免和正在进行的提交争用磁盘，也少一次写
        env["GIT_OPTIONAL_LOCKS"] = "0"
    else:
        # 任何写操作开始就清掉只读缓存，保证状态 / 历史立即反映最新结果
        _invalidate_git_cache()
    conf = [exe, "-c", "safe.directory=*", "-c", "core.quotepath=false"]
    if proxy:
        conf += ["-c", "http.proxy=" + proxy, "-c", "https.proxy=" + proxy]

    def _run():
        return subprocess.run(conf + args,
                              cwd=cwd, capture_output=True,
                              text=True, errors="replace", timeout=timeout,
                              stdin=subprocess.DEVNULL, env=env)

    # 先清理上次异常退出遗留的锁（有其它 git 进程占用时不会动）
    _clear_stale_index_lock(cwd)
    try:
        proc = _run()
    except subprocess.TimeoutExpired:
        # 超时被强杀的 git 可能留下锁，立刻清理（仍会检查是否有其它进程占用）
        _clear_stale_index_lock(cwd, min_age=0)
        return None, "git 命令执行超时"
    except OSError as e:
        return None, f"git 执行失败：{e}"

    # 仍然撞上 index.lock：确认是陈旧锁后清理并自动重试一次
    if _git_index_lock_error(proc) and _clear_stale_index_lock(cwd, min_age=0):
        try:
            proc = _run()
        except subprocess.TimeoutExpired:
            return None, "git 命令执行超时"
        except OSError as e:
            return None, f"git 执行失败：{e}"
    return proc, None


# 抓取 / 拉取的实时进度：键 "<repo根>|<verb>"，值 {lines, status, ts}
# 进度行由后台线程从 git stderr 流式读入，前端悬浮框轮询展示
_REMOTE_LIVE = {}
# 远程最新提交的在线查询缓存：键 (repo根, 分支)，值 (取到时间, 远程hash, 是否在线取到)
_REMOTE_HEAD_CACHE = {}
# 正在在线查询的键集合：轮询重叠时防止并发重复 ls-remote
_REMOTE_HEAD_INFLIGHT = set()

_RE_REMOTE_TOKENISH = re.compile(r"https://[^/\s]+@", re.I)


def _mask_url_cred(text):
    """报错 / 进度行里可能带出 https://user:pass@host 形式的远程地址，凭据部分打码。"""
    return _RE_REMOTE_TOKENISH.sub("https://***@", text or "")


def _live_key(root, verb):
    return f"{root}|{verb}"


def _git_live(cwd, args, timeout=_TIMEOUT, proxy="", lkey=""):
    """与 _git 等价的流式版本：git 的 stderr 进度（Receiving objects: xx%…）
    会被后台线程逐段读入 _REMOTE_LIVE[lkey]，供前端悬浮框轮询展示。

    返回值模拟 CompletedProcess（returncode / stdout / stderr），行为与 _git 一致。
    """
    exe = _git_exe()
    if not exe:
        return None, "未找到 git 命令，请先安装 Git"
    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_ASKPASS"] = "false"
    conf = [exe, "-c", "safe.directory=*", "-c", "core.quotepath=false"]
    if proxy:
        conf += ["-c", "http.proxy=" + proxy, "-c", "https.proxy=" + proxy]
    # pull/fetch 也可能被遗留的 index.lock 卡住，先尝试清理
    _clear_stale_index_lock(cwd)
    live = _REMOTE_LIVE.setdefault(lkey, {"lines": [], "status": "idle", "ts": 0})
    live.update({"lines": [], "status": "running", "ts": time.time()})
    try:
        proc = subprocess.Popen(conf + args, cwd=cwd,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, errors="replace", bufsize=256,
                                stdin=subprocess.DEVNULL, env=env)
    except OSError as e:
        live.update({"status": "fail", "lines": [f"git 执行失败：{e}"], "ts": time.time()})
        return None, f"git 执行失败：{e}"

    err_lines = []                                          # stderr 原文（汇总后当 stderr 返回）

    def _reader():
        buf = ""
        while True:
            ch = proc.stderr.read(256)
            if not ch:
                break
            buf += ch
            # git 进度用 \r 刷新同一行，普通输出用 \n；两种分隔都拆开
            parts = re.split(r"[\r\n]+", buf)
            buf = parts.pop() if parts else ""
            for ln in parts:
                ln = ln.strip()
                if ln:
                    err_lines.append(ln)
                    live["lines"] = err_lines[-8:]          # 悬浮框只看最近几行
                    live["ts"] = time.time()
        if buf.strip():
            err_lines.append(buf.strip())
            live["lines"] = err_lines[-8:]

    th = threading.Thread(target=_reader, daemon=True)
    th.start()
    def _hist_add(live, ok, msg):
        """最近 10 次执行历史（供悬浮框展示），凭据打码。"""
        hist = live.setdefault("hist", [])
        hist.append({"ts": time.strftime("%m-%d %H:%M:%S"), "ok": bool(ok),
                     "msg": _mask_url_cred(str(msg))[:200]})
        del hist[:-10]

    try:
        rc = proc.wait(timeout=timeout)
        th.join(2)
        out = (proc.stdout.read() or "") if proc.stdout else ""
        live["status"] = "done" if rc == 0 else "fail"
        live["ts"] = time.time()
        if rc == 0:
            _hist_add(live, True, err_lines[-1] if err_lines else "完成")
        else:
            msg = next((ln for ln in err_lines if ln.lower().startswith(("fatal", "error"))),
                       err_lines[-1] if err_lines else "执行失败")
            _hist_add(live, False, msg)
        return subprocess.CompletedProcess(args, rc, stdout=out,
                                           stderr="\n".join(err_lines)), None
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(5)
        live["status"] = "fail"
        live["ts"] = time.time()
        _hist_add(live, False, "执行超时")
        return None, "git 命令执行超时"


def _fail(msg, code=400):
    return jsonify({"error": msg}), code


_RE_SCP = re.compile(r"^[\w.\-]+@([\w.\-]+):")


def _remote_endpoint(url):
    """从 remote URL 解析 (host, port)；解析不出返回 (None, None)。"""
    url = (url or "").strip()
    m = _RE_SCP.match(url)                      # git@github.com:owner/repo.git
    if m:
        return m.group(1), 22
    try:
        parts = urlsplit(url)
    except Exception:
        return None, None
    if not parts.hostname:
        return None, None
    if parts.scheme in ("http", "https"):
        return parts.hostname, parts.port or (443 if parts.scheme == "https" else 80)
    if parts.scheme in ("ssh", "git+ssh", "ssh+git"):
        return parts.hostname, parts.port or 22
    if parts.scheme == "git":
        return parts.hostname, parts.port or 9418
    return None, None


def _probe_remote(url, timeout=4.0):
    """推送 / 拉取前快速探测远端端口。

    网络被墙 / DNS 解析到不可达 IP 时，git 自己会卡到超时，期间用户反复点推送
    就会堆出一堆「推送中」记录。这里先用 4 秒探第一个解析地址，不通立刻报错。
    """
    host, port = _remote_endpoint(url)
    if not host:
        return True, ""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as e:
        return False, "无法解析远端域名 %s：%s" % (host, e)
    v4 = [i for i in infos if i[0] == socket.AF_INET]
    candidates = v4 or infos
    if not candidates:
        return False, "无法解析远端域名 %s" % host
    family, socktype, proto, _canon, addr = candidates[0]
    ip = addr[0] if isinstance(addr, tuple) else str(addr)
    try:
        with socket.socket(family, socktype, proto) as s:
            s.settimeout(timeout)
            s.connect(addr)
        return True, ""
    except OSError as e:
        return False, ("无法连接 %s:%s（%s，%.0f 秒内未建立连接）：%s。"
                       "请检查服务器的网络 / DNS / 代理设置。"
                       % (host, port, ip, timeout, e))


def _repo_root(path):
    """返回 (仓库根目录, 错误)。不是仓库时返回 (None, None)。"""
    if not path or not os.path.isdir(path):
        return None, "目录不存在"
    if not _git_exe():
        return None, "未找到 git 命令，请先安装 Git"
    now = time.time()
    hit = _root_cache.get(path)
    if hit and now - hit[0] < _ROOT_TTL:
        return hit[1], hit[2]
    proc, err = _git(path, ["rev-parse", "--show-toplevel"])
    if err:
        return None, err
    root = proc.stdout.strip() if proc.returncode == 0 else None
    _root_cache[path] = (now, root, None)
    return root, None


def _parse_branch(line):
    info = {"branch": "", "upstream": "", "ahead": 0, "behind": 0, "detached": False}
    if not line:
        return info
    if line.startswith("No commits yet on "):
        info["branch"] = line[len("No commits yet on "):].strip()
        return info
    if line.startswith("HEAD (no branch)"):
        info["branch"] = "HEAD（游离）"
        info["detached"] = True
        return info
    main = line.split(" [")[0]
    if "..." in main:
        info["branch"], info["upstream"] = main.split("...", 1)
    else:
        info["branch"] = main
    if line.rstrip().endswith("]"):
        inner = line[line.rindex("[") + 1:line.rindex("]")]
        for part in inner.split(","):
            part = part.strip()
            # 兼容中文 locale 的「领先 1 / 落后 2」
            m = re.match(r"(?:ahead|领先)\s*(\d+)", part)
            if m:
                info["ahead"] = int(m.group(1))
            m = re.match(r"(?:behind|落后)\s*(\d+)", part)
            if m:
                info["behind"] = int(m.group(1))
    return info


# ---- 默认忽略的"构建/缓存产物"（只影响面板显示与一键 .gitignore，不改变仓库内容）----
_IGNORE_DIRS = {
    ".git", "__pycache__", ".venv", "venv", "env", ".env", "node_modules",
    "build", "dist", "out", "target", "vendor", ".idea", ".vscode", ".vs",
    ".pytest_cache", ".mypy_cache", ".ruff_cache", ".tox", ".cache", ".next",
    ".nuxt", ".parcel-cache", ".buildenv", "coverage", "htmlcov", ".sass-cache",
    "cmake-build-debug", "cmake-build-release", ".gradle", ".terraform",
}
_IGNORE_SUFFIX_DIRS = (".egg-info", ".egg", ".dist-info")
_IGNORE_EXTS = {".pyc", ".pyo", ".pyd", ".class", ".o", ".obj", ".a", ".lib",
                ".so", ".dll", ".dylib", ".log", ".tmp", ".swp", ".bak", ".cache"}
_IGNORE_FILES = {".DS_Store", "Thumbs.db", "npm-debug.log", "yarn-error.log", "desktop.ini"}


def _noisy(rel):
    """判断相对路径是否为常见的构建/缓存产物（按路径分段匹配，避免误伤同名源码）。"""
    parts = [p for p in rel.split("/") if p]
    if not parts:
        return False
    for seg in parts[:-1]:
        if seg in _IGNORE_DIRS or seg.endswith(_IGNORE_SUFFIX_DIRS):
            return True
    last = parts[-1]
    if last in _IGNORE_FILES or last in _IGNORE_DIRS or last.endswith(_IGNORE_SUFFIX_DIRS):
        return True
    return os.path.splitext(last)[1].lower() in _IGNORE_EXTS


_GITIGNORE_LINES = [
    "# ---- 由文件管理器自动生成：构建产物 / 缓存 / 依赖目录 ----",
    "__pycache__/", "*.py[cod]", "*.egg-info/", ".pytest_cache/", ".mypy_cache/", ".ruff_cache/",
    ".venv/", "venv/", "env/", ".env",
    "node_modules/", "build/", "dist/", "out/", "target/", "vendor/",
    ".idea/", ".vscode/", ".vs/", ".gradle/", ".terraform/", "cmake-build-*/",
    ".cache/", ".next/", ".nuxt/", ".parcel-cache/", "coverage/", "htmlcov/",
    "*.log", "*.tmp", "*.swp", "*.bak", ".DS_Store", "Thumbs.db", "desktop.ini",
]


def _parse_status(out):
    """解析 `git status --porcelain=v1 -z -b` 输出。"""
    entries = out.split("\0")
    branch_line, files = None, []
    idx = 0
    if entries and entries[0].startswith("##"):
        branch_line = entries[0][3:].strip()
        idx = 1
    while idx < len(entries):
        e = entries[idx]
        if len(e) < 4:
            idx += 1
            continue
        x, y, path = e[0], e[1], e[3:]
        if x in "RC" or y in "RC":             # 重命名/复制：下一个条目是原路径
            idx += 1
        files.append({"path": path, "x": x, "y": y})
        idx += 1
    return branch_line, files


@bp.route("/api/git/status")
def api_git_status():
    target = request.args.get("path", "")
    _log.info("GET /api/git/status path=%s", target)
    if not target or not os.path.isdir(target):
        return _fail("目录不存在")
    root, err = _repo_root(target)
    if err:
        return jsonify({"ok": False, "error": err, "is_repo": False})
    if not root:
        return jsonify({"ok": True, "is_repo": False, "repo": os.path.abspath(target)})

    # 未跟踪项默认全部返回；传 show_all=0 时才过滤缓存/构建产物（面板上可切换）
    show_all = (request.args.get("show_all", "1") or "1").lower() not in ("0", "false", "no")
    cache_key = (root, show_all)
    now = time.time()
    hit = _status_cache.get(cache_key)
    if hit and now - hit[0] < _STATUS_TTL:
        return jsonify(hit[1])

    # 单飞：同一仓库同一时刻只跑一次 git status，后来的请求等它出结果后直接复用
    with _key_lock("status:" + root):
        hit = _status_cache.get(cache_key)
        if hit and time.time() - hit[0] < _STATUS_TTL:
            return jsonify(hit[1])
        proc, err = _git(root, ["status", "--porcelain=v1", "-z", "-b", "--untracked-files=all"])
        if err:
            return jsonify({"ok": False, "error": err, "is_repo": True, "repo": root})
        if proc.returncode != 0:
            return jsonify({"ok": False, "error": proc.stderr.strip() or "读取状态失败",
                            "is_repo": True, "repo": root})

        branch_line, files = _parse_status(proc.stdout)
        staged, changed, untracked = [], [], []
        for f in files:
            x, y = f["x"], f["y"]
            if x == "?" and y == "?":
                untracked.append({"path": f["path"], "status": "U"})
                continue
            if x not in (" ", "?"):
                staged.append({"path": f["path"], "status": x})
            if y not in (" ", "?"):
                changed.append({"path": f["path"], "status": y})
        info = _parse_branch(branch_line)
        if show_all:
            show_untracked, hidden = untracked, 0
        else:
            show_untracked = [u for u in untracked if not _noisy(u["path"])]
            hidden = len(untracked) - len(show_untracked)
        payload = {
            "ok": True, "is_repo": True, "repo": root,
            "branch": info["branch"], "upstream": info["upstream"],
            "ahead": info["ahead"], "behind": info["behind"], "detached": info["detached"],
            "staged": staged, "changed": changed, "untracked": show_untracked,
            "hidden_untracked": hidden,
            "counts": {"staged": len(staged), "changed": len(changed),
                       "untracked": len(show_untracked), "hidden": hidden},
        }
        if len(_status_cache) > _CACHE_MAX:
            _status_cache.clear()
        _status_cache[cache_key] = (time.time(), payload)
        return jsonify(payload)


@bp.route("/api/git/diff")
def api_git_diff():
    repo = request.args.get("path", "")
    rel = request.args.get("file", "")
    staged = request.args.get("staged", "") in ("1", "true", "yes")
    untracked = request.args.get("untracked", "") in ("1", "true", "yes")
    _log.info("GET /api/git/diff file=%s staged=%s", rel, staged)
    root, err = _repo_root(repo)
    if err:
        return _fail(err)
    if not root:
        return _fail("不是 Git 仓库")
    if not rel:
        return _fail("缺少文件参数")

    # hash 存在时看的是「某个提交里的该文件改动」，否则是工作区/暂存区差异
    hash_rev = (request.args.get("hash") or "").strip()
    if hash_rev.startswith("-"):
        return _fail("参数不合法")
    # -U100000：全文件上下文，前端分栏对比需要展示整个文件而非仅变更片段
    if hash_rev:
        args = ["show", "--no-color", "--no-ext-diff", "-U100000", "--format=", hash_rev, "--", rel]
    else:
        args = ["diff", "--no-color", "--no-ext-diff", "-U100000"]
        if staged:
            args.append("--cached")
        args += ["--", rel]
    proc, err = _git(root, args)
    if err:
        return _fail(err, 500)
    text = proc.stdout
    # 未跟踪文件 git diff 为空：改用 --no-index 与空文件对比，展示为整文件新增
    if not text.strip() and untracked:
        proc2, err2 = _git(root, ["diff", "--no-color", "--no-ext-diff", "-U100000", "--no-index",
                                  "--", os.devnull, rel])
        if not err2 and proc2:
            text = proc2.stdout
    truncated = len(text) > _MAX_DIFF_BYTES
    return jsonify({
        "ok": True,
        "diff": text[:_MAX_DIFF_BYTES],
        "truncated": truncated,
        "empty": not text.strip(),
    })


@bp.route("/api/git/file-log")
def api_git_file_log():
    """单个文件的提交历史（「打开时间线」）：git log --follow"""
    repo = request.args.get("path", "")
    rel = request.args.get("file", "")
    try:
        limit = max(1, min(200, int(request.args.get("limit", "40"))))
    except (TypeError, ValueError):
        limit = 40
    _log.info("GET /api/git/file-log file=%s limit=%s", rel, limit)
    root, err = _repo_root(repo)
    if err:
        return _fail(err)
    if not root:
        return _fail("不是 Git 仓库")
    if not rel:
        return _fail("缺少文件参数")
    # %x1f = 单元分隔符，避免提交信息里出现分隔冲突
    proc, err = _git(root, ["log", "--follow", "--no-color", "--date=short",
                            "--pretty=format:%H%x1f%h%x1f%an%x1f%ad%x1f%s",
                            "-n", str(limit), "--", rel])
    if err:
        return _fail(err, 500)
    if proc.returncode != 0:
        return _fail((proc.stderr or "").strip() or "读取历史失败", 500)
    commits = []
    for line in proc.stdout.splitlines():
        parts = line.split("\x1f")
        if len(parts) >= 5:
            commits.append({
                "hash": parts[0], "short": parts[1], "author": parts[2],
                "date": parts[3], "subject": "\x1f".join(parts[4:]),
            })
    return jsonify({"ok": True, "commits": commits})


def _py_unified_diff(pa, pb):
    """git 不可用时的兜底：直接用 difflib 生成 unified diff"""
    import difflib

    def read_lines(p):
        try:
            with open(p, "r", encoding="utf-8", errors="replace") as f:
                return f.read(2 * 1024 * 1024).splitlines(keepends=True)
        except OSError:
            return []

    try:
        return "".join(difflib.unified_diff(read_lines(pa), read_lines(pb), fromfile=pa, tofile=pb))
    except Exception:
        return ""


@bp.route("/api/git/diff-files")
def api_git_diff_files():
    """任意两个文件的差异（「选择以进行比较」）。优先 git diff --no-index，回退 difflib。"""
    a = (request.args.get("a") or "").strip()
    b = (request.args.get("b") or "").strip()
    _log.info("GET /api/git/diff-files a=%s b=%s", a, b)
    if not a or not b:
        return _fail("缺少文件参数")
    pa = os.path.abspath(os.path.normpath(a))
    pb = os.path.abspath(os.path.normpath(b))
    if pa == pb:
        return _fail("请选择两个不同的文件进行比较")
    for p in (pa, pb):
        if not os.path.isfile(p):
            return _fail("文件不存在：" + p, 404)
    text = ""
    if _git_exe():
        # 以两者最近的公共父目录为工作目录、用相对路径比较，
        # 这样 diff 头显示成 a/package.json b/src/server.js 而不是一长串绝对路径
        try:
            base = os.path.commonpath([os.path.dirname(pa), os.path.dirname(pb)])
        except ValueError:
            base = os.path.dirname(pa)
        if not base or not os.path.isdir(base):
            base = os.path.dirname(pa)
        pa_arg = os.path.relpath(pa, base)
        pb_arg = os.path.relpath(pb, base)
        # --no-index 允许在非仓库目录下比较两个文件；有差异时返回码为 1，属正常情况
        proc, err = _git(base or None,
                         ["diff", "--no-color", "--no-ext-diff", "--no-index", "--", pa_arg, pb_arg])
        if not err and proc:
            text = proc.stdout or ""
    if not text.strip():
        text = _py_unified_diff(pa, pb)
    truncated = len(text) > _MAX_DIFF_BYTES
    return jsonify({
        "ok": True,
        "diff": text[:_MAX_DIFF_BYTES],
        "truncated": truncated,
        "empty": not text.strip(),
        "a": pa, "b": pb,
    })


@bp.route("/api/git/stage", methods=["POST"])
def api_git_stage():
    data = request.get_json(silent=True) or {}
    root, err = _repo_root(data.get("repo") or "")
    if err:
        return _fail(err)
    if not root:
        return _fail("不是 Git 仓库")
    files = [f for f in (data.get("files") or []) if f]
    if data.get("all"):
        # tracked_only: 只暂存已跟踪文件的改动（对应“更改”分组）
        args = ["add", "-u"] if data.get("tracked_only") else ["add", "-A"]
    elif files:
        args = ["add", "--"] + files
    else:
        return _fail("缺少文件参数")
    proc, err = _git(root, args)
    if err:
        return _fail(err, 500)
    if proc.returncode != 0:
        return _fail(proc.stderr.strip() or "暂存失败", 500)
    return jsonify({"ok": True})


@bp.route("/api/git/unstage", methods=["POST"])
def api_git_unstage():
    data = request.get_json(silent=True) or {}
    root, err = _repo_root(data.get("repo") or "")
    if err:
        return _fail(err)
    if not root:
        return _fail("不是 Git 仓库")
    files = [f for f in (data.get("files") or []) if f]
    if data.get("all"):
        args = ["reset", "-q", "HEAD"]
        fallback = ["rm", "--cached", "-r", "-q", "--", "."]
    elif files:
        args = ["reset", "-q", "HEAD", "--"] + files
        fallback = ["rm", "--cached", "-q", "--"] + files
    else:
        return _fail("缺少文件参数")
    proc, err = _git(root, args)
    if err:
        return _fail(err, 500)
    if proc.returncode != 0:
        # 仓库尚无提交（没有 HEAD）时回退到从索引移除
        proc2, err2 = _git(root, fallback)
        if err2 or proc2.returncode != 0:
            return _fail(proc.stderr.strip() or "取消暂存失败", 500)
    return jsonify({"ok": True})


@bp.route("/api/git/discard", methods=["POST"])
def api_git_discard():
    data = request.get_json(silent=True) or {}
    root, err = _repo_root(data.get("repo") or "")
    if err:
        return _fail(err)
    if not root:
        return _fail("不是 Git 仓库")
    files = [f for f in (data.get("files") or []) if f]
    if data.get("all"):
        targets = ["."]
    elif files:
        targets = files
    else:
        return _fail("缺少文件参数")
    proc, err = _git(root, ["checkout", "--"] + targets)
    if err:
        return _fail(err, 500)
    if proc.returncode != 0:
        proc2, err2 = _git(root, ["restore", "--worktree", "--"] + targets)
        if err2 or proc2.returncode != 0:
            return _fail(proc.stderr.strip() or "放弃更改失败", 500)
    return jsonify({"ok": True})


@bp.route("/api/git/delete-untracked", methods=["POST"])
def api_git_delete_untracked():
    """删除未跟踪的新增文件（“更改”分组里的 U 状态文件）。

    出于安全考虑只删除 git 认定的未跟踪文件（git ls-files --others --exclude-standard），
    已跟踪 / 被 .gitignore 忽略 / 仓库外的路径一律拒绝；删掉文件后顺手清理变空的父目录。
    """
    data = request.get_json(silent=True) or {}
    root, err = _repo_root(data.get("repo") or "")
    if err:
        return _fail(err)
    if not root:
        return _fail("不是 Git 仓库")
    root_abs = os.path.abspath(root)
    files = [f for f in (data.get("files") or []) if f]

    proc, err = _git(root, ["ls-files", "-z", "--others", "--exclude-standard"])
    if err:
        return _fail(err, 500)
    if proc.returncode != 0:
        return _fail(proc.stderr.strip() or "读取未跟踪文件失败", 500)
    untracked = {p.replace(os.sep, "/") for p in proc.stdout.split("\0") if p}

    if not files and not data.get("all"):
        return _fail("缺少文件参数")
    targets = sorted(untracked) if data.get("all") else files
    if not targets:
        return _fail("没有可删除的新增文件")

    removed, skipped, failed = [], [], []
    for rel in targets:
        rel = str(rel).replace(os.sep, "/").strip()
        if rel not in untracked:
            skipped.append(rel)
            continue
        full = os.path.abspath(os.path.join(root_abs, rel))
        if full != root_abs and os.path.commonpath([root_abs, full]) != root_abs:
            skipped.append(rel)
            continue
        try:
            if os.path.isdir(full) and not os.path.islink(full):
                shutil.rmtree(full)
            else:
                os.remove(full)
        except OSError as e:
            failed.append({"path": rel, "error": str(e)})
            continue
        removed.append(rel)
        # 清理因删除而变空的父目录（不越过仓库根）
        parent = os.path.dirname(full)
        while parent and parent != root_abs and parent.startswith(root_abs) and os.path.isdir(parent):
            try:
                if os.listdir(parent):
                    break
                os.rmdir(parent)
            except OSError:
                break
            parent = os.path.dirname(parent)

    _log.info("POST /api/git/delete-untracked removed=%s skipped=%s", len(removed), len(skipped))
    if not removed and failed:
        return jsonify({"ok": False, "error": failed[0]["error"], "removed": [], "failed": failed})
    return jsonify({"ok": True, "removed": removed, "skipped": skipped, "failed": failed})


@bp.route("/api/git/log")
def api_git_log():
    """提交历史（源代码管理“图形”区块）。limit / skip 支持前端滚动懒加载。"""
    repo = request.args.get("path", "")
    try:
        limit = max(1, min(200, int(request.args.get("limit", 30))))
    except (TypeError, ValueError):
        limit = 30
    try:
        skip = max(0, int(request.args.get("skip", 0)))
    except (TypeError, ValueError):
        skip = 0
    root, err = _repo_root(repo)
    if err:
        return jsonify({"ok": False, "error": err, "is_repo": False, "commits": []})
    if not root:
        return jsonify({"ok": True, "is_repo": False, "repo": os.path.abspath(repo), "commits": []})
    # %x1f 作为字段分隔符，避免提交信息中含逗号时解析出错；%d 为 ref 装饰（分支/标签）
    fmt = "%h%x1f%s%x1f%an%x1f%ad%x1f%d"
    # 可选：查看指定分支的历史（只读，不切换工作区分支）
    branch = (request.args.get("branch") or "").strip()
    cache_key = (root, limit, skip, branch)
    hit = _log_cache.get(cache_key)
    if hit and time.time() - hit[0] < _LOG_TTL:
        return jsonify(hit[1])

    with _key_lock("log:" + root):
        hit = _log_cache.get(cache_key)
        if hit and time.time() - hit[0] < _LOG_TTL:
            return jsonify(hit[1])
        args = ["log", f"-{limit}", f"--skip={skip}",
                "--date=format:%Y-%m-%d %H:%M", f"--pretty=format:{fmt}"]
        if branch and not branch.startswith("-") and not re.search(r"\s", branch):
            args.append(branch)
        proc, err = _git(root, args)
        if err:
            return jsonify({"ok": False, "is_repo": True, "repo": root, "error": err, "commits": []})
        commits = []
        if proc.returncode == 0:
            for line in proc.stdout.splitlines():
                parts = line.split("\x1f")
                if len(parts) >= 4:
                    refs = []
                    if len(parts) >= 5 and parts[4].strip():
                        refs = [r.strip() for r in parts[4].strip().strip("()").split(",") if r.strip()]
                    commits.append({"hash": parts[0], "subject": parts[1],
                                    "author": parts[2], "date": parts[3], "refs": refs})
        payload = {"ok": True, "is_repo": True, "repo": root, "commits": commits,
                   "has_more": len(commits) >= limit}
        if proc.returncode == 0:
            if len(_log_cache) > _CACHE_MAX:
                _log_cache.clear()
            _log_cache[cache_key] = (time.time(), payload)
        return jsonify(payload)


@bp.route("/api/git/branches")
def api_git_branches():
    """分支列表：当前分支 / 本地分支 / 远程分支（供图形区切换查看）。"""
    repo = request.args.get("path", "")
    root, err = _repo_root(repo)
    if err:
        return _fail(err)
    if not root:
        return _fail("不是 Git 仓库")
    current = ""
    pb, _e = _git(root, ["rev-parse", "--abbrev-ref", "HEAD"], timeout=5)
    if pb and pb.returncode == 0:
        current = (pb.stdout or "").strip()
    # 同时取全名与短名：本地分支名也可能含 "/"（如 feature/x），不能靠短名判断类型
    # 注意 for-each-ref 不支持 %x1f 转义，ref 名本身不含空格，这里用空格分隔
    proc, e = _git(root, ["for-each-ref", "--format=%(refname) %(refname:short)",
                          "refs/heads", "refs/remotes"], timeout=15)
    if e:
        return _fail(e, 500)
    local, remote = [], []
    for line in ((proc.stdout or "").splitlines() if proc and proc.returncode == 0 else []):
        if " " not in line.strip():
            continue
        full, short = line.strip().split(" ", 1)
        full, short = full.strip(), short.strip()
        if not short or short.endswith("/HEAD"):
            continue                    # 跳过 origin/HEAD 这类指针
        (remote if full.startswith("refs/remotes/") else local).append(short)
    return jsonify({"ok": True, "current": current, "local": local, "remote": remote})


def _rule_hit(rel, pattern):
    """判断相对路径是否命中一条 .gitignore 规则（够用即可：* 通配 / 目录 / 全路径）。"""
    p = str(pattern or "").strip().lstrip("/").rstrip("/")
    if not p:
        return False
    name = rel.rsplit("/", 1)[-1]
    if "/" not in p:                       # *.mp4、logs 这类：匹配文件名或该目录下的内容
        return fnmatch.fnmatchcase(name, p) or fnmatch.fnmatchcase(rel, p) or rel.startswith(p + "/")
    return fnmatch.fnmatchcase(rel, p) or rel.startswith(p + "/")


@bp.route("/api/git/untrack-ignored", methods=["POST"])
def api_git_untrack_ignored():
    """把「已被 .gitignore 忽略但仍被 Git 跟踪」的文件移出索引（本地文件保留）。

    .gitignore 只对未跟踪文件生效，已提交过的文件需要 `git rm --cached` 才会从仓库移除；
    这个接口就是替用户做这一步，提交并推送后文件才会从远端消失。
    patterns 可选：只处理被这些新规则命中的文件（避免误伤原有规则下的文件）。
    """
    data = request.get_json(silent=True) or {}
    root, err = _repo_root(data.get("repo") or "")
    if err:
        return _fail(err)
    if not root:
        return _fail("不是 Git 仓库")
    patterns = [str(p).strip() for p in (data.get("patterns") or []) if str(p).strip()]
    proc, err = _git(root, ["ls-files", "-ci", "--exclude-standard", "-z"])
    if err:
        return _fail(err, 500)
    if proc.returncode != 0:
        return _fail((proc.stderr or "").strip() or "读取已跟踪文件失败", 500)
    files = [f for f in (proc.stdout or "").split("\0") if f]
    if patterns:
        files = [f for f in files if any(_rule_hit(f, p) for p in patterns)]
    if not files:
        return jsonify({"ok": True, "removed": []})
    proc2, err = _git(root, ["rm", "--cached", "--quiet", "--"] + files)
    if err:
        return _fail(err, 500)
    if proc2.returncode != 0:
        return _fail((proc2.stderr or "").strip() or "移出索引失败", 500)
    _log.info("git rm --cached：移出 %d 个已被忽略的文件", len(files))
    return jsonify({"ok": True, "removed": files})


@bp.route("/api/git/show")
def api_git_show():
    """单个提交的详情与变更文件清单（图形区块展开时使用）。"""
    repo = request.args.get("path", "")
    rev = (request.args.get("hash") or "").strip() or "HEAD"
    if rev.startswith("-"):
        return _fail("参数不合法")
    root, err = _repo_root(repo)
    if err:
        return _fail(err)
    if not root:
        return _fail("不是 Git 仓库")

    fmt = "%H%x1f%h%x1f%s%x1f%an%x1f%ad%x1f%P"
    proc, err = _git(root, ["show", "-s", "--date=format:%Y-%m-%d %H:%M",
                            f"--pretty=format:{fmt}", rev])
    if err:
        return _fail(err, 500)
    if proc.returncode != 0:
        return _fail(proc.stderr.strip() or "读取提交失败", 500)
    parts = (proc.stdout.strip().split("\x1f") + [""] * 7)[:7]
    commit = {"full": parts[0], "hash": parts[1], "subject": parts[2],
              "author": parts[3], "date": parts[4],
              "parents": [p for p in parts[5].split() if p]}

    proc2, err2 = _git(root, ["show", "--name-status", "--format=", rev])
    if err2:
        return _fail(err2, 500)
    files, truncated = [], False
    for line in (proc2.stdout or "").splitlines():
        line = line.strip()
        if not line:
            continue
        segs = line.split("\t")
        if len(segs) < 2:
            continue
        code = segs[0].strip()
        path = segs[-1].strip()            # 重命名时形如 R100\told\tnew，取新路径
        if len(files) >= 500:
            truncated = True
            break
        files.append({"path": path, "status": code[:1]})

    # 变更统计（numstat 聚合；二进制文件计入文件数、不计行数；merge 提交无 diff 时为 0）
    stats = {"files": 0, "insertions": 0, "deletions": 0}
    proc3, err3 = _git(root, ["show", "--numstat", "--format=", rev])
    if not err3 and proc3.returncode == 0:
        for line in proc3.stdout.splitlines():
            segs = line.split("\t")
            if len(segs) < 3 or not segs[0].strip():
                continue
            stats["files"] += 1
            if segs[0] != "-":
                try:
                    stats["insertions"] += int(segs[0])
                except ValueError:
                    pass
            if segs[1] != "-":
                try:
                    stats["deletions"] += int(segs[1])
                except ValueError:
                    pass
    return jsonify({"ok": True, "repo": root, "commit": commit,
                    "files": files, "truncated": truncated, "stats": stats})


@bp.route("/api/git/commit", methods=["POST"])
def api_git_commit():
    data = request.get_json(silent=True) or {}
    root, err = _repo_root(data.get("repo") or "")
    if err:
        return _fail(err)
    if not root:
        return _fail("不是 Git 仓库")
    message = (data.get("message") or "").strip()
    amend = bool(data.get("amend"))          # 提交（修改）：git commit --amend
    if not message and not amend:
        return _fail("提交信息不能为空")
    commit_all = data.get("all")

    # 提交前给出可操作的友好提示，避免直接抛出 git 原生长文本错误
    # （amend 模式允许暂存区为空：仅修改上次提交信息也算合法操作）
    status_proc, status_err = _git(root, ["status", "--porcelain=v1", "-z", "-b", "--untracked-files=all"])
    if not status_err and status_proc.returncode == 0 and not amend:
        _branch, files = _parse_status(status_proc.stdout)
        has_staged = any(f["x"] not in (" ", "?") for f in files)
        has_changed = any(f["y"] not in (" ", "?") and f["x"] in (" ", "?") for f in files)
        has_untracked = any(f["x"] == "?" and f["y"] == "?" for f in files)
        if not has_staged:
            if has_untracked:
                return _fail("没有已暂存的文件。请先在下方文件右侧点击 + 暂存，或点击分组标题右侧的 + 暂存全部，然后再提交。", 400)
            if has_changed and not commit_all:
                return _fail("存在未暂存的已跟踪改动。请先暂存文件，或勾选「包含已跟踪改动」后直接提交。", 400)
            return _fail("没有要提交的更改。", 400)

    if amend and not message:
        args = ["commit", "--amend", "--no-edit"]
    elif amend:
        args = ["commit", "-m", message, "--amend"]
    else:
        args = ["commit", "-m", message]
    if commit_all:
        args.insert(1, "-a")
    proc, err = _git(root, args)
    if err:
        return _fail(err, 500)
    if proc.returncode != 0:
        stderr = (proc.stdout + proc.stderr).strip() or "提交失败"
        # 对已知错误场景给出更直接的提示
        if "nothing added to commit" in stderr or "no changes added to commit" in stderr:
            return _fail("没有已暂存的文件。请先暂存要提交的文件，然后再提交。", 400)
        if _git_index_lock_error(proc):
            return _fail("Git 索引被锁住（.git/index.lock）。请确认没有其它 Git 程序正在操作此仓库；"
                         "若确认是上次异常退出遗留的锁，稍后重试即可（系统会在安全时自动清理）。"
                         "原始错误：" + stderr[:200], 500)
        return _fail(stderr, 500)
    out = (proc.stdout.strip().splitlines() or [""])[0]
    return jsonify({"ok": True, "message": out})


@bp.route("/api/git/file")
def api_git_file():
    """取某个版本下的文件内容（用于“源码”视图）。"""
    repo = request.args.get("path", "")
    rev = (request.args.get("rev") or "").strip()
    rel = (request.args.get("file") or "").strip()
    if rev.startswith("-") or not rel:
        return _fail("参数不合法")
    root, err = _repo_root(repo)
    if err:
        return _fail(err)
    if not root:
        return _fail("不是 Git 仓库")
    spec = f"{rev}:{rel}" if rev else f":{rel}"
    proc, err = _git(root, ["show", spec])
    if err:
        return _fail(err, 500)
    if proc.returncode != 0:
        return _fail(proc.stderr.strip() or "读取文件失败", 500)
    text = proc.stdout
    truncated = len(text) > _MAX_DIFF_BYTES
    return jsonify({"ok": True, "content": text[:_MAX_DIFF_BYTES], "truncated": truncated,
                    "ext": os.path.splitext(rel)[1].lower().lstrip(".")})


def _remote_op(verb, timeout):
    """执行 fetch / pull / push 并返回结果；若保存了 HTTPS Token，自动注入。"""
    data = request.get_json(silent=True) or {}
    root, err = _repo_root(data.get("repo") or "")
    if err:
        return _fail(err)
    if not root:
        return _fail("不是 Git 仓库")
    creds = _load_git_creds()

    # 检查 origin 是否已配置，并取出原始 URL
    proc_url, _ = _git(root, ["remote", "get-url", "origin"])
    if not proc_url or proc_url.returncode != 0:
        return jsonify({
            "ok": False,
            "error": "当前仓库没有配置远程仓库 origin。请先设置远程仓库，例如：\n\ngit remote add origin https://github.com/用户名/仓库名.git",
            "output": ""
        }), 400
    origin_url = proc_url.stdout.strip()
    auth_url = _auth_remote_url(origin_url, creds)

    proxy = _proxy_cfg(creds) if _is_http_remote(origin_url) else ""

    # 推送：先解析分支并立刻落一条「推送中」记录（含本次提交明细），
    # 这样点推送后记录面板马上出现并显示实时进度；探活失败也会回写失败原因
    branch, has_upstream = "", False
    push_commits = []
    hid = None
    if verb == "push":
        proc_br, _ = _git(root, ["rev-parse", "--abbrev-ref", "HEAD"])
        branch = (proc_br.stdout.strip() if proc_br and proc_br.returncode == 0 else "")
        proc_up, _ = _git(root, ["rev-parse", "--abbrev-ref", f"{branch}@{{upstream}}"])
        has_upstream = bool(proc_up and proc_up.returncode == 0)
        push_commits = _push_commit_list(root, branch, has_upstream)
        hid = _push_hist_start(root, branch, push_commits)

    # 先探直连端口：网络不通时立刻失败，避免 git 卡满 120s、
    # 用户反复点推送堆出一堆「推送中」记录
    reachable, why = _probe_remote(origin_url)
    use_proxy = ""
    if not reachable:
        if proxy:
            proxy_ok, proxy_why = _probe_proxy(proxy)
            if proxy_ok:
                use_proxy = proxy          # 直连不通、代理可用 → 直接走兜底代理
            else:
                why += "；兜底代理 " + _mask_proxy(proxy) + " 也不可用：" + proxy_why
        if not use_proxy:
            _push_hist_finish(hid, False, why)
            return jsonify({"ok": False, "error": why, "output": ""}), 400

    args = [verb]
    if verb == "fetch":
        args += ["--prune", "--progress", auth_url]
    elif verb == "push":
        # --progress：非终端（管道）下也输出进度行，供记录面板实时展示
        args += ["--progress"]
        # 分支没有上游时自动发布（push -u <url> <branch>）
        if not has_upstream and branch and branch != "HEAD":
            args += ["-u", auth_url, branch]
        else:
            args += [auth_url]
    else:  # pull
        args += ["--progress", auth_url]

    # 低速断开：连接建立后 20 秒内几乎没有数据（<1KB/s）就主动断，避免半死不活地挂着
    # 抓取 / 拉取 / 推送统一流式执行，进度实时写入 _REMOTE_LIVE
    lkey = _live_key(root, verb) if verb in ("fetch", "pull") else ("push|%s" % hid if hid else "")
    def _run(via_proxy):
        full = ["-c", "http.lowSpeedLimit=1000", "-c", "http.lowSpeedTime=20"] + args
        if lkey:
            return _git_live(root, full, timeout=timeout, proxy=via_proxy, lkey=lkey)
        return _git(root, full, timeout=timeout, proxy=via_proxy)

    proc, err = _run(use_proxy)
    used_fallback = False
    proxy_retry_msg = ""
    if (err or proc is None or proc.returncode != 0) and proxy and not use_proxy:
        # 端口探得通、但 git 仍失败（DNS 污染 / TLS 劫持 / 半通网络）→ 用兜底代理再试一次
        proxy_ok, _proxy_why = _probe_proxy(proxy)
        if proxy_ok:
            proc2, err2 = _run(proxy)
            if not err2 and proc2 is not None and proc2.returncode == 0:
                proc, err = proc2, err2
                use_proxy = proxy
                used_fallback = True
            else:
                proxy_retry_msg = (err2 or ((proc2.stdout or "") + (proc2.stderr or "")).strip())[:300]
    if err:
        msg = str(err)
        if proxy and not use_proxy:
            msg += "（直连失败后已尝试兜底代理 " + _mask_proxy(proxy) + "，仍未成功）"
        _push_hist_finish(hid, False, msg)
        return _fail(msg, 500)
    out = ((proc.stdout or "") + (proc.stderr or "")).strip()
    if used_fallback:
        out = "直连失败，已自动改用代理 " + _mask_proxy(proxy) + " 重试成功\n" + out
    elif use_proxy:
        out = "直连不可达，已直接使用代理 " + _mask_proxy(use_proxy) + "\n" + out
    if proc.returncode != 0:
        if proxy_retry_msg:
            out += "\n（兜底代理 " + _mask_proxy(proxy) + " 重试也失败：" + proxy_retry_msg + "）"
        # 输出为空时至少记下返回码，避免记录里只有一句干巴巴的「失败」
        _push_hist_finish(hid, False, out or f"git 进程异常退出（返回码 {proc.returncode}，无输出）")
        # 对常见错误给出更直接的提示
        lowered = out.lower()
        if "does not appear to be a git repository" in lowered or "could not resolve" in lowered:
            return jsonify({
                "ok": False,
                "error": "无法访问远程仓库 origin。请检查远程地址是否正确，或网络是否可达。",
                "output": out
            }), 400
        if ("permission denied" in lowered or "authentication failed" in lowered or
                "could not read username" in lowered or "could not read password" in lowered or
                "invalid username or token" in lowered or
                "没有那个设备或地址" in out):
            hint = "保存的 Token 已失效或被撤销，请到 GitHub 重新生成后填入「设置 → Git 认证」"
            if "invalid username or token" not in lowered:
                hint = ("请到「设置 → Git 认证」填写 Personal Access Token，"
                        "或在远程地址中使用 https://<Token>@github.com/用户名/仓库名.git")
            return jsonify({
                "ok": False,
                "error": "访问远程仓库需要认证。" + hint,
                "output": out
            }), 400
        return jsonify({"ok": False, "error": out or f"{verb} 失败", "output": out}), 500
    _push_hist_finish(hid, True, out)
    return jsonify({"ok": True, "output": out})


@bp.route("/api/git/fetch", methods=["POST"])
def api_git_fetch():
    return _remote_op("fetch", 60)


@bp.route("/api/git/pull", methods=["POST"])
def api_git_pull():
    return _remote_op("pull", 60)


@bp.route("/api/git/branch/upstream", methods=["POST"])
def api_git_branch_upstream():
    """把当前分支关联到远程同名分支：fetch 一次 + 设置 upstream。

    仓库从没成功抓取/推送过时，本地既没有 origin/分支 引用、也没有上游配置，
    界面上就会显示「未关联」，远程提交说明也取不到——这个接口一次补齐。
    """
    data = request.get_json(silent=True) or {}
    root, err = _repo_root(data.get("repo") or "")
    if err:
        return _fail(err)
    if not root:
        return _fail("不是 Git 仓库")
    creds = _load_git_creds()
    pb, _e = _git(root, ["rev-parse", "--abbrev-ref", "HEAD"], timeout=5)
    if not pb or pb.returncode != 0 or not (pb.stdout or "").strip():
        return _fail("无法读取当前分支")
    branch = pb.stdout.strip()
    pu, _e = _git(root, ["remote", "get-url", "origin"], timeout=5)
    origin_url = (pu.stdout or "").strip() if pu and pu.returncode == 0 else ""
    if not origin_url:
        return _fail("当前仓库没有配置远程仓库 origin")
    url = _auth_remote_url(origin_url, creds)
    proxy = _proxy_cfg(creds) if _is_http_remote(origin_url) else ""
    refspec = branch + ":refs/remotes/origin/" + branch
    proc, e = _git(root, ["fetch", url, refspec], timeout=60, proxy=proxy)
    if (e or not proc or proc.returncode != 0) and proxy:
        proc, e = _git(root, ["fetch", url, refspec], timeout=60)   # 代理失败再直连一次
    if e or not proc or proc.returncode != 0:
        msg = e or ((proc.stdout or "") + (proc.stderr or "")).strip()
        return _fail("抓取远程分支失败：" + _mask_url_cred(msg)[:300], 500)
    p2, e2 = _git(root, ["branch", "--set-upstream-to=origin/" + branch, branch], timeout=10)
    if e2 or not p2 or p2.returncode != 0:
        msg = e2 or ((p2.stdout or "") + (p2.stderr or "")).strip()
        return _fail("设置关联分支失败：" + _mask_url_cred(msg)[:300], 500)
    _REMOTE_HEAD_CACHE.pop((root, branch), None)     # 清缓存，版本信息立即刷新
    return jsonify({"ok": True, "branch": branch, "output": "已关联 origin/" + branch})


@bp.route("/api/git/remote/live")
def api_git_remote_live():
    """抓取 / 拉取的实时进度（供工具栏按钮悬浮框轮询）。

    status: idle=没执行过 / running=进行中 / done=完成 / fail=失败；lines 为最近几行输出。
    """
    repo = request.args.get("repo", "")
    verb = (request.args.get("verb") or "").strip().lower()
    if verb not in ("fetch", "pull"):
        return _fail("参数不合法")
    root, err = _repo_root(repo)
    if err:
        return _fail(err)
    creds = _load_git_creds()
    live = _REMOTE_LIVE.get(_live_key(root or "", verb)) or {}
    lines = [_mask_url_cred(ln) for ln in (live.get("lines") or [])]
    # 版本信息：本地 / 远程最新提交（哈希、说明、时间）、领先落后、远程地址（脱敏）
    info = {}
    try:
        pb, _e = _git(root, ["rev-parse", "--abbrev-ref", "HEAD"], timeout=5)
        if pb and pb.returncode == 0:
            info["branch"] = pb.stdout.strip()
        branch = info.get("branch") or ""
        ph, _e = _git(root, ["rev-parse", "--short", "HEAD"], timeout=5)
        if ph and ph.returncode == 0:
            info["head"] = ph.stdout.strip()
        pl, _e = _git(root, ["log", "-1", "--format=%s%x09%cI"], timeout=5)
        if pl and pl.returncode == 0 and pl.stdout:
            parts = pl.stdout.strip().split("\t", 1)
            if len(parts) == 2:
                info["head_subject"], info["head_time"] = parts
        psb, _e = _git(root, ["status", "-sb"], timeout=5)
        if psb and psb.returncode == 0 and psb.stdout:
            # 注意：git 输出随系统语言变化，中文环境是「[领先 1]」「[落后 2]」
            first = psb.stdout.splitlines()[0]
            m = re.search(r"(?:ahead|领先)\s*(\d+)", first)
            if m:
                info["ahead"] = int(m.group(1))
            m = re.search(r"(?:behind|落后)\s*(\d+)", first)
            if m:
                info["behind"] = int(m.group(1))
            # "## main" 而没有 "main...origin/main"：本地分支没有关联远程跟踪分支
            if first.startswith("## ") and "..." not in first:
                info["no_upstream"] = True
        pu, _e = _git(root, ["remote", "get-url", "origin"], timeout=5)
        origin_url = pu.stdout.strip() if pu and pu.returncode == 0 else ""
        if origin_url:
            info["remote"] = _mask_url_cred(origin_url)
        # 远程分支最新提交：先取本地 origin/分支 的记录（含说明/时间）
        if branch:
            prl, _e = _git(root, ["log", "-1", "--format=%h%x09%s%x09%cI", "origin/" + branch], timeout=5)
            if prl and prl.returncode == 0 and prl.stdout:
                parts = prl.stdout.strip().split("\t", 2)
                if len(parts) == 3:
                    info["remote_head"], info["remote_subject"], info["remote_time"] = parts
            # 在线查远程真实最新 hash（成功缓存 60s / 失败 15s；失败回落本地 origin/分支 记录）
            ck = (root, branch)
            now = time.time()
            cached = _REMOTE_HEAD_CACHE.get(ck)
            # 刚完成过一次抓取 / 拉取 → 缓存已过期，强制重新在线查
            if cached and live.get("ts") and cached[0] < live["ts"]:
                cached = None
            if not cached or now - cached[0] > (60 if cached[2] else 15):
                online = ""
                if origin_url and ck not in _REMOTE_HEAD_INFLIGHT:
                    _REMOTE_HEAD_INFLIGHT.add(ck)   # 防止轮询重叠时并发重复在线查询
                    try:
                        url = _auth_remote_url(origin_url, creds)
                        args = ["ls-remote", url, "refs/heads/" + branch]
                        px = _proxy_cfg(creds) if _is_http_remote(origin_url) else ""
                        plr = None
                        if px:
                            plr, _e = _git(root, args, timeout=12, proxy=px)
                            if not (plr and plr.returncode == 0):
                                plr, _e = _git(root, args, timeout=12)
                        else:
                            plr, _e = _git(root, args, timeout=12)
                        if plr and plr.returncode == 0 and plr.stdout.strip():
                            online = plr.stdout.split()[0]
                    finally:
                        _REMOTE_HEAD_INFLIGHT.discard(ck)
                cached = (now, online, bool(online))
                _REMOTE_HEAD_CACHE[ck] = cached
            if cached and cached[1]:
                info["remote_head"] = cached[1][:7]
                info["remote_fresh"] = cached[2]
    except Exception:
        pass
    files, stat = [], ""
    # 拉取完成后给出「本次更新了哪些文件」：HEAD@{1} 是 pull 前的位置
    if (live.get("status") == "done" and verb == "pull" and root):
        try:
            pf, _e = _git(root, ["diff", "--name-status", "HEAD@{1}", "HEAD"], timeout=10)
            if pf and pf.returncode == 0:
                files = [ln for ln in (pf.stdout or "").splitlines() if ln.strip()]
            pst, _e = _git(root, ["diff", "--stat", "HEAD@{1}", "HEAD"], timeout=10)
            if pst and pst.returncode == 0:
                out = [ln for ln in (pst.stdout or "").splitlines() if ln.strip()]
                stat = out[-1] if out else ""
        except Exception:
            pass
    return jsonify({"ok": True, "status": live.get("status") or "idle",
                    "lines": lines, "ts": live.get("ts") or 0,
                    "hist": live.get("hist") or [],
                    "files": files, "stat": stat, "info": info})


@bp.route("/api/git/push", methods=["POST"])
def api_git_push():
    return _remote_op("push", 60)


_PUSH_HIST_KEEP = 2000                   # 推送记录最多保留条数（超出从旧到新删）
_ACTIVE_PUSH = set()                     # 本进程正在执行的推送记录 id（用来识别僵尸 running）

# git 推送 / 抓取的进度行（英文或中文 locale）：
#   "对象计数中: 22% (37/167)" / "Counting objects:  22% (37/167)" / "枚举对象中: 3, 完成."
# 这些行只适合实时展示进度，不应写进推送记录的最终输出里刷屏
_RE_GIT_PROGRESS_LINE = re.compile(
    r"^\s*(?:"
    r"(?:Counting|Compressing|Writing|Receiving|Resolving|Enumerating) objects"
    r"|Delta compression using"
    r"|Total \d+"
    r"|对象计数中|压缩对象中|写入对象中|接收对象中|解析增量中|枚举对象中"
    r"|使用 \d+ 个线程进行压缩|总共 \d+"
    r")"
)
_RE_GIT_PROGRESS_ANY = re.compile(r"\d+%\s*\(\d+/\d+\)")


def _push_clean_output(detail):
    """去掉推送输出里的进度刷屏行，保留 To / 分支 / 报错等有信息量的内容。"""
    kept = []
    for ln in str(detail or "").splitlines():
        s = ln.strip()
        if not s:
            continue
        if _RE_GIT_PROGRESS_LINE.match(s) or _RE_GIT_PROGRESS_ANY.search(s):
            continue
        kept.append(ln.rstrip())
    return "\n".join(kept)


def _cleanup_orphan_pushes():
    """进程启动时把上次运行遗留的「推送中」全部标记为中断。

    本进程刚启动，不可能有正在执行的推送；这些记录只会让人误以为还在推、
    或者让推送记录面板里一直有旋转图标。
    """
    try:
        with store_tx() as conn:
            conn.execute(
                "UPDATE git_push_history SET ok=0, status='fail', "
                "detail=CASE WHEN detail='' OR detail IS NULL THEN ? ELSE detail END "
                "WHERE status='running'",
                ("推送中断（服务重启或进程结束）；若远程仓库已有这些提交，可忽略此记录",))
    except Exception as e:                                  # noqa: BLE001
        _log.warning("清理遗留推送记录失败：%s", e)


_cleanup_orphan_pushes()


def _push_commit_list(root, branch, has_upstream):
    """本次推送将包含的提交明细（最多 20 条），用于推送记录里展示提交说明 / 文件变更统计。

    有上游：上游旧位置..HEAD 之间的提交；首次发布（无上游）：本地尚不在任何远程上的提交。
    """
    try:
        if has_upstream and branch:
            proc_old, _ = _git(root, ["rev-parse", f"{branch}@{{upstream}}"])
            old_sha = (proc_old.stdout.strip() if proc_old and proc_old.returncode == 0 else "")
            if not old_sha:
                return []
            spec = [f"{old_sha}..HEAD"]
        else:
            spec = ["--branches", "--not", "--remotes"]
        proc, _ = _git(root, ["log", "-n", "20", "--date=iso",
                              "--pretty=format:%h%x1f%an%x1f%ad%x1f%s",
                              "--shortstat"] + spec)
        if not proc or proc.returncode != 0:
            return []
        out, cur = [], None
        for ln in (proc.stdout or "").splitlines():
            if "\x1f" in ln:
                h, a, d, s = (ln.split("\x1f") + ["", "", "", ""])[:4]
                cur = {"h": h.strip(), "a": a.strip(), "d": d.strip(), "s": s.strip(), "st": ""}
                out.append(cur)
            elif cur is not None and "changed" in ln:
                cur["st"] = ln.strip()
        return out
    except Exception:                                       # noqa: BLE001
        return []


def _push_hist_start(repo, branch, commits):
    """push 开始时先落一条「推送中」记录（含提交明细），返回记录 id；失败返回 None 不影响主流程。

    顺带清理遗留的僵尸记录：服务重启 / 进程被杀会让旧记录永远停在「推送中」，
    超过 30 分钟仍是 running 的一律标记为失败。
    """
    try:
        # 时间阈值在 Python 里算好再传参：SQLite / MySQL 都兼容
        # （datetime('now','localtime') 是 SQLite 方言，MySQL 下会直接报错导致记录写不进去）
        cutoff = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() - 30 * 60))
        with store_tx() as conn:
            conn.execute(
                "UPDATE git_push_history SET ok=0, status='fail', "
                "detail=CASE WHEN detail='' OR detail IS NULL THEN '推送中断（服务重启或进程被杀）' ELSE detail END "
                "WHERE status='running' AND ts <= ?", (cutoff,))
            cur = conn.execute(
                "INSERT INTO git_push_history (ts, repo, branch, ok, status, commits, detail) "
                "VALUES (?,?,?,?,?,?,?)",
                (time.strftime("%Y-%m-%d %H:%M:%S"), repo, branch or "", 0, "running",
                 json.dumps(commits or [], ensure_ascii=False)[:8000], ""))
            hid = cur.lastrowid
        _ACTIVE_PUSH.add(hid)
        return hid
    except Exception as e:                                  # noqa: BLE001
        _log.warning("保存推送记录失败：%s", e)
        return None


def _push_hist_finish(hid, ok, detail):
    """push 结束后把记录回写为成功 / 失败，并清掉该次推送的实时进度缓存。

    detail 去掉刷屏的进度行并放宽长度上限，避免最终结果（To / 分支 / 报错）
    被进度行挤到 600 字截断之外；同时把可能带出的远程凭据打码。
    """
    if not hid:
        return
    _ACTIVE_PUSH.discard(hid)
    _REMOTE_LIVE.pop("push|%s" % hid, None)
    clean = _mask_url_cred(_push_clean_output(detail)).strip()[:4000]
    try:
        with store_tx() as conn:
            conn.execute("UPDATE git_push_history SET ok=?, status=?, detail=? WHERE id=?",
                         (1 if ok else 0, "ok" if ok else "fail",
                          clean, hid))
    except Exception as e:                                  # noqa: BLE001
        _log.warning("更新推送记录失败：%s", e)


@bp.route("/api/git/push/history", methods=["GET"])
def api_git_push_history_list():
    """推送记录（按时间倒序）。`?repo=` 只看该仓库，省略则返回全部；`?limit=` 默认 100。"""
    repo = str(request.args.get("repo") or "").strip()
    try:
        limit = int(request.args.get("limit", 100))
    except (TypeError, ValueError):
        limit = 100
    limit = max(1, min(limit, 500))
    # 清理僵尸「推送中」：本进程没有在执行、且已超过推送超时（120s）的记录，
    # 一定是服务重启 / 进程被杀留下的。直接标成「推送中断」，否则会一直显示“推送中”，
    # 让人误以为还没推成功、需要重新推送。
    try:
        # 时间阈值在 Python 里算好再传参（SQLite / MySQL 都兼容，避免 SQLite 方言 datetime() 在 MySQL 报错）
        cutoff150 = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() - 150))
        with store_tx() as conn:
            if _ACTIVE_PUSH:
                rows = conn.execute(
                    "SELECT id FROM git_push_history WHERE status='running' "
                    "AND ts <= ?", (cutoff150,)).fetchall()
            else:
                # 本进程没有任何推送在执行：所有 running 都是上次运行留下的
                rows = conn.execute(
                    "SELECT id FROM git_push_history WHERE status='running'").fetchall()
            for r in rows:
                if r["id"] in _ACTIVE_PUSH:
                    continue
                conn.execute(
                    "UPDATE git_push_history SET ok=0, status='fail', "
                    "detail=CASE WHEN detail='' OR detail IS NULL THEN ? ELSE detail END WHERE id=?",
                    ("推送中断（服务重启或进程结束）；若远程仓库已有这些提交，可忽略此记录", r["id"]))
    except Exception as e:                                  # noqa: BLE001
        _log.warning("清理僵尸推送记录失败：%s", e)
    sql = "SELECT id, ts, repo, branch, ok, status, commits, detail FROM git_push_history "
    args = ()
    if repo:
        sql += "WHERE repo=? "
        args = (repo,)
    sql += "ORDER BY id DESC LIMIT ?"
    args += (limit,)
    try:
        conn = store_conn()
        try:
            rows = conn.execute(sql, args).fetchall()
        finally:
            conn.close()
    except Exception as e:                                  # noqa: BLE001
        _log.warning("读取推送记录失败：%s", e)
        return jsonify({"error": "读取推送记录失败：%s" % e}), 500
    # 推送中的记录附带实时输出行（git stderr 进度），供记录面板展示进度条 / 日志
    items = []
    for r in rows:
        d = dict(r)
        if d.get("status") == "running":
            live = _REMOTE_LIVE.get("push|%s" % d["id"]) or {}
            d["live"] = [_mask_url_cred(ln) for ln in (live.get("lines") or [])][-8:]
        items.append(d)
    return jsonify({"items": items, "total": len(items)})


@bp.route("/api/git/push/history", methods=["DELETE"])
def api_git_push_history_delete():
    """清空推送记录：`?id=N` 删一条；`?repo=` 清该仓库；`?all=1` 全清。"""
    hid = request.args.get("id", type=int)
    repo = str(request.args.get("repo") or "").strip()
    all_flag = str(request.args.get("all") or "").lower() in ("1", "true", "yes")
    if not (hid or repo or all_flag):
        return jsonify({"error": "缺少 id / repo / all 参数"}), 400
    try:
        with store_tx() as conn:
            if hid:
                conn.execute("DELETE FROM git_push_history WHERE id=?", (hid,))
            elif repo:
                conn.execute("DELETE FROM git_push_history WHERE repo=?", (repo,))
            else:
                conn.execute("DELETE FROM git_push_history")
    except Exception as e:                                  # noqa: BLE001
        _log.warning("删除推送记录失败：%s", e)
        return jsonify({"error": "删除失败：%s" % e}), 500
    return jsonify({"ok": True})


@bp.route("/api/git/remote", methods=["GET", "POST"])
def api_git_remote():
    """查看 / 设置远程仓库（默认 origin）。"""
    if request.method == "GET":
        repo = request.args.get("path", "")
        root, err = _repo_root(repo)
        if err:
            return _fail(err)
        if not root:
            return _fail("不是 Git 仓库")
        proc, err = _git(root, ["remote", "-v"])
        if err:
            return _fail(err, 500)
        remotes = []
        for line in (proc.stdout or "").splitlines():
            parts = line.split()
            if len(parts) >= 3:
                remotes.append({"name": parts[0], "url": parts[1], "type": parts[2].strip("()")})
        return jsonify({"ok": True, "remotes": remotes, "repo": root})

    data = request.get_json(silent=True) or {}
    root, err = _repo_root(data.get("repo") or "")
    if err:
        return _fail(err)
    if not root:
        return _fail("不是 Git 仓库")
    name = (data.get("name") or "origin").strip()
    url = (data.get("url") or "").strip()
    if not url:
        return _fail("远程仓库地址不能为空")
    proc, _ = _git(root, ["remote", "get-url", name])
    exists = bool(proc and proc.returncode == 0)
    proc, err = _git(root, ["remote", "set-url" if exists else "add", name, url])
    if err:
        return _fail(err, 500)
    if proc.returncode != 0:
        return _fail(proc.stderr.strip() or "设置远程仓库失败", 500)
    return jsonify({"ok": True, "message": ("已更新" if exists else "已添加") + "远程仓库 " + name})


@bp.route("/api/git/remote/test", methods=["POST"])
def api_git_remote_test():
    """测试远程仓库地址是否可访问，并返回默认分支信息；支持临时传入 credentials。"""
    data = request.get_json(silent=True) or {}
    root, err = _repo_root(data.get("repo") or "")
    if err:
        return _fail(err)
    if not root:
        return _fail("不是 Git 仓库")
    url = (data.get("url") or "").strip()
    if not url:
        return _fail("远程仓库地址不能为空")
    # 优先使用请求里传入的临时 credentials，其次使用已保存的 credentials
    creds = data.get("credentials")
    if not isinstance(creds, dict):
        creds = _load_git_creds()
    url = _auth_remote_url(url, creds)
    # 兜底代理：先直连测试，直连失败（且代理端口可连）再走代理测一次；SSH 远程不适用
    proxy = _proxy_cfg(creds) if _is_http_remote(url) else ""
    # token 在线校验：public 仓库 ls-remote 匿名也能成功，不做这一步
    # 「测试连接」会假成功，推送时才暴雷（GitHub 401 Invalid username or token）
    if url.startswith("https://github.com/") and (creds or {}).get("type") == "https_token":
        tok = (creds.get("token") or "").strip()
        if tok:
            ok, info = _verify_github_token(tok, proxy=proxy)
            if not ok:
                return _fail("Token 校验失败：" + info, 400)
    proc, err = _git(root, ["ls-remote", "--symref", url, "HEAD"], timeout=20)
    via = "direct"
    if proxy and (err or proc is None or proc.returncode != 0) and _probe_proxy(proxy)[0]:
        proc2, err2 = _git(root, ["ls-remote", "--symref", url, "HEAD"], timeout=20, proxy=proxy)
        if not err2 and proc2 is not None and proc2.returncode == 0:
            proc, err = proc2, err2
            via = "proxy"
    if err:
        if err == "git 命令执行超时":
            return jsonify({
                "ok": False,
                "error": "连接远程仓库超时。如果是 HTTPS 私有仓库，请先到「设置 → Git 认证」填写 Token，或把地址改为 https://<Token>@github.com/用户名/仓库名.git。",
                "output": ""
            }), 400
        return _fail(err, 500)
    out = ((proc.stdout or "") + (proc.stderr or "")).strip()
    if proc.returncode != 0:
        lowered = out.lower()
        if "could not resolve" in lowered or "could not connect" in lowered or "unable to access" in lowered:
            return jsonify({
                "ok": False,
                "error": "无法访问该远程仓库，请检查地址是否正确或网络是否可达。",
                "output": out
            }), 400
        if ("authentication failed" in lowered or "permission denied" in lowered or
                "could not read username" in lowered or "could not read password" in lowered or
                "terminal prompts disabled" in lowered or
                "没有那个设备或地址" in out):
            return jsonify({
                "ok": False,
                "error": "认证失败，请检查是否有该仓库的访问权限。请到「设置 → Git 认证」填写 HTTPS Token，或将远程地址设为 https://<Token>@github.com/用户名/仓库名.git。",
                "output": out
            }), 400
        return jsonify({"ok": False, "error": out or "连接失败", "output": out}), 400
    default_branch = ""
    m = re.search(r"ref:\s*refs/heads/(\S+)", proc.stdout or "")
    if m:
        default_branch = m.group(1)
    return jsonify({
        "ok": True,
        "output": out,
        "default_branch": default_branch,
        "via": via,
        "message": "连接成功" +
                   ("（经代理 " + _mask_proxy(proxy) + "）" if via == "proxy" else "") +
                   (("，默认分支：" + default_branch) if default_branch else "")
    })


@bp.route("/api/git/credentials", methods=["GET"])
def api_git_credentials_get():
    """读取已保存的 Git 认证信息（Token / 带认证的代理地址脱敏返回）。"""
    creds = _load_git_creds()
    return jsonify(dict({
        "ok": True,
        "type": creds.get("type") or "none",
        "username": creds.get("username") or "",
        "token": _mask_token(creds.get("token") or ""),
        "host": creds.get("host") or "",
        "has_token": bool(creds.get("token")),
    }, **_proxy_public(creds)))


@bp.route("/api/git/credentials", methods=["POST"])
def api_git_credentials_post():
    """保存 Git 认证信息；Token 留空表示沿用旧值。"""
    data = request.get_json(silent=True) or {}
    creds = _load_git_creds()
    cred_type = (data.get("type") or "none").strip()
    if cred_type not in ("none", "https_token"):
        return _fail("不支持的认证类型")
    creds["type"] = cred_type
    if cred_type == "https_token":
        username = (data.get("username") or "").strip()
        host = (data.get("host") or "").strip()
        # 前端以 RSA 密文提交（tp1: 前缀），这里先解出明文
        token = transport.unwrap(data.get("token") or "").strip()
        if username:
            creds["username"] = username
        else:
            creds.pop("username", None)
        if host:
            creds["host"] = host
        else:
            creds.pop("host", None)
        if token:
            creds["token"] = token
    else:
        creds.pop("token", None)
        creds.pop("username", None)
        creds.pop("host", None)

    # 兜底代理：地址留空时——勾选中且是「脱敏回传」的旧值则沿用，否则视为清空
    proxy_on = bool(data.get("proxy_fallback"))
    keep_old = bool(data.get("proxy_keep"))
    # 前端同样以 RSA 密文提交代理地址（可能含用户名密码）
    proxy_url = transport.unwrap(data.get("proxy_url") or "").strip()
    if proxy_url and "***" not in proxy_url:
        norm = _normalize_proxy(proxy_url)
        if not norm:
            return _fail("代理地址格式不正确，示例：http://127.0.0.1:7890 或 socks5://127.0.0.1:1080")
        creds["proxy_url"] = norm
    elif keep_old and proxy_on and (creds.get("proxy_url") or "").strip():
        pass                                   # 含账号密码的地址被脱敏返回，留空 = 沿用
    else:
        creds.pop("proxy_url", None)
    if proxy_on and not (creds.get("proxy_url") or "").strip():
        return _fail("已启用兜底代理，请填写代理地址，例如 http://127.0.0.1:7890")
    creds["proxy_fallback"] = "1" if proxy_on else "0"

    _save_git_creds(creds)
    return jsonify(dict({
        "ok": True,
        "type": creds["type"],
        "token": _mask_token(creds.get("token") or ""),
        "has_token": bool(creds.get("token")),
        "username": creds.get("username") or "",
        "host": creds.get("host") or "",
    }, **_proxy_public(creds)))


@bp.route("/api/git/gitignore", methods=["POST"])
def api_git_gitignore():
    """把默认忽略规则写入仓库的 .gitignore（已存在则只追加缺少的行）。"""
    data = request.get_json(silent=True) or {}
    root, err = _repo_root(data.get("repo") or "")
    if err:
        return _fail(err, 500)
    if not root:
        return _fail("不是 Git 仓库")
    path = os.path.join(root, ".gitignore")
    lines = []
    if os.path.isfile(path):
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                lines = f.read().splitlines()
        except OSError as e:
            return _fail(f"读取 .gitignore 失败：{e}", 500)
    have = {l.strip() for l in lines}
    add = [l for l in _GITIGNORE_LINES if l.strip() not in have and not l.startswith("#")]
    if not add:
        return jsonify({"ok": True, "added": 0, "path": path})
    try:
        with open(path, "a", encoding="utf-8") as f:
            if lines and lines[-1].strip():
                f.write("\n")
            if not lines:
                f.write(_GITIGNORE_LINES[0] + "\n")
            f.write("\n".join(add) + "\n")
    except OSError as e:
        return _fail(f"写入 .gitignore 失败：{e}", 500)
    return jsonify({"ok": True, "added": len(add), "path": path})


@bp.route("/api/git/init", methods=["POST"])
def api_git_init():
    data = request.get_json(silent=True) or {}
    target = data.get("repo") or ""
    if not target or not os.path.isdir(target):
        return _fail("目录不存在")
    if not _git_exe():
        return _fail("未找到 git 命令，请先安装 Git")
    proc, err = _git(target, ["init"])
    if err:
        return _fail(err, 500)
    if proc.returncode != 0:
        return _fail(proc.stderr.strip() or "初始化失败", 500)
    return jsonify({"ok": True, "message": proc.stdout.strip().splitlines()[0] if proc.stdout.strip() else "已初始化"})
