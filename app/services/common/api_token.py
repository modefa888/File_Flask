"""API 访问令牌：开放接口的 Bearer Token 凭证（无需浏览器 Cookie 会话）。

安全设计
--------
- 明文 token 只在创建时返回一次，数据库只存 SHA-256 摘要（token_hash）；
  即便 store.db 泄露，也无法反推出可用 token。
- 校验用 hmac.compare_digest 做常量时间比较，抗时序侧信道。
- 令牌可设过期时间、可撤销（revoked），并记录最后使用时间 / IP / 次数。
- last_used 做节流落库（默认 30 秒一次），避免每个 API 请求都写盘 ——
  store.db 位于 FUSE/NTFS 挂载盘，逐请求写会明显拖慢接口。
- 同一令牌连续校验失败达到阈值后临时锁定，缓解暴力猜测。

角色与权限
----------
令牌创建时绑定一个 role（admin / member），上限不能超过创建者自身的角色；
还可绑定 scopes（功能模块白名单），进一步把令牌限制在「文件浏览 / AI 能力」等模块内。
「这个角色到底能访问哪些接口」仍由 services.adm.api_registry 的角色权限表决定 ——
令牌只是「免会话地扮演某个角色」，并额外受模块白名单约束，不绕过任何接口级鉴权。
"""
import hashlib
import json
import hmac
import secrets
import threading
import time

from ...log import get_logger
from .store_db import store_conn, store_tx

_log = get_logger()

TOKEN_PREFIX = "fm_live_"
_LAST_USED_GAP = 30           # last_used 落库节流（秒）
_MAX_FAILS = 10               # 连续失败锁定阈值
_FAIL_WINDOW = 5 * 60         # 失败计数窗口（秒）
_ROLE_RANK = {"member": 1, "admin": 2}

# 校验失败的短时计数（按 token hash）：内存态，进程重启即清零，不影响正确性
_fail_lock = threading.Lock()
_fails = {}                   # hash -> (count, first_fail_ts)


def _sha256(plain: str) -> str:
    return hashlib.sha256(plain.encode("utf-8")).hexdigest()


def normalize_scopes(value) -> list[str]:
    """把模块白名单归一化成去重、有序的 id 列表；空列表表示不限制模块。"""
    if isinstance(value, str):
        s = value.strip()
        if not s:
            return []
        try:
            value = json.loads(s)
        except (TypeError, ValueError):
            return []
    if not isinstance(value, (list, tuple, set)):
        return []
    out = []
    for x in value:
        v = str(x).strip()
        if v and v not in out:
            out.append(v)
    return out[:200]


def scopes_to_text(scopes) -> str:
    v = normalize_scopes(scopes)
    return json.dumps(v, ensure_ascii=False) if v else ""


def module_allowed(info: dict | None, module: str) -> bool:
    """令牌是否允许访问该模块。未设置白名单（空 scopes）时沿用角色权限，全部放行。"""
    if not info:
        return True
    scopes = info.get("scopes") or []
    if not scopes:
        return True
    return bool(module) and module in scopes


def _row_dict(row) -> dict:
    return {
        "id": row["id"],
        "name": row["name"],
        "prefix": row["prefix"],
        "role": row["role"],
        "scopes": normalize_scopes(row["scopes"] if "scopes" in row.keys() else ""),
        "owner": row["owner"],
        "created_at": row["created_at"],
        "expires_at": row["expires_at"],
        "last_used_at": row["last_used_at"],
        "last_used_ip": row["last_used_ip"],
        "use_count": row["use_count"],
        "revoked": row["revoked"],
    }


def _clear_fails(token_hash: str):
    with _fail_lock:
        _fails.pop(token_hash, None)


def _is_locked(token_hash: str) -> bool:
    with _fail_lock:
        rec = _fails.get(token_hash)
        if not rec:
            return False
        count, first = rec
        if time.time() - first > _FAIL_WINDOW:
            _fails.pop(token_hash, None)
            return False
        return count >= _MAX_FAILS


def _bump_fail(token_hash: str):
    with _fail_lock:
        now = time.time()
        rec = _fails.get(token_hash)
        if not rec or now - rec[1] > _FAIL_WINDOW:
            _fails[token_hash] = (1, now)
        else:
            _fails[token_hash] = (rec[0] + 1, rec[1])


def create_token(name: str, role: str, owner: str, ttl_days: int = 0, scopes=None) -> dict:
    """创建令牌。返回 {'token': 明文, 'info': 记录}；明文只在此处返回一次。

    ttl_days <= 0 表示永不过期。role 必须是合法角色（admin / member）。
    scopes 为允许访问的模块 id 列表；留空表示不限制模块（沿用角色权限）。
    """
    role = (role or "admin").strip().lower()
    if role not in _ROLE_RANK:
        raise ValueError("令牌角色必须是 admin 或 member")
    try:
        ttl_days = int(ttl_days)
    except (TypeError, ValueError):
        ttl_days = 0
    if ttl_days < 0:
        ttl_days = 0

    plain = TOKEN_PREFIX + secrets.token_urlsafe(32)
    token_hash = _sha256(plain)
    prefix = plain[: len(TOKEN_PREFIX) + 6]
    now = time.time()
    expires = now + ttl_days * 86400 if ttl_days > 0 else 0

    scope_ids = normalize_scopes(scopes)
    with store_tx() as conn:
        cur = conn.execute(
            "INSERT INTO api_token (name, prefix, token_hash, role, owner, created_at, expires_at, scopes) "
            "VALUES (?,?,?,?,?,?,?,?)",
            ((name or "").strip()[:80], prefix, token_hash, role, owner or "", now, expires,
             scopes_to_text(scope_ids)),
        )
        tid = cur.lastrowid
    _log.info("创建 API 令牌: id=%s name=%s role=%s owner=%s ttl=%sd scopes=%s",
              tid, name, role, owner, ttl_days, ",".join(scope_ids) or "*")
    return {"token": plain, "info": {"id": tid, "name": name, "prefix": prefix,
                                     "role": role, "owner": owner, "scopes": scope_ids,
                                     "created_at": now, "expires_at": expires}}


def verify_token(plain: str, ip: str = "") -> dict | None:
    """校验明文 token，成功返回令牌记录（含 role），失败返回 None。

    注意：这里只做「凭证有效性 + 角色」判定，不检查接口级权限 ——
    那是 auth._require_login 结合 api_registry 的职责。
    """
    if not plain or not isinstance(plain, str):
        return None
    plain = plain.strip()
    token_hash = _sha256(plain)
    if _is_locked(token_hash):
        return None

    conn = store_conn()
    try:
        row = conn.execute(
            "SELECT * FROM api_token WHERE token_hash=?", (token_hash,)
        ).fetchone()
    finally:
        conn.close()

    if row is None:
        _bump_fail(token_hash)
        return None
    # 常量时间比较，防止通过响应时间逐位推测摘要
    if not hmac.compare_digest(row["token_hash"], token_hash):
        _bump_fail(token_hash)
        return None
    if row["revoked"]:
        return None
    if row["expires_at"] and time.time() > row["expires_at"]:
        return None

    _clear_fails(token_hash)
    info = _row_dict(row)

    # last_used 节流落库：距上次记录超过阈值才写，避免每请求一次磁盘写
    now = time.time()
    if now - row["last_used_at"] >= _LAST_USED_GAP:
        try:
            with store_tx() as w:
                w.execute(
                    "UPDATE api_token SET last_used_at=?, last_used_ip=?, use_count=use_count+1 "
                    "WHERE id=?",
                    (now, (ip or "")[:64], row["id"]),
                )
            info["last_used_at"] = now
            info["last_used_ip"] = ip
            info["use_count"] = row["use_count"] + 1
        except Exception:
            pass  # 统计写失败不影响鉴权结果
    return info


def list_tokens() -> list:
    """令牌列表（脱敏：不含 token_hash，只有 prefix）。"""
    conn = store_conn()
    try:
        rows = conn.execute(
            "SELECT * FROM api_token ORDER BY created_at DESC, id DESC"
        ).fetchall()
        return [_row_dict(r) for r in rows]
    finally:
        conn.close()


def revoke_token(tid: int, revoked: bool = True) -> bool:
    with store_tx() as conn:
        cur = conn.execute("UPDATE api_token SET revoked=? WHERE id=?",
                           (1 if revoked else 0, int(tid)))
        return cur.rowcount > 0


def delete_token(tid: int) -> bool:
    with store_tx() as conn:
        cur = conn.execute("DELETE FROM api_token WHERE id=?", (int(tid),))
        return cur.rowcount > 0


def rename_token(tid: int, name: str) -> bool:
    with store_tx() as conn:
        cur = conn.execute("UPDATE api_token SET name=? WHERE id=?",
                           ((name or "").strip()[:80], int(tid)))
        return cur.rowcount > 0


def set_token_scopes(tid: int, scopes) -> bool:
    """修改令牌的模块白名单（空列表 = 不限模块）。"""
    with store_tx() as conn:
        cur = conn.execute("UPDATE api_token SET scopes=? WHERE id=?",
                           (scopes_to_text(scopes), int(tid)))
        return cur.rowcount > 0


def max_role_for(role: str) -> str:
    """把登录角色映射为可创建令牌的最高角色（不允许提权）。"""
    return role if role in _ROLE_RANK else "member"


def role_rank(role: str) -> int:
    """角色权限等级：member=1, admin=2（用于比较令牌角色是否越权）。"""
    return _ROLE_RANK.get((role or "").strip().lower(), 0)
