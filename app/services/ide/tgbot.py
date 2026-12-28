"""TG Bot 模块：多 Bot 管理 + 可视化节点流编排 + getUpdates / Webhook 执行引擎。

设计要点
--------
* 一个 bot = 一份「名称 / 类型 / Token / API 地址 / 代理 / 节点图 JSON」；
  Token 落库前用 secret.encrypt 加密，返回前端统一脱敏，更新时保留未改动的脱敏值。
* 多种 bot 类型（命令 / 菜单键盘 / 消息回复 / AI 对话 / 推送广播 / 自定义流程）共用
  同一套「触发器 → 逻辑 → 动作」节点图，类型决定新建时的预置模板与图标；
  创建后依然可以在画布上自由拖动、增删节点和连线。
* 启用中的 bot 由后台守护线程按 getUpdates 长轮询驱动；也支持 /api/tgbot/hook/<id>
  接收外部 Webhook 入站 JSON。所有收发动向写 tgbot_logs，前端可实时查看。
* 仅依赖标准库 + 项目已有的 store_db / secret / proxyutil，不引入第三方 Bot 框架。
"""
import datetime
import json
import random
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections import deque
from typing import Any, Dict, List, Optional, Tuple

from ...log import get_logger
from ..common import proxyutil, secret, store_db

_log = get_logger()

MAX_NODES = 200
MAX_EDGES = 400
MAX_STEPS = 60
MAX_TEXT = 3900
LOG_KEEP = 300
TG_TIMEOUT = 15

# ---------------------------------------------------------------------------
# Bot 类型 & 节点目录（通过 /api/tgbot/meta 下发给前端画布）
# ---------------------------------------------------------------------------

BOT_TYPES = [
    {"id": "command", "name": "命令机器人", "icon": "bi-terminal", "color": "#38bdf8",
     "desc": "预置 /start、/help 等命令入口，按命令分发不同回复"},
    {"id": "keyboard", "name": "菜单键盘机器人", "icon": "bi-grid-3x3-gap", "color": "#a78bfa",
     "desc": "带内联 / 回复按钮菜单，点击按钮触发对应回调动作"},
    {"id": "echo", "name": "关键词自动回复", "icon": "bi-chat-dots", "color": "#34d399",
     "desc": "收到消息后按关键词 / 正则判断，自动回复或转发"},
    {"id": "ai", "name": "AI 对话机器人", "icon": "bi-stars", "color": "#f472b6",
     "desc": "接入 OpenAI 兼容接口，把群聊 / 私聊消息交给模型生成回复"},
    {"id": "notify", "name": "推送广播机器人", "icon": "bi-megaphone", "color": "#fbbf24",
     "desc": "通过命令或 Webhook 触发，向指定 Chat ID 群发 / 推送消息"},
    {"id": "flow", "name": "空白自定义流程", "icon": "bi-diagram-3", "color": "#94a3b8",
     "desc": "从零开始拖拽节点与连线，自由编排任意机器人逻辑"},
    # ---------- 测试机器人（按全部 28 张卡片编排的开箱即用示例） ----------
    {"id": "test_trigger", "name": "测试·六类触发器", "icon": "bi-bullseye", "color": "#38bdf8",
     "group": "test", "desc": "命令/消息/按钮/HTTP/媒体/入群 6 类触发器逐一演练"},
    {"id": "test_logic", "name": "测试·逻辑控制", "icon": "bi-bezier2", "color": "#fbbf24",
     "group": "test", "desc": "条件分支/设置变量/正则提取/随机概率/延时/时间段 6 个逻辑节点"},
    {"id": "test_media", "name": "测试·媒体发送", "icon": "bi-images", "color": "#34d399",
     "group": "test", "desc": "相册多图/视频/音频/文件/输入状态一键演练"},
    {"id": "test_api", "name": "测试·接口与 AI", "icon": "bi-globe2", "color": "#fb923c",
     "group": "test", "desc": "HTTP 请求/JSON 解析/文本合成/群发/日志/按钮/AI 回复"},
    {"id": "test_save", "name": "测试·保存入库", "icon": "bi-database-add", "color": "#22d3ee",
     "group": "test", "desc": "保存用户消息/自定义信息/数据库按字段名自动存"},
    {"id": "test_all", "name": "测试·全卡片总览", "icon": "bi-grid-3x3-gap", "color": "#a78bfa",
     "group": "test", "desc": "28 张卡片全部摆在同一画布，逐张查看与自由连线"},
]

NODE_CATALOG = [
    # ---------- 触发器 ----------
    {"type": "trigger.command", "name": "命令触发", "group": "trigger", "icon": "bi-terminal", "color": "#38bdf8",
     "desc": "用户发送指定命令时触发，如 /start",
     "fields": [
         {"key": "command", "label": "命令", "type": "text", "placeholder": "/start", "value": "/start"},
         {"key": "match", "label": "匹配方式", "type": "select", "options": ["exact", "prefix"], "value": "exact"},
     ]},
    {"type": "trigger.message", "name": "消息触发", "group": "trigger", "icon": "bi-chat-left-text", "color": "#22d3ee",
     "desc": "按全部 / 包含 / 前缀 / 正则匹配任意消息",
     "fields": [
         {"key": "mode", "label": "匹配方式", "type": "select",
          "options": ["all", "contains", "starts", "regex"], "value": "all"},
         {"key": "keyword", "label": "关键字 / 正则", "type": "text", "placeholder": "留空表示匹配全部"},
     ]},
    {"type": "trigger.callback", "name": "按钮回调", "group": "trigger", "icon": "bi-hand-index-thumb", "color": "#60a5fa",
     "desc": "用户点击内联键盘按钮（callback_data）时触发",
     "fields": [
         {"key": "callback", "label": "回调数据", "type": "text", "placeholder": "留空匹配全部按钮"},
     ]},
    {"type": "trigger.webhook", "name": "HTTP 入口", "group": "trigger", "icon": "bi-inbox", "color": "#f59e0b",
     "desc": "外部 POST 到 /api/tgbot/hook/<bot_id> 时触发",
     "fields": [
         {"key": "note", "label": "说明", "type": "text", "placeholder": "例如：GitHub / 监控告警推送"},
     ]},
    {"type": "trigger.media", "name": "媒体文件", "group": "trigger", "icon": "bi-image", "color": "#818cf8",
     "desc": "收到图片 / 文件 / 语音时触发",
     "fields": [
         {"key": "media_type", "label": "媒体类型", "type": "select",
          "options": ["any", "photo", "document", "video", "audio", "voice", "sticker"], "value": "any"},
         {"key": "keyword", "label": "文件名包含", "type": "text", "placeholder": "留空表示不限"},
     ]},
    {"type": "trigger.newmember", "name": "入群欢迎", "group": "trigger", "icon": "bi-person-plus", "color": "#4ade80",
     "desc": "有新成员加入群组时触发",
     "fields": [
         {"key": "note", "label": "说明", "type": "text", "placeholder": "可用 {{member_names}} 欢迎"},
     ]},
    # ---------- 逻辑 ----------
    {"type": "logic.condition", "name": "条件分支", "group": "logic", "icon": "bi-bezier2", "color": "#fbbf24",
     "desc": "满足条件走「是」端口，否则走「否」端口",
     "fields": [
         {"key": "field", "label": "判断字段", "type": "select",
          "options": ["text", "command", "username", "chat_id", "vars", "http_response"], "value": "text"},
         {"key": "op", "label": "运算符", "type": "select",
          "options": ["contains", "equals", "starts", "regex", "nonempty"], "value": "contains"},
         {"key": "value", "label": "比较值", "type": "text", "placeholder": "支持 {{变量}}"},
         {"key": "var_name", "label": "变量名", "type": "text", "placeholder": "field=vars 时填写，如 level"},
     ]},
    {"type": "logic.setvar", "name": "设置变量", "group": "logic", "icon": "bi-braces", "color": "#c084fc",
     "desc": "把表达式存入变量，后续节点用 {{vars.名称}} 引用",
     "fields": [
         {"key": "name", "label": "变量名", "type": "text", "placeholder": "topic"},
         {"key": "value", "label": "变量值", "type": "text", "placeholder": "支持 {{text}} 等变量"},
     ]},
    {"type": "logic.delay", "name": "延时等待", "group": "logic", "icon": "bi-hourglass-split", "color": "#94a3b8",
     "desc": "向下游节点执行前等待若干秒（最多 10 秒）",
     "fields": [
         {"key": "seconds", "label": "秒数", "type": "number", "value": "1"},
     ]},
    {"type": "logic.random", "name": "随机概率", "group": "logic", "icon": "bi-shuffle", "color": "#f472b6",
     "desc": "按概率走「是 / 否」两个分支",
     "fields": [
         {"key": "percent", "label": "命中概率 %", "type": "number", "value": "50"},
     ]},
    {"type": "logic.extract", "name": "提取变量", "group": "logic", "icon": "bi-magic", "color": "#a78bfa",
     "desc": "正则从消息中提取内容存为变量",
     "fields": [
         {"key": "pattern", "label": "正则表达式", "type": "text", "placeholder": r"订单号[:：]\s*(\w+)",
          "value": r"订单号[:：]\s*(\w+)"},
         {"key": "var_name", "label": "存入变量名", "type": "text", "value": "match"},
         {"key": "default", "label": "未匹配默认值", "type": "text", "placeholder": "留空则为空"},
     ]},
    {"type": "logic.timewindow", "name": "时间段判断", "group": "logic", "icon": "bi-clock", "color": "#38bdf8",
     "desc": "按当前小时区间走「是 / 否」",
     "fields": [
         {"key": "from_hour", "label": "开始小时(0-23)", "type": "number", "value": "9"},
         {"key": "to_hour", "label": "结束小时(0-23)", "type": "number", "value": "18"},
     ]},
    # ---------- 动作 ----------
    {"type": "action.reply", "name": "发送消息", "group": "action", "icon": "bi-send", "color": "#34d399",
     "desc": "调用 Telegram sendMessage 回复当前聊天",
     "fields": [
         {"key": "text", "label": "消息内容", "type": "textarea", "rows": 3,
          "placeholder": "你好 {{first_name}}！", "value": "收到：{{text}}"},
         {"key": "parse_mode", "label": "格式", "type": "select",
          "options": ["", "HTML", "Markdown", "MarkdownV2"], "value": ""},
         {"key": "keyboard", "label": "按钮（可选）", "type": "textarea", "rows": 2,
          "placeholder": "是:yes,否:no|更多:more（每行一组，标签:回调值）"},
     ]},
    {"type": "action.keyboard", "name": "按钮菜单", "group": "action", "icon": "bi-grid", "color": "#a78bfa",
     "desc": "发送带内联 / 自定义键盘的菜单消息",
     "fields": [
         {"key": "text", "label": "菜单标题", "type": "text", "value": "请选择操作："},
         {"key": "buttons", "label": "按钮定义", "type": "textarea", "rows": 3,
          "value": "查看状态:status\n帮助:help", "placeholder": "每行一个按钮：标签:callback_data"},
         {"key": "inline", "label": "键盘类型", "type": "select",
          "options": ["inline", "reply"], "value": "inline"},
     ]},
    {"type": "action.ai", "name": "AI 生成回复", "group": "action", "icon": "bi-stars", "color": "#f472b6",
     "desc": "调用 OpenAI 兼容 /chat/completions 生成内容并发送",
     "fields": [
         {"key": "prompt", "label": "系统提示词", "type": "textarea", "rows": 3,
          "value": "你是一个友好、简洁的 Telegram 助手，用中文回复。",
          "placeholder": "支持 {{text}} / {{first_name}} 等变量"},
         {"key": "api_base", "label": "API 地址", "type": "text", "placeholder": "https://api.openai.com/v1"},
         {"key": "api_key", "label": "API Key", "type": "password", "placeholder": "留空则直接回复提示词渲染结果"},
         {"key": "model", "label": "模型", "type": "text", "placeholder": "gpt-4o-mini"},
         {"key": "save_as", "label": "结果变量名", "type": "text", "placeholder": "留空则直接发送"},
     ]},
    {"type": "action.http", "name": "调用 HTTP 接口", "group": "action", "icon": "bi-globe", "color": "#fb923c",
     "desc": "请求外部 API，响应可存入 {{http_response}}",
     "fields": [
         {"key": "url", "label": "请求地址", "type": "text", "placeholder": "https://api.example.com/..."},
         {"key": "method", "label": "方法", "type": "select",
          "options": ["GET", "POST", "PUT", "DELETE"], "value": "POST"},
         {"key": "headers", "label": "请求头（JSON）", "type": "text", "placeholder": '{"Content-Type":"application/json"}'},
         {"key": "body", "label": "请求体", "type": "textarea", "rows": 2, "placeholder": '{"msg":"{{text}}"}'},
         {"key": "save_as", "label": "结果变量名", "type": "text", "placeholder": "留空写入 http_response"},
     ]},
    {"type": "action.forward", "name": "转发消息 / 群发", "group": "action", "icon": "bi-forward", "color": "#2dd4bf",
     "desc": "把当前文本转发到指定 Chat ID（可多个，逗号分隔）",
     "fields": [
         {"key": "chat_id", "label": "目标 Chat ID", "type": "text",
          "placeholder": "留空表示当前聊天；多个用逗号分隔"},
         {"key": "text", "label": "转发内容", "type": "textarea", "rows": 2,
          "placeholder": "留空沿用 {{text}}"},
     ]},
    {"type": "action.log", "name": "记录日志", "group": "action", "icon": "bi-journal-text", "color": "#94a3b8",
     "desc": "在 bot 运行日志里写一条自定义记录",
     "fields": [
         {"key": "text", "label": "日志内容", "type": "text", "value": "{{first_name}}: {{text}}"},
     ]},
    {"type": "action.photo", "name": "发送图片", "group": "action", "icon": "bi-card-image", "color": "#34d399",
     "desc": "发送一张或多张图片（相册）",
     "fields": [
         {"key": "photo", "label": "图片地址 / file_id（多行可发多张）", "type": "textarea", "rows": 3,
          "placeholder": "每行一张，或用逗号分隔；多张合并为相册发送"},
         {"key": "caption", "label": "图片说明", "type": "textarea", "rows": 2,
          "placeholder": "支持 {{变量}}，相册时显示在第一张"},
     ]},
    {"type": "action.video", "name": "发送视频", "group": "action", "icon": "bi-camera-video", "color": "#fb7185",
     "desc": "发送网络视频或 Telegram file_id",
     "fields": [
         {"key": "video", "label": "视频地址 / file_id（多行可发多个）", "type": "textarea", "rows": 3,
          "placeholder": "每行一个，或用逗号分隔"},
         {"key": "caption", "label": "视频说明", "type": "textarea", "rows": 2,
          "placeholder": "支持 {{变量}}"},
         {"key": "supports_streaming", "label": "支持流式播放", "type": "select",
          "options": ["", "1", "0"], "value": "1"},
     ]},
    {"type": "action.audio", "name": "发送音频", "group": "action", "icon": "bi-music-note-beamed", "color": "#c084fc",
     "desc": "发送网络音频或 Telegram file_id",
     "fields": [
         {"key": "audio", "label": "音频地址 / file_id（多行可发多个）", "type": "textarea", "rows": 3,
          "placeholder": "每行一个，或用逗号分隔"},
         {"key": "caption", "label": "音频说明", "type": "textarea", "rows": 2,
          "placeholder": "支持 {{变量}}"},
         {"key": "title", "label": "曲目标题", "type": "text", "placeholder": "可选"},
         {"key": "performer", "label": "表演者", "type": "text", "placeholder": "可选"},
     ]},
    {"type": "action.document", "name": "发送文件", "group": "action", "icon": "bi-file-earmark-arrow-up", "color": "#22d3ee",
     "desc": "发送网络文件或 Telegram file_id",
     "fields": [
         {"key": "document", "label": "文件地址 / file_id", "type": "text",
          "placeholder": "https://... 或 Telegram file_id"},
         {"key": "caption", "label": "文件说明", "type": "textarea", "rows": 2,
          "placeholder": "支持 {{变量}}"},
     ]},
    {"type": "action.chataction", "name": "输入状态", "group": "action", "icon": "bi-three-dots", "color": "#94a3b8",
     "desc": "显示「正在输入」等状态提示",
     "fields": [
         {"key": "action", "label": "状态类型", "type": "select",
          "options": ["typing", "upload_photo", "record_video", "upload_document", "choose_sticker"],
          "value": "typing"},
     ]},
    {"type": "action.json", "name": "解析 JSON", "group": "action", "icon": "bi-filetype-json", "color": "#fb923c",
     "desc": "按路径取出 JSON 字段存入变量",
     "fields": [
         {"key": "source", "label": "数据来源", "type": "select",
          "options": ["http_response", "text", "update"], "value": "http_response"},
         {"key": "path", "label": "字段路径", "type": "text", "placeholder": "如 result.items.0.name",
          "value": ""},
         {"key": "save_as", "label": "存入变量名", "type": "text", "value": "json_value"},
     ]},
    {"type": "action.template", "name": "文本合成", "group": "action", "icon": "bi-input-cursor-text", "color": "#c084fc",
     "desc": "渲染变量模板并存入变量（不发送）",
     "fields": [
         {"key": "text", "label": "模板内容", "type": "textarea", "rows": 3,
          "placeholder": "你好 {{first_name}}，消息：{{text}}",
          "value": "{{first_name}}：{{text}}"},
         {"key": "save_as", "label": "存入变量名", "type": "text", "value": "tpl"},
     ]},
    {"type": "action.save_message", "name": "保存用户消息", "group": "action",
     "icon": "bi-chat-square-text", "color": "#38bdf8",
     "desc": "把用户发来的消息与发送人信息存入数据库，便于留存与统计",
     "fields": [
         {"key": "tag", "label": "保存标签", "type": "text", "value": "用户消息",
          "placeholder": "用于区分记录，如 客服消息 / 报名"},
         {"key": "content", "label": "保存内容", "type": "textarea", "rows": 2,
          "value": "{{text}}", "placeholder": "支持 {{text}} {{first_name}} 等变量，默认保存用户消息正文"},
         {"key": "include_meta", "label": "附带消息元信息", "type": "select",
          "options": ["1", "0"], "value": "1"},
     ]},
    {"type": "action.save_custom", "name": "自定义保存信息", "group": "action",
     "icon": "bi-bookmark-plus", "color": "#a78bfa",
     "desc": "按自定义模板与标签把任意加工结果存入数据库",
     "fields": [
         {"key": "tag", "label": "信息标签", "type": "text", "value": "自定义信息",
          "placeholder": "如 订单 / 反馈 / AI 回复"},
         {"key": "content", "label": "保存内容", "type": "textarea", "rows": 3,
          "value": "{{first_name}}：{{text}}", "placeholder": "支持 {{变量}}，可来自设置变量 / AI / HTTP 节点"},
         {"key": "extra", "label": "附加字段（JSON 或 键=值，可选）", "type": "textarea", "rows": 2,
          "placeholder": '如 {"score":"{{vars.score}}"} 或 score={{vars.score}}'},
     ]},
    {"type": "action.save_db", "name": "数据库保存信息", "group": "action",
     "icon": "bi-database-add", "color": "#22d3ee",
     "desc": "按目标表字段名自动匹配消息变量并 INSERT（支持中英文列名，无需手填映射）",
     "fields": [
         {"key": "conn", "label": "目标数据库", "type": "select", "options_key": "db_conns", "value": "",
          "placeholder": "留空写入内置 tgbot_saved 表"},
         {"key": "table", "label": "目标表名", "type": "text", "value": "tgbot_saved",
          "placeholder": "内置表默认 tgbot_saved；外部库填实际表名"},
         {"key": "override", "label": "额外 / 覆盖字段（可选，每行 字段名=值）", "type": "textarea", "rows": 2,
          "value": "", "placeholder": "留空即全自动按字段名匹配；如 score={{vars.score}}"},
         {"key": "tag", "label": "备注标签", "type": "text", "value": "数据库写入",
          "placeholder": "仅用于内置留痕，可留空"},
     ]},
]

NODE_MAP = {n["type"]: n for n in NODE_CATALOG}
TRIGGER_TYPES = tuple(n["type"] for n in NODE_CATALOG if n["type"].startswith("trigger."))


def db_conn_options() -> List[Dict[str, str]]:
    """已在后台配置的数据库连接（仅回传非敏感信息，供「数据库保存信息」卡片选择）。"""
    try:
        conn = store_db.store_conn()
        try:
            rows = conn.execute("SELECT id, name, kind FROM db_conns ORDER BY updated_at DESC").fetchall()
            return [{"id": str(r[0]), "name": str(r[1] or r[0]), "kind": str(r[2] or "")}
                    for r in rows if str(r[2] or "") in ("sqlite", "mysql", "postgres")]
        finally:
            conn.close()
    except Exception as e:
        _log.warning("读取数据库连接列表失败：%s", e)
        return []


def meta() -> Dict[str, Any]:
    return {"bot_types": BOT_TYPES, "nodes": NODE_CATALOG,
            "templates": {t["id"]: template_graph(t["id"]) for t in BOT_TYPES},
            "db_conns": db_conn_options(),
            "variables": ["text", "chat_id", "first_name", "username", "command", "args",
                          "callback", "media_type", "file_id", "file_name", "caption",
                          "member_names", "message_id", "bot_name", "update",
                          "http_response", "vars.<名称>"]}


def _node(nid: str, ntype: str, x: float, y: float, **params) -> Dict[str, Any]:
    spec = NODE_MAP.get(ntype, {})
    p = {f["key"]: f.get("value", "") for f in spec.get("fields", []) if f.get("value") is not None}
    p.update(params)
    return {"id": nid, "type": ntype, "x": x, "y": y, "label": spec.get("name", ntype), "params": p}


def _edge(frm: str, to: str, branch: str = "") -> Dict[str, Any]:
    return {"id": uuid.uuid4().hex[:10], "from": frm, "to": to, "branch": branch}


def template_graph(bot_type: str) -> Dict[str, Any]:
    """按 bot 类型生成开箱即用的可视化节点图。"""
    t = bot_type or "flow"
    if t == "command":
        nodes = [
            _node("c1", "trigger.command", 60, 150, command="/start"),
            _node("c2", "action.reply", 360, 90,
                  text="你好 {{first_name}}！我是 {{bot_name}}。\n发送 /help 查看可用命令。",
                  keyboard="帮助:/help"),
            _node("c3", "trigger.command", 60, 340, command="/help"),
            _node("c4", "action.reply", 360, 340,
                  text="可用命令：\n/start — 开始使用\n/help — 查看帮助"),
        ]
        edges = [_edge("c1", "c2"), _edge("c3", "c4")]
    elif t == "keyboard":
        nodes = [
            _node("k1", "trigger.command", 60, 160, command="/menu"),
            _node("k2", "action.keyboard", 360, 160, text="请选择功能：",
                  buttons="状态查询:status\n使用帮助:help", inline="inline"),
            _node("k3", "trigger.callback", 60, 380, callback="status"),
            _node("k4", "action.reply", 380, 380, text="✅ 机器人运行正常，当前聊天 {{chat_id}}"),
            _node("k5", "trigger.callback", 60, 580, callback="help"),
            _node("k6", "action.reply", 380, 580, text="点击菜单按钮即可触发对应功能。"),
        ]
        edges = [_edge("k1", "k2"), _edge("k3", "k4"), _edge("k5", "k6")]
    elif t == "echo":
        nodes = [
            _node("e1", "trigger.message", 60, 180, mode="all"),
            _node("e2", "logic.condition", 350, 180,
                  field="text", op="contains", value="你好"),
            _node("e3", "action.reply", 660, 90, text="你好 {{first_name}}！有什么可以帮你？"),
            _node("e4", "action.reply", 660, 300, text="已收到：{{text}}"),
        ]
        edges = [_edge("e1", "e2"), _edge("e2", "e3", "yes"), _edge("e2", "e4", "no")]
    elif t == "ai":
        nodes = [
            _node("a1", "trigger.message", 60, 180, mode="all"),
            _node("a2", "action.ai", 380, 180,
                  prompt="你是一个友好、简洁的 Telegram 助手，用中文回复用户消息。",
                  api_base="https://api.openai.com/v1", model="gpt-4o-mini"),
        ]
        edges = [_edge("a1", "a2")]
    elif t == "notify":
        nodes = [
            _node("n1", "trigger.webhook", 60, 160, note="外部系统 POST /api/tgbot/hook/<id>"),
            _node("n2", "action.reply", 380, 160, text="📢 推送通知：{{text}}"),
            _node("n3", "trigger.command", 60, 360, command="/broadcast"),
            _node("n4", "action.forward", 380, 360, chat_id="", text="广播：{{args}}"),
        ]
        edges = [_edge("n1", "n2"), _edge("n3", "n4")]
    elif t == "test_trigger":
        # 六类触发器逐一演练：在底部「选择触发入口」里可一键模拟每一种
        nodes = [
            _node("tt1", "trigger.command", 60, 80, command="/test"),
            _node("tt2", "action.reply", 360, 80,
                  text="命令触发成功！当前聊天 {{chat_id}}，可在下方切换其它触发入口试一试。",
                  keyboard="演示:/test"),
            _node("tt3", "trigger.message", 60, 240, mode="all"),
            _node("tt4", "action.log", 360, 240, text="[消息触发] {{first_name}}：{{text}}"),
            _node("tt5", "trigger.callback", 60, 400, callback="demo"),
            _node("tt6", "action.reply", 360, 400, text="按钮回调触发成功：{{callback}}"),
            _node("tt7", "trigger.webhook", 60, 560, note="POST /api/tgbot/hook/<bot_id>"),
            _node("tt8", "action.reply", 360, 560, text="📢 推送通知：{{text}}"),
            _node("tt9", "trigger.media", 60, 720, media_type="any"),
            _node("tt10", "action.reply", 360, 720, text="收到媒体：{{media_type}} / {{file_name}}"),
            _node("tt11", "trigger.newmember", 60, 880, note="模拟新成员入群"),
            _node("tt12", "action.reply", 360, 880, text="欢迎新成员 {{member_names}}！"),
        ]
        edges = [_edge("tt1", "tt2"), _edge("tt3", "tt4"), _edge("tt5", "tt6"),
                 _edge("tt7", "tt8"), _edge("tt9", "tt10"), _edge("tt11", "tt12")]
    elif t == "test_logic":
        # 六个逻辑节点全串起来：含条件 / 设变量 / 正则提取 / 随机 / 延时 / 时间段
        nodes = [
            _node("tl1", "trigger.message", 60, 340, mode="all"),
            _node("tl2", "logic.condition", 340, 340, field="text", op="contains", value="报名"),
            _node("tl3", "logic.setvar", 640, 140, name="topic", value="报名登记"),
            _node("tl4", "action.template", 940, 140,
                  text="{{first_name}} 已完成{{vars.topic}}", save_as="tpl"),
            _node("tl5", "action.reply", 1240, 140, text="{{vars.tpl}}"),
            _node("tl6", "logic.extract", 640, 440,
                  pattern=r"订单号[:：]\s*(\w+)", var_name="order", default="无"),
            _node("tl7", "logic.random", 940, 440, percent="50"),
            _node("tl8", "logic.delay", 1240, 320, seconds="0"),
            _node("tl9", "action.reply", 1540, 320, text="随机命中！订单号：{{vars.order}}"),
            _node("tl10", "logic.timewindow", 1240, 560, from_hour="9", to_hour="18"),
            _node("tl11", "action.reply", 1540, 500, text="工作时段：{{vars.order}}"),
            _node("tl12", "action.reply", 1540, 660, text="非工作时段：{{vars.order}}"),
        ]
        edges = [
            _edge("tl1", "tl2"),
            _edge("tl2", "tl3", "yes"), _edge("tl3", "tl4"), _edge("tl4", "tl5"),
            _edge("tl2", "tl6", "no"), _edge("tl6", "tl7"),
            _edge("tl7", "tl8", "yes"), _edge("tl8", "tl9"),
            _edge("tl7", "tl10", "no"),
            _edge("tl10", "tl11", "yes"), _edge("tl10", "tl12", "no"),
        ]
    elif t == "test_media":
        # 媒体类卡片演示：相册 / 视频 / 音频 / 文件 / 输入状态
        nodes = [
            _node("tm1", "trigger.command", 60, 320, command="/media"),
            _node("tm2", "action.chataction", 340, 320, action="upload_photo"),
            _node("tm3", "action.photo", 620, 100,
                  photo="https://picsum.photos/seed/tgbot_demo_1/480/320\n"
                        "https://picsum.photos/seed/tgbot_demo_2/480/320",
                  caption="相册示例：一条消息发两张图"),
            _node("tm4", "action.video", 620, 320,
                  video="https://www.w3schools.com/html/mov_bbb.mp4", caption="视频示例"),
            _node("tm5", "action.audio", 620, 540,
                  audio="https://www.w3schools.com/html/horse.mp3", caption="音频示例",
                  title="示例音频", performer="TG Bot"),
            _node("tm6", "action.document", 620, 760,
                  document="https://www.w3schools.com/html/html5_intro.asp", caption="文件示例"),
            _node("tm7", "action.reply", 940, 320,
                  text="媒体演示结束，可把上方地址改成自己的 URL 或 Telegram file_id。"),
        ]
        edges = [_edge("tm1", "tm2"), _edge("tm2", "tm3"), _edge("tm3", "tm4"),
                 _edge("tm4", "tm5"), _edge("tm5", "tm6"), _edge("tm6", "tm7")]
    elif t == "test_api":
        # HTTP / JSON / 合成 / 群发 / 日志 / 按钮 / AI 全覆盖
        nodes = [
            _node("ta1", "trigger.webhook", 60, 80, note="POST /api/tgbot/hook/<bot_id>"),
            _node("ta2", "action.http", 340, 80, url="https://httpbin.org/json", method="GET"),
            _node("ta3", "action.json", 620, 80,
                  source="http_response", path="slideshow.title", save_as="title"),
            _node("ta4", "action.template", 900, 80,
                  text="接口返回标题：{{vars.title}}", save_as="summary"),
            _node("ta5", "action.forward", 1180, 80, chat_id="", text="{{vars.summary}}"),
            _node("ta6", "action.log", 1460, 80, text="接口链路日志：{{vars.summary}}"),
            _node("ta7", "action.reply", 1740, 80, text="接口链路完成：{{vars.summary}}"),
            _node("ta8", "trigger.command", 60, 320, command="/menu"),
            _node("ta9", "action.keyboard", 340, 320, text="请选择测试功能：",
                  buttons="测试回调:demo\n查看状态:status", inline="inline"),
            _node("ta10", "trigger.callback", 60, 520, callback="demo"),
            _node("ta11", "action.reply", 340, 520, text="按钮回调触发：{{callback}}"),
            _node("ta12", "trigger.command", 60, 700, command="/ai"),
            _node("ta13", "action.ai", 340, 700,
                  prompt="你是一个友好、简洁的 Telegram 助手，用中文回复用户消息。",
                  api_base="https://api.openai.com/v1", model="gpt-4o-mini"),
        ]
        edges = [_edge("ta1", "ta2"), _edge("ta2", "ta3"), _edge("ta3", "ta4"),
                 _edge("ta4", "ta5"), _edge("ta5", "ta6"), _edge("ta6", "ta7"),
                 _edge("ta8", "ta9"), _edge("ta10", "ta11"), _edge("ta12", "ta13")]
    elif t == "test_save":
        # 三张保存类卡片演示，真实发送后可在底部「保存记录」看到落库结果
        nodes = [
            _node("ts1", "trigger.command", 60, 260, command="/save"),
            _node("ts2", "action.save_message", 340, 80,
                  tag="测试用户消息", content="{{text}}", include_meta="1"),
            _node("ts3", "action.save_custom", 340, 260,
                  tag="测试自定义", content="{{first_name}}：{{text}}",
                  extra='{"source":"test_save"}'),
            _node("ts4", "action.save_db", 340, 440,
                  conn="", table="tgbot_saved", tag="测试自动字段", override=""),
            _node("ts5", "action.reply", 660, 260,
                  text="已演示 3 种保存卡片，可在底部「保存记录」查看结果。"),
        ]
        edges = [_edge("ts1", "ts2"), _edge("ts2", "ts3"),
                 _edge("ts3", "ts4"), _edge("ts4", "ts5")]
    elif t == "test_all":
        # 全部卡片按分组铺开，附一条命令→回复的主链路，方便逐张查看与自由连线
        nodes, edges = [], []
        for gkey, base_y in (("trigger", 80), ("logic", 420), ("action", 760)):
            items = [n for n in NODE_CATALOG if n["group"] == gkey]
            for idx, spec in enumerate(items):
                col, row = idx % 4, idx // 4
                nodes.append(_node("all_%s_%d" % (gkey, idx), spec["type"],
                                   60 + col * 300, base_y + row * 170))
        edges.append(_edge("all_trigger_0", "all_action_0"))
    else:
        nodes = []
        edges = []
    return {"nodes": nodes, "edges": edges}


# ---------------------------------------------------------------------------
# 工具：JSON / 变量渲染 / HTTP
# ---------------------------------------------------------------------------

def _json_loads(raw: Any, default: Any):
    if raw in (None, ""):
        return default
    try:
        return json.loads(raw) if isinstance(raw, str) else raw
    except (ValueError, TypeError):
        return default


def _clean_graph(raw: Any) -> Dict[str, Any]:
    d = _json_loads(raw, {}) or {}
    if not isinstance(d, dict):
        d = {}
    nodes, edges = d.get("nodes"), d.get("edges")
    out_nodes, seen = [], set()
    if isinstance(nodes, list):
        for n in nodes[:MAX_NODES]:
            if not isinstance(n, dict):
                continue
            nid = str(n.get("id") or uuid.uuid4().hex[:10])
            if nid in seen:
                continue
            seen.add(nid)
            ntype = str(n.get("type") or "")
            if ntype not in NODE_MAP:
                continue
            params = n.get("params") if isinstance(n.get("params"), dict) else {}
            clean_p = {}
            for k, v in params.items():
                clean_p[str(k)[:60]] = str(v)[:4000] if v is not None else ""
            try:
                x, y = float(n.get("x") or 0), float(n.get("y") or 0)
            except (ValueError, TypeError):
                x, y = 0.0, 0.0
            out_nodes.append({"id": nid, "type": ntype, "x": x, "y": y,
                              "label": str(n.get("label") or NODE_MAP[ntype]["name"])[:60],
                              "params": clean_p})
    out_edges, eseen = [], set()
    if isinstance(edges, list):
        for e in edges[:MAX_EDGES]:
            if not isinstance(e, dict):
                continue
            frm, to = str(e.get("from") or ""), str(e.get("to") or "")
            if frm not in seen or to not in seen or frm == to:
                continue
            branch = "yes" if e.get("branch") == "yes" else ("no" if e.get("branch") == "no" else "")
            key = (frm, to, branch)
            if key in eseen:
                continue
            eseen.add(key)
            out_edges.append({"id": str(e.get("id") or uuid.uuid4().hex[:10]),
                              "from": frm, "to": to, "branch": branch})
    return {"nodes": out_nodes, "edges": out_edges}


_VAR_RE = re.compile(r"\{\{\s*([a-zA-Z0-9_.]+)\s*\}\}")


def render_vars(text: Any, ctx: Dict[str, Any]) -> str:
    """安全替换 {{text}} / {{vars.foo}} 等模板变量（不 eval）。"""
    if text is None:
        return ""
    s = str(text)

    def _rep(m):
        key = m.group(1)
        if key.startswith("vars."):
            v = (ctx.get("vars") or {}).get(key[5:], "")
        else:
            v = ctx.get(key, "")
            if v is None:
                v = ""
        return v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)

    return _VAR_RE.sub(_rep, s)[:MAX_TEXT]


def _split_media(raw: Any, ctx: Dict[str, Any], limit: int = 30) -> List[str]:
    """把按行 / 逗号分隔的多个媒体地址拆开，逐项渲染模板变量并去重。"""
    parts: List[str] = []
    seen = set()
    for seg in re.split(r"[\r\n,，;；]+", render_vars(raw, ctx)):
        s = seg.strip()
        if s and s not in seen:
            seen.add(s)
            parts.append(s)
    return parts[:limit]


def _urlopen(req, proxy: str = "", timeout: int = TG_TIMEOUT):
    proxy = (proxy or "").strip()
    if proxy:
        return proxyutil.build_opener(proxy).open(req, timeout=timeout)
    return urllib.request.urlopen(req, timeout=timeout)


# ---------------------------------------------------------------------------
# 统一中文错误文案（原始英文异常只写服务端日志，不暴露给页面）
# ---------------------------------------------------------------------------

_TG_DESC_ZH = [
    ("terminated by other getUpdates request",
     "其他程序正在使用同一 Token 轮询，请先关闭其他程序或改用 Webhook"),
    ("bot was blocked by the user", "机器人已被用户屏蔽，无法发送消息"),
    ("bot was kicked", "机器人已被移出群组，无法发送消息"),
    ("chat not found", "找不到目标聊天，请先与机器人对话或核对聊天 ID"),
    ("message is too long", "消息内容过长，请精简后重试"),
    ("can't parse entities", "消息格式有误，请检查 Markdown / HTML 语法"),
    ("unauthorized", "Bot Token 无效或已失效，请重新填写"),
    ("too many requests", "请求过于频繁，请稍后再试"),
    ("bad request", "请求参数有误，请检查 Token、聊天 ID 或节点参数"),
    ("forbidden", "没有操作权限，请检查机器人权限设置"),
    ("conflict", "请求发生冲突，请确认没有其他程序同时在使用该 Bot"),
    ("not found", "找不到对应的接口，请检查接口地址"),
]


def _tg_desc_zh(desc: str = "", raw: str = "", status: int = 0) -> str:
    """把 Telegram / 网关返回的英文错误描述转成自定义中文提示。"""
    s = str(desc or "").strip() or str(raw or "").strip()
    low = s.lower()
    for key, zh in _TG_DESC_ZH:
        if key in low:
            return zh
    if status == 401:
        return "Bot Token 无效或已失效，请重新填写"
    if status == 404:
        return "接口或代理返回异常，请检查 API 地址与代理设置"
    if status == 429:
        return "请求过于频繁，请稍后再试"
    if status:
        return "连接接口失败（HTTP %s），请检查 Token、代理与网络设置" % status
    if s and not re.search(r"[\u4e00-\u9fa5]", s):
        return "连接 Telegram 接口失败，请检查 Token、代理与网络设置"
    return s or "连接 Telegram 接口失败，请稍后重试"


def _zh_err(e: Exception, fallback: str = "操作失败，请稍后重试") -> str:
    """把底层英文异常统一翻译为自定义中文提示（原始异常仅写服务端日志）。"""
    try:
        _log.warning("TG Bot 底层异常：%s", e)
    except Exception:
        pass
    name = type(e).__name__.lower()
    try:
        reason = str(getattr(e, "reason", "") or "")
    except Exception:
        reason = ""
    text = ((str(e) or "") + " " + reason).lower()
    if re.search(r"[\u4e00-\u9fa5]", text) and not re.search(
            r"failed to fetch|connection refused|traceback|exception|error:", text):
        return (str(e) or fallback)[:300]
    if "connection refused" in text or "econnrefused" in text or "connect refused" in text:
        return "无法连接到服务，请检查网络或确认代理已启动后重试"
    if "timed out" in text or "timeout" in text:
        return "连接超时，请检查网络或代理设置后稍后重试"
    if "name or service not known" in text or "getaddrinfo" in text or "nodename nor servname" in text:
        return "无法解析服务地址，请检查网络或代理配置"
    if "ssl" in text or "certificate" in text or "cert_verify" in text:
        return "代理连接异常，请检查代理地址是否可用（或清空代理直连）"
    if "unauthorized" in text or "401" in text:
        return "Bot Token 无效或已失效，请重新填写"
    if "json" in text or "decode" in text:
        return "服务返回的数据格式异常，请稍后重试"
    if isinstance(e, urllib.error.HTTPError):
        return "连接接口失败（HTTP %s），请检查 Token、代理与网络设置" % e.code
    if "urlerror" in name or "connection" in text or "socket" in text or "oserror" in name:
        return "网络连接失败，请检查网络或代理设置后重试"
    return fallback


def _proxy_hint(proxy: str, msg: str) -> str:
    """配置了代理且为网络/连通性错误时，追加可操作的排查提示。"""
    if not (proxy or "").strip() or "清空代理" in msg:
        return msg
    for kw in ("Token 无效", "机器人已被", "找不到目标聊天", "请求参数有误", "未配置 Bot Token", "消息内容过长"):
        if kw in msg:
            return msg
    return msg + "（当前已配置代理，可尝试清空代理直连）"


def call_api(token: str, method: str, payload: Optional[Dict[str, Any]] = None,
             api_base: str = "https://api.telegram.org", proxy: str = "",
             timeout: int = TG_TIMEOUT) -> Dict[str, Any]:
    """调用 Telegram Bot API，返回 {'ok': bool, 'result': ..., 'error': ...}。"""
    token = (token or "").strip()
    if not token:
        return {"ok": False, "error": "未配置 Bot Token"}
    base = (api_base or "https://api.telegram.org").strip().rstrip("/") or "https://api.telegram.org"
    url = "%s/bot%s/%s" % (base, token, method)
    data = json.dumps(payload or {}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST",
                                 headers={"Content-Type": "application/json; charset=utf-8"})
    try:
        with _urlopen(req, proxy, timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
        try:
            obj = json.loads(raw) if raw else {}
        except ValueError:
            obj = {}
        if isinstance(obj, dict) and obj.get("ok"):
            return {"ok": True, "result": obj.get("result")}
        desc = obj.get("description") if isinstance(obj, dict) else ""
        return {"ok": False, "error": _proxy_hint(proxy, _tg_desc_zh(desc, raw))}
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            obj = json.loads(e.read().decode("utf-8", "replace"))
            detail = obj.get("description", "")
        except Exception:
            pass
        return {"ok": False, "error": _proxy_hint(proxy, _tg_desc_zh(detail, status=e.code))}
    except Exception as e:
        return {"ok": False, "error": _proxy_hint(proxy, _zh_err(e, "连接 Telegram 接口失败，请检查网络或代理设置后重试"))}


# ---------------------------------------------------------------------------
# 数据库 CRUD
# ---------------------------------------------------------------------------

def _row_to_dict(row, include_token: bool = False) -> Dict[str, Any]:
    d = dict(row)
    graph = _clean_graph(d.get("graph"))
    d["graph"] = graph
    raw_token = d.get("token") or ""
    d["token"] = raw_token if include_token else secret.mask(secret.decrypt(raw_token))
    d["has_token"] = bool(raw_token)
    d["enabled"] = bool(d.get("enabled"))
    for key in ("msg_count", "update_offset", "created_at", "updated_at", "last_run_at"):
        try:
            d[key] = float(d.get(key) or 0)
        except (ValueError, TypeError):
            d[key] = 0.0
    d["bot_type_name"] = next((t["name"] for t in BOT_TYPES if t["id"] == d.get("bot_type")), "自定义流程")
    return d


def list_bots(include_token: bool = False) -> List[Dict[str, Any]]:
    conn = store_db.store_conn()
    try:
        rows = conn.execute("SELECT * FROM tgbot_bots ORDER BY updated_at DESC, created_at DESC").fetchall()
        return [_row_to_dict(r, include_token) for r in rows]
    finally:
        conn.close()


def get_bot(bot_id: str, include_token: bool = False) -> Optional[Dict[str, Any]]:
    conn = store_db.store_conn()
    try:
        row = conn.execute("SELECT * FROM tgbot_bots WHERE id=?", (bot_id,)).fetchone()
        return _row_to_dict(row, include_token) if row else None
    finally:
        conn.close()


def create_bot(data: Dict[str, Any]) -> Dict[str, Any]:
    now = time.time()
    bid = uuid.uuid4().hex[:12]
    name = str(data.get("name") or "未命名 Bot").strip()[:80]
    btype = str(data.get("bot_type") or "flow").strip()
    if not any(t["id"] == btype for t in BOT_TYPES):
        btype = "flow"
    token = secret.encrypt(str(data.get("token") or "").strip())
    graph = _clean_graph(data.get("graph") if data.get("graph") is not None else template_graph(btype))
    with store_db.store_tx() as conn:
        conn.execute(
            """INSERT INTO tgbot_bots
               (id, name, bot_type, token, api_base, proxy, description, enabled, graph,
                update_offset, status, last_error, msg_count, created_at, updated_at, last_run_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (bid, name, btype, token,
             str(data.get("api_base") or "https://api.telegram.org").strip()[:300],
             str(data.get("proxy") or "").strip()[:300],
             str(data.get("description") or "").strip()[:500],
             1 if data.get("enabled") else 0,
             json.dumps(graph, ensure_ascii=False), 0, "", "", 0, now, now, 0))
    sync_workers()
    return get_bot(bid) or {}


def update_bot(bot_id: str, data: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    old = get_bot(bot_id, include_token=True)
    if not old:
        return None
    name = str(data.get("name", old["name"])).strip()[:80]
    btype = str(data.get("bot_type", old["bot_type"])).strip()
    if not any(t["id"] == btype for t in BOT_TYPES):
        btype = old["bot_type"]
    raw_tok = str(data.get("token", "") or "").strip()
    # 前端回传掩码 / 留空均视为「不修改 Token」
    if not raw_tok or "******" in raw_tok or secret.is_encrypted(raw_tok):
        token = old["token"]
    else:
        token = secret.encrypt(raw_tok)
    graph = _clean_graph(data["graph"]) if "graph" in data else old["graph"]
    with store_db.store_tx() as conn:
        conn.execute(
            """UPDATE tgbot_bots SET name=?, bot_type=?, token=?, api_base=?, proxy=?,
               description=?, graph=?, updated_at=? WHERE id=?""",
            (name, btype, token,
             str(data.get("api_base", old["api_base"]) or "").strip()[:300],
             str(data.get("proxy", old["proxy"]) or "").strip()[:300],
             str(data.get("description", old["description"]) or "").strip()[:500],
             json.dumps(graph, ensure_ascii=False), time.time(), bot_id))
    sync_workers()
    return get_bot(bot_id)


def delete_bot(bot_id: str) -> bool:
    with store_db.store_tx() as conn:
        cur = conn.execute("DELETE FROM tgbot_bots WHERE id=?", (bot_id,))
        deleted = cur.rowcount > 0
        conn.execute("DELETE FROM tgbot_logs WHERE bot_id=?", (bot_id,))
    sync_workers()
    return deleted


def duplicate_bot(bot_id: str) -> Optional[Dict[str, Any]]:
    src = get_bot(bot_id, include_token=True)
    if not src:
        return None
    return create_bot({"name": src["name"] + "（副本）", "bot_type": src["bot_type"],
                       "token": secret.decrypt(src["token"]), "api_base": src["api_base"],
                       "proxy": src["proxy"], "description": src["description"],
                       "graph": src["graph"]})


def set_enabled(bot_id: str, enabled: bool) -> Optional[Dict[str, Any]]:
    with store_db.store_tx() as conn:
        cur = conn.execute("UPDATE tgbot_bots SET enabled=?, status=?, last_error=?, updated_at=? WHERE id=?",
                           (1 if enabled else 0, "" if enabled else "已停用", "", time.time(), bot_id))
        if cur.rowcount <= 0:
            return None
    sync_workers()
    return get_bot(bot_id)


def set_offset(bot_id: str, offset: int) -> None:
    with store_db.store_tx() as conn:
        conn.execute("UPDATE tgbot_bots SET update_offset=? WHERE id=?", (int(offset), bot_id))


def add_log(bot_id: str, direction: str, text: str = "", chat_id: str = "", detail: str = "") -> None:
    try:
        with store_db.store_tx() as conn:
            conn.execute(
                """INSERT INTO tgbot_logs (id, bot_id, bot_name, direction, chat_id, text, detail, created_at)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (uuid.uuid4().hex[:12], bot_id, "", str(direction)[:20], str(chat_id)[:80],
                 str(text)[:MAX_TEXT], str(detail)[:2000], time.time()))
            # MySQL 不支持 DELETE ... WHERE id NOT IN (SELECT ... LIMIT ...)，
            # 先查再删在 SQLite / MySQL 下均兼容
            old = conn.execute(
                "SELECT id FROM tgbot_logs WHERE bot_id=? ORDER BY created_at DESC LIMIT ? OFFSET ?",
                (bot_id, 1000, LOG_KEEP)).fetchall()
            for r in old:
                conn.execute("DELETE FROM tgbot_logs WHERE id=?", (r[0],))
    except Exception as e:
        _log.warning("TG Bot 写日志失败：%s", e)


def list_logs(bot_id: str = "", limit: int = 80) -> List[Dict[str, Any]]:
    limit = max(1, min(int(limit or 80), 300))
    conn = store_db.store_conn()
    try:
        if bot_id:
            rows = conn.execute(
                "SELECT * FROM tgbot_logs WHERE bot_id=? ORDER BY created_at DESC LIMIT ?",
                (bot_id, limit)).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM tgbot_logs ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def add_saved(bot_id: str, kind: str, tag: str = "", content: str = "",
              chat_id: str = "", first_name: str = "", username: str = "",
              extra: Any = None, target: str = "", bot_name: str = "") -> str:
    """保存类节点的统一落库入口（内置 tgbot_saved 表）。"""
    sid = uuid.uuid4().hex[:12]
    if extra is not None and not isinstance(extra, str):
        extra = json.dumps(extra, ensure_ascii=False)
    try:
        with store_db.store_tx() as conn:
            conn.execute(
                """INSERT INTO tgbot_saved
                   (id, bot_id, bot_name, kind, tag, chat_id, first_name, username,
                    content, extra, target, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                (sid, str(bot_id or ""), str(bot_name or "")[:120], str(kind or "custom")[:24],
                 str(tag or "")[:120], str(chat_id or "")[:80],
                 str(first_name or "")[:120], str(username or "")[:120],
                 str(content or "")[:MAX_TEXT], str(extra or "")[:4000],
                 str(target or "")[:200], time.time()))
        return sid
    except Exception as e:
        _log.warning("TG Bot 写保存记录失败：%s", e)
        return ""


def list_saved(bot_id: str = "", limit: int = 80) -> List[Dict[str, Any]]:
    limit = max(1, min(int(limit or 80), 300))
    conn = store_db.store_conn()
    try:
        if bot_id:
            rows = conn.execute(
                "SELECT * FROM tgbot_saved WHERE bot_id=? ORDER BY created_at DESC LIMIT ?",
                (bot_id, limit)).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM tgbot_saved ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def _parse_kv(raw: Any) -> Dict[str, str]:
    """解析「字段名=值」多行文本或 JSON 对象，用于附加字段 / 数据库字段映射。"""
    s = str(raw or "").strip()
    if not s:
        return {}
    if s.startswith("{"):
        obj = _json_loads(s, None)
        if isinstance(obj, dict):
            return {str(k).strip(): "" if v is None else str(v)
                    for k, v in obj.items() if str(k).strip()}
        return {}
    out: Dict[str, str] = {}
    for line in s.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" in line:
            k, v = line.split("=", 1)
            k, v = k.strip(), v.strip()
            if k:
                out[k] = v
    return out


def _insert_external_db(conn_id: str, table: str, columns: Dict[str, str]) -> str:
    """按已配置的数据库连接执行 INSERT；返回空串表示成功，否则返回中文错误原因。"""
    try:
        from ...routes.common import dbconn
    except Exception:
        return "数据库连接模块暂不可用"
    conf = dbconn._load_conf(conn_id, with_password=True)
    if not conf:
        return "目标数据库连接不存在，请先在后台「数据库与 SSH」中配置"
    kind = str(conf.get("kind") or "")
    if kind not in ("sqlite", "mysql", "postgres"):
        return "该类数据库暂不支持写入，请选择 SQLite / MySQL / PostgreSQL 连接"
    tbl = str(table or "").strip()
    if not tbl or not re.match(r"^[\w\u4e00-\u9fff.$]+$", tbl):
        return "目标表名不合法，请只使用字母、数字、下划线、中文和点"
    pairs = [(str(k).strip(), v) for k, v in columns.items() if str(k).strip()]
    if not pairs:
        return "请填写至少一个「字段名=值」"
    for col, _ in pairs:
        if not re.match(r"^[\w\u4e00-\u9fff]+$", col):
            return "字段名不合法：%s" % col[:40]
    q_tbl = ".".join(dbconn._quote(kind, seg) for seg in tbl.split(".") if seg)
    q_cols = ", ".join(dbconn._quote(kind, col) for col, _ in pairs)
    ph = "?" if kind == "sqlite" else "%s"
    sql = "INSERT INTO %s (%s) VALUES (%s)" % (q_tbl, q_cols, ", ".join([ph] * len(pairs)))
    vals = [str(v)[:MAX_TEXT] for _, v in pairs]
    c = None
    try:
        c, _ = dbconn._open(conf, writable=True)
        if kind == "sqlite":
            c.execute(sql, vals)
            c.commit()
        else:
            with c.cursor() as cur:
                cur.execute(sql, vals)
            c.commit()
        return ""
    except Exception as e:
        _log.warning("TG Bot 写入外部数据库失败：%s", e)
        return "写入数据库失败：" + _zh_err(e, "请检查连接状态与目标表字段")
    finally:
        if c is not None:
            dbconn._close(c, kind)


# 按目标表字段名自动匹配消息上下文的常见同义列（键为归一化后的列名）
_AUTO_ALIASES: Dict[str, str] = {
    "content": "text", "message": "text", "msg": "text", "body": "text",
    "message_text": "text", "user_text": "text", "user_message": "text",
    "msg_content": "text", "message_body": "text", "reply": "text", "description": "text",
    "user_id": "chat_id", "sender_id": "chat_id", "from_id": "chat_id", "cid": "chat_id",
    "chat": "chat_id", "peer_id": "chat_id", "tg_id": "chat_id", "group_id": "chat_id",
    "user_name": "first_name", "nickname": "first_name", "nick": "first_name",
    "sender": "first_name", "from_name": "first_name", "from_user": "first_name",
    "full_name": "first_name", "real_name": "first_name", "display_name": "first_name",
    "uname": "username", "tg_username": "username", "account": "username",
    "cmd": "command", "callback_data": "callback", "data": "callback",
    "arguments": "args", "new_members": "member_names",
    "media_kind": "media_type", "media_id": "file_id",
    "filename": "file_name", "media_url": "file_id", "url": "file_id",
    "response": "http_response", "resp": "http_response", "api_response": "http_response",
    "bot": "bot_name", "botname": "bot_name",
    "msg_id": "message_id", "update_id": "message_id",
}
# 中文列名同样支持自动匹配（值为 ctx 变量名，或 __time__ / __date__ 表示自动填当前时间/日期）
_AUTO_ZH_ALIASES: Dict[str, str] = {
    "内容": "text", "消息": "text", "消息内容": "text", "正文": "text", "文本": "text",
    "留言": "text", "回复内容": "text", "描述": "text",
    "聊天id": "chat_id", "会话id": "chat_id", "群id": "chat_id", "用户id": "chat_id",
    "发送者id": "chat_id", "会话": "chat_id", "聊天号": "chat_id", "聊天编号": "chat_id",
    "昵称": "first_name", "姓名": "first_name", "名字": "first_name",
    "用户昵称": "first_name", "发送人": "first_name", "用户姓名": "first_name",
    "用户名": "username", "tg用户名": "username", "账号": "username", "用户账号": "username",
    "命令": "command", "指令": "command", "参数": "args",
    "回调": "callback", "回调数据": "callback", "按钮值": "callback",
    "媒体类型": "media_type", "文件类型": "media_type", "文件": "file_name",
    "文件名": "file_name", "文件id": "file_id", "说明": "caption", "标题": "caption",
    "标签": "tag", "备注": "tag", "分类": "tag",
    "机器人": "bot_name", "机器人名称": "bot_name", "bot名称": "bot_name",
    "消息id": "message_id",
    "时间": "__time__", "创建时间": "__time__", "记录时间": "__time__",
    "添加时间": "__time__", "更新时间": "__time__", "时间戳": "__time__",
    "日期": "__date__", "创建日期": "__date__", "统计日期": "__date__",
}
_AUTO_TIME_COLS = {"created_at", "created_time", "create_time", "created",
                   "time", "timestamp", "ts", "add_time", "insert_time",
                   "updated_at", "update_time", "update_at", "modify_time",
                   "modified_at", "ctime", "mtime", "createdon", "insert_at", "save_time"}
_AUTO_DATE_COLS = {"date", "created_date", "day", "stat_date", "dt", "created_day", "insert_date"}


def _col_key(name: Any) -> str:
    return re.sub(r"[^a-z0-9_]", "_", str(name or "").strip().lower())


def _auto_field_value(col: Dict[str, Any], bot: Dict[str, Any], ctx: Dict[str, Any],
                      tag: str = "") -> Tuple[Optional[str], str]:
    """按目标表字段名自动推导该列的值与来源；返回 (None, "") 表示跳过（交给数据库自增/默认/NULL）。"""
    name = str(col.get("name") or "").strip()
    key = _col_key(name)
    raw = re.sub(r"[\s\-_]+", "", name).lower()
    dtype = str(col.get("type") or "").lower()
    default = str(col.get("default") or "")
    # 自增 / 带默认值的列交给数据库自动生成，避免 INSERT 冲突
    if "auto_increment" in str(col.get("extra") or "").lower():
        return None, ""
    if "nextval(" in default.lower():
        return None, ""
    if default not in ("", "None"):
        return None, ""
    if col.get("pk") and ("int" in dtype or "serial" in dtype):
        return None, ""

    # 1) 与上下文变量同名
    if key in ctx and key not in ("vars", "update"):
        v = ctx[key]
        return ("" if v is None else str(v))[:MAX_TEXT], "变量 " + key
    # 2) 常见同义列名（英文 + 中文）
    src = _AUTO_ALIASES.get(key) or _AUTO_ZH_ALIASES.get(raw)
    if src in ("__time__", "__date__"):
        now = datetime.datetime.now()
        if src == "__date__" or key in _AUTO_DATE_COLS:
            return now.strftime("%Y-%m-%d"), "当前日期"
        if re.search(r"(int|serial|real|num)", dtype):
            return str(int(time.time())), "当前时间戳"
        return now.strftime("%Y-%m-%d %H:%M:%S"), "当前时间"
    if src and src in ctx and str(ctx[src] or "") != "":
        return str(ctx[src])[:MAX_TEXT], "变量 " + src
    # 3) 上游节点存入的 vars.<名称>
    vars_map = ctx.get("vars") if isinstance(ctx.get("vars"), dict) else {}
    for vk, vv in vars_map.items():
        if _col_key(vk) == key or re.sub(r"[\s\-_]+", "", vk).lower() == raw:
            return str(vv or "")[:MAX_TEXT], "vars." + vk
    # 4) 时间 / 日期列
    now = datetime.datetime.now()
    if key in _AUTO_TIME_COLS:
        if re.search(r"(int|serial|real|num)", dtype):
            return str(int(time.time())), "当前时间戳"
        return now.strftime("%Y-%m-%d %H:%M:%S"), "当前时间"
    if key in _AUTO_DATE_COLS:
        return now.strftime("%Y-%m-%d"), "当前日期"
    # 5) 内置元数据
    if key == "bot_id":
        return str(bot.get("id") or ""), "Bot ID"
    if key == "tag" or raw == "标签":
        return str(tag or "")[:120], "卡片标签"
    if key == "kind":
        return "database", "记录类型"
    return None, ""


def _table_columns(conn_id: str, table: str) -> Tuple[List[Dict[str, Any]], str]:
    """读取已配置数据库中目标表的列结构；返回 (columns, 中文错误)。"""
    try:
        from ...routes.common import dbconn
    except Exception:
        return [], "数据库连接模块暂不可用"
    conf = dbconn._load_conf(conn_id, with_password=True)
    if not conf:
        return [], "目标数据库连接不存在，请先在后台「数据库与 SSH」中配置"
    kind = str(conf.get("kind") or "")
    if kind not in ("sqlite", "mysql", "postgres"):
        return [], "该类数据库暂不支持写入，请选择 SQLite / MySQL / PostgreSQL 连接"
    tbl = str(table or "").strip()
    if not tbl or not re.match(r"^[\w\u4e00-\u9fff.$]+$", tbl):
        return [], "目标表名不合法，请只使用字母、数字、下划线、中文和点"
    parts = tbl.split(".")
    pure_table = parts[-1]
    schema = parts[-2] if len(parts) > 1 else ""
    use = dict(conf)
    if kind == "mysql" and schema:
        use["dbname"] = schema
    c = None
    try:
        c, _ = dbconn._open(use, writable=False)
        cur = c.cursor()
        dbname = schema if kind == "mysql" else (use.get("dbname") or "")
        cols = dbconn._columns_info(cur, kind, dbname, schema, pure_table)
        return cols, "" if cols else "目标表不存在或没有字段：" + tbl
    except Exception as e:
        _log.warning("TG Bot 读取目标表结构失败：%s", e)
        return [], "读取目标表字段失败：" + _zh_err(e, "请检查表名与连接状态")
    finally:
        if c is not None:
            dbconn._close(c, kind)


def preview_db_columns(conn_id: str, table: str, overrides: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """预览「按字段名自动存」的匹配结果（使用示例值，不写库），供前端属性面板展示。"""
    tag = "数据库写入"
    sample = {"text": "示例消息内容", "chat_id": "123456789", "first_name": "示例用户",
              "username": "demo_user", "command": "/start", "args": "", "callback": "",
              "media_type": "", "file_id": "", "file_name": "", "caption": "",
              "member_names": "", "message_id": "1001", "bot_name": "示例 Bot",
              "http_response": "", "vars": {}}
    overrides = overrides or {}
    if not conn_id:
        auto = [("chat_id", "变量 chat_id", sample["chat_id"]),
                ("first_name", "变量 first_name", sample["first_name"]),
                ("username", "变量 username", sample["username"]),
                ("content", "变量 text（同义列）", sample["text"]),
                ("tag", "卡片标签", tag),
                ("bot_name", "变量 bot_name", sample["bot_name"]),
                ("bot_id", "Bot ID", "<当前 Bot>"),
                ("created_at", "当前时间戳", "<自动>")]
        rows = [{"name": k, "source": s, "value": v} for k, s, v in auto]
        for k, v in overrides.items():
            hit = next((r for r in rows if r["name"] == k), None)
            if hit:
                hit["value"], hit["source"] = v, "手动覆盖"
            else:
                rows.append({"name": k, "value": v, "source": "手动覆盖"})
        return {"ok": True, "table": "tgbot_saved", "columns": rows, "sample": True}

    cols, err = _table_columns(conn_id, table)
    if err:
        return {"ok": False, "error": err}
    rows, skipped = [], []
    for c in cols:
        name = str(c.get("name") or "")
        v, src = _auto_field_value(c, {"id": "<当前 Bot>"}, sample, tag)
        if name in overrides:
            v, src = overrides[name], "手动覆盖"
        if v is not None:
            rows.append({"name": name, "source": src, "value": v})
        elif name not in overrides:
            skipped.append(name)
    return {"ok": True, "table": table, "columns": rows, "skipped": skipped, "sample": True}


# ---------------------------------------------------------------------------
# 节点流执行引擎
# ---------------------------------------------------------------------------

def _match_trigger(node: Dict[str, Any], event: Dict[str, Any]) -> bool:
    t = node["type"]
    p = node.get("params") or {}
    if t == "trigger.command":
        cmd = str(p.get("command") or "").strip().lower()
        if not cmd:
            return True
        got = str(event.get("command") or "").strip().lower()
        return got == cmd if p.get("match", "exact") == "exact" else got.startswith(cmd)
    if t == "trigger.message":
        if event.get("source") == "webhook":
            return False
        mode = p.get("mode") or "all"
        kw = str(p.get("keyword") or "").strip()
        text = str(event.get("text") or "")
        if mode == "all" or not kw:
            return mode == "all"
        if mode == "contains":
            return kw.lower() in text.lower()
        if mode == "starts":
            return text.lower().startswith(kw.lower())
        if mode == "regex":
            try:
                return bool(re.search(kw, text, re.I))
            except re.error:
                return False
        return False
    if t == "trigger.callback":
        if event.get("type") != "callback":
            return False
        cb = str(p.get("callback") or "").strip()
        return (not cb) or cb == str(event.get("callback") or "")
    if t == "trigger.webhook":
        return event.get("source") == "webhook"
    if t == "trigger.media":
        want = str(p.get("media_type") or "any").strip().lower()
        got = str(event.get("media_type") or "").strip().lower()
        if not got or (want != "any" and want != got):
            return False
        kw = str(p.get("keyword") or "").strip().lower()
        if not kw:
            return True
        hay = " ".join([str(event.get("file_name") or ""), str(event.get("caption") or ""),
                        str(event.get("text") or "")]).lower()
        return kw in hay
    if t == "trigger.newmember":
        return event.get("type") == "newmember"
    return False


def _cond_true(node: Dict[str, Any], ctx: Dict[str, Any]) -> bool:
    p = node.get("params") or {}
    field = p.get("field") or "text"
    if field == "vars":
        val = str((ctx.get("vars") or {}).get(p.get("var_name") or "", ""))
    else:
        val = str(ctx.get(field, ""))
    op = p.get("op") or "contains"
    target = render_vars(p.get("value", ""), ctx)
    if op == "nonempty":
        return bool(val.strip())
    if op == "equals":
        return val.strip().lower() == target.strip().lower()
    if op == "starts":
        return val.lower().startswith(target.lower())
    if op == "regex":
        try:
            return bool(re.search(target, val, re.I))
        except re.error:
            return False
    return target.lower() in val.lower()


def _parse_keyboard(raw: str, inline: bool = True) -> Dict[str, Any]:
    """'标签:回调,标签2:回调2|下一行' 或每行一组 → Telegram keyboard 结构。"""
    rows = []
    for line in str(raw or "").replace("|", "\n").splitlines():
        line = line.strip()
        if not line:
            continue
        row = []
        for item in line.split(","):
            item = item.strip()
            if not item:
                continue
            if ":" in item:
                label, cb = item.split(":", 1)
            else:
                label, cb = item, item
            label = label.strip()[:60]
            cell = {"text": label}
            if inline:
                cell["callback_data"] = cb.strip()[:60]
            elif label == "📱":
                cell["request_contact"] = True
            row.append(cell)
        if row:
            rows.append(row)
    if not rows:
        return {}
    return {"inline_keyboard": rows} if inline else {"keyboard": rows, "resize_keyboard": True}


def _http_json(url: str, method: str, headers: Dict[str, str], body: str,
               proxy: str = "", timeout: int = 12) -> str:
    url = (url or "").strip()
    if not url.startswith(("http://", "https://")):
        return ""
    hdrs = dict(headers or {})
    data = body.encode("utf-8") if body and method != "GET" else None
    if data and not any(k.lower() == "content-type" for k in hdrs):
        hdrs["Content-Type"] = "application/json; charset=utf-8"
    req = urllib.request.Request(url, data=data, method=method or "GET", headers=hdrs)
    with _urlopen(req, proxy, timeout) as resp:
        raw = resp.read().decode("utf-8", "replace")
    return raw[:4000]


def _ai_reply(p: Dict[str, Any], ctx: Dict[str, Any]) -> str:
    prompt = render_vars(p.get("prompt", ""), ctx)
    api_key = str(p.get("api_key") or "").strip()
    api_base = (p.get("api_base") or "https://api.openai.com/v1").strip().rstrip("/")
    model = (p.get("model") or "gpt-4o-mini").strip()
    if not api_key or not api_base:
        # 未配置模型密钥：直接渲染系统提示作为兜底，避免机器人静默无响应
        return prompt or "AI 节点尚未配置 API Key / 模型。"
    payload = {"model": model, "messages": [
        {"role": "system", "content": prompt or "你是一个简洁友好的助手。"},
        {"role": "user", "content": str(ctx.get("text") or "")},
    ]}
    raw = _http_json(api_base + "/chat/completions", "POST",
                     {"Authorization": "Bearer " + api_key}, json.dumps(payload, ensure_ascii=False))
    try:
        d = json.loads(raw)
        return str(d["choices"][0]["message"]["content"])[:MAX_TEXT]
    except (ValueError, KeyError, IndexError, TypeError) as e:
        _log.warning("AI 节点返回异常：%s", e)
        return "AI 接口返回异常，请检查接口地址与密钥配置"


def run_graph(bot: Dict[str, Any], event: Dict[str, Any], dry_run: bool = False) -> Dict[str, Any]:
    """执行 bot 的可视化节点图；dry_run=True 时只推演流程，不实际调用 Telegram 发送接口。"""
    graph = _clean_graph(bot.get("graph"))
    nodes = {n["id"]: n for n in graph["nodes"]}
    outgoing: Dict[str, List[Dict[str, Any]]] = {}
    for e in graph["edges"]:
        outgoing.setdefault(e["from"], []).append(e)

    ctx = {"bot_name": bot.get("name", ""), "vars": {}, "http_response": ""}
    for k, v in event.items():
        if k not in ("vars", "update"):
            ctx[k] = v
    ctx["update"] = json.dumps(event.get("update") or {}, ensure_ascii=False)[:2000]
    ctx["chat_id"] = str(event.get("chat_id") or "")
    ctx["text"] = str(event.get("text") or "")
    ctx["first_name"] = str(event.get("first_name") or "")
    ctx["username"] = str(event.get("username") or "")
    ctx["command"] = str(event.get("command") or "")
    ctx["args"] = str(event.get("args") or "")
    ctx["callback"] = str(event.get("callback") or "")
    for extra in ("media_type", "file_id", "file_name", "caption", "member_names", "message_id"):
        ctx[extra] = str(event.get(extra) or "")

    # bot 来自 get_bot(include_token=True) 时 token 为密文；decrypt 对明文原样返回
    token = secret.decrypt(bot.get("token", ""))
    api_base = bot.get("api_base") or "https://api.telegram.org"
    proxy = bot.get("proxy") or ""

    triggers = [n for n in nodes.values() if n["type"].startswith("trigger.")]
    matched = [n for n in triggers if _match_trigger(n, event)]
    if not matched:
        return {"ok": True, "matched": False, "steps": [], "replies": [],
                "message": "没有匹配的触发节点"}

    q = deque([(n["id"], "") for n in matched])
    seen = set()
    steps: List[Dict[str, Any]] = []
    replies: List[str] = []
    error = ""

    while q and len(steps) < MAX_STEPS:
        nid, via_branch = q.popleft()
        node = nodes.get(nid)
        if not node:
            continue
        key = (nid, via_branch)
        if key in seen:
            continue
        seen.add(key)
        ntype = node["type"]
        p = node.get("params") or {}
        step = {"node": node["label"], "type": ntype, "id": nid, "status": "ok"}
        branch = ""
        try:
            if ntype == "logic.condition":
                branch = "yes" if _cond_true(node, ctx) else "no"
                step["detail"] = "分支 → " + ("是" if branch == "yes" else "否")
            elif ntype == "logic.random":
                try:
                    percent = max(0.0, min(float(p.get("percent") or 0), 100.0))
                except (ValueError, TypeError):
                    percent = 0.0
                hit = random.random() * 100 < percent
                branch = "yes" if hit else "no"
                step["detail"] = "概率 %.0f%% → %s" % (percent, "是" if hit else "否")
            elif ntype == "logic.timewindow":
                try:
                    f = max(0, min(int(float(p.get("from_hour") or 0)), 23))
                    t = max(0, min(int(float(p.get("to_hour") or 0)), 24))
                except (ValueError, TypeError):
                    f, t = 0, 24
                hour = datetime.datetime.now().hour
                hit = (f <= hour < t) if f < t else (hour >= f or hour < t)
                branch = "yes" if hit else "no"
                step["detail"] = "当前 %d 点 → %s（%d-%d 点）" % (hour, "是" if hit else "否", f, t)
            elif ntype == "logic.extract":
                var_name = str(p.get("var_name") or "match").strip() or "match"
                pattern = render_vars(str(p.get("pattern") or ""), ctx)
                found = ""
                if pattern:
                    try:
                        m = re.search(pattern, ctx["text"], re.I | re.S)
                        if m:
                            found = m.group(1) if m.lastindex else m.group(0)
                    except re.error:
                        step["status"] = "err"
                        step["detail"] = "提取规则不是有效的正则表达式"
                        error = step["detail"]
                found = found or render_vars(str(p.get("default") or ""), ctx)
                ctx.setdefault("vars", {})[var_name] = found
                step["detail"] = "提取 vars." + var_name + " = " + (found[:120] or "（空）")
            elif ntype == "logic.setvar":
                name = str(p.get("name") or "").strip()
                if name:
                    ctx.setdefault("vars", {})[name] = render_vars(p.get("value", ""), ctx)
                step["detail"] = "设置 vars." + name
            elif ntype == "logic.delay":
                sec = max(0.0, min(float(p.get("seconds") or 0), 10.0))
                time.sleep(sec)
                step["detail"] = "等待 %.1f 秒" % sec
            elif ntype == "action.reply":
                text = render_vars(p.get("text", ""), ctx)
                payload: Dict[str, Any] = {"chat_id": ctx["chat_id"] or p.get("chat_id") or "",
                                           "text": text or " "}
                if p.get("parse_mode"):
                    payload["parse_mode"] = p["parse_mode"]
                kb = _parse_keyboard(p.get("keyboard", ""))
                if kb:
                    payload["reply_markup"] = kb
                step["detail"] = "发送：" + text[:120]
                replies.append(text)
                if not dry_run:
                    res = call_api(token, "sendMessage", payload, api_base, proxy)
                    if not res.get("ok"):
                        step["status"] = "err"
                        step["detail"] = res.get("error", "发送失败")
                        error = step["detail"]
            elif ntype == "action.keyboard":
                text = render_vars(p.get("text", ""), ctx)
                kb = _parse_keyboard(p.get("buttons", ""), inline=(p.get("inline", "inline") != "reply"))
                payload = {"chat_id": ctx["chat_id"] or "", "text": text or " "}
                if kb:
                    payload["reply_markup"] = kb
                step["detail"] = "菜单：" + text[:120]
                replies.append(text)
                if not dry_run:
                    res = call_api(token, "sendMessage", payload, api_base, proxy)
                    if not res.get("ok"):
                        step["status"] = "err"
                        step["detail"] = res.get("error", "发送失败")
                        error = step["detail"]
            elif ntype == "action.ai":
                content = _ai_reply(p, ctx)
                save_as = str(p.get("save_as") or "").strip()
                if save_as:
                    ctx.setdefault("vars", {})[save_as] = content
                    step["detail"] = "写入 vars." + save_as + "：" + content[:100]
                else:
                    step["detail"] = "AI 回复：" + content[:120]
                    replies.append(content)
                    if not dry_run:
                        res = call_api(token, "sendMessage",
                                       {"chat_id": ctx["chat_id"] or "", "text": content or " "},
                                       api_base, proxy)
                        if not res.get("ok"):
                            step["status"] = "err"
                            step["detail"] = res.get("error", "发送失败")
                            error = step["detail"]
            elif ntype == "action.http":
                hdrs = _json_loads(p.get("headers", ""), {}) or {}
                if not isinstance(hdrs, dict):
                    hdrs = {}
                hdrs = {str(k): render_vars(v, ctx) for k, v in hdrs.items()}
                raw = _http_json(render_vars(p.get("url", ""), ctx), p.get("method") or "POST",
                                 hdrs, render_vars(p.get("body", ""), ctx), proxy)
                key = str(p.get("save_as") or "").strip() or "http_response"
                ctx["http_response"] = raw
                ctx.setdefault("vars", {})[key] = raw
                step["detail"] = "HTTP 响应 " + raw[:100]
            elif ntype == "action.forward":
                targets = [x.strip() for x in str(p.get("chat_id") or "").replace("，", ",").split(",") if x.strip()]
                if not targets:
                    targets = [ctx["chat_id"]]
                content = render_vars(p.get("text", ""), ctx) or ctx["text"]
                for cid in targets:
                    replies.append(content)
                    step["detail"] = "转发到 " + cid + "：" + content[:80]
                    if not dry_run:
                        res = call_api(token, "sendMessage", {"chat_id": cid, "text": content or " "},
                                       api_base, proxy)
                        if not res.get("ok"):
                            step["status"] = "err"
                            step["detail"] = res.get("error", "转发失败")
                            error = step["detail"]
            elif ntype == "action.log":
                msg = render_vars(p.get("text", ""), ctx)
                step["detail"] = "日志：" + msg[:150]
                add_log(bot.get("id", ""), "log", msg, ctx["chat_id"])
            elif ntype == "action.photo":
                items = _split_media(p.get("photo", ""), ctx)
                caption = render_vars(p.get("caption", ""), ctx)
                if not items:
                    step["detail"] = "发送图片：未填图片地址"
                elif len(items) == 1:
                    payload = {"chat_id": ctx["chat_id"] or "", "photo": items[0]}
                    if caption:
                        payload["caption"] = caption
                    step["detail"] = "发送图片：" + items[0][:90]
                    replies.append(caption or "[图片] " + items[0][:80])
                    if not dry_run:
                        res = call_api(token, "sendPhoto", payload, api_base, proxy)
                        if not res.get("ok"):
                            step["status"] = "err"
                            step["detail"] = res.get("error", "图片发送失败")
                            error = step["detail"]
                else:
                    # 多张图片合并为相册（sendMediaGroup），一条消息发送；Telegram 单组上限 10 张
                    groups = [items[i:i + 10] for i in range(0, len(items), 10)]
                    step["detail"] = "发送相册 %d 组 / 共 %d 张：%s" % (
                        len(groups), len(items), ", ".join(items[:3])[:80])
                    replies.append(caption or ("[图片×%d] " % len(items) + ", ".join(items[:3])[:80]))
                    if not dry_run:
                        for gi, chunk in enumerate(groups):
                            media = []
                            for idx, url in enumerate(chunk):
                                m = {"type": "photo", "media": url}
                                if gi == 0 and idx == 0 and caption:
                                    m["caption"] = caption
                                media.append(m)
                            res = call_api(token, "sendMediaGroup",
                                           {"chat_id": ctx["chat_id"] or "", "media": media},
                                           api_base, proxy)
                            if not res.get("ok"):
                                step["status"] = "err"
                                step["detail"] = res.get("error", "相册发送失败")
                                error = step["detail"]
                                break
            elif ntype == "action.video":
                items = _split_media(p.get("video", ""), ctx)
                caption = render_vars(p.get("caption", ""), ctx)
                stream = str(p.get("supports_streaming") or "").strip()
                step["detail"] = "发送视频：" + (", ".join(items[:3])[:90] or "（未填视频地址）")
                for idx, url in enumerate(items):
                    payload = {"chat_id": ctx["chat_id"] or "", "video": url}
                    if idx == 0 and caption:
                        payload["caption"] = caption
                    if stream in ("1", "0"):
                        payload["supports_streaming"] = (stream == "1")
                    replies.append(caption if idx == 0 and caption else "[视频] " + url[:80])
                    if not dry_run:
                        res = call_api(token, "sendVideo", payload, api_base, proxy)
                        if not res.get("ok"):
                            step["status"] = "err"
                            step["detail"] = res.get("error", "视频发送失败")
                            error = step["detail"]
                            break
            elif ntype == "action.audio":
                items = _split_media(p.get("audio", ""), ctx)
                caption = render_vars(p.get("caption", ""), ctx)
                title = render_vars(p.get("title", ""), ctx)
                performer = render_vars(p.get("performer", ""), ctx)
                step["detail"] = "发送音频：" + (", ".join(items[:3])[:90] or "（未填音频地址）")
                for idx, url in enumerate(items):
                    payload = {"chat_id": ctx["chat_id"] or "", "audio": url}
                    if idx == 0:
                        if caption:
                            payload["caption"] = caption
                        if title:
                            payload["title"] = title
                        if performer:
                            payload["performer"] = performer
                    replies.append(caption if idx == 0 and caption else "[音频] " + url[:80])
                    if not dry_run:
                        res = call_api(token, "sendAudio", payload, api_base, proxy)
                        if not res.get("ok"):
                            step["status"] = "err"
                            step["detail"] = res.get("error", "音频发送失败")
                            error = step["detail"]
                            break
            elif ntype == "action.document":
                doc = render_vars(str(p.get("document") or "").strip(), ctx)
                caption = render_vars(p.get("caption", ""), ctx)
                payload = {"chat_id": ctx["chat_id"] or "", "document": doc}
                if caption:
                    payload["caption"] = caption
                step["detail"] = "发送文件：" + (doc[:90] or "（未填文件地址）")
                if doc:
                    replies.append(caption or "[文件] " + doc[:80])
                    if not dry_run:
                        res = call_api(token, "sendDocument", payload, api_base, proxy)
                        if not res.get("ok"):
                            step["status"] = "err"
                            step["detail"] = res.get("error", "文件发送失败")
                            error = step["detail"]
            elif ntype == "action.chataction":
                act = str(p.get("action") or "typing").strip() or "typing"
                step["detail"] = "状态提示：" + act
                if not dry_run:
                    res = call_api(token, "sendChatAction",
                                   {"chat_id": ctx["chat_id"] or "", "action": act}, api_base, proxy)
                    if not res.get("ok"):
                        step["status"] = "err"
                        step["detail"] = res.get("error", "状态发送失败")
                        error = step["detail"]
            elif ntype == "action.json":
                src = str(p.get("source") or "http_response")
                raw = ctx.get(src, "")
                if isinstance(raw, str):
                    obj = _json_loads(raw, None)
                else:
                    obj = raw
                if obj is None:
                    obj = _json_loads(ctx.get("http_response", ""), None)
                if obj is None:
                    step["status"] = "err"
                    step["detail"] = "来源内容不是有效 JSON，请先接入 HTTP 接口或传入 JSON 文本"
                    error = step["detail"]
                else:
                    path = str(p.get("path") or "").strip()
                    cur = obj
                    if path:
                        for seg in path.split("."):
                            seg = seg.strip()
                            if isinstance(cur, dict):
                                cur = cur.get(seg)
                            elif isinstance(cur, list):
                                try:
                                    cur = cur[int(seg)]
                                except (ValueError, IndexError):
                                    cur = None
                            else:
                                cur = None
                            if cur is None:
                                break
                    val = "" if cur is None else (json.dumps(cur, ensure_ascii=False)
                                                 if isinstance(cur, (dict, list)) else str(cur))
                    key = str(p.get("save_as") or "json_value").strip() or "json_value"
                    ctx.setdefault("vars", {})[key] = val
                    step["detail"] = "解析 vars." + key + " = " + (val[:120] or "（空）")
            elif ntype == "action.template":
                val = render_vars(p.get("text", ""), ctx)
                key = str(p.get("save_as") or "tpl").strip() or "tpl"
                ctx.setdefault("vars", {})[key] = val
                step["detail"] = "合成 vars." + key + " = " + (val[:120] or "（空）")
            elif ntype == "action.save_message":
                content = render_vars(p.get("content", ""), ctx) or ctx["text"]
                tag = render_vars(p.get("tag", ""), ctx) or "用户消息"
                extra = {}
                if str(p.get("include_meta", "1")) != "0":
                    extra = {k: ctx.get(k, "") for k in
                             ("command", "args", "callback", "media_type", "file_id",
                              "file_name", "caption", "member_names") if ctx.get(k)}
                if dry_run:
                    step["detail"] = "推演保存用户消息 [" + tag + "]：" + content[:120]
                else:
                    sid = add_saved(bot.get("id", ""), "user_message", tag, content,
                                    ctx["chat_id"], ctx["first_name"], ctx["username"], extra,
                                    bot_name=ctx.get("bot_name", ""))
                    if not sid:
                        step["status"] = "err"
                        step["detail"] = "保存用户消息失败，请检查数据库状态"
                        error = step["detail"]
                    else:
                        step["detail"] = "已保存用户消息 [" + tag + "]：" + content[:120]
            elif ntype == "action.save_custom":
                content = render_vars(p.get("content", ""), ctx)
                tag = render_vars(p.get("tag", ""), ctx) or "自定义信息"
                extra = _parse_kv(render_vars(p.get("extra", ""), ctx)) or None
                if dry_run:
                    step["detail"] = "推演保存信息 [" + tag + "]：" + content[:120]
                else:
                    sid = add_saved(bot.get("id", ""), "custom", tag, content,
                                    ctx["chat_id"], ctx["first_name"], ctx["username"], extra,
                                    bot_name=ctx.get("bot_name", ""))
                    if not sid:
                        step["status"] = "err"
                        step["detail"] = "保存信息失败，请检查数据库状态"
                        error = step["detail"]
                    else:
                        step["detail"] = "已保存信息 [" + tag + "]：" + content[:120]
            elif ntype == "action.save_db":
                conn_id = str(p.get("conn") or "").strip()
                table = render_vars(str(p.get("table") or "tgbot_saved").strip(), ctx) or "tgbot_saved"
                tag = render_vars(p.get("tag", ""), ctx) or "数据库写入"
                # 兼容旧卡片手填的 columns 字段，统一作为「额外 / 覆盖字段」
                overrides = _parse_kv(render_vars(p.get("override") or p.get("columns") or "", ctx))
                if conn_id:
                    cols, err = _table_columns(conn_id, table)
                    if err:
                        step["status"] = "err"
                        step["detail"] = err
                        error = err
                    else:
                        columns = {}
                        for c in cols:
                            v, _ = _auto_field_value(c, bot, ctx, tag)
                            if v is not None:
                                columns[str(c.get("name") or "")] = v
                        columns.update(overrides)
                        if not columns:
                            step["status"] = "err"
                            step["detail"] = "目标表没有可自动匹配的字段，可在「额外 / 覆盖字段」中指定"
                            error = step["detail"]
                        elif dry_run:
                            step["detail"] = "推演按字段名自动写入 " + conn_id + "." + table + \
                                             "（%d 个字段：%s）" % (len(columns), ", ".join(list(columns)[:6]))
                        else:
                            err = _insert_external_db(conn_id, table, columns)
                            if err:
                                step["status"] = "err"
                                step["detail"] = err
                                error = err
                            else:
                                add_saved(bot.get("id", ""), "database", tag,
                                          columns.get("content") or columns.get("text") or
                                          json.dumps(columns, ensure_ascii=False)[:MAX_TEXT],
                                          ctx["chat_id"], ctx["first_name"], ctx["username"],
                                          {"table": table, "fields": list(columns.keys()), "auto": True},
                                          conn_id + "/" + table, bot_name=ctx.get("bot_name", ""))
                                step["detail"] = "已按字段名自动写入 " + conn_id + "." + table + \
                                                 "（%d 个字段：%s）" % (len(columns), ", ".join(list(columns)[:6]))
                else:
                    # 内置 tgbot_saved 表：按列名自动映射消息上下文
                    columns = {"chat_id": ctx["chat_id"], "first_name": ctx["first_name"],
                               "username": ctx["username"],
                               "content": ctx["text"] or ctx.get("caption", ""),
                               "tag": tag, "bot_id": str(bot.get("id") or ""),
                               "created_at": str(int(time.time()))}
                    columns.update(overrides)
                    if dry_run:
                        step["detail"] = "推演按字段名自动写入内置表 " + table + \
                                         "（%d 个字段）" % len(columns)
                    else:
                        sid = add_saved(bot.get("id", ""), "database", tag,
                                        columns.get("content") or
                                        json.dumps(columns, ensure_ascii=False)[:MAX_TEXT],
                                        columns.get("chat_id", ""), columns.get("first_name", ""),
                                        columns.get("username", ""),
                                        {"table": table, "fields": list(columns.keys()), "auto": True},
                                        "builtin/" + table, bot_name=ctx.get("bot_name", ""))
                        if not sid:
                            step["status"] = "err"
                            step["detail"] = "写入内置数据库失败，请检查数据库状态"
                            error = step["detail"]
                        else:
                            step["detail"] = "已按字段名自动写入内置表 " + table + \
                                             "（%d 个字段）" % len(columns)
            steps.append(step)
            # 分支推进：条件 / 概率 / 时间段节点只走命中的 yes/no；其余节点走所有出边
            for e in outgoing.get(nid, []):
                if branch:
                    b = e.get("branch") or "yes"
                    if b != branch:
                        continue
                    q.append((e["to"], b))
                else:
                    q.append((e["to"], ""))
        except Exception as e:
            step["status"] = "err"
            step["detail"] = _zh_err(e, "节点执行出错，请检查该节点参数配置")
            error = step["detail"]
            steps.append(step)
    return {"ok": not error, "matched": True, "steps": steps, "replies": replies,
            "error": error, "truncated": len(steps) >= MAX_STEPS}


# ---------------------------------------------------------------------------
# 入站解析（getUpdates / Webhook）
# ---------------------------------------------------------------------------

def event_from_update(upd: Dict[str, Any]) -> Dict[str, Any]:
    """把 Telegram Update 归一化为节点流执行上下文。"""
    if not isinstance(upd, dict):
        return {}
    if "callback_query" in upd:
        cq = upd["callback_query"] or {}
        frm = cq.get("from") or {}
        msg = cq.get("message") or cq.get("message_reply") or {}
        chat = msg.get("chat") or {}
        return {"type": "callback", "source": "telegram",
                "callback": str(cq.get("data") or ""),
                "text": str(msg.get("text") or cq.get("data") or ""),
                "message_id": str(msg.get("message_id") or cq.get("message_id") or ""),
                "chat_id": str(chat.get("id") or ""),
                "first_name": str(frm.get("first_name") or ""),
                "username": str(frm.get("username") or ""),
                "command": "", "args": "", "update": upd}
    msg = upd.get("message") or upd.get("edited_message") or upd.get("channel_post") or {}
    if not isinstance(msg, dict):
        msg = {}
    frm = msg.get("from") or {}
    chat = msg.get("chat") or {}
    base = {"source": "telegram",
            "chat_id": str(chat.get("id") or ""),
            "message_id": str(msg.get("message_id") or ""),
            "first_name": str(frm.get("first_name") or ""),
            "username": str(frm.get("username") or ""),
            "command": "", "args": "", "media_type": "", "file_id": "",
            "file_name": "", "caption": "", "member_names": "", "update": upd}
    # 新成员入群
    newcomers = msg.get("new_chat_members")
    if isinstance(newcomers, list) and newcomers:
        names = []
        for u in newcomers:
            if isinstance(u, dict):
                names.append(str(u.get("first_name") or u.get("username") or "").strip())
        base.update({"type": "newmember", "member_names": ", ".join(x for x in names if x),
                     "text": "新成员：" + ", ".join(x for x in names if x)})
        return base
    # 媒体 / 文件
    media_type, media_obj = "", None
    for key in ("photo", "document", "video", "audio", "voice", "sticker"):
        val = msg.get(key)
        if val:
            media_type = key
            media_obj = val[-1] if (key == "photo" and isinstance(val, list) and val) else val
            break
    caption = str(msg.get("caption") or "")
    text = str(msg.get("text") or caption or "")
    if text.startswith("/"):
        parts = text.split(None, 1)
        base["command"] = parts[0].split("@")[0].lower()
        base["args"] = parts[1] if len(parts) > 1 else ""
    if isinstance(media_obj, dict):
        base.update({"media_type": media_type,
                     "file_id": str(media_obj.get("file_id") or ""),
                     "file_name": str(media_obj.get("file_name") or media_obj.get("file_unique_id") or "")})
    base.update({"type": "message", "text": text, "caption": caption})
    return base


def handle_update(bot: Dict[str, Any], upd: Dict[str, Any]) -> Dict[str, Any]:
    ev = event_from_update(upd)
    if not ev:
        return {"ok": False, "error": "无效 Update"}
    label = ev["text"] or ("[按钮] " + ev["callback"])
    add_log(bot["id"], "in", label, ev["chat_id"], "来自 Telegram getUpdates")
    res = run_graph(bot, ev)
    for reply in res.get("replies") or []:
        add_log(bot["id"], "out", reply, ev["chat_id"], "节点流输出")
    if res.get("error"):
        add_log(bot["id"], "err", res["error"], ev["chat_id"])
    with store_db.store_tx() as conn:
        conn.execute("UPDATE tgbot_bots SET msg_count=msg_count+1, last_run_at=? WHERE id=?",
                     (time.time(), bot["id"]))
    return res


def handle_webhook(bot_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    bot = get_bot(bot_id, include_token=True)
    if not bot:
        return {"ok": False, "error": "Bot 不存在"}
    if "update_id" in body and ("message" in body or "callback_query" in body):
        return handle_update(bot, body)
    # 普通 JSON 推送：把主体渲染为 {{text}}，可指定 chat_id
    text = body.get("text") or body.get("message") or json.dumps(body, ensure_ascii=False)
    ev = {"type": "newmember" if body.get("type") == "newmember" else "message",
          "source": "webhook", "text": str(text)[:MAX_TEXT],
          "chat_id": str(body.get("chat_id") or ""),
          "message_id": str(body.get("message_id") or ""),
          "first_name": str(body.get("first_name") or "Webhook"),
          "username": str(body.get("username") or ""),
          "command": "", "args": "",
          "media_type": str(body.get("media_type") or ""),
          "file_id": str(body.get("file_id") or ""),
          "file_name": str(body.get("file_name") or ""),
          "caption": str(body.get("caption") or ""),
          "member_names": str(body.get("member_names") or ""),
          "update": body}
    add_log(bot_id, "in", ev["text"], ev["chat_id"], "来自 Webhook")
    res = run_graph(bot, ev)
    for reply in res.get("replies") or []:
        add_log(bot_id, "out", reply, ev["chat_id"], "Webhook 输出")
    if res.get("error"):
        add_log(bot_id, "err", res["error"], ev["chat_id"])
    return res


# ---------------------------------------------------------------------------
# 后台 getUpdates 轮询管理
# ---------------------------------------------------------------------------

_WORKERS: Dict[str, Dict[str, Any]] = {}
_WLOCK = threading.RLock()


def _fingerprint(bot: Dict[str, Any]) -> str:
    return "|".join([bot.get("token", ""), bot.get("api_base", ""), bot.get("proxy", "")])


def _worker_loop(bot_id: str, stop_evt: threading.Event, fp: str) -> None:
    err_streak = 0
    while not stop_evt.is_set():
        bot = get_bot(bot_id, include_token=True)
        if not bot or not bot.get("enabled") or _fingerprint(bot) != fp:
            return
        try:
            res = call_api(bot["token"], "getUpdates",
                           {"offset": int(bot.get("update_offset") or 0), "timeout": 10,
                            "allowed_updates": ["message", "edited_message", "channel_post", "callback_query"]},
                           bot.get("api_base"), bot.get("proxy"), timeout=15)
            if not res.get("ok"):
                err_streak += 1
                err = str(res.get("error") or "连接异常，请检查网络或 Token 配置")
                with store_db.store_tx() as conn:
                    conn.execute("UPDATE tgbot_bots SET status=?, last_error=? WHERE id=?",
                                 ("连接异常", err[:300], bot_id))
                if err_streak == 1:
                    add_log(bot_id, "err", err[:300], "", "getUpdates 失败")
                stop_evt.wait(min(30, 3 + err_streak * 3))
                continue
            err_streak = 0
            updates = res.get("result") or []
            for upd in updates:
                if not isinstance(upd, dict) or "update_id" not in upd:
                    continue
                set_offset(bot_id, int(upd["update_id"]) + 1)
                fresh = get_bot(bot_id, include_token=True)
                if fresh:
                    try:
                        handle_update(fresh, upd)
                    except Exception as e:
                        add_log(bot_id, "err", _zh_err(e, "处理消息异常，请检查节点配置")[:300], "", "处理 Update 异常")
            with store_db.store_tx() as conn:
                conn.execute("UPDATE tgbot_bots SET status=?, last_error=? WHERE id=?",
                             ("运行中", "", bot_id))
        except Exception as e:
            err_streak += 1
            err = _zh_err(e, "连接异常，请检查网络或 Token 配置")[:300]
            with store_db.store_tx() as conn:
                conn.execute("UPDATE tgbot_bots SET status=?, last_error=? WHERE id=?",
                             ("连接异常", err, bot_id))
            if err_streak == 1:
                add_log(bot_id, "err", err, "", "getUpdates 异常")
            stop_evt.wait(min(30, 3 + err_streak * 3))


def sync_workers() -> Dict[str, Any]:
    """按数据库启用状态启动 / 停止 / 重启各 bot 的轮询线程（幂等）。"""
    try:
        bots = list_bots(include_token=True)
    except Exception as e:
        _log.warning("TG Bot 同步轮询线程失败：%s", e)
        return {"running": 0}
    want = {b["id"]: _fingerprint(b) for b in bots if b.get("enabled") and b.get("has_token")}
    with _WLOCK:
        for bid in list(_WORKERS.keys()):
            w = _WORKERS[bid]
            if bid not in want or want[bid] != w["fp"]:
                w["stop"].set()
                _WORKERS.pop(bid, None)
        for bid, fp in want.items():
            if bid in _WORKERS:
                continue
            stop_evt = threading.Event()
            th = threading.Thread(target=_worker_loop, args=(bid, stop_evt, fp),
                                  name="tgbot-%s" % bid, daemon=True)
            _WORKERS[bid] = {"stop": stop_evt, "fp": fp, "thread": th}
            th.start()
        return {"running": len(_WORKERS)}


def start_all() -> None:
    sync_workers()


def stop_all() -> None:
    with _WLOCK:
        for w in _WORKERS.values():
            w["stop"].set()
        _WORKERS.clear()


def worker_status() -> Dict[str, Any]:
    with _WLOCK:
        return {"running": len(_WORKERS), "ids": list(_WORKERS.keys())}
