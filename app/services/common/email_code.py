"""注册邮箱验证码：生成 / 发送 / 校验 / 限流。

- 复用通知模块的 SMTP 发送能力（notify_smtp + 全局通知配置，密码由通知模块解密），
  不额外新增邮件配置；发到注册人填写的邮箱（force_recipient）。
- 验证码本身不明文落库：store_meta 里按 sha1(email) 存 {code_sha256, exp, sent_at}。
- 发送限流：同一邮箱 COOLDOWN 秒内只能发一次；每个码 TTL 秒后过期。
- 校验成功后 consume 掉该码（一次性），防止重放。
"""
import hashlib
import hmac
import json
import secrets
import time

from ...log import get_logger
from .store_db import get_meta, set_meta

_log = get_logger()

_META_PREFIX = "auth.email_code."
TTL = 600          # 验证码有效期（秒）
COOLDOWN = 60      # 同一邮箱发送间隔（秒）


def _key(email: str) -> str:
    return _META_PREFIX + hashlib.sha1((email or "").strip().lower().encode("utf-8")).hexdigest()


def _hash(code: str) -> str:
    return hashlib.sha256(("email-code|" + (code or "")).encode("utf-8")).hexdigest()


def smtp_status() -> dict:
    """当前是否具备发送邮件能力（只读配置，不泄露密码）。"""
    try:
        from .notifications import _read_cfg
        cfg = _read_cfg()
        smtp = cfg.get("smtp") or {}
        host = str(smtp.get("host") or "").strip()
        user = str(smtp.get("username") or "").strip()
        pw = str(smtp.get("password") or "")
        return {"configured": bool(host), "host": host,
                "ready": bool(host and user and pw)}
    except Exception as e:
        return {"configured": False, "host": "", "ready": False, "error": str(e)}


def send_code(email: str) -> tuple:
    """发送验证码到邮箱。返回 (ok: bool, message: str, wait_seconds: int)。

    wait_seconds>0 表示处于冷却期，还需等待的秒数。
    """
    email = (email or "").strip().lower()
    if not email or "@" not in email:
        return False, "邮箱格式不正确", 0

    key = _key(email)
    now = int(time.time())
    try:
        raw = get_meta(key)
        prev = json.loads(raw) if raw else {}
    except Exception:
        prev = {}
    wait = int(prev.get("sent_at") or 0) + COOLDOWN - now
    if wait > 0:
        return False, "发送过于频繁，请稍后再试", wait

    # 生成 6 位数字验证码
    code = "%06d" % secrets.randbelow(1000000)
    from .notifications import notify_smtp
    try:
        res = notify_smtp(
            "邮箱验证码",
            "你的注册验证码是：%s\n\n验证码 %d 分钟内有效，请勿转发给他人。" % (code, TTL // 60),
            force_recipient=email,
        )
    except Exception as e:
        _log.warning("发送注册验证码失败: %s", e)
        return False, "邮件发送失败：" + str(e), 0
    if not res.ok:
        _log.warning("发送注册验证码失败: %s", res.detail)
        return False, "邮件发送失败：" + res.detail, 0

    payload = {"code_sha": _hash(code), "exp": now + TTL, "sent_at": now}
    set_meta(key, json.dumps(payload))
    _log.info("已发送注册验证码到 %s", email)
    return True, "验证码已发送，请查收邮件", COOLDOWN


def verify_code(email: str, code: str, consume: bool = True) -> bool:
    """校验验证码是否正确且未过期。成功（默认）会消费掉验证码，防止重放。"""
    email = (email or "").strip().lower()
    code = (code or "").strip()
    if not email or not code:
        return False
    key = _key(email)
    try:
        raw = get_meta(key)
        data = json.loads(raw) if raw else {}
    except Exception:
        return False
    exp = int(data.get("exp") or 0)
    if not exp or int(time.time()) > exp:
        return False
    if not hmac.compare_digest(str(data.get("code_sha") or ""), _hash(code)):
        return False
    if consume:
        try:
            set_meta(key, json.dumps({"code_sha": "", "exp": 0,
                                      "sent_at": int(data.get("sent_at") or 0)}))
        except Exception:
            pass
    return True
