"""V2Ray / Xray / sing-box 运行管理：拉取订阅、生成配置、启动 / 停止内核、状态与日志。

进程模型：本模块在 Flask 进程内维护一个单例，负责拉起一个内核子进程
（xray / v2ray / sing-box，类型由可执行文件名判定，见 v2raycfg.core_kind）。
子进程用独立的会话（start_new_session=True）启动，因此不会随请求结束而退出；
父进程重启后靠 data/v2ray/state.json 里的 pid 重新「接管」上一个子进程。

对外接口：
    status()                      汇总状态（内核 / 进程 / 入站 / 分享地址）
    start(node_id)                按节点生成配置并启动
    stop()                        停止内核
    restart()                     重启（沿用当前节点）
    traffic()                     实时网速 + 各节点 / 总流量统计（持久化在库里）
    reset_traffic()               流量统计清零
    log_tail(lines)               读取运行日志末尾若干行
    clear_log()                   清空运行日志
    fetch_subscription(sub)       拉取并解析一个订阅，返回 (链接列表, 错误信息)
    fetch_and_store(sub)          拉取订阅并把节点写入库（覆盖该订阅旧节点）
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed

import gzip
import ipaddress
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

from ... import config
from ...log import get_logger
from ..common import proxyutil, secret
from . import v2raycfg, v2raydb

_log = get_logger()

_DIR = os.path.join(config.DATA_ROOT, "v2ray")
_CONFIG_FILE = os.path.join(_DIR, "config.json")
_LOG_FILE = os.path.join(_DIR, "xray.log")
_CONN_LOG = os.path.join(_DIR, "conn_events.log")   # 节点连接情况日志（手动 / 自动切换 / 验证 / 回收站）
_STATE_FILE = os.path.join(_DIR, "state.json")
_CORE_DIR = os.path.join(_DIR, "core")
_VERSIONS_DIR = os.path.join(_DIR, "versions")   # 多版本共存：data/v2ray/versions/v<版本号>/

# 版本目录里可能出现的内核可执行文件名（xray / v2ray / sing-box 三种）
_EXE_NAMES = ("xray", "xray.exe", "v2ray", "v2ray.exe", "sing-box", "sing-box.exe")
# 内核输出里的终端颜色控制符（sing-box 的 FATAL/WARN 带颜色）
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")

_LOG_MAX = 512 * 1024          # 运行日志超过此大小就截断（保留末尾）
_lock = threading.RLock()
_proc = None                   # 当前子进程句柄（本进程内）
_meta = {}                     # 当前运行的元信息：node_id / node_name / started_at / core / config
_boot_checked = False


def _ensure_dir():
    os.makedirs(_CORE_DIR, exist_ok=True)


# ---------------------------------------------------------------------------
# 状态文件（跨进程重启接管）
# ---------------------------------------------------------------------------

def _read_state() -> dict:
    try:
        with open(_STATE_FILE, "r", encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_state(d: dict):
    _ensure_dir()
    try:
        tmp = _STATE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=2)
        os.replace(tmp, _STATE_FILE)
    except OSError as e:
        _log.warning("写入 V2Ray 状态文件失败: %s", e)


def _pid_alive(pid: int) -> bool:
    """判断 pid 是否仍存活，且确实是内核进程（避免 pid 被复用误判）。"""
    if not pid or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except PermissionError:
        # 进程存在但属主不同（如内核以 root 运行、Flask 以普通用户运行）：
        # kill(pid, 0) 会抛 EPERM，这恰恰说明进程活着，不能当成已死。
        pass
    except OSError:
        return False
    try:
        with open("/proc/%d/cmdline" % pid, "rb") as f:
            cmd = f.read().decode("utf-8", "replace")
    except OSError:
        return True                 # 读不到 cmdline（非 Linux）时按存活处理
    return "xray" in cmd or "v2ray" in cmd or "sing-box" in cmd


def _proc_mem(pid: int) -> int:
    """内核进程的常驻内存（字节）；取不到（非 Linux / 进程已退出）返回 0。"""
    if not pid:
        return 0
    try:
        with open("/proc/%d/status" % pid, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return 0


def _kernel_pid() -> int:
    """当前内核进程 pid（本进程拉起或接管的）；没在跑返回 0。"""
    if _proc is not None and _proc.poll() is None:
        return _proc.pid
    pid = int(_read_state().get("pid") or 0)
    return pid if pid and _pid_alive(pid) else 0


def _boot_check():
    """首次调用时，尝试接管上次遗留的内核进程（父进程重启场景）。"""
    global _boot_checked, _meta
    if _boot_checked:
        return
    _boot_checked = True
    st = _read_state()
    pid = int(st.get("pid") or 0)
    if pid and _pid_alive(pid):
        _meta = {"node_id": st.get("node_id", ""), "node_name": st.get("node_name", ""),
                 "started_at": float(st.get("started_at") or 0), "core": st.get("core", ""),
                 "external": True}
        _log.info("接管已运行的 V2Ray 内核进程 pid=%s", pid)
        return
    if pid:
        try:
            os.remove(_STATE_FILE)
        except OSError:
            pass
    # state.json 丢失（父进程重启 / 上次异常退出）但内核仍在监听业务端口：
    # 扫描该端口，若发现是本项目主代理内核，写入 state 接管，界面即可正确显示运行中，
    # 而不是一边实际在跑、一边显示「未运行」还误报端口冲突。
    settings = _settings()
    port = int(settings.get("socks_port") or 10808)
    for proc in _own_core_procs():
        if port not in proc["ports"]:
            continue
        base = os.path.basename(proc["config"])
        # 排除本地服务端节点内核（配置是 srv-*.json / server-config.json）
        if base.startswith("srv-") or base == "server-config.json":
            continue
        cand = proc["pid"]
        _meta = {"node_id": str(settings.get("active_node") or ""), "node_name": "",
                 "started_at": time.time(), "core": "", "external": True}
        _write_state({"pid": cand, "node_id": _meta["node_id"],
                      "started_at": _meta["started_at"], "core": ""})
        _log.info("state 缺失，已按配置端口接管主代理内核 pid=%s", cand)
        break


# ---------------------------------------------------------------------------
# 入站端口 / 分享地址
# ---------------------------------------------------------------------------

def _port_free(port: int) -> bool:
    """端口是否空闲（未监听）。"""
    if not port:
        return False
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("0.0.0.0", int(port)))
        return True
    except OSError:
        return False
    finally:
        s.close()


def _own_core_procs() -> list:
    """扫描本机所有「本项目 data/v2ray 配置」的内核进程。

    返回 [{'pid':int, 'config':str, 'ports':set(int)}]。不依赖读取 /proc/<pid>/fd
    （非 root 读不到 root 内核的 fd），而是从进程 cmdline 里的 -c 配置文件读出
    监听端口，因此普通权限也能准确识别自家内核占用的端口。
    """
    out = []
    cfg_dir = os.path.normpath(_DIR).replace("\\", "/")
    try:
        names = [n for n in os.listdir("/proc") if n.isdigit()]
    except OSError:
        return out
    for name in names:
        pid = int(name)
        if pid == os.getpid():
            continue
        try:
            with open("/proc/%d/cmdline" % pid, "rb") as f:
                argv = f.read().decode("utf-8", "replace").split("\0")
        except OSError:
            continue
        if not any(x in " ".join(argv) for x in ("xray", "v2ray", "sing-box")):
            continue
        # 取 -c 指定的配置文件路径
        config_path = ""
        if "-c" in argv:
            i = argv.index("-c")
            if i + 1 < len(argv):
                config_path = argv[i + 1]
        if not config_path or cfg_dir not in config_path.replace("\\", "/"):
            continue
        # 从配置里读监听端口（inbounds[].port）
        ports = set()
        try:
            with open(config_path, "r", encoding="utf-8") as f:
                conf = json.load(f)
            for ib in (conf.get("inbounds") or []):
                p = int((ib or {}).get("port") or 0)
                if p:
                    ports.add(p)
        except (OSError, ValueError, TypeError):
            pass
        out.append({"pid": pid, "config": config_path, "ports": ports})
    return out


def _is_own_core(pid: int) -> bool:
    """PID 是否为本模块拉起的内核进程：cmdline 指向本项目 data/v2ray 下的配置。"""
    return any(p["pid"] == pid for p in _own_core_procs())


def _reap_orphan_cores(port: int, keep_pid: int = 0) -> list:
    """清理占用 port 的「孤儿」内核进程（本项目内核但已失去管理记录）。

    只清理满足全部条件的进程：配置里监听该端口、cmdline 指向本项目 data/v2ray、
    且不在受管记录（state.json / 本地节点 state / keep_pid）里。返回被清理的 PID。
    """
    reaped = []
    managed = set()
    sp = int(_read_state().get("pid") or 0)
    if sp:
        managed.add(sp)
    try:
        for name in os.listdir(_DIR):
            if name.endswith(".state.json") or name == "server-state.json":
                try:
                    with open(os.path.join(_DIR, name), "r", encoding="utf-8") as f:
                        d = json.load(f)
                    npid = int((d or {}).get("pid") or 0)
                    if npid:
                        managed.add(npid)
                except (OSError, ValueError):
                    pass
    except OSError:
        pass
    if keep_pid:
        managed.add(keep_pid)
    for proc in _own_core_procs():
        pid, ports = proc["pid"], proc["ports"]
        if pid in managed or port not in ports:
            continue
        _log.warning("清理占用端口 %s 的孤儿内核进程 pid=%s（%s）", port, pid, proc["config"])
        _kill(pid)
        reaped.append(pid)
    return reaped


def _share_urls(port: int, listen: str, user: str, pwd: str, http_port: int = 0) -> list:
    """给出可供其他用户填写的代理地址（局域网 + 本机；开了 HTTP 入站再补 http:// 条目）。"""
    auth = ""
    if user:
        auth = "%s:%s@" % (user, pwd or "")
    ip = v2raycfg.lan_ip()
    urls = []
    if listen == "0.0.0.0" and ip:
        urls.append({"label": "局域网", "url": "socks5://%s%s:%s" % (auth, ip, port)})
        if http_port:
            urls.append({"label": "局域网 HTTP", "url": "http://%s%s:%s" % (auth, ip, http_port)})
    urls.append({"label": "本机", "url": "socks5://%s127.0.0.1:%s" % (auth, port)})
    if http_port:
        urls.append({"label": "本机 HTTP", "url": "http://%s127.0.0.1:%s" % (auth, http_port)})
    return urls


# ---------------------------------------------------------------------------
# 日志
# ---------------------------------------------------------------------------

def log_tail(lines: int = 200) -> str:
    lines = max(1, min(int(lines or 200), 2000))
    try:
        with open(_LOG_FILE, "r", encoding="utf-8", errors="replace") as f:
            buf = f.readlines()
        return "".join(buf[-lines:])
    except OSError:
        return ""


def clear_log():
    try:
        open(_LOG_FILE, "w", encoding="utf-8").close()
    except OSError:
        pass


def _trim_log():
    """日志过大时只保留末尾部分，避免长期运行把磁盘写满。"""
    try:
        if os.path.getsize(_LOG_FILE) > _LOG_MAX:
            with open(_LOG_FILE, "r", encoding="utf-8", errors="replace") as f:
                buf = f.readlines()
            keep, size = [], 0
            for line in reversed(buf):
                size += len(line.encode("utf-8", "replace"))
                if size > _LOG_MAX // 2:
                    break
                keep.append(line)
            with open(_LOG_FILE, "w", encoding="utf-8") as f:
                f.write("".join(reversed(keep)))
    except OSError:
        pass


# ---------------------------------------------------------------------------
# 启动 / 停止
# ---------------------------------------------------------------------------

def _settings() -> dict:
    """读模块设置；入站密码落库时是密文，这里还原成明文供生成配置使用。"""
    st = v2raydb.all_settings()
    st["socks_pass"] = secret.decrypt(st.get("socks_pass"))
    return st


def _flag(v, default: int = 1) -> int:
    """把设置值安全地解析成 0/1 开关；空值 / 非数字时用默认。
    注意不能写 `v or ""`：v 为整数 0（=用户明确选了停用）时会被当成空值吞掉。"""
    try:
        s = str(v).strip()
        return int(s) if s != "" else default
    except (TypeError, ValueError):
        return default


def _auth_on(st: dict) -> bool:
    """SOCKS5 认证开关是否生效：0.0.0.0 监听强制启用，本机监听由 auth_enabled 决定。"""
    if (st.get("socks_listen") or "127.0.0.1") == "0.0.0.0":
        return True
    return _flag(st.get("auth_enabled"), 1) == 1


def _apply_auth(st: dict) -> dict:
    """返回「生效视图」：认证关闭时清空 user / pass（只影响内存副本，落库凭据保留）。"""
    if not _auth_on(st):
        st["socks_user"], st["socks_pass"] = "", ""
    return st


def core_path_key(kind: str) -> str:
    """内核路径按类型分开存：xray/v2ray 用 core_path，sing-box 用 core_path_singbox。"""
    return "core_path_singbox" if str(kind or "") == "sing-box" else "core_path"


def pick_core(st: dict) -> str:
    """取当前应使用的内核路径：按 core_kind 取对应的手动路径，其次自动探测。"""
    kind = str(st.get("core_kind") or "")
    manual = str(st.get(core_path_key(kind)) or "").strip()
    return v2raycfg.find_core(manual, prefer=kind)


# 新版 Xray（26.10.21 起）禁止「VLESS 无 TLS 也无其它加密」且服务器为公网 IP 的出站：
#   infra/conf: vless without TLS or other encryption is prohibited unless
#   the server address is a private IP or domain
# 这类节点在新版 Xray 下起不来，但 sing-box 仍支持；本机有 sing-box 时自动改用 sing-box。
_PLAIN_VLESS_ERR = "vless without TLS"
_XRAY_PLAIN_VLESS_CACHE = {}       # (path, mtime, size) -> 该内核是否拒绝此类出站


def _is_public_ip(host: str) -> bool:
    try:
        ip = ipaddress.ip_address(str(host or "").strip())
    except ValueError:
        return False
    return bool(ip.is_global)


def _node_plain_vless_public(node: dict) -> bool:
    """节点是否是「VLESS + 无 TLS/REALITY + 服务器为公网 IP」——新版 Xray 拒绝的组合。"""
    if str(node.get("proto") or "").lower() != "vless":
        return False
    sec = str(node.get("tls") or "none").lower()
    if sec in ("tls", "reality"):
        return False
    return _is_public_ip(node.get("server"))


def _core_rejects_plain_vless(core: str) -> bool:
    """该内核是否会拒绝「VLESS 无 TLS 公网 IP」出站（按内核二进制缓存探测结果）。"""
    if not core or v2raycfg.core_kind(core) == "sing-box":
        return False
    try:
        stt = os.stat(core)
        key = (core, stt.st_mtime, stt.st_size)
    except OSError:
        return False
    hit = _XRAY_PLAIN_VLESS_CACHE.get(key)
    if hit is not None:
        return hit
    reject = False
    tmp = os.path.join(_DIR, "_probe-vless.json")
    cfg = {
        "log": {"loglevel": "warning"},
        "inbounds": [{"tag": "socks", "listen": "127.0.0.1", "port": 10808,
                      "protocol": "socks", "settings": {"auth": "noauth"}}],
        "outbounds": [v2raycfg.build_outbound({
            "proto": "vless", "server": "1.1.1.1", "port": 443,
            "uuid": "00000000-0000-0000-0000-000000000000", "tls": "none", "net": "tcp",
        }, core)],
    }
    try:
        os.makedirs(_DIR, exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cfg, f)
        reject = _PLAIN_VLESS_ERR in _validate_config(core, tmp)
    except OSError:
        reject = False
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass
    _XRAY_PLAIN_VLESS_CACHE[key] = reject
    return reject


def _find_singbox_core(st: dict, exclude: str = "") -> str:
    """找一个可用的 sing-box 内核（手动指定 / 多版本目录 / 自带目录 / PATH）。"""
    cands = []
    manual = str(st.get(core_path_key("sing-box")) or "").strip()
    if manual:
        cands.append(manual)
    for v in installed_versions("sing-box"):
        if v.get("ok"):
            cands.append(v.get("path") or "")
    cands.append(os.path.join(_CORE_DIR, "sing-box"))
    w = shutil.which("sing-box")
    if w:
        cands.append(w)
    for p in cands:
        p = str(p or "")
        if not p or p == exclude or not os.path.isfile(p) or not os.access(p, os.X_OK):
            continue
        if v2raycfg.core_kind(p) == "sing-box" and v2raycfg.core_version(p):
            return p
    return ""


def core_for_node(st: dict, node: dict) -> str:
    """给节点挑一个能跑它的内核。

    默认用 pick_core()；但节点若是「VLESS 无 TLS/加密 + 公网 IP」，当前 Xray
    内核会拒绝它、而本机又装了 sing-box 时，自动改用 sing-box。
    """
    core = pick_core(st)
    if not core or not _node_plain_vless_public(node):
        return core
    if not _core_rejects_plain_vless(core):
        return core
    sb = _find_singbox_core(st, exclude=core)
    if sb:
        _log.info("节点 %s 为 VLESS 无 TLS 且服务器是公网 IP，当前内核会拒绝，自动改用 sing-box：%s",
                  node.get("name") or node.get("id") or "", sb)
        return sb
    return core


def _gen_creds(st: dict) -> None:
    """补齐缺失的 SOCKS5 用户名 / 密码：明文进 st，落库（密码加密保存）。"""
    import secrets
    changed = False
    if not str(st.get("socks_user") or "").strip():
        st["socks_user"] = "u" + secrets.token_hex(4)
        v2raydb.set_setting("socks_user", st["socks_user"])
        changed = True
    if not str(st.get("socks_pass") or ""):
        st["socks_pass"] = secrets.token_urlsafe(12)
        v2raydb.set_setting("socks_pass", secret.encrypt(st["socks_pass"]))
        changed = True
    if changed:
        _log.warning("SOCKS5 认证已自动生成（用户名 %s，密码加密落库）", st["socks_user"])


def _ensure_lan_auth(st: dict) -> None:
    """监听 0.0.0.0（局域网可用）时强制启用 SOCKS5 认证，避免裸奔代理被同网段任意使用。"""
    if (st.get("socks_listen") or "127.0.0.1") != "0.0.0.0":
        return
    if _flag(st.get("auth_enabled"), 1) != 1:
        st["auth_enabled"] = 1
        v2raydb.set_setting("auth_enabled", 1)
    if str(st.get("socks_user") or "").strip() and str(st.get("socks_pass") or "").strip():
        return
    _gen_creds(st)


def gen_lan_auth() -> dict:
    """界面选择 0.0.0.0 时立即生成凭据（无视当前落库的监听地址），返回明文供回填显示。"""
    with _lock:
        st = _settings()
        _gen_creds(st)
        return {"socks_user": str(st.get("socks_user") or ""),
                "socks_pass": str(st.get("socks_pass") or "")}


def _validate_config(core: str, cfg_path: str) -> str:
    """校验配置，返回空串表示通过，否则返回中文错误。

    Xray / V2Ray 用 `run -test -c`，sing-box 用 `check -c`。
    """
    if v2raycfg.core_kind(core) == "sing-box":
        args = [core, "check", "-c", cfg_path]
    else:
        args = [core, "run", "-test", "-c", cfg_path]
    try:
        p = subprocess.run(args, capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.SubprocessError) as e:
        return "内核校验失败：%s" % e
    if p.returncode == 0:
        return ""
    # sing-box 的报错带终端颜色控制符，直接显示到界面上很难看，先剥掉
    detail = _ANSI_RE.sub("", (p.stderr or "") + (p.stdout or "")).strip()
    return "内核校验配置未通过：%s" % (detail[-800:] or ("退出码 %s" % p.returncode))


def _write_and_validate(core: str, cfg: dict) -> str:
    """把配置写盘并交给内核自检；返回空串表示通过。"""
    tmp = _CONFIG_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    os.replace(tmp, _CONFIG_FILE)
    return _validate_config(core, _CONFIG_FILE)


def _local_nodes_for_main(core: str, main_ports: set) -> list:
    """收集「共用内核」模式下要并入主配置的本地服务端节点。

    仅 Xray 内核支持（sing-box 的服务端入站格式不同，回退独立进程）。
    端口与主代理端口冲突的节点跳过，避免配置校验失败。
    """
    if v2raycfg.core_kind(core) == "sing-box":
        return []
    out = []
    for r in v2raydb.list_enabled_local_servers():
        port = int(r.get("port") or 0)
        if not port or port in main_ports:
            continue
        c = dict(r.get("cfg") or {})
        out.append({
            "sid": r["id"], "name": r.get("name") or "本地节点",
            "proto": r.get("proto") or "vless", "port": port,
            "uuid": c.get("uuid") or "", "security": c.get("security") or "none",
            "sni": c.get("sni") or "", "dest": c.get("dest") or "",
            "shortid": c.get("shortid") or "", "privatekey": c.get("privatekey") or "",
            "flow": c.get("flow") or "", "fp": c.get("fp") or "",
            "outbound": c.get("outbound") or "proxy",
        })
    return out


def start(node_id: str, auto_probe: bool = True) -> dict:
    """按节点启动内核；已有进程则先停掉。返回 status()。
    auto_probe=True（手动连接 / 切换节点）时，启动成功后后台实测一次
    真连通延迟并写进节点测速台账，界面上的延迟标签会自动更新；
    看门狗切换链 / 测速路由临时切回等内部调用传 False，避免重复探测。"""
    global _proc, _meta
    with _lock:
        st = _settings()
        _ensure_lan_auth(st)
        st = _apply_auth(st)
        core = pick_core(st)
        if not core:
            return {"error": "没有找到可用的 Xray / V2Ray / sing-box 内核，请先安装或手动指定路径"}

        node = v2raydb.get_node(node_id)
        if not node:
            return {"error": "节点不存在，请重新选择"}

        port = int(st.get("socks_port") or 10808)
        if _proc is None and not _port_free(port) and not _running_unmanaged():
            # 端口被占：先尝试清理本项目遗留的孤儿内核（父进程重启后失去管理记录的），
            # 仍被占才判定为外部程序占用，避免把自家进程误报成冲突。
            _reap_orphan_cores(port)
            if not _port_free(port) and not _running_unmanaged():
                owners = [p["pid"] for p in _own_core_procs() if port in p["ports"]]
                detail = ("（PID %s）" % ", ".join(str(p) for p in sorted(owners))) if owners else ""
                return {"error": "端口 %s 已被其它进程占用%s，请先在设置里改端口或结束占用进程" %
                        (port, detail)}

        _ensure_dir()
        core = core_for_node(st, node)
        kind = v2raycfg.core_kind(core)
        # 共用内核：把已启用的本地服务端节点并入同一份配置 / 同一个内核进程
        main_ports = {port, int(st.get("http_port") or 0),
                      int(st.get("api_port") or 0)}
        opts = dict(st, core_path=core)
        opts["local_nodes"] = _local_nodes_for_main(core, main_ports)
        try:
            cfg = v2raycfg.build_config(node, opts)
        except ValueError as e:
            return {"error": "生成配置失败：%s" % e}

        err = _write_and_validate(core, cfg)
        if err and kind != "sing-box" and _PLAIN_VLESS_ERR in err:
            # 兜底：探测缓存万一没命中（内核刚升级等），实际校验报了这个错也一样改走 sing-box
            sb = _find_singbox_core(st, exclude=core)
            if sb:
                core, kind = sb, "sing-box"
                opts["core_path"] = core
                opts["local_nodes"] = []
                _log.warning("节点 %s 不被当前 Xray 内核接受（VLESS 无 TLS 公网 IP），改为用 sing-box 启动",
                             node.get("name") or node.get("id") or "")
                try:
                    cfg = v2raycfg.build_config(node, opts)
                    err = _write_and_validate(core, cfg)
                except ValueError as e:
                    return {"error": "生成配置失败：%s" % e}
        if err and kind == "sing-box" and "experimental" in cfg:
            # 个别 sing-box 版本没有 clash_api（或字段改名）→ 去掉统计段再试一次，
            # 「代理能用」比「有实时网速」重要
            cfg.pop("experimental", None)
            err = _write_and_validate(core, cfg)
            if not err:
                _log.warning("当前 sing-box 不支持 clash_api 统计接口，已关闭实时网速采样")
        if err:
            if _PLAIN_VLESS_ERR in err:
                return {"error": ("该节点是 VLESS（无 TLS / 加密）且服务器地址是公网 IP %s，"
                                  "当前 Xray 内核已禁止这类出站。\n"
                                  "请改选带 TLS / REALITY 的节点，或安装 sing-box 内核后重试。")
                        % node.get("server")}
            return {"error": err}

        _stop_locked()

        _trim_log()
        try:
            logf = open(_LOG_FILE, "a", encoding="utf-8")
        except OSError as e:
            return {"error": "无法写入运行日志：%s" % e}
        try:
            # 独立会话 + 把 stdin 接到 /dev/null，避免随 Flask 的请求 / 终端退出而收到 SIGHUP
            _proc = subprocess.Popen([core, "run", "-c", _CONFIG_FILE], cwd=_DIR,
                                     stdin=subprocess.DEVNULL, stdout=logf, stderr=logf,
                                     start_new_session=True)
        except OSError as e:
            logf.close()
            return {"error": "启动内核失败：%s" % e}
        finally:
            logf.close()

        time.sleep(1.0)
        if _proc.poll() is not None:
            tail = log_tail(35)
            code = _proc.returncode
            _proc = None
            return {"error": "内核启动后立即退出（退出码 %s）。\n%s" % (code, tail[-1200:])}

        _meta = {"node_id": node.get("id") or "", "node_name": node.get("name") or "",
                 "started_at": time.time(), "core": core}
        _write_state({"pid": _proc.pid, "node_id": _meta["node_id"],
                      "node_name": _meta["node_name"], "started_at": _meta["started_at"],
                      "core": core, "port": port})
        v2raydb.set_setting("active_node", _meta["node_id"])
        _log.info("V2Ray 内核已启动 pid=%s 节点=%s 端口=%s", _proc.pid, _meta["node_name"], port)
        _node_disp = _meta["node_name"] or _meta["node_id"]
        if auto_probe:
            _conn_log("manual", "手动连接节点：%s" % _node_disp)
        else:
            _conn_log("auto", "自动切换到节点：%s" % _node_disp)
        _ensure_failover_thread()          # 连上节点即确保自动切换看门狗在跑
        _reset_stat_prev()                 # 新内核计数从 0 开始，清掉旧基准
        _ensure_stats_thread()             # 流量统计常驻采样：关掉页面也继续累加
        if auto_probe:
            threading.Thread(target=_probe_after_switch, args=(_meta["node_id"],),
                             daemon=True, name="v2ray-postprobe").start()
        return status()


def _running_unmanaged() -> bool:
    """当前是否有一个「非本进程管理」但仍在运行的内核（重启接管场景）。"""
    st = _read_state()
    pid = int(st.get("pid") or 0)
    return bool(pid and _pid_alive(pid) and (_proc is None or _proc.pid != pid))


def _stop_locked() -> bool:
    """内部使用（调用方已持锁）：停止本进程管理的或接管的那个内核进程。"""
    global _proc, _meta
    stopped = False
    if _proc is not None:
        stopped = _kill(_proc.pid)
        _proc = None
        stopped = True
    else:
        st = _read_state()
        pid = int(st.get("pid") or 0)
        if pid and _pid_alive(pid):
            _kill(pid)
            stopped = True
    _meta = {}
    try:
        os.remove(_STATE_FILE)
    except OSError:
        pass
    return stopped


def stop() -> dict:
    with _lock:
        _boot_check()
        stopped = _stop_locked()
    return {"stopped": stopped, "status": status()}


def _kill(pid: int) -> bool:
    """先 SIGTERM 再 SIGKILL，连同进程组一起结束。"""
    if not pid:
        return False
    try:
        os.killpg(os.getpgid(pid), signal.SIGTERM)
    except OSError:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            return False
    for _ in range(20):
        time.sleep(0.1)
        if not _pid_alive(pid):
            return True
    try:
        os.killpg(os.getpgid(pid), signal.SIGKILL)
    except OSError:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
    return True


# ---------------------------------------------------------------------------
# 单节点「真延迟」探测（临时独立内核实例，不影响主实例）
# ---------------------------------------------------------------------------

_probe_lock = threading.Lock()
_probe_ports = set()           # 并发探测时已占用的临时端口（防撞）


def _probe_port() -> int:
    """申请一个空闲回环端口给临时探测实例（登记防并发冲突，用完释放）。"""
    with _probe_lock:
        st = _settings()
        used = _probe_ports | {int(st.get("socks_port") or 0),
                               int(st.get("http_port") or 0),
                               int(st.get("api_port") or 0)}
        for _ in range(50):
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.bind(("127.0.0.1", 0))
            p = s.getsockname()[1]
            s.close()
            if p not in used:
                _probe_ports.add(p)
                return p
    raise OSError("无法分配探测用端口")


def _wait_temp_ready(proc, port: int, timeout: float = 2.0) -> bool:
    """等临时内核的 SOCKS 入站开始监听（比固定 sleep 0.9s 更快也更稳）。
    返回 False 表示进程已退出或超时未监听。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if proc.poll() is not None:
            return False
        s = None
        try:
            s = socket.create_connection(("127.0.0.1", port), timeout=0.15)
            return True
        except OSError:
            time.sleep(0.03)
        finally:
            if s is not None:
                try:
                    s.close()
                except OSError:
                    pass
    return False


def _temp_instance(node: dict) -> dict:
    """为节点起一个临时独立内核实例（回环端口、独立配置文件、无认证/HTTP/统计API）。
    成功返回 {"proc", "port", "cfg"}，失败返回 {"error"}。调用方在 finally 里调 _temp_cleanup。"""
    st = _settings()
    core = core_for_node(st, node)
    if not core:
        return {"error": "没有找到可用的 Xray / V2Ray / sing-box 内核，请先安装或手动指定路径"}
    port = _probe_port()
    cfg_path = os.path.join(_DIR, "probe-%d.json" % port)
    ti = {"proc": None, "cfg": cfg_path, "port": port}   # 提前建好，任何一步失败都能统一清理
    try:
        try:
            cfg = v2raycfg.build_config(node, dict(st, core_path=core, socks_port=port,
                                                   socks_listen="127.0.0.1", http_port=0,
                                                   api_port=0, socks_user="", socks_pass=""))
        except ValueError as e:
            _temp_cleanup(ti)
            return {"error": "生成配置失败：%s" % e}
        with open(cfg_path, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False)
        proc = subprocess.Popen([core, "run", "-c", cfg_path], cwd=_DIR,
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, start_new_session=True)
        ti["proc"] = proc
        if not _wait_temp_ready(proc, port):
            code = proc.poll()
            _temp_cleanup(ti)
            return {"error": "内核启动失败（退出码 %s）" % code if code is not None else "内核启动超时"}
        return ti
    except Exception:                   # noqa: BLE001
        _temp_cleanup(ti)
        raise


def _temp_cleanup(ti: dict) -> None:
    """杀掉临时实例进程、删除临时配置、释放端口（可重复调用）。"""
    proc = ti.get("proc")
    if proc is not None and proc.poll() is None:
        try:
            proc.kill()
            proc.wait(timeout=1.5)
        except Exception:               # noqa: BLE001
            pass
    try:
        os.unlink(ti.get("cfg") or "")
    except OSError:
        pass
    with _probe_lock:
        _probe_ports.discard(ti.get("port"))


def real_ping(node_id: str, timeout: float = 8.0) -> dict:
    """单节点「真延迟」：为该节点起一个临时独立内核实例，
    经它请求 204 探测地址——真的能出网（账号可用、没被墙）才返回毫秒延迟；
    出不去一律判「不可用」。不触碰正在运行的主实例（不切换当前节点）。
    返回 {"ok": True, "ms": int} 或 {"ok": False, "error": 中文原因}。"""
    node = v2raydb.get_node(node_id)
    if not node:
        return {"ok": False, "error": "节点不存在"}
    ti = _temp_instance(node)
    if ti.get("error"):
        return {"ok": False, "error": ti["error"]}
    try:
        # 必须用 socks5h://：域名交给代理内核远端解析。用 socks5:// 会先在本机解析
        # www.gstatic.com，DNS 被污染 / 解析失败时所有节点都会被误判超时。
        opener = proxyutil.build_opener(proxy="socks5h://127.0.0.1:%d" % ti["port"])
        req = urllib.request.Request("http://www.gstatic.com/generate_204",
                                     headers={"User-Agent": "FileFlask-V2Ray/1.0"})
        t0 = time.time()
        with opener.open(req, timeout=timeout) as resp:
            body = resp.read(256)
            # 204 探测必须真的是 204：账号失效 / 订阅过期的代理服务器会返回
            # HTTP 200 + 错误页（如 [ERROR] Please get new subscription link），
            # 不校验状态码就会把错误页当「验证通过」，废节点永远清不进回收站
            if getattr(resp, "status", 200) != 204:
                snippet = body[:120].decode("utf-8", "replace").strip().replace("\n", " ")
                return {"ok": False, "error": "代理服务异常（HTTP %d）%s"
                        % (getattr(resp, "status", 200), "：" + snippet if snippet else "")}
        return {"ok": True, "ms": int((time.time() - t0) * 1000)}
    except urllib.error.HTTPError as e:
        return {"ok": False, "error": proxyutil.http_status_text(e.code)}
    except Exception as e:              # noqa: BLE001
        return {"ok": False, "error": proxyutil.friendly_error(e, "http://www.gstatic.com/generate_204")}
    finally:
        _temp_cleanup(ti)


def real_dl(node_id: str, urls, timeout: float = 25.0) -> dict:
    """单节点「真下载测速」：临时独立内核实例 + curl 经该节点拉测速文件，返回 Mbps。
    与 real_ping 一样不影响主实例（不切换当前节点）。urls 依次回退。"""
    node = v2raydb.get_node(node_id)
    if not node:
        return {"ok": False, "error": "节点不存在"}
    ti = _temp_instance(node)
    if ti.get("error"):
        return {"ok": False, "error": ti["error"]}
    errs = []
    try:
        for url in urls:
            tag = url.split("//", 1)[1].split("/", 1)[0]
            try:
                p = subprocess.run(
                    ["curl", "-x", "socks5h://127.0.0.1:%d" % ti["port"], "-sS", "-L",
                     "-o", "/dev/null", "-w", "%{speed_download} %{http_code}",
                     "--max-time", str(int(timeout)), url],
                    capture_output=True, text=True, timeout=timeout + 5)
            except FileNotFoundError:
                return {"ok": False, "error": "系统缺少 curl，无法下载测速"}
            except subprocess.TimeoutExpired:
                errs.append(tag + "：超时")
                continue
            out = (p.stdout or "").strip().split()
            if p.returncode != 0 or not out:
                errs.append(tag + "：" + ((p.stderr or "").strip()[:120] or "curl 退出码 %s" % p.returncode))
                continue
            try:
                speed = float(out[0])
            except ValueError:
                errs.append(tag + "：无法解析测速结果")
                continue
            code = out[1] if len(out) > 1 else ""
            if not code.startswith("2"):
                errs.append(tag + "：HTTP " + code)
                continue
            return {"ok": True, "mbps": round(speed * 8 / 1e6, 2)}
        return {"ok": False, "error": "下载测速失败（所有测速源均不可用）：" + "；".join(errs[:3])}
    finally:
        _temp_cleanup(ti)


def inbound_clients() -> dict:
    """实时连接到代理入站端口（SOCKS5 / HTTP）的客户端列表。
    读系统 ss 的 TCP 连接表里「对端 = 本机入站端口」的已建立连接，按来源 IP 聚合。
    返回 {"ok": True, "items": [...], "total": 总连接数}；内核未运行时 items 为空。"""
    st = _settings()
    ports = {}
    if st.get("socks_port"):
        ports[int(st["socks_port"])] = "SOCKS5"
    if st.get("http_port"):
        ports[int(st["http_port"])] = "HTTP"
    if not ports:
        return {"ok": True, "items": [], "total": 0, "hint": "未启用入站端口"}
    try:
        p = subprocess.run(["ss", "-tnp"], capture_output=True, text=True, timeout=5)
    except FileNotFoundError:
        return {"ok": False, "error": "系统缺少 ss 命令，无法统计连接"}
    items = {}
    for line in (p.stdout or "").splitlines()[1:]:
        tk = line.split()
        # ESTAB  RecvQ SendQ Local Peer [users:(("xray",pid=...,fd=...))]
        if len(tk) < 5 or tk[0] != "ESTAB":
            continue
        try:
            lport = int(tk[3].rsplit(":", 1)[1])
        except (IndexError, ValueError):
            continue
        if lport not in ports:
            continue
        ip = tk[4].rpartition(":")[0].strip("[]")
        it = items.setdefault(ip, {"ip": ip, "conns": 0, "inbound": ports[lport],
                                   "lports": set(), "procs": set()})
        it["conns"] += 1
        it["lports"].add(str(lport))
        m = re.search(r'\(\("([^"]+)"', " ".join(tk[5:]))
        if m:
            it["procs"].add(m.group(1))
    out = [{"ip": it["ip"], "conns": it["conns"],
            "inbound": it["inbound"] + " :" + " :".join(sorted(it["lports"])),
            "procs": sorted(it["procs"])}
           for it in items.values()]
    out.sort(key=lambda x: -x["conns"])
    return {"ok": True, "items": out, "total": sum(i["conns"] for i in out)}


def restart() -> dict:
    with _lock:
        st = _read_state()
        node_id = _meta.get("node_id") or st.get("node_id") or _settings().get("active_node")
    if not node_id:
        return {"error": "还没有连接过节点，无法重启"}
    return start(node_id)


# ---------------------------------------------------------------------------
# 状态汇总
# ---------------------------------------------------------------------------

def _route_assets(core: str) -> dict:
    """当前内核目录里有没有 geo 资源（决定大陆分流能做到多完整）。

    Xray 官方包自带 geoip.dat / geosite.dat；自定义路径或精简安装可能没有，
    配置生成会退回只按 .cn 域名分流，这里把检测结果告诉前端便于提示。
    """
    d = os.path.dirname(os.path.abspath(core)) if core else _CORE_DIR
    return {"geoip": os.path.isfile(os.path.join(d, "geoip.dat")),
            "geosite": os.path.isfile(os.path.join(d, "geosite.dat")),
            "dir": d}


def status() -> dict:
    with _lock:
        _boot_check()
        st = _settings()
        core = pick_core(st)
        pid = 0
        if _proc is not None and _proc.poll() is None:
            pid = _proc.pid
        else:
            sp = int(_read_state().get("pid") or 0)
            if sp and _pid_alive(sp):
                pid = sp
        running = bool(pid)
        if running:
            # 运行中的可能是按节点自动切换后的内核（例如 sing-box 兜底），以实际进程为准
            rc = str(_meta.get("core") or _read_state().get("core") or "").strip()
            if rc and os.path.isfile(rc):
                core = rc
        port = int(st.get("socks_port") or 10808)
        listen = st.get("socks_listen") or "0.0.0.0"
        node = v2raydb.get_node(_meta.get("node_id")) if _meta.get("node_id") else None
        if not node and running:
            sp = _read_state().get("node_id")
            node = v2raydb.get_node(sp) if sp else None
        eff = _apply_auth(dict(st))   # 认证关闭时：状态栏 / 分享链接不带凭据（落库值保留）
        return {
            "core": {"path": core, "ok": bool(core),
                     "version": v2raycfg.core_version(core) if core else "",
                     "kind": v2raycfg.core_kind(core) if core else "",
                     "dir": _CORE_DIR},
            "mem": {"rss": _proc_mem(pid)},
            "today": v2raydb.traffic_today(),       # 今日累计流量（侧栏显示）
            "running": running,
            "pid": pid,
            "started_at": _meta.get("started_at") or _read_state().get("started_at") or 0,
            "uptime": int(time.time() - (_meta.get("started_at") or
                                         float(_read_state().get("started_at") or 0)))
            if running else 0,
            "node": {"id": node.get("id"), "name": node.get("name"), "proto": node.get("proto"),
                     "server": node.get("server"), "port": node.get("port")} if node else None,
            "inbound": {"socks_port": port, "listen": listen, "http_port": int(st.get("http_port") or 0),
                        "auth": bool(str(eff.get("socks_user") or "").strip())},
            "share": _share_urls(port, listen, str(eff.get("socks_user") or ""),
                                 str(eff.get("socks_pass") or ""),
                                 int(eff.get("http_port") or 0)),
            "port_free": _port_free(port),
            "settings": {k: v for k, v in st.items() if k != "socks_pass"},
            "has_pass": bool(str(st.get("socks_pass") or "").strip()),
            "route_assets": _route_assets(core),
            "log_file": _LOG_FILE,
        }


# ---------------------------------------------------------------------------
# 流量统计：后台线程每 2 秒向内核 stats API 查询代理出站的上下行计数，
# 与上次相减得到「实时网速」，并把增量累到当前节点 / 总行（落库持久化）。
# ---------------------------------------------------------------------------

_STAT_INTERVAL = 2.0          # 采样间隔（秒）
_stat_lock = threading.Lock()
_stat = {"speed_up": 0.0, "speed_down": 0.0, "ts": 0.0,
         "prev": {}, "api_ok": False}       # prev = 上次内核计数器（检测重启清零）
_stats_thread = None


def _xray_counters(core: str, api_port: int) -> dict:
    """Xray / V2Ray：`api statsquery` 取 proxy 出站的上下行累计字节。"""
    try:
        p = subprocess.run([core, "api", "statsquery", "--server=127.0.0.1:%d" % api_port],
                           capture_output=True, text=True, timeout=5)
        if p.returncode != 0:
            return {}
        j = json.loads(p.stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        return {}
    out = {}
    for it in (j.get("stat") or []):
        name = str((it or {}).get("name") or "")
        if name.startswith("outbound>>>proxy>>>traffic>>>"):
            out[name.rsplit(">>>", 1)[-1]] = int(str(it.get("value") or 0) or 0)
    return out


# 访问本机 clash_api 用独立 opener：否则会被环境变量里的 http_proxy 绕去代理
_LOCAL_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _singbox_counters(api_port: int) -> dict:
    """sing-box：clash_api 的 /connections 返回累计上下行字节。

    部分版本只回活动连接列表（没有 uploadTotal / downloadTotal），
    此时退化为累加当前活动连接的字节数（连接关闭前的最后一段会略少计）。
    """
    try:
        with _LOCAL_OPENER.open("http://127.0.0.1:%d/connections" % api_port, timeout=4) as resp:
            j = json.loads(resp.read(512 * 1024).decode("utf-8", "replace"))
    except Exception:                          # noqa: BLE001
        return {}
    if not isinstance(j, dict):
        return {}
    up, down = j.get("uploadTotal"), j.get("downloadTotal")
    if up is None or down is None:
        conns = [c for c in (j.get("connections") or []) if isinstance(c, dict)]
        up = sum(int(c.get("upload") or 0) for c in conns)
        down = sum(int(c.get("download") or 0) for c in conns)
    try:
        return {"uplink": int(up or 0), "downlink": int(down or 0)}
    except (TypeError, ValueError):
        return {}


def _stats_sample():
    """采样一次内核统计；内核未运行 / API 未开启时速度归零。"""
    try:
        st = status()
    except Exception:                          # noqa: BLE001
        return
    core = (st.get("core") or {}).get("path") or ""
    kind = (st.get("core") or {}).get("kind") or ""
    api_port = int((st.get("settings") or {}).get("api_port") or 0)
    node_id = (st.get("node") or {}).get("id") or ""
    counters = {}
    if st.get("running") and core and api_port:
        if kind == "sing-box":
            counters = _singbox_counters(api_port)
        else:
            counters = _xray_counters(core, api_port)
    ok = "uplink" in counters and "downlink" in counters
    now = time.time()
    du = dd = 0.0
    with _stat_lock:
        prev = _stat.get("prev") or {}
        last_ts = float(_stat.get("ts") or 0)
        su = sd = 0.0
        if ok and prev and last_ts:
            dt = max(0.5, now - last_ts)
            pu, pd = int(prev.get("up") or 0), int(prev.get("down") or 0)
            # 计数变小说明内核重启过（换节点 / 重启服务），本次只重置基准不记增量，
            # 否则会一直等到新计数超过旧基准才开始累加，中间的流量全丢
            if counters["uplink"] >= pu and counters["downlink"] >= pd:
                du = counters["uplink"] - pu
                dd = counters["downlink"] - pd
                if (du or dd) and node_id and v2raydb.stats_owner():
                    # 增量计入当前节点 + 全局总行 + 今日行（一次事务）
                    v2raydb.add_traffic_sample(node_id, du, dd)
            su, sd = du / dt, dd / dt
        _stat.update({"speed_up": su, "speed_down": sd, "ts": now, "api_ok": ok,
                      "prev": {"up": counters.get("uplink", 0),
                               "down": counters.get("downlink", 0)} if ok else {}})
    # 客户端使用统计：内核在跑就采样（连接在线即累计时长；有流量增量再分摊流量）
    if ok and st.get("running"):
        try:
            dt = max(0.5, now - (last_ts or 0)) if last_ts else 0.0
            if dt:
                cl = inbound_clients()
                if cl.get("ok") and cl.get("items") and v2raydb.stats_owner():
                    _usage_sample(cl["items"], du, dd, dt)
        except Exception:                  # noqa: BLE001
            pass


def _stats_loop():
    while True:
        try:
            _stats_sample()
        except Exception:                      # noqa: BLE001
            pass
        time.sleep(_STAT_INTERVAL)


def _ensure_stats_thread():
    global _stats_thread
    if _stats_thread is None or not _stats_thread.is_alive():
        _stats_thread = threading.Thread(target=_stats_loop, daemon=True,
                                         name="v2ray-stats")
        _stats_thread.start()


def ensure_stats_thread():
    """确保流量采样线程在跑（应用启动 / 连接节点时调用）。

    采样必须是常驻的：增量靠「本次计数 - 上次计数」算出来，一旦中间有段时间没采样，
    那段时间的流量就永久丢了（以前只在打开「概览」页时才启动线程，关掉页面就不统计）。
    """
    _ensure_stats_thread()


def _reset_stat_prev():
    """内核重启后计数从 0 开始：清掉旧的采样基准，避免第一个窗口被当成 0 增量。"""
    with _stat_lock:
        _stat["prev"] = {}
        _stat["ts"] = 0.0


# ---------------------------------------------------------------------------
# 客户端使用统计：按来源 IP 记录 流量（上/下行）、使用时长、首次 / 最后使用。
# 内核 stats API 只有全站上下行计数、不区分来源 IP——把每个采样周期的增量按
# 「各 IP 活动连接数占比」分摊到客户端（近似但够用）；时长按在线秒数累计。
# 数据落库（设置表 client_usage），进程重启后继续累计。
# ---------------------------------------------------------------------------

_USAGE_KEY = "client_usage"
_usage_lock = threading.Lock()
_usage_cache = None                     # 进程内缓存：读一次库，之后内存累加
_usage_last_save = 0.0                  # 上次落库时间（脏数据节流，最多 10 秒一次）


def _usage_load() -> dict:
    global _usage_cache
    if _usage_cache is None:
        try:
            j = json.loads(v2raydb.all_settings().get(_USAGE_KEY) or "{}")
            _usage_cache = j if isinstance(j, dict) else {}
        except Exception:                  # noqa: BLE001
            _usage_cache = {}
    return _usage_cache


def _usage_save(force: bool = False) -> None:
    global _usage_last_save, _usage_cache
    now = time.time()
    if not force and now - _usage_last_save < 10.0:
        return
    try:
        data = dict(_usage_cache or {})
        if len(data) > 200:                # 上限保护：只留最近活跃的 200 个客户端
            data = dict(sorted(data.items(),
                               key=lambda kv: -((kv[1] or {}).get("last") or 0))[:200])
        v2raydb.set_setting(_USAGE_KEY, json.dumps(data, ensure_ascii=False))
        _usage_cache = data
        _usage_last_save = now
    except Exception:                      # noqa: BLE001
        pass


def _usage_sample(clients: list, du: float, dd: float, dt: float) -> None:
    """一个采样周期：clients = 实时连接按 IP 聚合的客户端，
    du / dd = 本周期上下行增量字节，dt = 周期秒数（在线时长 +dt）。"""
    if not clients:
        return
    now = int(time.time())
    total_conns = sum(c.get("conns") or 0 for c in clients) or 1
    with _usage_lock:
        data = _usage_load()
        for c in clients:
            ip = str(c.get("ip") or "")
            if not ip:
                continue
            share = (c.get("conns") or 0) / total_conns
            row = data.get(ip) if isinstance(data.get(ip), dict) else {}
            if not row:
                row = {"up": 0, "down": 0, "dur": 0, "first": now, "last": 0}
            row["up"] = int(row.get("up") or 0) + int(du * share)
            row["down"] = int(row.get("down") or 0) + int(dd * share)
            row["dur"] = int(row.get("dur") or 0) + max(1, int(dt))
            row["last"] = now
            data[ip] = row
        _usage_save()


def client_usage() -> list:
    """客户端使用统计（按最后使用倒序）；online = 10 秒内仍活跃。"""
    now = int(time.time())
    with _usage_lock:
        rows = []
        for ip, row in (_usage_load() or {}).items():
            if not isinstance(row, dict):
                continue
            rows.append({"ip": ip, "up": int(row.get("up") or 0),
                         "down": int(row.get("down") or 0),
                         "dur": int(row.get("dur") or 0),
                         "first": int(row.get("first") or 0),
                         "last": int(row.get("last") or 0)})
    for r in rows:
        r["online"] = now - (r["last"] or 0) <= 10
    rows.sort(key=lambda x: -(x["last"] or 0))
    return rows


def client_usage_reset() -> None:
    """清空客户端使用统计。"""
    global _usage_cache, _usage_last_save
    with _usage_lock:
        _usage_cache = {}
        _usage_last_save = 0.0
        _usage_save(force=True)


def traffic() -> dict:
    """实时网速 + 流量统计：{speed, total, nodes, api_ok, mem}。"""
    _ensure_stats_thread()
    with _stat_lock:
        speed = {"up": round(_stat.get("speed_up") or 0.0),
                 "down": round(_stat.get("speed_down") or 0.0)}
        api_ok = bool(_stat.get("api_ok"))
    rows = v2raydb.traffic_rows()
    tot = rows.get("__total__") or {}
    by_id = {n.get("id"): n for n in v2raydb.list_nodes()}
    nodes = []
    for nid, r in rows.items():
        if nid == "__total__":
            continue
        n = by_id.get(nid)
        if not n:
            continue                           # 节点已删除的残留记录不再展示
        nodes.append({"id": nid, "name": n.get("name"), "proto": n.get("proto"),
                      "up": r["up"], "down": r["down"]})
    nodes.sort(key=lambda x: -(x["up"] + x["down"]))
    return {"speed": speed, "api_ok": api_ok,
            "total": {"up": int(tot.get("up") or 0), "down": int(tot.get("down") or 0)},
            "nodes": nodes,
            "mem": _proc_mem(_kernel_pid())}        # 跟着 5 秒轮询一起刷新


def reset_traffic() -> dict:
    """清零全部流量统计（含总行），并把内存计数器基准清掉。"""
    v2raydb.reset_traffic()
    with _stat_lock:
        _stat["prev"] = {}
    return {"ok": True, "traffic": traffic()}


# ---------------------------------------------------------------------------
# 节点失效自动切换（后台看门狗，与网页开关无关，关掉浏览器也持续运行）
# ---------------------------------------------------------------------------
_FAILOVER_INTERVAL = 60        # 探测间隔（秒）
_failover_bad = 0              # 当前节点连续探测失败次数
_failover_thread = None


def _auto_failover_on() -> bool:
    """是否开启「节点失效自动切换」（落库在设置表 auto_failover，0/1）。
    用户从没设置过时默认开启——节点挂了自动换是预期行为，可在管理面板关掉。"""
    try:
        raw = v2raydb.all_settings().get("auto_failover")
        return raw is None or int(raw or 0) == 1
    except Exception:                      # noqa: BLE001
        return True


def _node_reachable(host: str, port: int, timeout: float = 5) -> bool:
    """TCP 握手探一次：能连上即认为节点可达（与前端 / 路由的 ping 同口径）。"""
    if not host or not port:
        return False
    s = None
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(timeout)
        s.connect((host, int(port)))
        return True
    except Exception:                      # noqa: BLE001
        return False
    finally:
        if s is not None:
            try:
                s.close()
            except Exception:              # noqa: BLE001
                pass


def _failover_pick(cur_id: str, exclude=()) -> dict | None:
    """在当前节点之外挑一个最优候选：优先用测速数据里延迟最低的可用节点，
    没测速数据时退而取列表里第一个「实际连通」的节点；都连不上就返回第一个（仍会尝试，但至少换了）。
    exclude：切换链里已试过失败的节点 id，跳过避免原地打转。"""
    nodes = [n for n in v2raydb.list_nodes()
             if n.get("id") != cur_id and n.get("id") not in exclude]
    if not nodes:
        return None
    metrics = {}
    try:
        metrics = json.loads(v2raydb.all_settings().get("node_metrics") or "{}")
    except Exception:                      # noqa: BLE001
        metrics = {}
    cands = []
    for n in nodes:
        m = metrics.get(n.get("id")) if isinstance(metrics, dict) else None
        p = m.get("ping") if isinstance(m, dict) else None
        cands.append((n, p if isinstance(p, int) and p >= 0 else None))
    # 有测速数据的排前面、按延迟升序；没测速数据的排后面
    cands.sort(key=lambda x: (x[1] is None, x[1] if x[1] is not None else 1e9))
    for n, _ in cands:
        if _node_reachable(n.get("server"), int(n.get("port") or 0), timeout=4):
            return n
    return cands[0][0] if cands else None


_conn_lock = threading.Lock()


def _conn_log(kind: str, msg: str) -> None:
    """记一条节点连接情况日志（data/v2ray/conn_events.log，JSONL 追加）。
    kind：manual=手动连接 / disconnect=手动断开 / auto=自动切换 / probe=连通验证 /
          trash=自动移回收站 / fail=连接失败。前端「日志」页按类型着色展示。"""
    try:
        line = json.dumps({"ts": time.strftime("%Y-%m-%d %H:%M:%S"),
                           "kind": kind, "msg": str(msg)}, ensure_ascii=False)
        with _conn_lock:
            with open(_CONN_LOG, "a", encoding="utf-8") as f:
                f.write(line + "\n")
    except Exception:                      # noqa: BLE001
        pass


def conn_events(limit: int = 200) -> list:
    """读取最近的节点连接记录（倒序返回最新在前）。"""
    try:
        with _conn_lock:
            with open(_CONN_LOG, "r", encoding="utf-8") as f:
                lines = f.readlines()
        out = []
        for ln in reversed(lines[-max(1, min(1000, int(limit or 200))):]):
            try:
                out.append(json.loads(ln))
            except Exception:              # noqa: BLE001
                continue
        return out
    except OSError:
        return []


def trim_conn_log(keep: int = 2000) -> None:
    """连接日志裁剪：只保留最近 keep 条，避免无限膨胀。"""
    try:
        with _conn_lock:
            with open(_CONN_LOG, "r", encoding="utf-8") as f:
                lines = f.readlines()
            if len(lines) <= keep:
                return
            with open(_CONN_LOG, "w", encoding="utf-8") as f:
                f.writelines(lines[-keep:])
    except Exception:                      # noqa: BLE001
        pass


def clear_conn_log() -> None:
    """清空节点连接记录。"""
    try:
        with _conn_lock:
            with open(_CONN_LOG, "w", encoding="utf-8") as f:
                f.write("")
    except Exception:                      # noqa: BLE001
        pass


def _metric_write(nid: str, ping: int) -> None:
    """把切换 / 验证得到的真延迟写进节点测速台账（与路由层 node_metrics 同结构；
    ping<0 表示实测不可用，前端按「超时」展示）。"""
    _node_metric_set(nid, ping=ping)


# 同一节点真连通验证连续失败达到这么多次 → 自动移入回收站（软删，列表里不再出现）。
# 设 2 次而非 1 次是为了防「连上瞬间网络闪断」这种单次抖动误删好节点；
# 真正废掉的节点（订阅过期 / 被墙）反复验证必失败，很快就会被清掉。
_NODE_FAIL_LIMIT = 2


def _node_metric_set(nid: str, ping=None, fail=None, dl=None) -> None:
    """写节点测速台账：更新真延迟与/或连续验证失败计数与/或下载测速（Mbps）。"""
    try:
        try:
            m = json.loads(v2raydb.all_settings().get("node_metrics") or "{}")
        except Exception:                  # noqa: BLE001
            m = {}
        if not isinstance(m, dict):
            m = {}
        row = m.get(nid) if isinstance(m.get(nid), dict) else {}
        if ping is not None:
            row["ping"] = int(ping)
        if fail is not None:
            row["fail"] = int(fail)
        if dl is not None:
            row["dl"] = round(float(dl), 2)
        row["ts"] = int(time.time())
        m[nid] = row
        v2raydb.set_setting("node_metrics", json.dumps(m, ensure_ascii=False))
    except Exception:                      # noqa: BLE001
        pass


def _node_fail_count(nid: str) -> int:
    try:
        m = json.loads(v2raydb.all_settings().get("node_metrics") or "{}")
        return int((m.get(nid) or {}).get("fail") or 0)
    except Exception:                      # noqa: BLE001
        return 0


def _node_fail_bump(nid: str, ok: bool = False) -> bool:
    """记录一次真连通验证结果：成功 → 清零失败计数；失败 → +1，达到阈值则
    自动移入回收站（至少保留一个节点，避免断网时把列表清空）。返回是否已被移走。"""
    if ok:
        _node_metric_set(nid, fail=0)
        return False
    fail = _node_fail_count(nid) + 1
    if fail < _NODE_FAIL_LIMIT:
        _node_metric_set(nid, fail=fail)
        return False
    try:
        n = v2raydb.get_node(nid)
        if n and len(v2raydb.list_nodes()) > 1:   # 至少留一个，防止整体断网误清
            v2raydb.delete_nodes([nid])
            _conn_log("trash", "节点 %s 连续验证失败 %d 次，已自动移入回收站" % (n.get("name") or nid, fail))
            _log.warning("节点 %s 真连通连续失败 %d 次，已自动移入回收站",
                         n.get("name") or nid, fail)
            return True
    except Exception as e:                 # noqa: BLE001
        _log.warning("自动移入回收站失败：%s", e)
    return False


def _probe_after_switch(nid: str) -> None:
    """连接 / 切换节点后异步验证一次真连通并更新延迟台账：
    成功写毫秒数并清零失败计数，失败写 -1 并累加失败计数（达到阈值自动移回收站）。
    手动连接的节点验证失败时**立即**进入自动切换链——不用等看门狗下一轮。"""
    try:
        name = (v2raydb.get_node(nid) or {}).get("name") or nid
        r = real_ping(nid, timeout=8.0)
        _metric_write(nid, int(r["ms"]) if r.get("ok") else -1)
        if r.get("ok"):
            _node_fail_bump(nid, ok=True)
            _conn_log("probe", "连通验证通过：%s（延迟 %dms）" % (name, r["ms"]))
            _log.info("节点 %s 连通验证通过，延迟 %dms", nid, r["ms"])
            return
        _conn_log("probe", "连通验证失败：%s（%s）" % (name, r.get("error") or "未知原因"))
        _log.warning("节点 %s 连通验证失败：%s，立即尝试自动切换", nid, r.get("error"))
        _node_fail_bump(nid)               # 失败计数 +1，达阈值会自动移回收站
        _failover_chain(nid, name)
    except Exception as e:                 # noqa: BLE001
        _log.warning("节点 %s 连通验证异常：%s", nid, e)


# 切换链并发保护：看门狗与手动连接后的验证可能同时触发，避免两条链互相打架
_FAILOVER_BUSY = threading.Lock()


def _failover_chain(cur_id: str, cur_name: str = "") -> None:
    """节点失效后的自动切换链：换下一个节点 → 真连通验证（实测出网 + 延迟），
    验证不过就继续换下一个，直到找到可用节点或把候选全部试完。
    每次验证结果都写进延迟台账，界面能看到各节点最新的可用状态。"""
    if not _FAILOVER_BUSY.acquire(blocking=False):
        _log.info("已有切换在进行中，跳过本次切换链（当前节点 %s）", cur_name or cur_id)
        return
    try:
        _failover_chain_locked(cur_id, cur_name)
    finally:
        _FAILOVER_BUSY.release()


def _failover_chain_locked(cur_id: str, cur_name: str = "") -> None:
    tried = {cur_id}
    failed = []                            # 本次链里真连通验证失败的候选（链末兜底再 +1）
    for _ in range(30):                    # 防御上限：异常数据也不会死循环
        cand = _failover_pick(cur_id, exclude=tried)
        if not cand:
            _log.warning("节点 %s 已失效，候选节点均已试过仍不可用", cur_name or cur_id)
            _conn_log("auto", "自动切换失败：候选节点均已试过仍不可用（当前停留在 %s）" % (cur_name or cur_id))
            break
        r = start(cand.get("id"), auto_probe=False)
        if r.get("error"):
            _log.warning("自动切换到 %s 失败：%s", cand.get("name"), r.get("error"))
            _conn_log("fail", "自动切换到 %s 失败：%s" % (cand.get("name") or cand.get("id"), r.get("error")))
            tried.add(cand.get("id"))
            continue
        _log.warning("节点失效自动切换：%s → %s", cur_name or cur_id, cand.get("name"))
        _conn_log("auto", "自动切换节点：%s → %s" % (cur_name or cur_id, cand.get("name") or cand.get("id")))
        cur_id, cur_name = cand.get("id"), cand.get("name")
        pr = real_ping(cur_id, timeout=8.0)
        _metric_write(cur_id, int(pr["ms"]) if pr.get("ok") else -1)
        if pr.get("ok"):
            _node_fail_bump(cur_id, ok=True)
            _conn_log("probe", "切换后验证通过：%s（延迟 %dms），节点可用" % (cur_name, pr["ms"]))
            _log.info("自动切换后验证通过：%s 延迟 %dms", cur_name, pr["ms"])
            return
        _conn_log("probe", "切换后验证失败：%s（%s），继续换下一个" % (cur_name, pr.get("error") or "未知原因"))
        _log.warning("切换后验证失败：%s（%s），继续换下一个节点", cur_name, pr.get("error"))
        _node_fail_bump(cur_id)            # 失败计数 +1（达到阈值自动移回收站）
        failed.append(cur_id)
        tried.add(cur_id)
    # 整条链都没找到可用节点：把本轮验证失败的候选再补一次计数，确保废节点被清到回收站
    for nid in failed:
        _node_fail_bump(nid)


def _main_proxy_ok(timeout: float = 8.0) -> bool:
    """经主实例 socks 入站实测能否真出网（204 探测，域名交给内核解析）。
    TCP 握手只说明节点服务器端口开着——账号失效 / 订阅过期 / 协议被墙时
    它照样通，所以看门狗判断节点死活必须看「代理真的能上网」。"""
    st = status()
    if not st.get("running"):
        return False
    port = int((st.get("inbound") or {}).get("socks_port") or 0)
    if not port:
        return False
    try:
        s = _apply_auth(_settings())
        user, pwd = str(s.get("socks_user") or ""), str(s.get("socks_pass") or "")
        auth = ("%s:%s@" % (urllib.parse.quote(user, safe=""),
                            urllib.parse.quote(pwd, safe=""))) if user else ""
        opener = proxyutil.build_opener(proxy="socks5h://%s127.0.0.1:%d" % (auth, port))
        req = urllib.request.Request("http://www.gstatic.com/generate_204",
                                     headers={"User-Agent": "FileFlask-V2Ray/1.0"})
        with opener.open(req, timeout=timeout) as resp:
            resp.read(64)
            # 同 real_ping：200 错误页（订阅过期提示等）不能算「能出网」
            return getattr(resp, "status", 200) == 204
        return False
    except Exception:                      # noqa: BLE001
        return False


def _failover_loop():
    """看门狗主循环：每 60 秒探测当前节点（TCP 握手 + 经主实例实测出网），
    连续 2 次失败则进入自动切换链（切换后逐个真连通验证，不行继续换）。"""
    global _failover_bad
    while True:
        if not _auto_failover_on():
            time.sleep(3)
            continue
        try:
            st = status()
            if not st.get("running"):
                _failover_bad = 0
                time.sleep(_FAILOVER_INTERVAL)
                continue
            node = st.get("node") or {}
            cid = node.get("id") or ""
            if _node_reachable(node.get("server"), int(node.get("port") or 0), timeout=5) \
                    and _main_proxy_ok(timeout=8):
                _failover_bad = 0
            else:
                _failover_bad += 1
                _conn_log("probe", "看门狗探测：%s 连接异常（第 %d 次）" %
                          (node.get("name") or cid or "当前节点", _failover_bad))
                # 连续两次失败才切换，避免网络抖动误判
                if _failover_bad >= 2:
                    _failover_bad = 0
                    _failover_chain(cid, node.get("name") or "")
        except Exception as e:             # noqa: BLE001
            _log.warning("节点失效自动切换异常：%s", e)
        time.sleep(_FAILOVER_INTERVAL)


def _ensure_failover_thread():
    """确保看门狗线程在跑（守护线程，进程退出即结束）。"""
    global _failover_thread
    if _failover_thread is None or not _failover_thread.is_alive():
        _failover_thread = threading.Thread(target=_failover_loop, daemon=True,
                                           name="v2ray-failover")
        _failover_thread.start()


def set_auto_failover(on: bool) -> dict:
    """开启 / 关闭「节点失效自动切换」；开启时立即拉起后台看门狗线程。"""
    v2raydb.set_setting("auto_failover", 1 if on else 0)
    if on:
        _ensure_failover_thread()
    return status()


# ---------------------------------------------------------------------------
# 定时测速 + 自动选最快节点（后台线程；关闭状态时空转等待，不占资源）
# ---------------------------------------------------------------------------
_SPEEDTEST_EVENT = threading.Event()       # 「立即测一轮」唤醒信号
_SPEEDTEST_LAST = 0.0                      # 最近一轮完成时间（epoch；重启归零，开启态会立即补跑一轮）
_speedtest_thread = None
_SPEEDTEST_WORKING = False                 # 一轮是否正在跑（/status 展示用）

_SPEEDTEST_TOP_DL = 3                      # 开「同时测下载」时只对延迟最快的 N 个节点加测
# 与路由层 _DL_URLS 同源的测速文件（依次回退；改这里也要同步路由层）
_SPEEDTEST_DL_URLS = [
    "https://speed.cloudflare.com/__down?bytes=25000000",
    "https://proof.ovh.net/files/10Mb.dat",
    "https://proof.ovh.net/files/100Mb.dat",
]
# 自动选最快的防抖阈值：新节点要比当前节点快 20% 以上才切换，避免两个差不多的节点来回跳
_SPEEDTEST_PICK_GAIN = 0.8


def _speedtest_cfg() -> dict:
    """读取定时测速配置（settings 落库；键没设置过时给默认值）。"""
    try:
        st = v2raydb.all_settings()
    except Exception:                      # noqa: BLE001
        st = {}

    def _on(key: str, dft: bool = False) -> bool:
        try:
            v = st.get(key)
            return dft if v is None else int(v or 0) == 1
        except Exception:                  # noqa: BLE001
            return dft

    try:
        interval = int(st.get("speedtest_interval") or 30)
    except Exception:                      # noqa: BLE001
        interval = 30
    try:
        last = json.loads(st.get("speedtest_last") or "{}")
    except Exception:                      # noqa: BLE001
        last = {}
    return {
        "on": _on("speedtest_on"), "interval": max(5, min(1440, interval)),
        "pick": _on("speedtest_pick"), "dl": _on("speedtest_dl"),
        "last": last if isinstance(last, dict) else {},
    }


def speedtest_state() -> dict:
    """定时测速当前配置 + 最近一轮结果（给路由 /status 组装，前端弹窗展示）。"""
    cfg = _speedtest_cfg()
    return {"on": cfg["on"], "interval": cfg["interval"], "pick": cfg["pick"],
            "dl": cfg["dl"], "last": cfg["last"], "working": _SPEEDTEST_WORKING}


def set_speedtest(on: bool, interval: int = 30, pick: bool = False, dl: bool = False) -> dict:
    """保存定时测速配置；开启时确保后台线程已拉起。"""
    try:
        interval = max(5, min(1440, int(interval or 30)))
    except (TypeError, ValueError):
        interval = 30
    v2raydb.set_settings({"speedtest_on": 1 if on else 0,
                          "speedtest_interval": interval,
                          "speedtest_pick": 1 if pick else 0,
                          "speedtest_dl": 1 if dl else 0})
    if on:
        ensure_speedtest_thread()
    return speedtest_state()


def _speedtest_pick_best(results: dict) -> tuple | None:
    """从本轮测速结果里挑最快的可用节点，返回 (node_id, ms)；全挂返回 None。"""
    ok = [(nid, r["ms"]) for nid, r in results.items() if r.get("ok")]
    return min(ok, key=lambda x: x[1]) if ok else None


def _speedtest_round(cfg: dict | None = None) -> None:
    """跑一轮定时测速：全量节点并发 real_ping（临时独立内核，不碰主连接）写台账；
    可选对最快的几个加测下载；开「自动选最快」时按防抖规则切换到更快节点。"""
    global _SPEEDTEST_LAST, _SPEEDTEST_WORKING
    if _SPEEDTEST_WORKING:
        return
    _SPEEDTEST_WORKING = True
    switched = False
    try:
        cfg = cfg or _speedtest_cfg()
        nodes = v2raydb.list_nodes()
        if not nodes:
            return
        _conn_log("speedtest", "定时测速开始：共 %d 个节点%s" % (
            len(nodes), "（含下载测速）" if cfg.get("dl") else ""))
        # 并发 8 路：与路由层 /ping-batch real 模式同口径，临时实例互不冲突
        results = {}
        with ThreadPoolExecutor(max_workers=8) as pool:
            futs = {pool.submit(real_ping, n.get("id"), 8.0): n for n in nodes}
            for fu in as_completed(futs):
                n = futs[fu]
                try:
                    r = fu.result()
                except Exception:              # noqa: BLE001
                    r = {"ok": False, "error": "测速异常"}
                results[n.get("id")] = r
                _node_metric_set(n.get("id"), ping=int(r["ms"]) if r.get("ok") else -1)
        ok_list = [(nid, r["ms"]) for nid, r in results.items() if r.get("ok")]
        best = _speedtest_pick_best(results)

        # 加测下载：只测真连通里延迟最快的几个（临时实例逐个测，别太密）
        if cfg.get("dl") and ok_list:
            for nid, _ms in sorted(ok_list, key=lambda x: x[1])[:_SPEEDTEST_TOP_DL]:
                try:
                    rd = real_dl(nid, _SPEEDTEST_DL_URLS, timeout=20.0)
                    if rd.get("ok"):
                        _node_metric_set(nid, dl=rd["mbps"])
                except Exception:              # noqa: BLE001
                    pass

        # 自动选最快：当前节点测不通 → 立即换；否则要快 20% 以上才换（防抖动）
        cur = status().get("node") or {}
        cur_id = cur.get("id") or ""
        if cfg.get("pick") and best and best[0] != cur_id:
            cur_r = results.get(cur_id)
            cur_ms = cur_r["ms"] if (cur_r and cur_r.get("ok")) else None
            do_switch = cur_ms is None or best[1] < cur_ms * _SPEEDTEST_PICK_GAIN
            if do_switch and _FAILOVER_BUSY.acquire(blocking=False):
                try:
                    best_name = (v2raydb.get_node(best[0]) or {}).get("name") or best[0]
                    r = start(best[0], auto_probe=False)   # 测速流程自测，无需再探测
                    if not r.get("error"):
                        switched = True
                        _conn_log("speedtest", "自动选最快：%s → %s（%dms%s）" % (
                            cur.get("name") or cur_id or "（未连接）", best_name, best[1],
                            "，原节点不可用" if cur_ms is None else "，更快"))
                    else:
                        _conn_log("speedtest", "自动选最快切换到 %s 失败：%s" % (best_name, r.get("error")))
                finally:
                    _FAILOVER_BUSY.release()

        _SPEEDTEST_LAST = time.time()
        best_name = (v2raydb.get_node(best[0]) or {}).get("name") if best else ""
        best_ping = best[1] if best else None
        v2raydb.set_setting("speedtest_last", json.dumps({
            "ts": int(time.time()), "tested": len(nodes), "ok": len(ok_list),
            "best_id": best[0] if best else "", "best_name": best_name or "",
            "best_ping": best_ping, "switched": switched}, ensure_ascii=False))
        _conn_log("speedtest", "定时测速完成：%d/%d 可用，最快 %s（%s）%s" % (
            len(ok_list), len(nodes), best_name or "—",
            ("%dms" % best_ping) if best_ping is not None else "全部不可用",
            "，已切换到最快节点" if switched else ""))
        _log.info("定时测速完成：%d/%d 可用，最快 %s %s", len(ok_list), len(nodes),
                  best_name or "—", best_ping)
    except Exception as e:                 # noqa: BLE001
        _log.warning("定时测速异常：%s", e)
    finally:
        _SPEEDTEST_WORKING = False


def _speedtest_loop():
    """定时测速主循环：平时每 20 秒醒一次看配置；到点 / 收到「立即测一轮」信号就跑。"""
    global _SPEEDTEST_LAST
    while True:
        try:
            fired = _SPEEDTEST_EVENT.wait(timeout=20)
            _SPEEDTEST_EVENT.clear()
            cfg = _speedtest_cfg()
            due = cfg["on"] and (time.time() - _SPEEDTEST_LAST) >= cfg["interval"] * 60
            if fired or due:
                _speedtest_round(cfg)
        except Exception as e:             # noqa: BLE001
            _log.warning("定时测速线程异常：%s", e)


def ensure_speedtest_thread():
    """确保定时测速线程在跑（守护线程，进程退出即结束）。"""
    global _speedtest_thread
    if _speedtest_thread is None or not _speedtest_thread.is_alive():
        _speedtest_thread = threading.Thread(target=_speedtest_loop, daemon=True,
                                             name="v2ray-speedtest")
        _speedtest_thread.start()


def run_speedtest_now() -> dict:
    """立即触发一轮定时测速（后台异步执行；线程未起时顺手拉起）。"""
    ensure_speedtest_thread()
    _SPEEDTEST_EVENT.set()
    return speedtest_state()


# ---------------------------------------------------------------------------
# 订阅拉取
# ---------------------------------------------------------------------------

def _node_proxy_url() -> str:
    """当前已连接节点对应的本机 socks 代理地址（带认证开关生效的凭据）；未运行返回空。

    用 socks5h://：域名交给内核去解析。本机 DNS 经常解析不了被墙/被污染的订阅域名
    （socks5:// 是本机解析，遇到这种域名会直接「无法解析域名」而失败）。
    """
    st = status()
    if not st.get("running"):
        return ""
    s = _apply_auth(_settings())
    user, pwd = str(s.get("socks_user") or ""), str(s.get("socks_pass") or "")
    # 凭据要转义：密码里带 @ / : / 空格 时，不转义会把代理地址拼坏
    auth = ("%s:%s@" % (urllib.parse.quote(user, safe=""),
                        urllib.parse.quote(pwd, safe=""))) if user else ""
    port = int((st.get("inbound") or {}).get("socks_port") or 10808)
    return "socks5h://%s127.0.0.1:%d" % (auth, port)


def _proxy_remote_dns(proxy: str) -> str:
    """本机 socks5 代理 → socks5h：让代理解析域名。

    socks5:// 是「本机先解析再连 IP」，指向本机内核时没有任何好处，
    反而会被本机 DNS 拖死（订阅域名经常本地解析不了）。
    """
    p = str(proxy or "").strip()
    if not p:
        return ""
    try:
        u = urllib.parse.urlsplit(p if "://" in p else "http://" + p)
    except ValueError:
        return p
    if (u.scheme or "").lower() != "socks5":
        return p
    if (u.hostname or "").lower() not in ("127.0.0.1", "localhost", "::1", "0.0.0.0"):
        return p
    return "socks5h://" + p.split("://", 1)[1]


# HTML / JSON 跳转页里的真实地址：<meta http-equiv="refresh" content="0; url=...">、
# window.location.href = "..." / location.replace("...")、<a href="...">
_SUB_HTML_REDIRECT_RE = re.compile(
    r'(?:url=|window\.location(?:\.href)?\s*=\s*|location\.(?:href|replace)\s*[=(]\s*)'
    r'[\'"]?\s*(https?://[^\s\'"<>;]+)', re.I)
_SUB_HREF_RE = re.compile(r"""(?:href|src)\s*=\s*['"]([^'"]+)['"]""", re.I)
_SUB_URL_RE = re.compile(r"https?://[^\s'\"<>()\\]+", re.I)

# 拉订阅用的 UA：不少面板按 UA 决定返回「门户网页」「base64 订阅」还是 Clash 配置
_SUB_UAS = (
    "Mozilla/5.0 (compatible; FileFlask-V2Ray/1.0)",
    "v2rayN/6.31",
)

# 像订阅地址的特征（避免把 css / js / 统计脚本当成跳转目标）
_SUB_HINTS = (".txt", "/sub", "subscription", "token=", "/api/v1/client", "clash", "base64")


def _sub_looks_like_link(url: str) -> bool:
    low = str(url or "").lower()
    return low.startswith(("http://", "https://")) and any(k in low for k in _SUB_HINTS)


def _sub_candidates(text: str, base: str = "") -> list:
    """从跳转页 / 下载页里挑出可能的真实订阅地址（meta 刷新、JS 跳转、a[href]、裸链接）。"""
    html = str(text or "")[:16384]
    raw = [m.group(1) for m in _SUB_HTML_REDIRECT_RE.finditer(html)]
    raw += [m.group(1) for m in _SUB_HREF_RE.finditer(html)]
    raw += [m.group(0) for m in _SUB_URL_RE.finditer(html)]
    out = []
    for u in raw:
        u = str(u).strip().rstrip(".,;)]}'\"")
        if base and u:
            u = urllib.parse.urljoin(base, u)   # /sub.txt 这类相对地址按页面地址补全
        if u and u not in out and _sub_looks_like_link(u):
            out.append(u)
    return out[:5]


def _sub_content_hint(text: str) -> str:
    """内容是网页 / Clash 配置时，给一句能看懂的原因（带页面标题，便于判断是什么页）。"""
    raw = str(text or "")
    low = raw[:4096].lower()
    if "proxies:" in low and ("type: vmess" in low or "type: vless" in low or "type: ss" in low):
        return "（该地址返回的是 Clash 配置，本模块只支持 vmess/vless/trojan/ss 分享链接）"
    if "<html" in low or "<!doctype" in low or "<body" in low:
        m = re.search(r"<title[^>]*>\s*([^<]{1,60})\s*</title>", raw, re.I)
        title = re.sub(r"\s+", " ", m.group(1)).strip() if m else ""
        extra = ("，页面标题「%s」" % title) if title else ""
        return "（返回的是网页%s，可能需要登录、换 UA 或挂代理）" % extra
    return ""


def _sub_fetch_raw(url: str, proxy: str, ua: str = ""):
    """拉取一个订阅地址：手动跟随 3xx 重定向（支持相对地址与 http/https 互跳）。

    返回 (原始字节, 最终地址, 错误信息)；出错时字节为空。
    """
    cur = str(url or "").strip()
    headers = {"User-Agent": ua or _SUB_UAS[0], "Accept": "*/*"}
    for _ in range(8):
        if not cur.startswith(("http://", "https://")):
            return b"", cur, "订阅重定向到了不支持的地址：%s" % cur
        try:
            opener = proxyutil.build_opener(proxy=proxy, follow_redirects=False)
            req = urllib.request.Request(cur, headers=headers)
            with opener.open(req, timeout=30) as resp:
                code = resp.getcode()
                loc = (resp.headers.get("Location") or "").strip()
                if 300 <= code < 400 and loc:
                    cur = urllib.parse.urljoin(cur, loc)
                    continue
                return resp.read(4 * 1024 * 1024), cur, ""
        except urllib.error.HTTPError as e:
            # follow_redirects=False 时 3xx 以 HTTPError 抛出，Location 在其 headers 里
            loc = ""
            try:
                loc = (e.headers.get("Location") or "").strip()
            except Exception:                      # noqa: BLE001
                pass
            if e.code in (301, 302, 303, 307, 308) and loc:
                cur = urllib.parse.urljoin(cur, loc)
                continue
            return b"", cur, "订阅请求失败：%s" % proxyutil.http_status_text(e.code)
        except Exception as e:                  # noqa: BLE001
            return b"", cur, proxyutil.friendly_error(e, cur)
    return b"", cur, "订阅重定向次数过多（超过 8 次）"


def _sub_decode(raw: bytes) -> str:
    """订阅原始字节 → 文本：解 gzip（部分服务器强制压缩）、去 BOM。"""
    if raw[:2] == b"\x1f\x8b":
        try:
            raw = gzip.decompress(raw)
        except OSError:
            pass
    return raw.decode("utf-8", "replace").lstrip("\ufeff").strip()


def _sub_landing_links(text: str, proxy: str, origin: str, errs: list) -> list:
    """内容不是订阅时，从页面里找出真实地址逐个抓取（支持「跳转到 txt 下载页」这种站点）。"""
    for cand in _sub_candidates(text, origin):
        if cand == origin:
            continue
        raw, final, err = _sub_fetch_raw(cand, proxy)
        if err:
            errs.append("跳转地址 %s：%s" % (cand, err))
            continue
        links = v2raycfg.parse_subscription(_sub_decode(raw))
        if links:
            _log.info("订阅 %s 经跳转页抓到 %s（%d 条）", origin, final, len(links))
            return links
    return []


def fetch_subscription(sub: dict):
    """拉取订阅内容，返回 (分享链接列表, 错误信息)。

    通道顺序：设置里的代理（订阅自带的 proxy / 全局 sub_proxy）→ 当前节点的本机 socks → 直连。
    代理留空也能用：正在连接节点时优先走它，直连只在最后兜底（订阅站大多需要翻墙）。
    每个通道失败、或拿到网页解析不出节点，都会继续换下一个通道；
    同一通道拿到内容但没解析出节点时，再换一个 UA（v2rayN）重试——
    不少面板按 UA 决定返回「门户网页」还是「base64 订阅」。

    跳转处理：手动跟随 3xx（含相对地址 / http↔https 互跳）；
    返回的是网页时，从 meta 刷新 / JS location / a[href] 里找出 .txt 等真实订阅地址再抓。
    """
    url = str((sub or {}).get("url") or "").strip()
    if not url:
        return [], "订阅地址为空"

    configured = _proxy_remote_dns(str((sub or {}).get("proxy") or "").strip()
                                   or str(_settings().get("sub_proxy") or "").strip())
    channels = []
    if configured:
        channels.append(configured)
    node_px = _node_proxy_url()
    if node_px:
        channels.append(node_px)            # 当前连接节点的本机 socks（所以代理可以不填）
    channels.append("")                     # 直连兜底
    channels = [p for i, p in enumerate(channels) if p not in channels[:i]]

    errs = []
    for px in channels:
        label = ("代理 " + px) if px else "直连"
        last_text = ""
        for ua in _SUB_UAS:
            raw, final, err = _sub_fetch_raw(url, px, ua)
            if err:
                errs.append("%s：%s" % (label, err))
                _log.info("订阅 %s 走%s失败：%s", url, label, err)
                break                       # 网络层失败，换 UA 没用 → 换下一个通道
            if final != url:
                _log.info("订阅 %s 重定向到 %s（%s）", url, final, label)
            last_text = _sub_decode(raw)
            links = v2raycfg.parse_subscription(last_text)
            if not links:
                links = _sub_landing_links(last_text, px, final or url, errs)
            if links:
                if label != "直连":
                    _log.info("订阅 %s 经%s拉取成功（%d 条）", url, label, len(links))
                return links, ""
        if last_text:
            errs.append("%s：返回内容里没有节点%s" % (label, _sub_content_hint(last_text)))
    return [], "；".join(errs[-4:]) or "订阅拉取失败"


def fetch_and_store(sub: dict) -> dict:
    """拉取订阅并覆盖该订阅下的节点；返回 {ok, count, error}。"""
    sid = str((sub or {}).get("id") or "")
    links, err = fetch_subscription(sub)
    if err:
        if sid:
            v2raydb.set_sub_result(sid, error=err)
        return {"ok": False, "count": 0, "error": err}
    nodes = []
    bad = 0
    for ln in links:
        try:
            nodes.append(v2raycfg.parse_share_link(ln))
        except ValueError:
            bad += 1
    if sid:
        v2raydb.clear_sub_nodes(sid)
    n = v2raydb.add_nodes(nodes, sub_id=sid)
    if sid:
        v2raydb.set_sub_result(sid, node_count=n, error="")
    note = ""
    if bad:
        note = "（另有 %s 条链接无法解析，已跳过）" % bad
    return {"ok": True, "count": n, "error": "", "note": note}


def _manual_paths(st: dict) -> list:
    """两种内核各自手动指定的路径（都参与探测，避免换了类型就找不到自定义位置的内核）。"""
    out = []
    for key in ("core_path", "core_path_singbox"):
        p = str(st.get(key) or "").strip()
        if p:
            out.append(p)
    return out


def _detect_extra(st: dict) -> list:
    """探测范围：应用自带安装目录 + 两种内核的手动路径 + 多版本安装目录。

    多版本目录（data/v2ray/versions/xxx/）必须带上，否则「按版本安装」的内核
    探测不到，界面会一直提示「本机还没有该内核」。
    """
    extra = [_CORE_DIR] + _manual_paths(st)
    try:
        for name in sorted(os.listdir(_VERSIONS_DIR), reverse=True):
            p = os.path.join(_VERSIONS_DIR, name)
            if os.path.isdir(p):
                extra.append(p)
    except OSError:
        pass
    return extra


def core_info() -> dict:
    """内核探测信息：已找到的候选 + 当前选用 + 当前内核类型。"""
    st = _settings()
    extra = _detect_extra(st)
    cores = v2raycfg.detect_cores(extra=extra)
    cur = pick_core(st)
    plat, arch = v2raycfg.platform_arch()
    return {"found": cores, "current": cur,
            "version": v2raycfg.core_version(cur) if cur else "",
            "kind": v2raycfg.core_kind(cur) if cur else "",
            "prefer": str(st.get("core_kind") or "xray"),
            "platform": "%s/%s" % (plat, arch)}


# ---------------------------------------------------------------------------
# 后台任务：内核探测 / 下载的实时进度（前端用 SSE 拉，画进度条）
# ---------------------------------------------------------------------------
_JOBS = {}
_JOBS_LOCK = threading.Lock()
_JOB_TTL = 1800                # 任务记录保留时长（秒），避免内存里越积越多
_JOB_LOG_MAX = 60              # 每个任务最多保留多少行步骤日志

# 阶段名 → 中文说明（on_phase 回调给的是英文键）
_PHASE_TEXT = {"download": "正在下载内核", "extract": "正在解压", "done": "正在校验"}


def _job_sweep():
    """清掉过期任务（调用方需持有 _JOBS_LOCK）。"""
    now = time.time()
    for k in [k for k, v in _JOBS.items() if now - v["ts"] > _JOB_TTL]:
        _JOBS.pop(k, None)


def job_new(kind: str) -> str:
    """登记一个后台任务，返回任务 id。"""
    jid = uuid.uuid4().hex[:12]
    with _JOBS_LOCK:
        _job_sweep()
        _JOBS[jid] = {"id": jid, "kind": kind, "phase": "准备中", "pct": 0,
                      "got": 0, "total": 0, "done": False, "ok": None,
                      "error": "", "result": None, "log": [],
                      "ts": time.time(), "ver": 1}
    return jid


def _job_patch(jid: str, **kw):
    """更新任务字段并让版本号自增（SSE 靠版本号判断是否有新内容）。"""
    with _JOBS_LOCK:
        j = _JOBS.get(jid)
        if not j:
            return
        j.update(kw)
        j["ver"] += 1
        j["ts"] = time.time()


def _job_log(jid: str, line: str):
    with _JOBS_LOCK:
        j = _JOBS.get(jid)
        if not j:
            return
        j["log"] = (j["log"] + [line])[-_JOB_LOG_MAX:]
        j["ver"] += 1
        j["ts"] = time.time()


def job_get(jid: str):
    """取任务快照（线程安全；不存在返回 None）。"""
    with _JOBS_LOCK:
        j = _JOBS.get(jid)
        return dict(j) if j else None


def _run_detect(jid: str, kind: str = ""):
    """后台探测。kind 为空 = 全部类型，否则只探测该类型（前端按当前 Tab 传入）。"""
    only = "sing-box" if str(kind or "") == "sing-box" else ("xray" if kind else "")
    label = "sing-box" if only == "sing-box" else "xray / v2ray"
    seen = []
    try:
        def progress(i, total, path):
            _job_patch(jid, phase="正在探测内核", pct=int(i * 100 / total) if total else 0)
            if path and path not in seen:
                seen.append(path)
                _job_log(jid, "检测 " + path)

        # 探测范围 = 系统目录 + 应用自带安装目录 data/v2ray/core + 用户手动指定的内核路径，
        # 否则「一键下载装到 data/v2ray/core」的内核会被误报成「本机没有可用内核」
        st_now = _settings()
        extra = _detect_extra(st_now)
        cores = v2raycfg.detect_cores(progress=progress, extra=extra, only=only)
        for c in cores:
            _job_log(jid, "可用：%s · %s" % (c["version"], c["path"]))
        if not cores:
            _job_log(jid, "未发现可用的 %s 内核，可点下方按钮下载" % label)
        _job_patch(jid, phase="探测完成", pct=100, done=True, ok=True,
                   result={"found": cores, "kind": only})
    except Exception as e:                     # noqa: BLE001
        _job_patch(jid, phase="探测失败", done=True, ok=False, error=str(e))


def _run_download(jid: str, url: str, dest: str = "", auto_use: bool = True,
                  kind: str = "xray"):
    _ensure_dir()
    last = {"t": 0.0, "pct": -1}

    def progress(got, total):
        pct = int(got * 100 / total) if total else 0
        now = time.time()
        # 限流：进度没变且距上次刷新不足 0.3 秒就跳过，避免 SSE 洪泛
        if pct == last["pct"] and now - last["t"] < 0.3:
            return
        last.update(t=now, pct=pct)
        _job_patch(jid, phase="正在下载内核", pct=pct, got=got, total=total)

    def phase(name):
        _job_patch(jid, phase=_PHASE_TEXT.get(name, name))
        if name == "extract":
            _job_patch(jid, pct=100)
        _job_log(jid, _PHASE_TEXT.get(name, name))

    # 直连 GitHub 经常不通：先登记兜底代理（订阅代理 / 本机节点代理），下载失败会自动改走它们
    v2raycfg.set_fallback_proxies(_fallback_proxies())
    try:
        _job_log(jid, "开始下载 %s 内核（%s/%s）" % (kind, *v2raycfg.platform_arch()))
        _job_log(jid, "已配置/运行中的代理可达时优先走代理；否则直连 GitHub 并自动切换加速镜像")

        def on_log(line):
            _job_log(jid, line)

        exe = v2raycfg.download_core(dest or _CORE_DIR, url=url, progress=progress,
                                     on_phase=phase, on_log=on_log, kind=kind)
    except ValueError as e:
        _job_patch(jid, phase="下载失败", done=True, ok=False, error=str(e))
        return
    ver = v2raycfg.core_version(exe)
    if auto_use:
        # 路径按类型分开存：xray 写 core_path，sing-box 写 core_path_singbox
        v2raydb.set_settings({core_path_key(kind): exe, "core_kind": kind})
    _log.info("已下载 %s 内核：%s (%s)", kind, exe, ver)
    _job_log(jid, "安装完成：%s %s" % (ver, exe))
    _job_patch(jid, phase="安装完成", pct=100, done=True, ok=True,
               result={"path": exe, "version": ver, "auto_use": auto_use})


def core_detect_job(kind: str = "") -> str:
    """后台执行内核探测（进度通过 job_* 查询 / SSE 推送）。

    kind 为空 = 全部类型；传 xray / sing-box 时只探测该类型。
    """
    jid = job_new("detect")
    threading.Thread(target=_run_detect, args=(jid, str(kind or "")), daemon=True).start()
    return jid


def core_download_job(url: str = "", kind: str = "xray") -> str:
    """后台下载内核到 data/v2ray/core，成功后自动登记路径与类型。"""
    kind = "sing-box" if str(kind or "") == "sing-box" else "xray"
    jid = job_new("download")
    threading.Thread(target=_run_download, args=(jid, str(url or "")),
                     kwargs={"kind": kind}, daemon=True).start()
    return jid


def _run_geo_download(jid: str, dest: str):
    try:
        _job_patch(jid, phase="正在下载 geo 数据", pct=0)
        files = v2raycfg.download_geo(
            dest,
            progress=lambda got, total: _job_patch(
                jid, got=got, total=total,
                pct=int(got * 100 / total) if total else 0),
            on_log=lambda line: _job_log(jid, line),
        )
        _job_patch(jid, phase="下载完成", pct=100, done=True, ok=True,
                   result={"dir": dest, "files": files})
    except Exception as e:                     # noqa: BLE001
        _job_patch(jid, phase="下载失败", done=True, ok=False, error=str(e))


def geo_download_job() -> str:
    """后台下载 geoip.dat / geosite.dat 到当前内核目录（只补数据，不重下内核）。"""
    core = pick_core(_settings())
    dest = os.path.dirname(os.path.abspath(core)) if core else _CORE_DIR
    jid = job_new("geo")
    threading.Thread(target=_run_geo_download, args=(jid, dest), daemon=True).start()
    return jid


# ---------------------------------------------------------------------------
# 多版本管理：按版本安装 / 已安装列表 / 一键切换
# ---------------------------------------------------------------------------

def _dir_exe(d: str, kind: str = "") -> str:
    """在版本目录里找内核可执行文件（兼容解压出子目录的情况）。"""
    names = ("sing-box", "sing-box.exe") if kind == "sing-box" else _EXE_NAMES
    for name in names:
        exe = os.path.join(d, name)
        if os.path.isfile(exe):
            return exe
    for root, _ds, files in os.walk(d):
        for f in files:
            if f in names:
                return os.path.join(root, f)
    return ""


def _ver_dir(ver: str, kind: str = "xray") -> str:
    """多版本安装目录：xray → versions/v1.2.3；sing-box → versions/sing-box-v1.2.3。"""
    return os.path.join(_VERSIONS_DIR, ("sing-box-v" if kind == "sing-box" else "v") + ver)


def _safe_ver(version: str) -> str:
    """版本号清洗（只留 0-9a-z.-，去掉首位的 v），非法则抛 ValueError。"""
    ver = str(version or "").strip().lstrip("vV")
    if not re.fullmatch(r"[0-9][0-9A-Za-z.\-]*", ver):
        raise ValueError("无效的版本号：%s" % version)
    return ver


def installed_versions(kind: str = "") -> list:
    """扫描 data/v2ray/versions 下的多版本安装，返回 [{dir, version, path, ok, kind}]，新版本在前。"""
    out = []
    try:
        names = sorted(os.listdir(_VERSIONS_DIR), reverse=True)
    except OSError:
        names = []
    for d in names:
        full = os.path.join(_VERSIONS_DIR, d)
        exe = _dir_exe(full)
        if not exe:
            continue
        k = v2raycfg.core_kind(exe)
        if kind and k != kind:
            continue
        ver = v2raycfg.core_version(exe)
        out.append({"dir": d, "version": ver or "", "path": exe, "ok": bool(ver), "kind": k})
    return out


def core_versions_info(kind: str = "xray") -> dict:
    """多版本信息：指定类型内核的已安装版本 + 该类内核「使用中」的版本 / 路径。

    面板是按内核类型分开的，所以不能把另一种内核的版本号 / 路径混进来
    （之前切到 sing-box Tab 时「当前使用」还显示 xray 的版本）。
    """
    st = _settings()
    cur = pick_core(st)
    cur_kind = v2raycfg.core_kind(cur) if cur else ""
    same = bool(cur) and cur_kind == kind
    return {"kind": kind, "installed": installed_versions(kind),
            "current": cur if same else "",
            "current_version": v2raycfg.core_version(cur) if same else "",
            "current_kind": cur_kind}


def _fallback_proxies() -> list:
    """直连 / 镜像都失败时可用于重试的代理：订阅拉取代理 + 当前节点的本机 socks。

    与「拉订阅」同一套思路：先试设置里的代理，再试正在运行的内核出口。
    """
    out = []
    try:
        p = str(_settings().get("sub_proxy") or "").strip()
    except Exception:                          # noqa: BLE001
        p = ""
    if p:
        out.append(_proxy_remote_dns(p))
    try:
        node = _node_proxy_url()               # 内核没在跑时返回空串
    except Exception:                          # noqa: BLE001
        node = ""
    if node and node not in out:
        out.append(node)
    return out


def core_remote_versions(kind: str = "xray", limit: int = 30) -> list:
    """拉官方版本列表（直连 / 镜像失败时自动改走订阅代理、本机节点代理重试）。"""
    v2raycfg.set_fallback_proxies(_fallback_proxies())
    return v2raycfg.list_versions(limit, kind)


def core_install_version_job(version: str, kind: str = "xray") -> str:
    """后台下载安装指定版本的内核到 data/v2ray/versions/（不自动切换）。"""
    kind = "sing-box" if str(kind or "") == "sing-box" else "xray"
    ver = _safe_ver(version)
    url = v2raycfg.release_url(ver, kind)    # 顺带校验版本号
    jid = job_new("download")
    threading.Thread(target=_run_download, args=(jid, url),
                     kwargs={"dest": _ver_dir(ver, kind), "auto_use": False,
                             "kind": kind}, daemon=True).start()
    return jid


def core_use_version(version: str, kind: str = "xray") -> dict:
    """把当前使用的内核切换到已安装的指定版本；内核在跑就自动重启加载。"""
    kind = "sing-box" if str(kind or "") == "sing-box" else "xray"
    ver = _safe_ver(version)
    exe = _dir_exe(_ver_dir(ver, kind), kind)
    if not exe:
        return {"error": "版本 %s %s 尚未安装，请先下载安装" % (kind, ver)}
    real_ver = v2raycfg.core_version(exe)
    if not real_ver:
        return {"error": "该版本内核不可用（无法执行 version 命令）"}
    v2raydb.set_settings({core_path_key(kind): exe, "core_kind": kind})
    _log.info("内核已切换到 %s %s (%s)", kind, real_ver, exe)
    running = status().get("running")
    if running:
        r = restart()                          # 沿用当前节点重启，加载新内核
        if r.get("error"):
            return {"ok": True, "version": real_ver, "path": exe,
                    "restarted": False, "error": r["error"]}
    return {"ok": True, "version": real_ver, "path": exe, "restarted": running}


# 服务进程一起来就把看门狗拉起（开关关闭时线程自会空转休眠）：
# 覆盖「服务重启后内核是接管状态、没人调 start()」的场景
_ensure_failover_thread()
