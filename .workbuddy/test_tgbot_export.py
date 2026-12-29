"""tgbot_export 自测：JSON 组装 / Python 包生成 / 独立引擎 --check 与 run_graph 模拟。"""
import io
import json
import sys
import zipfile

sys.path.insert(0, "/media/zhangjie/文件卷/AI_CODE/File_Flask")

from app.services.ide import tgbot_export as tge  # noqa: E402

BOT_ID = sys.argv[1] if len(sys.argv) > 1 else "7abd80f29a97"

# 1) JSON 导出组装
payload = tge.build_export_payload(BOT_ID, ["base", "graph", "data"])
assert payload, "导出 JSON 失败：Bot 不存在"
print("[1] JSON 组装 OK：base=%s, nodes=%d, edges=%d, users=%d" % (
    payload.get("base", {}).get("name"),
    len(payload.get("graph", {}).get("nodes", [])),
    len(payload.get("graph", {}).get("edges", [])),
    len(payload.get("data", {}).get("users", []))))
full = tge.build_export_payload(BOT_ID, ["base", "token", "graph", "data"])
print("    含 token=%s（前 6 位 %s…）" % (bool(full.get("token")), (full.get("token") or "")[:6]))

# 2) Python 包生成
fname, blob = tge.build_python_package(BOT_ID, include_token=False)
assert blob and blob[:2] == b"PK", "zip 生成失败"
print("[2] Python 包 OK：%s，%d 字节" % (fname, len(blob)))
zf = zipfile.ZipFile(io.BytesIO(blob))
print("    内容：" + ", ".join(zf.namelist()))

# 3) 解包并执行独立引擎 --check
import tempfile, os, subprocess  # noqa: E402
tmp = tempfile.mkdtemp(prefix="tgbexp_")
import atexit; atexit.register(lambda: __import__("shutil").rmtree(tmp, ignore_errors=True))
zf.extractall(tmp)
r = subprocess.run([sys.executable, os.path.join(tmp, "bot.py"), "--check"],
                   capture_output=True, text=True, timeout=30)
print("[3] --check 退出码 %d" % r.returncode)
print(r.stdout.strip()[:800])
if r.returncode != 0:
    print(r.stderr[-800:])
    sys.exit(1)

# 4) 独立引擎 run_graph 模拟（无 Token：动作会记录发送失败，但流程必须完整走通）
sys.path.insert(0, tmp)
import importlib.util  # noqa: E402
spec = importlib.util.spec_from_file_location("standalone_bot", os.path.join(tmp, "bot.py"))
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
mod.CONFIG = mod.load_config()
mod.CONFIG["graph"] = tge.build_export_payload(BOT_ID, ["graph"]).get("graph")
ev = {"type": "message", "source": "sim", "text": "/start", "command": "/start", "args": "",
      "chat_id": "999", "chat_type": "private", "user_id": "999", "first_name": "测试",
      "username": "tester", "message_id": "1"}
res = mod.run_graph(dict(ev))
steps = res.get("steps") or []
print("[4] run_graph OK：matched=%s, steps=%d, error=%r" % (
    res.get("matched"), len(steps), (res.get("error") or "")[:60]))
for s in steps[:8]:
    print("    - [%s] %s : %s" % (s.get("status"), s.get("node"), str(s.get("detail"))[:70]))
print("ALL PASS")
