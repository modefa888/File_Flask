"""注册开关与注册策略：控制前端自助注册新账号的入口与账号要求。

- 默认值来自 app/config.py 的 ALLOW_REGISTER（可由 .env 的 ALLOW_REGISTER 覆盖，默认开启）；
- 管理员可在后台「注册设置」里修改策略；状态记进统一存储库 store_meta
  （键 auth.allow_register 为总开关，auth.register_policy 为完整策略 JSON）。
- store_meta 里的值优先于 env 默认值，便于不重启服务即可切换。
- 策略覆盖：邮箱是否收集 / 必填、用户名字符与长度、密码长度与复杂度、
  邀请码、新账号默认角色。校验以服务端为准，前端只做同步提示。
"""
import json
import re

from ... import config
from ...services.common.store_db import get_meta, set_meta

_META_KEY = "auth.allow_register"
_POLICY_KEY = "auth.register_policy"

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

# 默认策略：保持与项目原有注册行为一致（用户名 2-32 中文/字母/数字/下划线，密码 6 位）
DEFAULT_POLICY = {
    "email_mode": "off",          # off=不收集 / optional=选填 / required=必填
    "email_unique": True,         # 邮箱唯一（注册时查重）
    "email_verify": False,        # 邮箱验证码：注册须先验证邮箱（需 email_mode≠off + SMTP 已配置）
    "username_use_email": False,  # 强制邮箱即用户名：注册页用户名由邮箱自动填充，登录名就是邮箱
    "username_min": 2,
    "username_max": 32,
    "username_allow_cn": True,    # 中文
    "username_allow_latin": True, # 字母
    "username_allow_digit": True, # 数字
    "username_allow_underscore": True,
    "password_min": 6,
    "password_require_letter": False,
    "password_require_digit": False,
    "invite_code": "",            # 空 = 不需要邀请码
    "default_role": "member",     # 新账号默认角色（仅 member / admin）
}

# 允许的字符集：键 -> 正则片段（用于拼出完整匹配式）
_CHAR_CLASS = {
    "username_allow_cn": r"\u4e00-\u9fa5",
    "username_allow_latin": r"A-Za-z",
    "username_allow_digit": r"0-9",
    "username_allow_underscore": r"_",
}


def registration_open() -> bool:
    """当前是否允许前端自助注册（store_meta 优先于 env 默认值）。"""
    try:
        v = get_meta(_META_KEY)
    except Exception:
        v = None
    if v is not None:
        return v not in ("0", "false", "no", "off", "")
    return bool(config.ALLOW_REGISTER)


def set_registration_open(on: bool) -> None:
    """持久化保存「是否允许前端注册」开关。"""
    set_meta(_META_KEY, "1" if on else "0")


def _clamp_int(v, lo, hi, default):
    try:
        n = int(v)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, n))


def get_policy() -> dict:
    """读取注册策略（合并默认值；总开关单独放 enabled 字段，便于后台一次拉取）。"""
    policy = dict(DEFAULT_POLICY)
    try:
        raw = get_meta(_POLICY_KEY)
    except Exception:
        raw = None
    if raw:
        try:
            saved = json.loads(raw)
            if isinstance(saved, dict):
                for k in DEFAULT_POLICY:
                    if k in saved:
                        policy[k] = saved[k]
        except Exception:
            pass
    # 归一化
    policy["email_mode"] = policy["email_mode"] if policy["email_mode"] in ("off", "optional", "required") else "off"
    policy["email_unique"] = bool(policy["email_unique"])
    policy["username_use_email"] = bool(policy["username_use_email"])
    if policy["username_use_email"]:
        # 邮箱即用户名：必须有邮箱且不能重复，否则登录名会冲突
        policy["email_mode"] = "required"
        policy["email_unique"] = True
    policy["email_verify"] = bool(policy["email_verify"]) and policy["email_mode"] != "off"
    policy["username_min"] = _clamp_int(policy["username_min"], 1, 32, 2)
    policy["username_max"] = _clamp_int(policy["username_max"], policy["username_min"], 64, 32)
    if policy["username_max"] < policy["username_min"]:
        policy["username_max"] = policy["username_min"]
    for k in _CHAR_CLASS:
        policy[k] = bool(policy[k])
    policy["password_min"] = _clamp_int(policy["password_min"], 4, 64, 6)
    policy["password_require_letter"] = bool(policy["password_require_letter"])
    policy["password_require_digit"] = bool(policy["password_require_digit"])
    policy["invite_code"] = str(policy["invite_code"] or "")
    policy["default_role"] = policy["default_role"] if policy["default_role"] in ("member", "admin") else "member"
    policy["enabled"] = registration_open()
    policy["username_regex"] = username_regex(policy)
    policy["username_hint"] = username_hint(policy)
    policy["password_hint"] = password_hint(policy)
    return policy


def save_policy(data: dict) -> dict:
    """校验并保存策略。返回合并后的策略（含 enabled）；非法字段回退默认值。"""
    data = data or {}
    cur = {k: v for k, v in get_policy().items() if k in DEFAULT_POLICY}
    nxt = dict(cur)
    for k in DEFAULT_POLICY:
        if k not in data:
            continue
        v = data.get(k)
        if k in ("username_min", "username_max", "password_min"):
            nxt[k] = _clamp_int(v, 1, 64, cur[k])
        elif k in ("email_unique", "email_verify", "username_use_email",
                   "username_allow_cn", "username_allow_latin",
                   "username_allow_digit", "username_allow_underscore",
                   "password_require_letter", "password_require_digit"):
            nxt[k] = bool(v)
        elif k == "email_mode":
            nxt[k] = v if v in ("off", "optional", "required") else cur[k]
        elif k == "default_role":
            nxt[k] = v if v in ("member", "admin") else cur[k]
        elif k == "invite_code":
            nxt[k] = str(v or "").strip()[:128]
    # 归一化交叉约束
    nxt["username_use_email"] = bool(nxt["username_use_email"])
    if nxt["username_use_email"]:
        nxt["email_mode"] = "required"
        nxt["email_unique"] = True
    nxt["email_verify"] = bool(nxt["email_verify"]) and nxt["email_mode"] != "off"
    nxt["username_min"] = _clamp_int(nxt["username_min"], 1, 32, 2)
    nxt["username_max"] = _clamp_int(nxt["username_max"], nxt["username_min"], 64, 32)
    if nxt["username_max"] < nxt["username_min"]:
        nxt["username_max"] = nxt["username_min"]
    nxt["password_min"] = _clamp_int(nxt["password_min"], 4, 64, 6)

    set_meta(_POLICY_KEY, json.dumps(
        {k: nxt[k] for k in DEFAULT_POLICY}, ensure_ascii=False))
    if "enabled" in data:
        set_registration_open(bool(data.get("enabled")))
    return get_policy()


def username_regex(policy: dict) -> str:
    """按允许的字符类型拼出用户名正则（不含长度，长度单独校验）。"""
    chars = "".join(frag for k, frag in _CHAR_CLASS.items() if policy.get(k))
    return chars


def username_hint(policy: dict) -> str:
    if policy.get("username_use_email"):
        return "使用注册邮箱作为用户名"
    parts = []
    if policy.get("username_allow_cn"):
        parts.append("中文")
    if policy.get("username_allow_latin"):
        parts.append("字母")
    if policy.get("username_allow_digit"):
        parts.append("数字")
    if policy.get("username_allow_underscore"):
        parts.append("下划线")
    return "%s-%s 位%s" % (policy["username_min"], policy["username_max"], "、".join(parts) or "指定字符")


def password_hint(policy: dict) -> str:
    s = "至少 %d 位" % policy["password_min"]
    extra = []
    if policy.get("password_require_letter"):
        extra.append("字母")
    if policy.get("password_require_digit"):
        extra.append("数字")
    if extra:
        s += "，须含" + "和".join(extra)
    return s


def validate_signup(policy: dict, username: str, password: str, email: str = "",
                    invite_code: str = "", email_code: str = "") -> str:
    """服务端校验注册输入。合法返回空串，否则返回错误提示。"""
    username = (username or "").strip()
    email = (email or "").strip()
    if policy.get("username_use_email"):
        # 邮箱即用户名：跳过普通用户名的字符/长度规则，改以邮箱为准
        if not email:
            return "请填写邮箱（当前设置使用邮箱作为用户名）"
        if not _EMAIL_RE.match(email):
            return "邮箱格式不正确"
        if len(email) > 64:
            return "邮箱地址过长，无法作为用户名"
        if username.lower() != email.lower():
            return "用户名需与注册邮箱一致"
    else:
        chars = username_regex(policy)
        lo, hi = policy["username_min"], policy["username_max"]
        if not (lo <= len(username) <= hi):
            return "用户名需为 %d-%d 位" % (lo, hi)
        if not chars:
            return "后台未配置任何允许的用户名字符，请联系管理员"
        try:
            if not re.fullmatch("[" + chars + "]{%d,%d}" % (lo, hi), username):
                return "用户名格式不正确：" + username_hint(policy)
        except re.error:
            return "用户名规则配置有误，请联系管理员"

    if len(password or "") < policy["password_min"]:
        return "密码" + password_hint(policy)
    if policy.get("password_require_letter") and not re.search(r"[A-Za-z]", password):
        return "密码需包含字母"
    if policy.get("password_require_digit") and not re.search(r"\d", password):
        return "密码需包含数字"

    mode = policy["email_mode"]
    if mode != "off":
        if mode == "required" and not email:
            return "请填写邮箱"
        if email and not _EMAIL_RE.match(email):
            return "邮箱格式不正确"
        if email and policy.get("email_unique"):
            from .users import email_exists
            if email_exists(email):
                return "该邮箱已被注册"
        if policy.get("email_verify"):
            if not email:
                return "请填写邮箱以接收验证码"
            if not (email_code or "").strip():
                return "请填写邮箱验证码"
            from .email_code import verify_code
            if not verify_code(email, email_code):
                return "邮箱验证码错误或已过期，请重新获取"

    code = policy.get("invite_code") or ""
    if code and (invite_code or "").strip() != code:
        return "邀请码不正确"
    return ""
