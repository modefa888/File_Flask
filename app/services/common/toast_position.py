"""后台 Toast 通知位置配置（store_meta 持久化，不重启生效）。

位置取值固定为 5 种，写入时做白名单校验，非法值回退到默认右下角。
前端在 /admin 页面由 window.ADM_TOAST_POSITION 注入，进页面即按此定位；
设置页改动后调用 ADM.setToastPosition() 即时生效并写回这里。
"""
from . import store_db

META_KEY = "adm.toast_position"
DEFAULT = "bottom-right"

# 值 -> 说明（供后台设置界面展示）
POSITIONS = {
    "bottom-right": "右下角",
    "bottom-left": "左下角",
    "top-right": "右上角",
    "top-left": "左上角",
    "center": "顶部居中",
}


def get_position():
    """读取当前位置，非法/未设置时返回默认右下角。"""
    try:
        val = str(store_db.get_meta(META_KEY, DEFAULT) or DEFAULT).strip()
    except Exception:
        val = DEFAULT
    return val if val in POSITIONS else DEFAULT


def set_position(value):
    """写入位置（白名单校验），返回最终生效的值。"""
    val = str(value or "").strip()
    if val not in POSITIONS:
        val = DEFAULT
    store_db.set_meta(META_KEY, val)
    return val
