"""本地自建 SearXNG 的环境管理：检测 / 一键安装 / 启动 / 停止 / 重启。

目录约定（均在 data/searxng 下）：
    searxng-src/   源码
    venv/          独立虚拟环境
    settings.yml   实例配置
    searxng.pid    本服务启动的进程 PID
    searxng.log    运行日志

设计要点：
    · 子进程用 start_new_session=True 启动，不随 Flask 请求结束而退出；
    · 安装是后台线程任务，前端通过 job id 轮询进度；
    · 已安装时安装任务幂等，只补齐缺失项，不重复下载/安装。
"""
from __future__ import annotations

import os
import re
import secrets
import signal
import socket
import subprocess
import sys
import tarfile
import threading
import time
import urllib.request
import uuid

from ... import config
from ...log import get_logger

_log = get_logger()

_DIR = os.path.join(config.DATA_ROOT, "searxng")
_SRC = os.path.join(_DIR, "searxng-src")
_VENV = os.path.join(_DIR, "venv")
_VENV_PY = os.path.join(_VENV, "bin", "python")
_VENV_PIP = os.path.join(_VENV, "bin", "pip")
_SETTINGS = os.path.join(_DIR, "settings.yml")
_PID_FILE = os.path.join(_DIR, "searxng.pid")
_LOG_FILE = os.path.join(_DIR, "searxng.log")
_TARBALL_URL = "https://codeload.github.com/searxng/searxng/tar.gz/refs/heads/master"
_DEFAULT_PORT = 8081

_lock = threading.RLock()
_jobs: dict[str, dict] = {}
_proc = None


def _default_settings() -> str:
    """生成一份可直接用于国内网络的最小配置（Bing + 360，json 已开启）。"""
    return """# SearXNG 配置（File_Flask 本地自建实例）
use_default_settings:
  engines:
    keep_only:
      - bing
      - 360search

general:
  debug: false
  instance_name: "File_Flask SearXNG"

search:
  safe_search: 0
  autocomplete: ""
  formats:
    - html
    - json

server:
  bind_address: "127.0.0.1"
  port: 8081
  secret_key: "%s"
  limiter: false
  image_proxy: false

engines:
  - name: bing
    disabled: false
    base_url: "https://cn.bing.com"
  - name: 360search
    disabled: false

outgoing:
  request_timeout: 5.0
  max_request_timeout: 10.0
""" % secrets.token_hex(32)


def _read_addr() -> tuple[str, int]:
    host, port = "127.0.0.1", _DEFAULT_PORT
    try:
        with open(_SETTINGS, "r", encoding="utf-8") as f:
            text = f.read()
        m = re.search(r"(?m)^\s*port:\s*(\d+)", text)
        if m:
            port = int(m.group(1))
        m = re.search(r"(?m)^\s*bind_address:\s*[\"']?([^\s\"']+)", text)
        if m:
            host = m.group(1)
    except OSError:
        pass
    return host, port


def _port_open(host: str, port: int, timeout: float = 0.4) -> bool:
    if host in ("0.0.0.0", "::"):
        host = "127.0.0.1"
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except OSError:
        return False


def _pid_alive(pid: int) -> bool:
    if not pid:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _read_pid() -> int:
    try:
        with open(_PID_FILE, "r", encoding="utf-8") as f:
            return int((f.read().strip() or "0"))
    except (OSError, ValueError):
        return 0


def _write_pid(pid: int) -> None:
    os.makedirs(_DIR, exist_ok=True)
    with open(_PID_FILE, "w", encoding="utf-8") as f:
        f.write(str(pid))


def _remove_pid() -> None:
    try:
        os.remove(_PID_FILE)
    except OSError:
        pass


def _kill_pid(pid: int) -> bool:
    if not pid or not _pid_alive(pid):
        return False
    try:
        os.killpg(os.getpgid(pid), signal.SIGTERM)
    except OSError:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            return False
    for _ in range(25):
        if not _pid_alive(pid):
            return True
        time.sleep(0.1)
    try:
        os.killpg(os.getpgid(pid), signal.SIGKILL)
    except OSError:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
    return not _pid_alive(pid)


def _pid_by_port(port: int) -> int:
    """用 fuser 按端口反查 PID（/proc 扫描不可见时的兜底）。"""
    try:
        r = subprocess.run(["fuser", "-n", "tcp", str(port)],
                           capture_output=True, text=True, timeout=3)
        for tok in (r.stdout or "").split():
            pid = int(tok) if tok.isdigit() else 0
            if pid and _pid_alive(pid):
                return pid
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return 0


def _adopt_pid() -> int:
    """端口在监听但缺 PID 记录时，认领 searx.webapp 进程。

    先扫 /proc 的 cmdline；不可见时用 fuser 按端口反查。认领失败不影响搜索，
    只是停止按钮会提示为非托管实例。
    """
    try:
        names = os.listdir("/proc")
    except OSError:
        names = []
    for name in names:
        if not name.isdigit():
            continue
        try:
            with open("/proc/%s/cmdline" % name, "rb") as f:
                cmd = f.read().decode("utf-8", "replace")
        except OSError:
            continue
        if "searx.webapp" in cmd and "-m" in cmd:
            pid = int(name)
            if _pid_alive(pid):
                _write_pid(pid)
                return pid
    pid = _pid_by_port(_read_addr()[1])
    if pid:
        _write_pid(pid)
    return pid


def _version() -> str:
    if not os.path.isfile(_VENV_PY):
        return ""
    try:
        r = subprocess.run(
            [_VENV_PY, "-c", "import importlib.metadata as m;print(m.version('searxng'))"],
            capture_output=True, text=True, timeout=8,
        )
        return (r.stdout or "").strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def log_tail(lines: int = 100) -> str:
    try:
        with open(_LOG_FILE, "r", encoding="utf-8", errors="replace") as f:
            return "".join(f.readlines()[-max(1, min(int(lines), 500)):])
    except (OSError, ValueError):
        return ""


def status() -> dict:
    """环境检测 + 运行状态汇总（不发起搜索请求，适合前端轮询）。"""
    src_ok = os.path.isfile(os.path.join(_SRC, "searx", "webapp.py"))
    venv_ok = os.path.isfile(_VENV_PY)
    cfg_ok = os.path.isfile(_SETTINGS)
    host, port = _read_addr()
    listening = _port_open(host, port)
    pid = _read_pid()
    if not _pid_alive(pid):
        pid = 0
    if listening and not pid:
        pid = _adopt_pid()
        if not _pid_alive(pid):
            pid = 0
    # 以端口为准判定服务是否在跑；PID 可能被复用，单独看 PID 会误报
    running = listening
    managed = bool(pid and listening)
    installed = src_ok and venv_ok
    checks = {
        "python": {"ok": True, "detail": sys.version.split()[0]},
        "venv": {"ok": venv_ok, "detail": "已创建" if venv_ok else "未创建"},
        "source": {"ok": src_ok, "detail": "已下载" if src_ok else "未下载"},
        "settings": {"ok": cfg_ok, "detail": os.path.basename(_SETTINGS) if cfg_ok else "缺失"},
        "port": {
            "ok": not listening or running,
            "detail": "%s:%s %s" % (host, port, "已监听" if listening else "空闲"),
        },
    }
    return {
        "installed": installed,
        "running": running,
        "managed": managed,
        "pid": pid,
        "host": host,
        "port": port,
        "url": "http://%s:%s" % ("127.0.0.1" if host == "0.0.0.0" else host, port),
        "version": _version(),
        "checks": checks,
        "log_tail": log_tail(40),
    }


def start() -> dict:
    """启动 SearXNG（幂等：已在运行则直接返回状态）。"""
    global _proc
    with _lock:
        st = status()
        if st["running"]:
            return {"ok": True, "already": True, "status": st}
        if not st["installed"]:
            return {"error": "环境未安装，请先点「一键安装」"}
        os.makedirs(_DIR, exist_ok=True)
        if not os.path.isfile(_SETTINGS):
            with open(_SETTINGS, "w", encoding="utf-8") as f:
                f.write(_default_settings())
        env = os.environ.copy()
        env["SEARXNG_SETTINGS_PATH"] = _SETTINGS
        try:
            logf = open(_LOG_FILE, "a", encoding="utf-8")
        except OSError as e:
            return {"error": "无法写运行日志：%s" % e}
        try:
            _proc = subprocess.Popen(
                [_VENV_PY, "-m", "searx.webapp"], cwd=_SRC, env=env,
                stdin=subprocess.DEVNULL, stdout=logf, stderr=logf,
                start_new_session=True,
            )
        except OSError as e:
            logf.close()
            return {"error": "启动失败：%s" % e}
        finally:
            logf.close()
        _write_pid(_proc.pid)
        host, port = _read_addr()
        for _ in range(40):
            if _proc.poll() is not None:
                _remove_pid()
                return {"error": "进程退出（code=%s）：%s" % (
                    _proc.returncode, log_tail(20))}
            if _port_open(host, port):
                break
            time.sleep(0.25)
        _log.info("SearXNG 已启动：pid=%s url=http://%s:%s", _proc.pid, host, port)
        return {"ok": True, "status": status()}


def stop() -> dict:
    """停止本服务启动的 SearXNG 进程。"""
    global _proc
    with _lock:
        pid = _read_pid()
        host, port = _read_addr()
        if not pid:
            if not _port_open(host, port):
                return {"ok": True, "stopped": False, "status": status()}
            pid = _adopt_pid()          # 尝试认领非托管实例，认领不到才报错
            if not pid:
                return {"error": "端口正在监听但没有 PID 记录，可能不是本模块启动的实例"}
        if not _pid_alive(pid):
            _remove_pid()                      # 清理上次异常退出残留的 PID
            if not _port_open(host, port):
                return {"ok": True, "stopped": False, "status": status()}
            return {"error": "PID %s 已失效但端口仍被占用" % pid, "status": status()}
        killed = _kill_pid(pid)
        _remove_pid()
        _proc = None
        # PID 在沙箱里可能被迅速复用，因此以端口是否关闭为最终判定
        if not killed and _port_open(host, port):
            return {"error": "进程 %s 未能结束" % pid, "status": status()}
        return {"ok": True, "stopped": True, "status": status()}


def restart() -> dict:
    with _lock:
        s = stop()
        if s.get("error"):
            return s
        return start()


def _log_job(jid: str, step: str, percent: int | None = None, line: str = "") -> None:
    with _lock:
        j = _jobs.get(jid)
        if not j:
            return
        j["step"] = step
        if percent is not None:
            j["percent"] = max(0, min(100, int(percent)))
        if line:
            j["log"].append(line.rstrip()[:500])
            j["log"] = j["log"][-120:]


def _run_cmd(jid: str, cmd: list[str], cwd: str | None = None, timeout: int = 900) -> None:
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout)
    if r.returncode:
        tail = (r.stderr or r.stdout or "").strip().splitlines()[-12:]
        raise RuntimeError("%s 失败（code=%s）：%s" % (
            " ".join(cmd[:3]), r.returncode, " | ".join(tail)))


def _extract_source(jid: str) -> None:
    """下载源码 tarball 并安全解压（跳过文件系统不支持的 :socket 条目）。"""
    tmp_tar = os.path.join(_DIR, "searxng-src.tar.gz")
    _log_job(jid, "下载 SearXNG 源码", 12)
    req = urllib.request.Request(_TARBALL_URL, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=180) as r:
        data = r.read()
    with open(tmp_tar, "wb") as f:
        f.write(data)
    _log_job(jid, "解压源码", 18)
    with tarfile.open(tmp_tar, "r:gz") as tf:
        names = tf.getnames()
        if not names:
            raise RuntimeError("源码包为空")
        top = names[0].split("/")[0]
        for m in tf.getmembers():
            if m.name.endswith(":socket") or m.name.split("/")[0] != top:
                continue
            try:
                tf.extract(m, _DIR)
            except OSError:
                continue
    extracted = os.path.join(_DIR, top)
    if not os.path.isdir(extracted):
        raise RuntimeError("源码解压失败")
    if os.path.isdir(_SRC):
        import shutil
        shutil.rmtree(_SRC)
    os.rename(extracted, _SRC)
    if not os.path.isfile(os.path.join(_SRC, "searx", "webapp.py")):
        raise RuntimeError("源码结构异常：缺少 searx/webapp.py")


def _run_install(jid: str) -> None:
    try:
        os.makedirs(_DIR, exist_ok=True)
        if os.path.isfile(os.path.join(_SRC, "searx", "webapp.py")):
            _log_job(jid, "源码已存在，跳过下载", 20, "已检测到本地源码")
        else:
            _extract_source(jid)

        if os.path.isfile(_VENV_PY):
            _log_job(jid, "虚拟环境已存在，跳过创建", 30)
        else:
            _log_job(jid, "创建虚拟环境", 28)
            _run_cmd(jid, [sys.executable, "-m", "venv", _VENV], timeout=300)

        _log_job(jid, "安装构建依赖", 45)
        _run_cmd(jid, [_VENV_PIP, "install", "-q", "-U", "pip", "setuptools", "wheel",
                       "pyyaml", "msgspec", "typing-extensions", "pybind11"], timeout=900)
        _log_job(jid, "安装 SearXNG", 70)
        _run_cmd(jid, [_VENV_PIP, "install", "-q", "--use-pep517", "--no-build-isolation",
                       "-e", "."], cwd=_SRC, timeout=1200)

        if os.path.isfile(_SETTINGS):
            _log_job(jid, "配置已存在，保持不变", 88)
        else:
            _log_job(jid, "写入默认配置", 88)
            with open(_SETTINGS, "w", encoding="utf-8") as f:
                f.write(_default_settings())
        _log_job(jid, "完成", 100, "环境检测通过，可启动服务")
        with _lock:
            j = _jobs.get(jid)
            if j:
                j["state"] = "done"
                j["result"] = status()
    except Exception as e:  # noqa: BLE001
        _log.warning("SearXNG 安装失败：%s", e)
        _log_job(jid, "失败", None, str(e))
        with _lock:
            j = _jobs.get(jid)
            if j:
                j["state"] = "error"
                j["error"] = str(e)


def install_job() -> str:
    """启动后台安装任务，返回 job id（用 job_get 轮询进度）。"""
    with _lock:
        for old in [k for k, v in _jobs.items()
                    if v.get("state") in ("done", "error") and time.time() - v.get("ts", 0) > 1800]:
            _jobs.pop(old, None)
        jid = uuid.uuid4().hex
        _jobs[jid] = {
            "id": jid, "state": "running", "percent": 0, "step": "准备安装",
            "log": [], "error": "", "result": None, "ts": time.time(),
        }
    threading.Thread(target=_run_install, args=(jid,),
                     daemon=True, name="searxng-install").start()
    return jid


def job_get(jid: str) -> dict | None:
    with _lock:
        j = _jobs.get(str(jid) or "")
        return dict(j) if j else None
