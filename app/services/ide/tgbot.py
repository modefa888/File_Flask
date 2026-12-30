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
import hashlib
import json
import os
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
from ..common import bot_db


def _ensure_bot_data(bot_id: str) -> None:
    """确保 Bot 独立数据文件存在；文件首次创建时迁移主库遗留数据。
    Bot 运行数据（消息/日志/保存记录/用户列表）一律存独立 sqlite 文件，
    与主库后端（sqlite / mysql）无关；主库只保留 Bot 注册表。"""
    if not bot_id:
        return
    try:
        if bot_db.ensure_bot_db(bot_id):
            bot_db.migrate_bot_data(bot_id)
    except Exception as e:
        _log.warning("TG Bot 独立数据文件准备失败（bot=%s）：%s", bot_id, e)


def _bot_tx(bot_id: str):
    """Bot 数据写事务：固定走 Bot 独立 sqlite 数据文件。"""
    return bot_db.bot_tx(bot_id)


def _bot_conn(bot_id: str):
    """Bot 数据读连接：固定走 Bot 独立 sqlite 数据文件。"""
    return bot_db.bot_conn(bot_id)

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
    {"id": "group", "name": "群管理机器人", "icon": "bi-shield-lock", "color": "#fb923c",
     "desc": "入群欢迎、加群审批、禁言/踢人、置顶/删消息、群设置与关键词过滤，开箱即用的群管闭环"},
    {"id": "flow", "name": "空白自定义流程", "icon": "bi-diagram-3", "color": "#94a3b8",
     "desc": "从零开始拖拽节点与连线，自由编排任意机器人逻辑"},
    # ---------- 测试机器人（按全部 29 张卡片编排的开箱即用示例） ----------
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
     "group": "test", "desc": "全部卡片摆在同一画布，逐张查看与自由连线"},
]

NODE_CATALOG = [
    # ---------- 触发器 ----------
    {"type": "trigger.command", "name": "命令触发", "group": "trigger", "icon": "bi-terminal", "color": "#38bdf8",
     "desc": "用户发送指定命令时触发，如 /start；可限制管理员/普通用户与私聊/群聊",
     "fields": [
         {"key": "command", "label": "命令", "type": "text", "placeholder": "/start", "value": "/start"},
         {"key": "match", "label": "匹配方式", "type": "select", "options": ["exact", "prefix"], "value": "exact"},
         {"key": "allowed_roles", "label": "使用权限", "type": "select",
          "options": ["所有人", "仅管理员", "仅普通用户"], "value": "所有人"},
         {"key": "allowed_chats", "label": "聊天类型", "type": "select",
          "options": ["全部", "仅私聊", "仅群聊"], "value": "全部"},
         {"key": "admin_ids", "label": "管理员 ID", "type": "text", "value": "",
          "placeholder": "Telegram 数字用户 ID，逗号分隔；用于「仅管理员 / 仅普通用户」判定"},
     ]},
    {"type": "trigger.message", "name": "消息触发", "group": "trigger", "icon": "bi-chat-left-text", "color": "#22d3ee",
     "desc": "按全部 / 包含 / 前缀 / 正则匹配任意消息",
     "fields": [
         {"key": "mode", "label": "匹配方式", "type": "select",
          "options": ["all", "contains", "starts", "regex"], "value": "all"},
         {"key": "keyword", "label": "关键字 / 正则", "type": "text", "placeholder": "留空表示匹配全部"},
     ]},
    {"type": "trigger.callback", "name": "按钮回调", "group": "trigger", "icon": "bi-hand-index-thumb", "color": "#60a5fa",
     "desc": "用户点击内联键盘按钮（callback_data）时触发；可写多个值，支持前缀 / 正则与动态参数",
     "fields": [
         {"key": "callback", "label": "回调数据", "type": "textarea", "rows": 2,
          "placeholder": "可写多个，换行 / 逗号 / 竖线分隔；如 help,status,about 或 del:,page:；留空匹配全部按钮"},
         {"key": "mode", "label": "匹配方式", "type": "select",
          "options": ["exact", "starts", "contains", "regex"], "value": "exact",
          "option_labels": {"exact": "精确（默认）", "starts": "前缀 · 动态参数",
                            "contains": "包含", "regex": "正则"}},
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
    {"type": "trigger.join_request", "name": "加群申请", "group": "trigger", "icon": "bi-person-check", "color": "#34d399",
     "desc": "用户申请加入群组 / 频道时触发，可交给「频道与加群管理」自动或手动审批",
     "fields": [
         {"key": "chat_filter", "label": "限定群 / 频道 ID", "type": "text", "placeholder": "留空匹配全部申请"},
     ]},
    {"type": "trigger.channel_post", "name": "频道帖子", "group": "trigger", "icon": "bi-megaphone", "color": "#38bdf8",
     "desc": "频道发布新帖子时触发，可按帖子文字过滤",
     "fields": [
         {"key": "mode", "label": "匹配方式", "type": "select",
          "options": ["all", "contains", "starts", "regex"], "value": "all"},
         {"key": "keyword", "label": "关键字 / 正则", "type": "text", "placeholder": "留空表示匹配全部帖子"},
     ]},
    {"type": "trigger.edited_message", "name": "编辑消息", "group": "trigger", "icon": "bi-pencil-square", "color": "#94a3b8",
     "desc": "用户编辑已发送的消息后触发，可按编辑后的文字过滤",
     "fields": [
         {"key": "mode", "label": "匹配方式", "type": "select",
          "options": ["all", "contains", "starts", "regex"], "value": "all"},
         {"key": "keyword", "label": "关键字 / 正则", "type": "text", "placeholder": "留空表示匹配全部"},
     ]},
    {"type": "trigger.left_member", "name": "成员退群", "group": "trigger", "icon": "bi-person-dash", "color": "#fb7185",
     "desc": "群成员退出群组时触发，可记录退群或发送通知",
     "fields": [
         {"key": "note", "label": "说明", "type": "text", "placeholder": "可用 {{first_name}} 记录退群用户"},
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
         {"key": "keyboard", "label": "按钮（可选）", "type": "textarea", "rows": 4,
          "placeholder": "每行一组（同组多个按钮用逗号分隔，可并排显示）：\n帮助:help\n是:yes,否:no\n跳转链接:https://example.com、加群:@mygroup（值写成网址或 @群/频道 即为跳转按钮）"},
         {"key": "layout", "label": "按钮布局", "type": "select",
          "options": ["自动（按输入分行）", "每行 1 个（竖排）", "每行 2 个", "每行 3 个", "每行 4 个", "全部排成一行"],
          "value": "自动（按输入分行）"},
     ]},
    {"type": "action.keyboard", "name": "按钮菜单", "group": "action", "icon": "bi-grid", "color": "#a78bfa",
     "desc": "发送带内联 / 自定义键盘的菜单消息",
     "fields": [
         {"key": "text", "label": "菜单标题", "type": "text", "value": "请选择操作："},
         {"key": "buttons", "label": "按钮定义", "type": "textarea", "rows": 4,
          "value": "查看状态:status,帮助:help\n返回:back",
          "placeholder": "每行一组，同组多个按钮用逗号分隔：\n查看状态:status,帮助:help\n跳转链接:https://example.com、加群:@mygroup（自动识别为跳转按钮）"},
         {"key": "layout", "label": "按钮布局", "type": "select",
          "options": ["自动（按输入分行）", "每行 1 个（竖排）", "每行 2 个", "每行 3 个", "每行 4 个", "全部排成一行"],
          "value": "自动（按输入分行）"},
         {"key": "inline", "label": "键盘类型", "type": "select",
          "options": ["inline", "reply"], "value": "inline"},
     ]},
    {"type": "action.setmenu", "name": "菜单设置", "group": "action", "icon": "bi-list-task", "color": "#3390ec",
     "desc": "设置 Telegram 底部蓝色「菜单」按钮与命令列表（setMyCommands）",
     "fields": [
         {"key": "commands", "label": "命令列表（每行：/命令 说明）", "type": "textarea", "rows": 5,
          "value": "/start 😀欢迎命令\n/mediagroups 查看多媒体消息列表（管理员）\n"
                   "/single-videos 查看单视频消息列表（管理员）\n/addchannel 将频道添加到管理（频道内使用）",
          "placeholder": "/start 😀欢迎命令\n/help 查看帮助（管理员）\n每行一条，可用空格或冒号分隔命令与说明"},
         {"key": "scope", "label": "生效范围", "type": "select",
          "options": ["所有聊天", "仅私聊", "仅群聊", "仅群管理员"], "value": "所有聊天"},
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
    {"type": "action.media_nav", "name": "媒体导航", "group": "action",
     "icon": "bi-collection-play", "color": "#38bdf8",
     "desc": "扫描服务器媒体目录，自动生成分类 + 分页按钮菜单，点击条目直接发送文件（按钮回调自动接管，无需额外连线）",
     "fields": [
         {"key": "title", "label": "菜单标题", "type": "text", "value": "🎬 媒体导航",
          "placeholder": "支持 {{vars}} 变量"},
         {"key": "dir_path", "label": "媒体根目录", "type": "text", "value": "",
          "placeholder": "服务器上的目录，如 /media/文件卷/电影"},
         {"key": "mode", "label": "分类方式", "type": "select",
          "options": ["按子目录分类", "按扩展名分类", "全部平铺"], "value": "按子目录分类"},
         {"key": "per_page", "label": "每页条目数", "type": "text", "value": "8",
          "placeholder": "1-30"},
         {"key": "send_kind", "label": "点击条目后", "type": "select",
          "options": ["发送视频", "发送图片", "发送文件"], "value": "发送视频"},
         {"key": "caption", "label": "发送说明文字", "type": "text", "value": "",
          "placeholder": "留空不附带；支持 {{file_name}} {{file_size}}"},
     ]},
    {"type": "action.video_manage", "name": "单个视频管理", "group": "action",
     "icon": "bi-camera-reels", "color": "#fb7185",
     "desc": "列出目录中的视频文件（分页按钮），点击发送视频；配置管理员 ID 后可点 🗑 删除文件",
     "fields": [
         {"key": "title", "label": "列表标题", "type": "text", "value": "📹 视频管理"},
         {"key": "dir_path", "label": "视频目录", "type": "text", "value": "",
          "placeholder": "服务器上的目录，如 /media/文件卷/视频"},
         {"key": "per_page", "label": "每页条目数", "type": "text", "value": "6",
          "placeholder": "1-30"},
         {"key": "admin_ids", "label": "管理员 ID（可删除）", "type": "text", "value": "",
          "placeholder": "Telegram 数字用户 ID，逗号分隔；留空则不显示删除按钮"},
     ]},
    {"type": "action.channel_manage", "name": "频道与加群管理", "group": "action",
     "icon": "bi-megaphone", "color": "#f59e0b",
     "desc": "自动 / 手动审批加群申请；接在命令后可查看频道信息与待审批列表并点按钮批准 / 拒绝（回调自动接管）",
     "fields": [
         {"key": "mode", "label": "审批模式", "type": "select",
          "options": ["自动批准", "手动审批"], "value": "自动批准"},
         {"key": "chat_ids", "label": "适用频道 / 群 ID", "type": "text", "value": "",
          "placeholder": "逗号分隔，留空表示全部；如 -1001234567890"},
         {"key": "welcome", "label": "批准后欢迎语", "type": "textarea", "rows": 2,
          "value": "欢迎 {{first_name}} 加入！",
          "placeholder": "私聊发送给被批准的用户，支持 {{first_name}} {{username}}"},
         {"key": "admin_ids", "label": "审批管理员 ID", "type": "text", "value": "",
          "placeholder": "Telegram 数字用户 ID，逗号分隔；留空则任何人都可点审批按钮（不推荐）"},
     ]},
    {"type": "action.user_manage", "name": "用户管理", "group": "action",
     "icon": "bi-people-fill", "color": "#a78bfa",
     "desc": "查看使用过本 Bot 的用户统计与列表，自定义管理员、拉黑 / 解封、群发通知（按钮回调自动接管，无需额外连线）",
     "fields": [
         {"key": "title", "label": "菜单标题", "type": "text", "value": "👥 用户管理"},
         {"key": "admin_ids", "label": "超级管理员 ID", "type": "text", "value": "",
          "placeholder": "Telegram 数字用户 ID，逗号分隔；这些用户可管理名单/拉黑/群发，留空则仅已登记管理员可操作"},
         {"key": "per_page", "label": "每页用户数", "type": "text", "value": "8",
          "placeholder": "1-20"},
         {"key": "allow_broadcast", "label": "允许群发通知", "type": "select",
          "options": ["允许", "禁止"], "value": "允许"},
     ]},
    {"type": "action.edit_message", "name": "编辑消息", "group": "action", "icon": "bi-pencil-square", "color": "#38bdf8",
     "desc": "修改已发送消息的文字或内联按钮，留空消息 ID 表示编辑当前消息",
     "fields": [
         {"key": "message_id", "label": "消息 ID", "type": "text", "placeholder": "留空 = 当前消息"},
         {"key": "text", "label": "新的消息内容", "type": "textarea", "rows": 3, "placeholder": "支持 {{变量}}；留空则只更新按钮"},
         {"key": "keyboard", "label": "新内联按钮（可选）", "type": "textarea", "rows": 3, "placeholder": "每行一组，例：查看:cb_view"},
     ]},
    {"type": "action.delete_message", "name": "删除消息", "group": "action", "icon": "bi-trash3", "color": "#fb7185",
     "desc": "删除指定消息（留空消息 ID 表示删除当前消息），需机器人有删除权限",
     "fields": [
         {"key": "message_id", "label": "消息 ID", "type": "text", "placeholder": "留空 = 当前消息"},
     ]},
    {"type": "action.answer_callback", "name": "回调应答", "group": "action", "icon": "bi-reply", "color": "#2dd4bf",
     "desc": "回应按钮回调，弹出提示或结束加载状态（可与按钮回调触发器配合）",
     "fields": [
         {"key": "text", "label": "提示文字", "type": "text", "placeholder": "已处理"},
         {"key": "show_alert", "label": "弹窗提醒", "type": "select", "options": ["否", "是"], "value": "否"},
     ]},
    {"type": "action.poll", "name": "发送投票", "group": "action", "icon": "bi-bar-chart", "color": "#f59e0b",
     "desc": "发送投票卡片（问题 + 多个选项，支持匿名 / 多选）",
     "fields": [
         {"key": "question", "label": "投票问题", "type": "text", "placeholder": "今天吃什么？"},
         {"key": "options", "label": "选项（每行一个）", "type": "textarea", "rows": 4, "value": "选项一\n选项二"},
         {"key": "anonymous", "label": "匿名投票", "type": "select", "options": ["匿名", "实名"], "value": "匿名"},
         {"key": "multiple", "label": "多选", "type": "select", "options": ["单选", "多选"], "value": "单选"},
     ]},
    {"type": "action.lottery", "name": "抽奖", "group": "action", "icon": "bi-gift", "color": "#ec4899",
     "desc": "发起抽奖（按钮 / 关键词 / 群消息数报名，定时或满人数开奖）或即时抽取名单；支持 {{变量}} 与结果写入变量",
     "fields": [
         {"key": "flow", "label": "抽奖模式", "type": "select",
          "options": ["即时开奖", "发起抽奖"], "value": "即时开奖"},
         {"key": "title", "label": "活动标题", "type": "text", "value": "🎉 抽奖结果",
          "placeholder": "发起抽奖时作为活动公告标题展示给群成员"},
         {"key": "desc", "label": "活动说明 / 奖品", "type": "textarea", "rows": 2,
          "placeholder": "如：一等奖 1 名 · 奖励 100 元红包；支持 {{变量}}",
          "when": [{"flow": ["发起抽奖"]}]},
         {"key": "join_mode", "label": "参与方式", "type": "select",
          "options": ["点击按钮参与", "发送关键词参与", "按钮+关键词", "群消息计数参与", "按名单参与"],
          "value": "点击按钮参与",
          "when": [{"flow": ["发起抽奖"]}]},
         {"key": "keyword", "label": "参与关键词（多个用逗号/换行）", "type": "text", "value": "我要抽奖",
          "placeholder": "全员发送关键词即报名，多个关键词用逗号分隔",
          "when": [{"flow": ["发起抽奖"], "join_mode": ["发送关键词参与", "按钮+关键词"]}]},
         {"key": "keyword_match", "label": "关键词匹配方式", "type": "select",
          "options": ["包含", "精确", "开头", "正则"], "value": "包含",
          "when": [{"flow": ["发起抽奖"], "join_mode": ["发送关键词参与", "按钮+关键词"]}]},
         {"key": "min_messages", "label": "群消息数量门槛（条）", "type": "number", "value": "10",
          "placeholder": "用户在本群发满该条数自动获得参与资格",
          "when": [{"flow": ["发起抽奖"], "join_mode": ["群消息计数参与"]}]},
         {"key": "join_btn", "label": "参与按钮文字", "type": "text", "value": "🎉 我要参与",
          "when": [{"flow": ["发起抽奖"], "join_mode": ["点击按钮参与", "按钮+关键词"]}]},
         {"key": "draw_trigger", "label": "开奖条件", "type": "select",
          "options": ["满足人数开奖", "指定时间开奖", "时间或人数先到", "手动开奖"],
          "value": "满足人数开奖",
          "when": [{"flow": ["发起抽奖"]}]},
         {"key": "target_count", "label": "开奖参与人数", "type": "number", "value": "10",
          "placeholder": "报名人数达到该值自动开奖",
          "when": [{"flow": ["发起抽奖"], "draw_trigger": ["满足人数开奖", "时间或人数先到"]}]},
         {"key": "draw_time", "label": "开奖时间", "type": "text", "value": "+30分钟",
          "placeholder": "支持 +30分钟 / 2小时 / 2026-12-31 20:00 / 20:00",
          "when": [{"flow": ["发起抽奖"], "draw_trigger": ["指定时间开奖", "时间或人数先到"]}]},
         {"key": "draw_btn", "label": "开奖按钮文字", "type": "text", "value": "🏁 立即开奖",
          "when": [{"flow": ["发起抽奖"]}]},
         {"key": "admin_only_draw", "label": "仅管理员可点开奖按钮", "type": "select",
          "options": ["是", "否"], "value": "是",
          "when": [{"flow": ["发起抽奖"]}]},
         {"key": "allow_rejoin", "label": "允许重复报名", "type": "select",
          "options": ["否", "是"], "value": "否",
          "when": [{"flow": ["发起抽奖"]}]},
         {"key": "session_tag", "label": "活动标识（同群多活动）", "type": "text", "value": "",
          "placeholder": "可选，留空为默认活动；不同标识可在同群并行多个抽奖",
          "when": [{"flow": ["发起抽奖"]}]},
         {"key": "mode", "label": "抽奖算法（发起抽奖从报名者中抽取，随机数字仅即时开奖可用）", "type": "select",
          "options": ["随机抽取", "可重复抽取", "权重抽取", "顺序轮流", "全员中奖", "随机数字"],
          "value": "随机抽取"},
         {"key": "participants", "label": "参与者名单（每行一个）", "type": "textarea", "rows": 5,
          "value": "张三\n李四\n王五\n赵六",
          "placeholder": "每行一个，也支持逗号 / 顿号分隔；权重抽取可写「名字:3」；支持 {{vars.member_names}}",
          "when": [{"flow": ["即时开奖"]}, {"flow": ["发起抽奖"], "join_mode": ["按名单参与"]}]},
         {"key": "count", "label": "中奖人数 / 个数", "type": "number", "value": "1"},
         {"key": "range", "label": "数字范围（随机数字算法）", "type": "text", "value": "1-100",
          "placeholder": "如 1-100 或 1~100",
          "when": [{"mode": ["随机数字"]}]},
         {"key": "shuffle", "label": "打乱中奖顺序", "type": "select", "options": ["否", "是"], "value": "否"},
         {"key": "save_as", "label": "结果存入变量名", "type": "text", "value": "lottery",
          "placeholder": "下游可用 {{vars.lottery}} / {{vars.lottery.winner}} 读取"},
     ]},
    {"type": "action.lottery_setup", "name": "抽奖设置", "group": "action", "icon": "bi-sliders2", "color": "#db2777",
     "desc": "在 Telegram 聊天里用按钮/对话自定义设置抽奖条件（参与方式、开奖条件、名额、标题等）并一键发起，建议接在 /抽奖 命令后",
     "fields": [
         {"key": "title", "label": "默认活动标题", "type": "text", "value": "🎉 群抽奖活动",
          "placeholder": "进入设置时的默认标题，用户可在 TG 里改"},
         {"key": "desc", "label": "默认活动说明 / 奖品", "type": "textarea", "rows": 2,
          "placeholder": "如：一等奖 100 元红包；支持 {{变量}}"},
         {"key": "join_mode", "label": "默认参与方式", "type": "select",
          "options": ["点击按钮参与", "发送关键词参与", "按钮+关键词", "群消息计数参与", "按名单参与"],
          "value": "点击按钮参与"},
         {"key": "keyword", "label": "默认参与关键词", "type": "text", "value": "我要抽奖"},
         {"key": "min_messages", "label": "默认发言门槛（条）", "type": "number", "value": "10"},
         {"key": "draw_trigger", "label": "默认开奖条件", "type": "select",
          "options": ["满足人数开奖", "指定时间开奖", "时间或人数先到", "手动开奖"],
          "value": "满足人数开奖"},
         {"key": "target_count", "label": "默认开奖人数", "type": "number", "value": "10"},
         {"key": "draw_time", "label": "默认开奖时间", "type": "text", "value": "+30分钟",
          "placeholder": "支持 +30分钟 / 2小时 / 2026-12-31 20:00 / 20:00"},
         {"key": "count", "label": "默认中奖名额", "type": "number", "value": "1"},
         {"key": "admin_only_draw", "label": "仅管理员可点开奖按钮", "type": "select",
          "options": ["是", "否"], "value": "是"},
         {"key": "admin_only_setup", "label": "仅管理员可设置抽奖", "type": "select",
          "options": ["是", "否"], "value": "是",
          "placeholder": "设为「是」时普通用户点设置/输入参数会被拦截"},
         {"key": "allow_rejoin", "label": "允许重复报名", "type": "select",
          "options": ["否", "是"], "value": "否"},
         {"key": "save_as", "label": "结果存入变量名", "type": "text", "value": "lottery"},
     ]},
    {"type": "action.location", "name": "发送位置", "group": "action", "icon": "bi-geo-alt", "color": "#34d399",
     "desc": "发送地理位置卡片（经纬度，可选地点名称）",
     "fields": [
         {"key": "latitude", "label": "纬度", "type": "text", "value": "39.9087"},
         {"key": "longitude", "label": "经度", "type": "text", "value": "116.3975"},
         {"key": "title", "label": "地点名称", "type": "text", "placeholder": "可选，如：天安门"},
     ]},
    {"type": "action.contact", "name": "发送联系人", "group": "action", "icon": "bi-person-lines-fill", "color": "#60a5fa",
     "desc": "发送联系人名片（姓名 + 电话）",
     "fields": [
         {"key": "phone_number", "label": "电话号码", "type": "text", "placeholder": "+8613800000000"},
         {"key": "first_name", "label": "名字", "type": "text", "placeholder": "客服"},
         {"key": "last_name", "label": "姓氏", "type": "text", "placeholder": "可选"},
     ]},
    {"type": "action.member_manage", "name": "群成员管理", "group": "action", "icon": "bi-shield-lock", "color": "#fb923c",
     "desc": "禁言 / 解禁 / 移出群聊 / 封禁 / 解封 / 设管理员（默认操作当前用户，可配管理员 ID 限制）",
     "fields": [
         {"key": "action", "label": "操作", "type": "select",
          "options": ["禁言", "解除禁言", "移出群聊", "封禁", "解除封禁", "设为管理员", "取消管理员"], "value": "禁言"},
         {"key": "chat_id", "label": "群 / 频道 ID", "type": "text", "placeholder": "留空 = 当前聊天"},
         {"key": "user_id", "label": "目标用户 ID", "type": "text", "placeholder": "留空 = 当前用户"},
         {"key": "minutes", "label": "禁言分钟数", "type": "number", "value": "10"},
         {"key": "admin_ids", "label": "允许操作的管理员 ID", "type": "text", "placeholder": "可选，逗号分隔"},
     ]},
    {"type": "action.pin_message", "name": "置顶消息", "group": "action", "icon": "bi-pin-angle", "color": "#f472b6",
     "desc": "置顶或取消置顶消息（默认当前消息），需机器人有置顶权限",
     "fields": [
         {"key": "action", "label": "操作", "type": "select", "options": ["置顶", "取消置顶"], "value": "置顶"},
         {"key": "chat_id", "label": "群 / 频道 ID", "type": "text", "placeholder": "留空 = 当前聊天"},
         {"key": "message_id", "label": "消息 ID", "type": "text", "placeholder": "留空 = 当前消息"},
         {"key": "silent", "label": "静默置顶", "type": "select", "options": ["否", "是"], "value": "否"},
     ]},
    {"type": "action.chat_info", "name": "群组/频道信息", "group": "action", "icon": "bi-info-circle", "color": "#38bdf8",
     "desc": "查询群组 / 频道信息、成员数或成员身份，可存入变量供后续判断",
     "fields": [
         {"key": "chat_id", "label": "群 / 频道 ID", "type": "text", "placeholder": "留空 = 当前聊天"},
         {"key": "user_id", "label": "查询成员 ID", "type": "text", "placeholder": "可选，填写后查询该成员身份"},
         {"key": "save_as", "label": "存入变量名", "type": "text", "value": "chat_info"},
     ]},
    {"type": "action.group_settings", "name": "群设置", "group": "action", "icon": "bi-gear-wide-connected", "color": "#f59e0b",
     "desc": "修改群名称 / 群简介、生成邀请链接、全员禁言 / 解禁、设置管理员头衔、查看管理员列表（需机器人为群管理员且有对应权限）",
     "fields": [
         {"key": "action", "label": "操作", "type": "select",
          "options": ["修改群名称", "修改群简介", "生成邀请链接", "全员禁言", "解除全员禁言",
                      "设置管理员头衔", "管理员列表"], "value": "修改群名称"},
         {"key": "chat_id", "label": "群 ID", "type": "text", "placeholder": "留空 = 当前聊天"},
         {"key": "value", "label": "名称 / 简介 / 头衔", "type": "text",
          "placeholder": "修改群名称、群简介或管理员头衔时填写，支持 {{变量}}"},
         {"key": "user_id", "label": "目标管理员 ID", "type": "text",
          "placeholder": "设置管理员头衔时填写该管理员的用户 ID"},
         {"key": "admin_ids", "label": "允许操作的管理员 ID", "type": "text",
          "placeholder": "可选，逗号分隔；填写后仅这些 ID 可执行本节点"},
         {"key": "save_as", "label": "结果存入变量名", "type": "text", "value": "group_settings",
          "placeholder": "邀请链接 / 管理员列表等结果存入 {{vars.名称}}"},
     ]},
    {"type": "action.query_messages", "name": "消息查询", "group": "action", "icon": "bi-search", "color": "#818cf8",
     "desc": "查询本 Bot 收发消息记录，支持关键词 / 方向筛选，可存入变量或直接回复列表",
     "fields": [
         {"key": "keyword", "label": "关键词", "type": "text", "placeholder": "留空 = 全部消息"},
         {"key": "direction", "label": "方向", "type": "select", "options": ["全部", "收到", "发出"], "value": "全部"},
         {"key": "limit", "label": "条数", "type": "number", "value": "10"},
         {"key": "save_as", "label": "存入变量名", "type": "text", "value": "messages"},
     ]},
    {"type": "action.query_logs", "name": "日志查询", "group": "action", "icon": "bi-journal-text", "color": "#94a3b8",
     "desc": "查询本 Bot 运行日志，可按关键词筛选并回复或存入变量",
     "fields": [
         {"key": "keyword", "label": "关键词", "type": "text", "placeholder": "留空 = 全部日志"},
         {"key": "limit", "label": "条数", "type": "number", "value": "10"},
         {"key": "save_as", "label": "存入变量名", "type": "text", "value": "logs"},
     ]},
    {"type": "action.db_query", "name": "数据库查询", "group": "action", "icon": "bi-database", "color": "#22d3ee",
     "desc": "只读 SQL 查询本 Bot 独立 sqlite 数据库，可存入变量供后续使用",
     "fields": [
         {"key": "sql", "label": "只读 SQL", "type": "textarea", "rows": 3,
          "placeholder": "SELECT * FROM tgbot_saved ORDER BY created_at DESC LIMIT 20"},
         {"key": "limit", "label": "最多行数", "type": "number", "value": "20"},
         {"key": "save_as", "label": "存入变量名", "type": "text", "value": "db_rows"},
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
            "variables": ["text", "chat_id", "user_id", "first_name", "username", "command", "args",
                          "callback", "cb_key", "cb_arg", "cb_p1", "cb_p2", "cb_p3",
                          "cb_m1", "cb_m2", "cb_m3",
                          "media_type", "file_id", "file_name", "caption",
                          "member_names", "message_id", "bot_name", "update",
                          "http_response", "vars.<名称>"]}


def _node(nid: str, ntype: str, x: float, y: float, **params) -> Dict[str, Any]:
    spec = NODE_MAP.get(ntype, {})
    p = {f["key"]: f.get("value", "") for f in spec.get("fields", []) if f.get("value") is not None}
    p.update(params)
    return {"id": nid, "type": ntype, "x": x, "y": y, "label": spec.get("name", ntype), "params": p}


def _edge(frm: str, to: str, branch: str = "") -> Dict[str, Any]:
    return {"id": uuid.uuid4().hex[:10], "from": frm, "to": to, "branch": branch}


def _command_card_test_graph():
    """命令机器人「卡片测试中心」子图：一张菜单卡 + 多种 Telegram 卡片 + 按钮回调闭环。

    所有节点 id 以 ct_ 开头，便于往已有命令机器人实例增量追加而不冲突。
    """
    from typing import Tuple as _Tuple
    def N(nid, ntype, x, y, label=None, **params):
        n = _node(nid, ntype, x, y, **params)
        if label:
            n["label"] = label
        return n

    menu_kb = (
        "📝 富文本卡:ct_rich,🖼 图片卡:ct_photo\n"
        "🎬 视频卡:ct_video,🎵 音频卡:ct_audio\n"
        "📄 文件卡:ct_doc,📊 投票卡:ct_poll\n"
        "📍 位置卡:ct_loc,👤 联系人卡:ct_contact\n"
        "⌨️ 按钮菜单:ct_menu,🔢 动态参数:echo:你好\n"
        "🔙 返回菜单:ct_back"
    )
    back_kb = "🔙 返回卡片测试中心:ct_back"
    nodes = [
        N("ct_cmd", "trigger.command", 60, 560, "命令 · /cards 卡片测试", command="/cards"),
        N("ct_menu_cmd", "trigger.command", 60, 720, "命令 · /menu 主菜单", command="/menu"),
        N("ct_menu_reply", "action.reply", 360, 620, "卡片测试中心菜单",
          text="🧩 <b>卡片测试中心</b>\n点击下方按钮测试各类 Telegram 卡片与按钮回调；随时发送 /cards 可回到本菜单。",
          parse_mode="HTML", keyboard=menu_kb, layout="每行 2 个"),

        N("ct_cb_rich", "trigger.callback", 60, 900, "回调 · 富文本卡", callback="ct_rich"),
        N("ct_act_rich", "action.reply", 360, 900, "富文本卡片（HTML）",
          text="<b>粗体</b> <i>斜体</i> <u>下划线</u> <s>删除线</s>\n"
               "<code>行内代码</code> <span class=\"tg-spoiler\">剧透内容</span> #卡片测试\n"
               "<blockquote>引用块：点下方按钮可继续测试其它卡片</blockquote>\n"
               "<a href=\"https://core.telegram.org/bots/api\">Telegram Bot API</a>",
          parse_mode="HTML", keyboard=back_kb),
        N("ct_cb_photo", "trigger.callback", 740, 900, "回调 · 图片卡", callback="ct_photo"),
        N("ct_act_photo", "action.photo", 1040, 900, "发送图片卡片",
          photo="https://picsum.photos/seed/tgbot_card/600/360",
          caption="🖼 图片卡片示例（发送 /cards 继续测试）"),

        N("ct_cb_video", "trigger.callback", 60, 1080, "回调 · 视频卡", callback="ct_video"),
        N("ct_act_video", "action.video", 360, 1080, "发送视频卡片",
          video="https://www.w3schools.com/html/mov_bbb.mp4", caption="🎬 视频卡片示例"),
        N("ct_cb_audio", "trigger.callback", 740, 1080, "回调 · 音频卡", callback="ct_audio"),
        N("ct_act_audio", "action.audio", 1040, 1080, "发送音频卡片",
          audio="https://www.w3schools.com/html/horse.mp3", caption="🎵 音频卡片示例",
          title="示例音频", performer="TG Bot"),

        N("ct_cb_doc", "trigger.callback", 60, 1260, "回调 · 文件卡", callback="ct_doc"),
        N("ct_act_doc", "action.document", 360, 1260, "发送文件卡片",
          document="https://www.w3schools.com/html/html5_intro.asp", caption="📄 文件卡片示例"),
        N("ct_cb_poll", "trigger.callback", 740, 1260, "回调 · 投票卡", callback="ct_poll"),
        N("ct_act_poll", "action.poll", 1040, 1260, "发送投票卡片",
          question="你最喜欢哪种卡片？", options="富文本卡片\n图片 / 相册\n按钮菜单\n投票 / 位置 / 名片",
          anonymous="匿名", multiple="单选"),

        N("ct_cb_loc", "trigger.callback", 60, 1440, "回调 · 位置卡", callback="ct_loc"),
        N("ct_act_loc", "action.location", 360, 1440, "发送位置卡片",
          latitude="39.9087", longitude="116.3975", title="天安门"),
        N("ct_cb_contact", "trigger.callback", 740, 1440, "回调 · 联系人卡", callback="ct_contact"),
        N("ct_act_contact", "action.contact", 1040, 1440, "发送联系人名片",
          phone_number="+8613800000000", first_name="客服", last_name="小助手"),

        N("ct_cb_menu", "trigger.callback", 60, 1620, "回调 · 按钮菜单卡", callback="ct_menu"),
        N("ct_act_menu", "action.keyboard", 360, 1620, "按钮菜单卡片",
          text="⌨️ 二级按钮菜单：点下面的按钮继续体验按钮回调",
          buttons="📊 查看状态:ct_status,🔢 点我改名:echo:世界\n🔙 返回菜单:ct_back",
          layout="自动（按输入分行）", inline="inline"),
        N("ct_cb_echo", "trigger.callback", 740, 1620, "回调 · 动态参数 echo:",
          callback="echo:", mode="starts"),
        N("ct_act_echo", "action.reply", 1040, 1620, "动态参数演示回复",
          text="🔢 动态回调参数演示：\n原始回调：{{callback}}\n前缀：{{cb_key}}\n动态参数：{{cb_arg}}\n第 1 段：{{cb_p1}}\n第 2 段：{{cb_p2}}",
          keyboard=back_kb),

        N("ct_cb_back", "trigger.callback", 60, 1800, "回调 · 返回菜单", callback="ct_back"),
        N("ct_cb_status", "trigger.callback", 740, 1800, "回调 · 查看状态", callback="ct_status"),
        N("ct_act_status", "action.reply", 1040, 1800, "状态回复",
          text="✅ 机器人运行正常\n当前聊天：{{chat_id}}\n触发回调：{{callback}}",
          keyboard=back_kb),
        N("ct_cb_misc", "trigger.callback", 60, 1980, "回调 · 兼容旧按钮",
          callback="back,cancel,confirm"),
        N("ct_act_misc", "action.answer_callback", 360, 1980, "回调应答提示",
          text="已收到：{{callback}}", show_alert="否"),
    ]
    edges = [
        _edge("ct_cmd", "ct_menu_reply"), _edge("ct_menu_cmd", "ct_menu_reply"),
        _edge("ct_cb_back", "ct_menu_reply"),
        _edge("ct_cb_rich", "ct_act_rich"), _edge("ct_cb_photo", "ct_act_photo"),
        _edge("ct_cb_video", "ct_act_video"), _edge("ct_cb_audio", "ct_act_audio"),
        _edge("ct_cb_doc", "ct_act_doc"), _edge("ct_cb_poll", "ct_act_poll"),
        _edge("ct_cb_loc", "ct_act_loc"), _edge("ct_cb_contact", "ct_act_contact"),
        _edge("ct_cb_menu", "ct_act_menu"), _edge("ct_cb_echo", "ct_act_echo"),
        _edge("ct_cb_status", "ct_act_status"), _edge("ct_cb_misc", "ct_act_misc"),
    ]
    return nodes, edges


def _group_manager_graph():
    """群管理机器人子图：入群欢迎 / 加群审批 / 退群通知 / 群管面板与按钮回调闭环 /
    禁言踢人 / 置顶删消息 / 群设置 / 关键词过滤。所有 id 以 gm_ 开头便于增量追加。"""
    def N(nid, ntype, x, y, label=None, **params):
        n = _node(nid, ntype, x, y, **params)
        if label:
            n["label"] = label
        return n

    panel_kb = (
        "ℹ️ 群信息:gm_info,👑 管理员列表:gm_admins\n"
        "🔗 邀请链接:gm_invite,✏️ 改群名:gm_settitle\n"
        "🔇 全员禁言:gm_muteall,🔊 解除全员禁言:gm_unmuteall\n"
        "🛡 成员管理:gm_modmenu,⚙️ 群设置:gm_setmenu\n"
        "📌 置顶消息:gm_pin,🗑 删除消息:gm_delmsg\n"
        "👥 用户管理:gm_users,🔙 返回:gm_back"
    )
    mod_kb = (
        "🔇 禁言 10 分钟:gm_mute,🔊 解除禁言:gm_unmute\n"
        "👢 移出群聊:gm_kick,🚫 封禁:gm_ban\n"
        "🛡 设为管理员:gm_promote,👑 取消管理员:gm_demote\n"
        "🔙 返回面板:gm_back"
    )
    set_kb = (
        "✏️ 改群名称:gm_settitle,📝 改群简介:gm_setdesc\n"
        "🔗 邀请链接:gm_invite,🏷 设管理员头衔:gm_settitle\n"
        "👑 管理员列表:gm_admins,📌 置顶公告:gm_pin\n"
        "🔙 返回面板:gm_back"
    )
    back_panel = "🔙 返回管理面板:gm_back"
    nodes = [
        # 命令入口
        N("gm_cmd", "trigger.command", 60, 80, "命令 · /group 管理面板", command="/group"),
        N("gm_start", "trigger.command", 60, 240, "命令 · /start 欢迎", command="/start"),
        N("gm_panel", "action.reply", 380, 160, "群管理面板",
          text="🛡 <b>{{bot_name}} · 群管理面板</b>\n当前群：{{chat_id}}\n点下方按钮执行群管操作（需机器人为管理员并具备相应权限）。",
          parse_mode="HTML", keyboard=panel_kb),
        N("gm_start_reply", "action.reply", 380, 300, "启动欢迎",
          text="你好 {{first_name}}！我是群管理助手 {{bot_name}}。\n发送 /group 打开群管理面板。",
          keyboard="打开管理面板:/group"),
        # 入群欢迎 / 加群审批 / 退群通知
        N("gm_newmember", "trigger.newmember", 60, 440, "触发 · 入群欢迎", note="新成员入群时欢迎"),
        N("gm_welcome", "action.reply", 380, 440, "入群欢迎语",
          text="🎉 欢迎 {{member_names}} 加入本群！\n请阅读群规，文明交流～"),
        N("gm_joinreq", "trigger.join_request", 60, 600, "触发 · 加群申请", note="用户申请入群"),
        N("gm_approve", "action.channel_manage", 380, 600, "自动批准加群申请",
          mode="自动批准", welcome="欢迎 {{first_name}} 加入！"),
        N("gm_left", "trigger.left_member", 60, 760, "触发 · 成员退群", note="成员退出时记录"),
        N("gm_left_reply", "action.reply", 380, 760, "退群提示",
          text="👋 {{first_name}} 已离开群聊。"),
        # 群信息 / 管理员列表 / 邀请链接 / 群设置
        N("gm_cb_info", "trigger.callback", 740, 80, "回调 · 群信息", callback="gm_info"),
        N("gm_act_info", "action.chat_info", 1040, 80, "查询群信息与成员数", save_as="group_info"),
        N("gm_cb_admins", "trigger.callback", 740, 220, "回调 · 管理员列表", callback="gm_admins"),
        N("gm_act_admins", "action.group_settings", 1040, 220, "查看管理员列表",
          action="管理员列表", save_as="admin_list"),
        N("gm_cb_invite", "trigger.callback", 740, 360, "回调 · 邀请链接", callback="gm_invite"),
        N("gm_act_invite", "action.group_settings", 1040, 360, "生成群邀请链接",
          action="生成邀请链接", save_as="invite_link"),
        N("gm_cb_settitle", "trigger.callback", 740, 500, "回调 · 修改群名称", callback="gm_settitle"),
        N("gm_act_settitle", "action.group_settings", 1040, 500, "修改群名称示例",
          action="修改群名称", value="欢迎来到 {{bot_name}} 群", keyboard=back_panel),
        N("gm_cb_setdesc", "trigger.callback", 740, 640, "回调 · 修改群简介", callback="gm_setdesc"),
        N("gm_act_setdesc", "action.group_settings", 1040, 640, "修改群简介示例",
          action="修改群简介", value="本群由 {{bot_name}} 管理，欢迎文明交流。", keyboard=back_panel),
        N("gm_cb_muteall", "trigger.callback", 740, 780, "回调 · 全员禁言", callback="gm_muteall"),
        N("gm_act_muteall", "action.group_settings", 1040, 780, "开启全员禁言",
          action="全员禁言", keyboard=back_panel),
        N("gm_cb_unmuteall", "trigger.callback", 740, 920, "回调 · 解除全员禁言", callback="gm_unmuteall"),
        N("gm_act_unmuteall", "action.group_settings", 1040, 920, "解除全员禁言",
          action="解除全员禁言", keyboard=back_panel),
        # 二级菜单
        N("gm_cb_modmenu", "trigger.callback", 1420, 120, "回调 · 成员管理菜单", callback="gm_modmenu"),
        N("gm_act_modmenu", "action.reply", 1720, 120, "成员管理菜单",
          text="🛡 成员管理：以下命令默认作用于当前消息发送者，可在节点里改「目标用户 ID」指定他人。",
          keyboard=mod_kb),
        N("gm_cb_setmenu", "trigger.callback", 1420, 280, "回调 · 群设置菜单", callback="gm_setmenu"),
        N("gm_act_setmenu", "action.reply", 1720, 280, "群设置菜单",
          text="⚙️ 群设置：请在对应节点里填写要设置的群名称 / 简介 / 目标管理员 ID。",
          keyboard=set_kb),
        # 成员管理动作
        N("gm_cb_mute", "trigger.callback", 1420, 440, "回调 · 禁言", callback="gm_mute"),
        N("gm_act_mute", "action.member_manage", 1720, 440, "禁言 10 分钟",
          action="禁言", minutes="10", keyboard=back_panel),
        N("gm_cb_unmute", "trigger.callback", 1420, 580, "回调 · 解除禁言", callback="gm_unmute"),
        N("gm_act_unmute", "action.member_manage", 1720, 580, "解除禁言",
          action="解除禁言", keyboard=back_panel),
        N("gm_cb_kick", "trigger.callback", 1420, 720, "回调 · 移出群聊", callback="gm_kick"),
        N("gm_act_kick", "action.member_manage", 1720, 720, "移出群聊",
          action="移出群聊", keyboard=back_panel),
        N("gm_cb_ban", "trigger.callback", 1420, 860, "回调 · 封禁", callback="gm_ban"),
        N("gm_act_ban", "action.member_manage", 1720, 860, "永久封禁",
          action="封禁", keyboard=back_panel),
        N("gm_cb_promote", "trigger.callback", 1420, 1000, "回调 · 设为管理员", callback="gm_promote"),
        N("gm_act_promote", "action.member_manage", 1720, 1000, "设为管理员",
          action="设为管理员", keyboard=back_panel),
        N("gm_cb_demote", "trigger.callback", 1420, 1140, "回调 · 取消管理员", callback="gm_demote"),
        N("gm_act_demote", "action.member_manage", 1720, 1140, "取消管理员",
          action="取消管理员", keyboard=back_panel),
        # 置顶 / 删消息 / 用户管理 / 返回
        N("gm_cb_pin", "trigger.callback", 2100, 120, "回调 · 置顶消息", callback="gm_pin"),
        N("gm_act_pin", "action.pin_message", 2400, 120, "置顶当前消息", action="置顶", keyboard=back_panel),
        N("gm_cb_delmsg", "trigger.callback", 2100, 280, "回调 · 删除消息", callback="gm_delmsg"),
        N("gm_act_delmsg", "action.delete_message", 2400, 280, "删除当前消息", keyboard=back_panel),
        N("gm_cb_users", "trigger.callback", 2100, 440, "回调 · 用户管理", callback="gm_users"),
        N("gm_act_users", "action.user_manage", 2400, 440, "用户管理面板", title="👥 用户管理"),
        N("gm_cb_back", "trigger.callback", 2100, 600, "回调 · 返回面板", callback="gm_back"),
        # 关键词过滤（广告词自动删消息 + 禁言）
        N("gm_ad", "trigger.message", 60, 940, "消息 · 广告词过滤", mode="contains", keyword="加微信"),
        N("gm_ad_del", "action.delete_message", 380, 940, "删除广告消息"),
        N("gm_ad_mute", "action.member_manage", 700, 940, "禁言发广告者",
          action="禁言", minutes="60"),
    ]
    edges = [
        _edge("gm_cmd", "gm_panel"), _edge("gm_start", "gm_start_reply"),
        _edge("gm_cb_back", "gm_panel"),
        _edge("gm_newmember", "gm_welcome"),
        _edge("gm_joinreq", "gm_approve"),
        _edge("gm_left", "gm_left_reply"),
        _edge("gm_cb_info", "gm_act_info"),
        _edge("gm_cb_admins", "gm_act_admins"),
        _edge("gm_cb_invite", "gm_act_invite"),
        _edge("gm_cb_settitle", "gm_act_settitle"),
        _edge("gm_cb_setdesc", "gm_act_setdesc"),
        _edge("gm_cb_muteall", "gm_act_muteall"),
        _edge("gm_cb_unmuteall", "gm_act_unmuteall"),
        _edge("gm_cb_modmenu", "gm_act_modmenu"),
        _edge("gm_cb_setmenu", "gm_act_setmenu"),
        _edge("gm_cb_mute", "gm_act_mute"),
        _edge("gm_cb_unmute", "gm_act_unmute"),
        _edge("gm_cb_kick", "gm_act_kick"),
        _edge("gm_cb_ban", "gm_act_ban"),
        _edge("gm_cb_promote", "gm_act_promote"),
        _edge("gm_cb_demote", "gm_act_demote"),
        _edge("gm_cb_pin", "gm_act_pin"),
        _edge("gm_cb_delmsg", "gm_act_delmsg"),
        _edge("gm_cb_users", "gm_act_users"),
        _edge("gm_ad", "gm_ad_del"), _edge("gm_ad_del", "gm_ad_mute"),
    ]
    return nodes, edges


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
                  text="可用命令：\n/start — 开始使用\n/help — 查看帮助\n/cards — 卡片测试中心"),
        ]
        edges = [_edge("c1", "c2"), _edge("c3", "c4")]
        cn, ce = _command_card_test_graph()
        nodes += cn
        edges += ce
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
    elif t == "group":
        nodes, edges = _group_manager_graph()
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
                              "from": frm, "to": to, "branch": branch,
                              "data": str(e.get("data") or "")[:4000]})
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


def _edge_data(raw: Any, ctx: Dict[str, Any]) -> Dict[str, str]:
    """解析连线上的自定义数据：每行「键=值」（兼容 JSON 对象），值内支持 {{变量}}。

    解析后的键值对会写入该连线下游节点的 vars 上下文，通过 {{vars.键名}} 读取；
    不同分支各自持有独立副本，互不污染。
    """
    if not raw:
        return {}
    out: Dict[str, str] = {}
    s = str(raw)
    t = s.strip()
    if t.startswith("{"):
        try:
            obj = json.loads(t)
            if isinstance(obj, dict):
                for k, v in obj.items():
                    kk = str(k or "").strip()[:60]
                    if kk:
                        out[kk] = render_vars(v, ctx)
                return out
        except (ValueError, TypeError):
            pass
    for line in s.replace("\r\n", "\n").split("\n"):
        line = line.strip()
        if not line or line.startswith("#") or line.startswith("//"):
            continue
        sep = "=" if "=" in line else (":" if ":" in line else "")
        if not sep:
            continue
        k, v = line.split(sep, 1)
        kk = k.strip()[:60]
        if kk:
            out[kk] = render_vars(v.strip(), ctx)
    return out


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


# ---------------------------------------------------------------------------
# 抽奖卡片：多类型抽奖算法（随机 / 可重复 / 权重 / 轮流 / 全员 / 随机数字）
# ---------------------------------------------------------------------------

LOTTERY_MODES = ("随机抽取", "可重复抽取", "权重抽取", "顺序轮流", "全员中奖", "随机数字")


def _lottery_entries(raw: Any, weighted: bool = False) -> List[tuple]:
    """解析参与者名单：按行 / 逗号 / 顿号 / 分号 / 竖线拆分；权重模式支持「名字:3」。"""
    items: List[tuple] = []
    for seg in re.split(r"[\r\n,，、;；|]+", str(raw or "")):
        s = seg.strip()
        if not s:
            continue
        w = 1.0
        if weighted:
            m = re.match(r"^(.+?)\s*[:：=]\s*([0-9]+(?:\.[0-9]+)?)\s*$", s)
            if m:
                s = m.group(1).strip()
                w = max(0.0, float(m.group(2)))
        if s:
            items.append((s[:120], w))
    return items


def _lottery_draw(mode: str, entries: List[tuple], count: int, lo: int, hi: int,
                  shuffle: bool, cursor: int = 0) -> tuple:
    """执行抽奖，返回 (winners, total, next_cursor)。"""
    names = [x[0] for x in entries]
    if mode == "随机数字":
        span = max(0, hi - lo + 1)
        n = min(count, span)
        nums = random.sample(range(lo, hi + 1), n) if n else []
        return [str(x) for x in nums], span, cursor
    if not names:
        return [], 0, cursor
    total = len(names)
    next_cursor = cursor
    if mode == "可重复抽取":
        winners = [random.choice(names) for _ in range(count)]
    elif mode == "权重抽取":
        pool = [(n, w) for n, w in entries if w > 0]
        winners: List[str] = []
        while pool and len(winners) < count:
            tw = sum(w for _, w in pool)
            if tw <= 0:
                break
            r = random.random() * tw
            acc = 0.0
            pick = len(pool) - 1
            for i, (_, w) in enumerate(pool):
                acc += w
                if r < acc:
                    pick = i
                    break
            winners.append(pool[pick][0])
            pool.pop(pick)
    elif mode == "顺序轮流":
        start = (int(cursor) % total + total) % total
        n = min(count, total)
        winners = [names[(start + i) % total] for i in range(n)]
        next_cursor = (start + n) % total
        if shuffle:
            random.shuffle(winners)
        return winners, total, next_cursor
    elif mode == "全员中奖":
        winners = list(names)
    else:  # 随机抽取（不放回）
        winners = random.sample(names, min(count, total))
    if shuffle:
        random.shuffle(winners)
    return winners, total, next_cursor


def _lottery_run(p: Dict[str, Any], ctx: Dict[str, Any], cursor: int = 0) -> Dict[str, Any]:
    """解析抽奖卡片参数并给出完整结果（不落库、不发消息）。"""
    mode = str(p.get("mode") or "随机抽取").strip()
    if mode not in LOTTERY_MODES:
        mode = "随机抽取"
    title = render_vars(p.get("title") or "🎉 抽奖结果", ctx).strip()[:120] or "🎉 抽奖结果"
    try:
        count = max(1, min(int(float(p.get("count") or 1)), 100))
    except (ValueError, TypeError):
        count = 1
    shuffle = str(p.get("shuffle") or "否") == "是"
    save_as = re.sub(r"[^A-Za-z0-9_.\u4e00-\u9fff]", "",
                     str(p.get("save_as") or "lottery").strip())[:60] or "lottery"
    rng = re.match(r"^\s*(-?\d+)\s*[-~—至]\s*(-?\d+)\s*$",
                   str(p.get("range") or "1-100").strip())
    lo, hi = (int(rng.group(1)), int(rng.group(2))) if rng else (1, 100)
    if lo > hi:
        lo, hi = hi, lo
    if hi - lo > 100000:
        hi = lo + 100000
    weighted = mode == "权重抽取"
    entries = _lottery_entries(render_vars(p.get("participants", ""), ctx), weighted)
    winners, total, next_cursor = _lottery_draw(mode, entries, count, lo, hi, shuffle, cursor)
    if mode == "随机数字":
        ok = bool(winners)
        err = "" if ok else "数字范围无效，请检查「数字范围」格式（如 1-100）"
    else:
        ok = total > 0 and bool(winners)
        err = "" if ok else "参与者名单为空，请填写参与者名单（支持 {{vars.member_names}}）"
    return {"ok": ok, "error": err, "mode": mode, "title": title, "winners": winners,
            "entries": [x[0] for x in entries],
            "weights": [x[1] for x in entries] if weighted else None,
            "total": total, "count": count, "lo": lo, "hi": hi,
            "shuffle": shuffle, "save_as": save_as, "next_cursor": next_cursor}


def _lottery_text(res: Dict[str, Any]) -> str:
    """把抽奖结果拼成 Telegram 消息文本。"""
    mode, winners = res["mode"], res["winners"]
    joiner = "、"
    if mode == "随机数字":
        head = res["title"] + " · " + mode + "\n范围 " + str(res["lo"]) + "-" + \
               str(res["hi"]) + " · 抽取 " + str(len(winners)) + " 个"
        return head + "\n" + ("🔢 中奖号码：" + joiner.join(winners) if winners
                              else "⚠️ " + res["error"])
    head = res["title"] + " · " + mode + "\n参与 " + str(res["total"]) + \
           " 人 · 抽取 " + str(len(winners)) + " 位"
    if mode == "权重抽取":
        head += "（按权重）"
    return head + "\n" + ("🏆 中奖名单：" + joiner.join(winners) if winners
                          else "⚠️ " + res["error"])


# ---------------------------------------------------------------------------
# 发起抽奖：报名会话（按钮 / 关键词 / 群消息计数）+ 定时 / 满人数 / 手动开奖
# ---------------------------------------------------------------------------

LOTTERY_FLOWS = ("即时开奖", "发起抽奖")
LOTTERY_JOIN_MODES = ("点击按钮参与", "发送关键词参与", "按钮+关键词", "群消息计数参与", "按名单参与")
LOTTERY_DRAW_TRIGGERS = ("满足人数开奖", "指定时间开奖", "时间或人数先到", "手动开奖")
_LOT_UNITS = {"分钟": 60, "分": 60, "m": 60, "min": 60, "小时": 3600, "时": 3600,
              "h": 3600, "天": 86400, "日": 86400, "d": 86400, "秒": 1, "s": 1}


def _lottery_parse_time(raw: Any, now: Optional[float] = None) -> float:
    """解析开奖时间：+30分钟 / 2小时后 / 2026-12-31 20:00 / 20:00，返回 unix 秒；失败返回 0。"""
    s = str(raw or "").strip()
    if not s:
        return 0.0
    now = now if now is not None else time.time()
    m = re.match(r"^\+?\s*(\d+(?:\.\d+)?)\s*(分钟|分|m|min|小时|时|h|天|日|d|秒|s)\s*后?$", s, re.I)
    if m:
        sec = _LOT_UNITS.get(m.group(2).lower(), 60)
        return now + max(1.0, min(float(m.group(1)) * sec, 365 * 86400))
    m = re.match(r"^(\d+(?:\.\d+)?)\s*(分钟|分|m|min|小时|时|h|天|日|d|秒|s)\s*后$", s, re.I)
    if m:
        sec = _LOT_UNITS.get(m.group(2).lower(), 60)
        return now + max(1.0, min(float(m.group(1)) * sec, 365 * 86400))
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y/%m/%d %H:%M", "%Y-%m-%d"):
        try:
            return float(time.mktime(time.strptime(s, fmt)))
        except ValueError:
            pass
    m = re.match(r"^(\d{1,2}):(\d{2})$", s)
    if m:
        lt = time.localtime(now)
        try:
            ts = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday,
                              int(m.group(1)), int(m.group(2)), 0, 0, 0, -1))
            return ts if ts > now else ts + 86400
        except (ValueError, OverflowError):
            pass
    return 0.0


def _lottery_fmt_time(ts: float) -> str:
    try:
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(float(ts)))
    except (ValueError, TypeError, OverflowError):
        return ""


def _lottery_tag_key(raw: Any) -> str:
    return re.sub(r"[^A-Za-z0-9_\u4e00-\u9fff]", "", str(raw or "").strip())[:10] or "0"


def _lottery_session_key(nid: str, chat_id: str, tag_key: str) -> str:
    return "lot|%s|%s|%s" % (nid, chat_id or "", tag_key or "0")


def _lottery_cb(nid: str, tag_key: str, act: str) -> str:
    return "lot:%s:%s:%s" % (nid, tag_key or "0", act)


def _lottery_ensure_table(c) -> None:
    c.execute("CREATE TABLE IF NOT EXISTS tgbot_lottery_sessions "
              "(k TEXT PRIMARY KEY, chat_id TEXT, node_id TEXT, tag TEXT, title TEXT, "
              "status TEXT, draw_at REAL DEFAULT 0, target_count INTEGER DEFAULT 0, "
              "params TEXT DEFAULT '{}', state TEXT DEFAULT '{}', "
              "created_at REAL, drawn_at REAL)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_lot_sess_open "
              "ON tgbot_lottery_sessions(status, chat_id, draw_at)")


def _lot_session_get(bid: str, k: str) -> Optional[Dict[str, Any]]:
    try:
        with _bot_tx(bid) as c:
            _lottery_ensure_table(c)
            r = c.execute("SELECT * FROM tgbot_lottery_sessions WHERE k=?", (k,)).fetchone()
            return dict(zip(r.keys(), r)) if r else None
    except Exception:
        return None


def _lot_session_save(bid: str, k: str, **kw: Any) -> None:
    try:
        with _bot_tx(bid) as c:
            _lottery_ensure_table(c)
            old = c.execute("SELECT created_at FROM tgbot_lottery_sessions WHERE k=?", (k,)).fetchone()
            created = kw.get("created_at") or (old[0] if old else time.time())
            c.execute("INSERT OR REPLACE INTO tgbot_lottery_sessions "
                      "(k, chat_id, node_id, tag, title, status, draw_at, target_count, "
                      "params, state, created_at, drawn_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                      (k, str(kw.get("chat_id") or ""), str(kw.get("node_id") or ""),
                       str(kw.get("tag") or "0"), str(kw.get("title") or ""),
                       str(kw.get("status") or "open"), float(kw.get("draw_at") or 0),
                       int(kw.get("target_count") or 0), json.dumps(kw.get("params") or {},
                                                                     ensure_ascii=False),
                       json.dumps(kw.get("state") or {}, ensure_ascii=False),
                       float(created), float(kw.get("drawn_at") or 0)))
    except Exception as e:
        _log.warning("抽奖会话保存失败：%s", e)


def _lot_sessions(bid: str, chat_id: str = "", open_only: bool = True,
                  due: bool = False) -> List[Dict[str, Any]]:
    try:
        with _bot_tx(bid) as c:
            _lottery_ensure_table(c)
            sql = "SELECT * FROM tgbot_lottery_sessions WHERE 1=1"
            args: List[Any] = []
            if chat_id:
                sql += " AND chat_id=?"
                args.append(str(chat_id))
            if open_only:
                sql += " AND status='open'"
            if due:
                sql += " AND draw_at>0 AND draw_at<=?"
                args.append(time.time())
            sql += " ORDER BY created_at DESC"
            return [dict(zip(r.keys(), r)) for r in c.execute(sql, args).fetchall()]
    except Exception:
        return []


def _lot_campaign_params(p: Dict[str, Any], ctx: Dict[str, Any]) -> Dict[str, Any]:
    """渲染发起抽奖配置中的 {{变量}} 并归一化。"""
    rv = lambda k, d="": render_vars(p.get(k) or d, ctx).strip()
    mode = rv("mode", "随机抽取")
    # 发起抽奖是从「报名者名单」中抽中奖用户；「随机数字」是无名单摇号，
    # 与报名/满人数开奖流程语义冲突（会出现 0 人也开出随机数字），强制回退。
    if mode not in LOTTERY_MODES or mode == "随机数字":
        mode = "随机抽取"
    join_mode = rv("join_mode", "点击按钮参与")
    if join_mode not in LOTTERY_JOIN_MODES:
        join_mode = "点击按钮参与"
    draw_trigger = rv("draw_trigger", "满足人数开奖")
    if draw_trigger not in LOTTERY_DRAW_TRIGGERS:
        draw_trigger = "满足人数开奖"
    def _num(k, d, lo, hi):
        try:
            return max(lo, min(int(float(rv(k, d))), hi))
        except (ValueError, TypeError):
            return d
    def _yes(k, d):
        v = rv(k, d)
        return v == "是" if v in ("是", "否") else (d == "是")
    tag_key = _lottery_tag_key(rv("session_tag", ""))
    return {
        "flow": "发起抽奖",
        "title": rv("title", "🎉 抽奖活动")[:120] or "🎉 抽奖活动",
        "desc": rv("desc", "")[:600],
        "join_mode": join_mode,
        "keyword": rv("keyword", "我要抽奖")[:200],
        "keyword_match": rv("keyword_match", "包含"),
        "min_messages": _num("min_messages", 10, 1, 100000),
        "message_scope": rv("message_scope", "本次抽奖开始后"),
        "join_btn": rv("join_btn", "🎉 我要参与")[:60] or "🎉 我要参与",
        "draw_trigger": draw_trigger,
        "target_count": _num("target_count", 10, 1, 100000),
        "draw_time": rv("draw_time", "+30分钟")[:80],
        "draw_at": _lottery_parse_time(rv("draw_time", "+30分钟")),
        "draw_btn": rv("draw_btn", "🏁 立即开奖")[:60] or "🏁 立即开奖",
        "admin_only_draw": _yes("admin_only_draw", "是"),
        "allow_rejoin": _yes("allow_rejoin", "否"),
        "tag": tag_key,
        "mode": mode,
        "count": _num("count", 1, 1, 100),
        "range": rv("range", "1-100")[:40],
        "shuffle": _yes("shuffle", "否"),
        "save_as": re.sub(r"[^A-Za-z0-9_.\u4e00-\u9fff]", "",
                          rv("save_as", "lottery"))[:60] or "lottery",
        "participants": render_vars(p.get("participants") or "", ctx) if join_mode == "按名单参与" else "",
    }


def _lottery_keyword_hit(text: str, keyword: str, match_mode: str) -> bool:
    """按 包含 / 精确 / 开头 / 正则 判断是否命中参与关键词（多个用逗号/换行分隔）。"""
    raw = str(text or "").strip()
    if not raw:
        return False
    keys = [x.strip() for x in re.split(r"[\r\n,，、;；|]+", str(keyword or "")) if x.strip()]
    if not keys:
        return False
    mm = str(match_mode or "包含")
    for k in keys:
        try:
            if mm == "精确" and raw == k:
                return True
            if mm == "开头" and raw.startswith(k):
                return True
            if mm == "正则" and re.search(k, raw, re.I):
                return True
            if mm == "包含" and k in raw:
                return True
        except re.error:
            continue
    return False


def _lottery_desc_text(cfg: Dict[str, Any], state: Dict[str, Any], status: str = "open",
                       reason: str = "") -> str:
    """活动公告 / 进度文案。"""
    parts = [cfg.get("title") or "🎉 抽奖活动"]
    if cfg.get("desc"):
        parts.append(cfg["desc"])
    jm = cfg.get("join_mode") or "点击按钮参与"
    if jm == "点击按钮参与":
        join_txt = "点击下方「" + cfg.get("join_btn", "🎉 我要参与") + "」报名"
    elif jm == "发送关键词参与":
        join_txt = "发送「" + cfg.get("keyword", "我要抽奖") + "」报名"
    elif jm == "按钮+关键词":
        join_txt = "点「" + cfg.get("join_btn", "🎉 我要参与") + "」或发送「" + \
                   cfg.get("keyword", "我要抽奖") + "」报名"
    elif jm == "群消息计数参与":
        join_txt = "在本群发言满 " + str(cfg.get("min_messages", 10)) + " 条自动获得参与资格"
    else:
        join_txt = "按预设名单参与"
    dt = cfg.get("draw_trigger") or "满足人数开奖"
    if dt == "指定时间开奖":
        draw_txt = _lottery_fmt_time(cfg.get("draw_at")) or cfg.get("draw_time") or "指定时间"
        draw_txt += " 自动开奖"
    elif dt == "满足人数开奖":
        draw_txt = "满 " + str(cfg.get("target_count", 10)) + " 人自动开奖"
    elif dt == "时间或人数先到":
        draw_txt = "满 " + str(cfg.get("target_count", 10)) + " 人或 " + \
                   (_lottery_fmt_time(cfg.get("draw_at")) or cfg.get("draw_time") or "指定时间") + " 先到即开奖"
    else:
        draw_txt = "由管理员手动开奖（「" + cfg.get("draw_btn", "🏁 立即开奖") + "」）"
    parts.append("────────────")
    parts.append("📌 参与：" + join_txt)
    parts.append("⏰ 开奖：" + draw_txt)
    parts.append("🎁 名额：抽取 " + str(cfg.get("count", 1)) + " 位中奖者")
    entries = state.get("participants") or []
    parts.append("👥 当前报名：" + str(len(entries)) + " 人" +
                 (("（满 " + str(cfg.get("target_count")) + " 人）") if dt in ("满足人数开奖", "时间或人数先到") else ""))
    if status == "drawn":
        winners = (state.get("winners") or [])
        parts.append("🏆 开奖结果：" + ("、".join(winners) if winners else "无人参与，本次抽奖已结束"))
        if reason:
            parts.append("（" + reason + "）")
    return "\n".join(parts)


def _lottery_markup(cfg: Dict[str, Any], nid: str, admin: bool = False,
                    origin_chat: str = "") -> Dict[str, Any]:
    """活动公告内联按钮。

    群公告（admin=False）：当「仅管理员可点开奖按钮=是」时，只保留参与按钮，
      不显示「立即开奖 / 查看进度」，普通用户看不到管理员操作入口。
    管理员私聊管理卡（admin=True）：仅含「立即开奖 / 查看进度」，回调附带
      原群 chat_id（第 5 段）以便精确定位群内会话。
    """
    tag = cfg.get("tag", "0")
    suffix = (":" + str(origin_chat)) if (admin and origin_chat) else ""
    rows: List[List[Dict[str, str]]] = []
    if not admin and cfg.get("join_mode") in ("点击按钮参与", "按钮+关键词"):
        rows.append([_tg_btn(cfg.get("join_btn", "🎉 我要参与"), _lottery_cb(nid, tag, "join"))])
    if admin or not cfg.get("admin_only_draw"):
        rows.append([_tg_btn(cfg.get("draw_btn", "🏁 立即开奖"),
                             _lottery_cb(nid, tag, "draw") + suffix),
                     _tg_btn("📋 查看进度", _lottery_cb(nid, tag, "info") + suffix)])
    return {"inline_keyboard": rows}


def _lottery_card(cfg: Dict[str, Any], state: Dict[str, Any], status: str,
                  reason: str = "", nid: str = "") -> Dict[str, Any]:
    """供模拟窗口渲染的结构化活动卡片。"""
    return {
        "kind": "campaign", "status": status, "reason": reason, "node_id": nid,
        "title": cfg.get("title", ""), "desc": cfg.get("desc", ""),
        "join_mode": cfg.get("join_mode", ""), "draw_trigger": cfg.get("draw_trigger", ""),
        "mode": cfg.get("mode", ""), "winners": state.get("winners") or [],
        "total": len(state.get("participants") or []),
        "count": cfg.get("count", 1), "target_count": cfg.get("target_count", 0),
        "draw_at": cfg.get("draw_at", 0), "keyword": cfg.get("keyword", ""),
        "min_messages": cfg.get("min_messages", 0), "tag": cfg.get("tag", "0"),
        "participants": [x.get("name", "") for x in (state.get("participants") or [])],
        "text": _lottery_desc_text(cfg, state, status, reason),
    }


def _lottery_join_state(row: Dict[str, Any], user_id: str, name: str,
                        weight: float = 1.0, msg_count: Optional[int] = None) -> tuple:
    """写入一名报名者，返回 (新 state, 是否新报名, 提示)。"""
    cfg = _json_loads(row.get("params"), {}) or {}
    state = _json_loads(row.get("state"), {}) or {}
    entries: List[Dict[str, Any]] = list(state.get("participants") or [])
    uid = str(user_id or "")
    disp = str(name or "").strip()[:120] or ("用户" + uid[-6:] if uid else "匿名")
    allow = bool(cfg.get("allow_rejoin"))
    if msg_count is not None:
        counts: Dict[str, int] = dict(state.get("msg_counts") or {})
        counts[uid] = int(msg_count)
        state["msg_counts"] = counts
    found = next((x for x in entries if uid and str(x.get("id") or "") == uid
                  and str(x.get("id") or "") != ""), None)
    if found is not None and not allow:
        return state, False, "您已经报名过本轮抽奖啦，请等待开奖～"
    if found is not None:
        found["name"] = disp
        found["n"] = int(found.get("n") or 1) + 1
        return state, True, "再次报名成功！当前共 %d 人参与" % len(entries)
    entries.append({"id": uid, "name": disp, "w": float(weight), "n": 1})
    state["participants"] = entries
    return state, True, "✅ 报名成功！当前共 %d 人参与" % len(entries)


def _lottery_finish(bid: str, row: Dict[str, Any], reason: str,
                    dry_run: bool = False, token: str = "", api_base: str = "",
                    proxy: str = "", state_override: Optional[Dict[str, Any]] = None,
                    send_msg: bool = True) -> Dict[str, Any]:
    """开奖：计算中奖名单、落库并发送结果消息。返回完整结果字典。"""
    cfg = _json_loads(row.get("params"), {}) or {}
    state = state_override if state_override is not None else (_json_loads(row.get("state"), {}) or {})
    entries = [(str(x.get("name") or ""), float(x.get("w") or 1))
               for x in (state.get("participants") or [])]
    k = row.get("k", "")
    # 无人报名时禁止凭空开奖：手动开奖保持活动 open 以便继续报名；到时间自动开奖则结束活动
    if not entries:
        is_manual = "手动" in str(reason or "")
        tip = ("⚠️ 当前 0 人报名，暂不能开奖，请等待用户参与后再试～" if is_manual
               else "⏰ 已到开奖时间，但无人参与，本次抽奖已结束")
        res = {"ok": False, "empty": True, "error": tip, "kind": "result",
               "mode": cfg.get("mode", "随机抽取"), "title": cfg.get("title", "🎉 抽奖结果"),
               "winners": [], "total": 0, "count": cfg.get("count", 1),
               "save_as": cfg.get("save_as", "lottery"), "reason": reason,
               "tag": cfg.get("tag", "0")}
        state["winners"] = []
        state["result"] = res
        _lot_session_save(bid, k, chat_id=row.get("chat_id", ""), node_id=row.get("node_id", ""),
                          tag=row.get("tag", "0"), title=row.get("title", ""),
                          status="open" if is_manual else "drawn",
                          draw_at=row.get("draw_at", 0), target_count=row.get("target_count", 0),
                          params=cfg, state=state, created_at=row.get("created_at"),
                          drawn_at=0 if is_manual else time.time())
        if send_msg and not dry_run and token:
            try:
                call_api(token, "sendMessage", {"chat_id": row.get("chat_id") or "", "text": tip},
                         api_base, proxy)
            except Exception as e:
                _log.warning("抽奖无人报名提示发送失败：%s", e)
        return res
    cur = 0
    if cfg.get("mode") == "顺序轮流":
        try:
            _k = k + "|cursor"
            with _bot_tx(bid) as c:
                _lottery_ensure_table(c)
                rr = c.execute("SELECT v FROM tgbot_lottery_cursor WHERE k=?", (_k,)).fetchone()
                cur = int(rr[0]) if rr else 0
        except Exception:
            cur = 0
    winners, total, next_cursor = _lottery_draw(
        cfg.get("mode", "随机抽取"), entries, int(cfg.get("count") or 1),
        int((re.match(r"^\s*(-?\d+)", str(cfg.get("range") or "1-100")) or [None, "1"])[1]),
        int((re.search(r"[-~—至]\s*(-?\d+)", str(cfg.get("range") or "1-100")) or [None, "100"])[1]),
        bool(cfg.get("shuffle")), cur)
    state["winners"] = winners
    res = {"ok": bool(winners), "error": "" if winners else "无人参与，本次抽奖已结束",
           "kind": "result", "mode": cfg.get("mode", "随机抽取"),
           "title": cfg.get("title", "🎉 抽奖结果"), "winners": winners,
           "total": total, "count": cfg.get("count", 1), "save_as": cfg.get("save_as", "lottery"),
           "reason": reason, "tag": cfg.get("tag", "0")}
    state["result"] = res
    _lot_session_save(bid, k, chat_id=row.get("chat_id", ""), node_id=row.get("node_id", ""),
                      tag=row.get("tag", "0"), title=row.get("title", ""), status="drawn",
                      draw_at=row.get("draw_at", 0), target_count=row.get("target_count", 0),
                      params=cfg, state=state, created_at=row.get("created_at"), drawn_at=time.time())
    if cfg.get("mode") == "顺序轮流" and not dry_run:
        try:
            with _bot_tx(bid) as c:
                _lottery_ensure_table(c)
                c.execute("INSERT INTO tgbot_lottery_cursor(k,v,updated_at) VALUES(?,?,?) "
                          "ON CONFLICT(k) DO UPDATE SET v=excluded.v, updated_at=excluded.updated_at",
                          (k + "|cursor", int(next_cursor), time.time()))
        except Exception:
            pass
    text = _lottery_desc_text(cfg, state, "drawn", reason)
    if send_msg and not dry_run and token:
        try:
            call_api(token, "sendMessage", {"chat_id": row.get("chat_id") or "", "text": text},
                     api_base, proxy)
        except Exception as e:
            _log.warning("抽奖开奖消息发送失败：%s", e)
    return res


def _lottery_handle_event(bot: Dict[str, Any], event: Dict[str, Any],
                          dry_run: bool = False) -> tuple:
    """抽奖会话事件拦截：返回 (steps, notices, consumed_result)。

    - lot:<nid>:<tag>:join/draw/info 按钮回调：消费事件，直接完成报名 / 开奖 / 进度查询；
    - 群关键词消息 / 群消息计数：不消费事件（原触发器照常执行），仅追加报名进度通知。
    """
    bid = str(bot.get("id") or "")
    chat_id = str(event.get("chat_id") or "")
    uid = str(event.get("user_id") or "")
    name = str(event.get("first_name") or event.get("username") or "")
    if str(event.get("source") or "") in ("test", "sim") and not uid:
        uid = "sim:" + (name or "user")
    ev_type = str(event.get("type") or "")
    text = str(event.get("text") or "")
    cb = str(event.get("callback") or "")
    token = secret.decrypt(bot.get("token", ""))
    api_base = bot.get("api_base") or "https://api.telegram.org"
    proxy = bot.get("proxy") or ""
    steps: List[Dict[str, Any]] = []
    notices: List[Dict[str, Any]] = []
    nid = ""
    toast = ""
    toast_alert = False

    def _notice(txt, cfg, state, status="open", reason=""):
        return {"text": txt, "kind": "lottery", "send": True,
                "lottery": _lottery_card(cfg, state, status, reason, nid)}

    def _done(nts, tip="", alert=False):
        """构造自接管结果，附带 Telegram 按钮点击后的成功/失败提示。"""
        return {"ok": True, "matched": True, "steps": steps,
                "replies": [n["text"] for n in nts],
                "cards": [{"text": n["text"], "kind": n["kind"], "markup": {},
                           "lottery": n["lottery"]} for n in nts],
                "menus": [], "message": "",
                "toast": (tip or toast)[:190], "toast_alert": bool(alert or toast_alert)}

    def _target_hit(sess, cfg, state, reason):
        tc = int(cfg.get("target_count") or 0)
        if tc > 0 and len(state.get("participants") or []) >= tc and \
                cfg.get("draw_trigger") in ("满足人数开奖", "时间或人数先到"):
            # 由调用方的 notices 统一发送结果消息，避免与活动公告重复
            return _lottery_finish(bid, sess, reason, dry_run, token, api_base, proxy,
                                   state_override=state, send_msg=False)
        return None

    # 1) 活动按钮回调：lot:<nid>:<tag>:<act>
    if ev_type == "callback" and cb.startswith("lot:"):
        parts = cb.split(":")
        if len(parts) >= 4:
            nid, tag, act = parts[1], parts[2], parts[3]
            origin = parts[4] if len(parts) >= 5 else ""
            # 管理卡在私聊里点按钮时，用回调附带的原群 chat_id 定位群内会话
            lookup_chat = origin or chat_id
            rows = [r for r in _lot_sessions(bid, lookup_chat) if str(r.get("node_id")) == nid
                    and str(r.get("tag") or "0") == tag]
            if not rows:
                rows = _lot_sessions(bid, lookup_chat)
            if not rows and origin:
                rows = [r for r in _lot_sessions(bid) if str(r.get("node_id")) == nid
                        and str(r.get("tag") or "0") == tag]
            row = rows[0] if rows else None
            if not row:
                _msg = "⚠️ 该抽奖活动不存在或已结束，请重新发起。"
                _nts = [_notice(_msg, {"title": "抽奖", "join_mode": "点击按钮参与"}, {}, "drawn")]
                steps.append({"node": "抽奖", "type": "action.lottery", "status": "err",
                              "detail": "活动不存在"})
                return steps, _nts, _done(_nts, tip="⚠️ 抽奖活动不存在或已结束", alert=True)
            cfg = _json_loads(row.get("params"), {}) or {}
            state = _json_loads(row.get("state"), {}) or {}
            if act == "join":
                state, joined, msg = _lottery_join_state(row, uid, name)
                if joined:
                    _lot_session_save(bid, row["k"], chat_id=chat_id, node_id=row.get("node_id"),
                                      tag=row.get("tag"), title=row.get("title"), status="open",
                                      draw_at=row.get("draw_at"), target_count=row.get("target_count"),
                                      params=cfg, state=state, created_at=row.get("created_at"))
                steps.append({"node": "抽奖报名", "type": "action.lottery", "id": row.get("node_id"),
                              "status": "ok" if joined else "blocked", "detail": msg})
                res = _target_hit(row, cfg, state, "人数达标自动开奖") if joined else None
                toast, toast_alert = msg, not joined
                if res:
                    toast = "🎉 报名成功，人数达标已自动开奖！"
                    notices.append(_notice(_lottery_desc_text(cfg, state, "drawn", "人数达标自动开奖"),
                                           cfg, state, "drawn", "人数达标自动开奖"))
                    steps.append({"node": "抽奖开奖", "type": "action.lottery", "id": row.get("node_id"),
                                  "status": "ok", "detail": "开奖：" + "、".join(res["winners"])[:120]})
                else:
                    notices.append(_notice(msg, cfg, state))
            elif act == "draw":
                if cfg.get("admin_only_draw") and str(event.get("source") or "") not in ("test", "sim"):
                    admins = set(ctx_admins(bot))
                    if uid not in admins:
                        msg = "⛔ 仅管理员可以开奖（当前用户：" + (name or (uid or "未知")) + "）"
                        steps.append({"node": "抽奖开奖", "type": "action.lottery",
                                      "status": "blocked", "detail": msg})
                        notices.append(_notice(msg, cfg, state))
                        return steps, notices, _done(notices, tip="⛔ 仅管理员可以开奖", alert=True)
                res = _lottery_finish(bid, row, "管理员手动开奖", dry_run, token, api_base, proxy,
                                      state_override=state, send_msg=False)
                if res.get("empty"):
                    notices.append(_notice(res["error"], cfg, state, "open"))
                    steps.append({"node": "抽奖开奖", "type": "action.lottery", "id": row.get("node_id"),
                                  "status": "blocked", "detail": res["error"]})
                    toast, toast_alert = res["error"], True
                else:
                    _result_txt = _lottery_desc_text(cfg, state, "drawn", "管理员手动开奖")
                    notices.append(_notice(_result_txt, cfg, state, "drawn", "管理员手动开奖"))
                    steps.append({"node": "抽奖开奖", "type": "action.lottery", "id": row.get("node_id"),
                                  "status": "ok", "detail": "开奖：" + "、".join(res["winners"])[:120]})
                    toast = "🏁 开奖成功：" + ("、".join(res["winners"])[:120] or "已完成")
                    # 管理员从私聊管理卡开奖时，同步把结果公告发回原群
                    if origin and origin != chat_id and not dry_run and token:
                        try:
                            call_api(token, "sendMessage",
                                     {"chat_id": origin, "text": _result_txt}, api_base, proxy)
                        except Exception as _e:
                            _log.warning("抽奖群开奖公告发送失败：%s", _e)
            elif act == "info":
                msg = _lottery_desc_text(cfg, state, "open")
                notices.append(_notice(msg, cfg, state))
                steps.append({"node": "抽奖进度", "type": "action.lottery", "id": row.get("node_id"),
                              "status": "ok", "detail": "查看进度：" + str(len(state.get("participants") or [])) + " 人"})
                toast = "📋 当前报名 %d 人（名额 %d 位）" % (
                    len(state.get("participants") or []), int(cfg.get("count") or 1))
            elif act == "simjoin" and str(event.get("source") or "") in ("test", "sim"):
                # 模拟区专用：一键补充 3 位演示报名者，便于快速验证「满人数开奖」
                for k in range(1, 4):
                    _nm = "模拟成员%d" % (len(state.get("participants") or []) + 1)
                    state, _, _ = _lottery_join_state(row, "sim_lot_%d_%d" % (time.time_ns(), k),
                                                      _nm, weight=1.0)
                _lot_session_save(bid, row["k"], chat_id=chat_id, node_id=row.get("node_id"),
                                  tag=row.get("tag"), title=row.get("title"), status="open",
                                  draw_at=row.get("draw_at"), target_count=row.get("target_count"),
                                  params=cfg, state=state, created_at=row.get("created_at"))
                msg = "🧪 已模拟 3 人报名，当前共 %d 人参与" % len(state.get("participants") or [])
                toast = msg
                res = _target_hit(row, cfg, state, "人数达标自动开奖")
                if res:
                    toast = "🎉 模拟报名达标，已自动开奖！"
                    notices.append(_notice(_lottery_desc_text(cfg, state, "drawn", "人数达标自动开奖"),
                                           cfg, state, "drawn", "人数达标自动开奖"))
                    steps.append({"node": "抽奖开奖", "type": "action.lottery", "id": row.get("node_id"),
                                  "status": "ok", "detail": "开奖：" + "、".join(res["winners"])[:120]})
                else:
                    notices.append(_notice(msg, cfg, state))
                steps.append({"node": "抽奖模拟报名", "type": "action.lottery",
                              "id": row.get("node_id"), "status": "ok", "detail": msg})
            else:
                notices.append(_notice("⚠️ 未知活动操作", cfg, state))
                toast, toast_alert = "⚠️ 未知活动操作", True
            return steps, notices, _done(notices)

    # 2) 群关键词 / 消息计数报名（不消费事件）
    if ev_type in ("message", "edited_message", "channel_post") and chat_id and uid:
        for row in _lot_sessions(bid, chat_id):
            cfg = _json_loads(row.get("params"), {}) or {}
            state = _json_loads(row.get("state"), {}) or {}
            jm = cfg.get("join_mode") or ""
            joined = False
            msg = ""
            reason = ""
            hit = False
            if jm in ("发送关键词参与", "按钮+关键词") and _lottery_keyword_hit(
                    text, cfg.get("keyword", ""), cfg.get("keyword_match", "包含")):
                state, joined, msg = _lottery_join_state(row, uid, name)
                hit = True
                reason = "关键词报名达标开奖"
            elif jm == "群消息计数参与":
                counts = dict(state.get("msg_counts") or {})
                prev = int(counts.get(uid) or 0)
                counts[uid] = prev + 1
                need = int(cfg.get("min_messages") or 10)
                state["msg_counts"] = counts
                if counts[uid] >= need:
                    state, joined, msg = _lottery_join_state(row, uid, name, msg_count=counts[uid])
                    if prev < need:
                        msg = "🎉 发言满 " + str(need) + " 条，已自动获得抽奖资格！当前共 " + \
                              str(len(state.get("participants") or [])) + " 人参与"
                        hit = True
                    reason = "消息数达标开奖"
                else:
                    _lot_session_save(bid, row["k"], chat_id=chat_id, node_id=row.get("node_id"),
                                      tag=row.get("tag"), title=row.get("title"), status="open",
                                      draw_at=row.get("draw_at"), target_count=row.get("target_count"),
                                      params=cfg, state=state, created_at=row.get("created_at"))
            if hit or joined:
                _lot_session_save(bid, row["k"], chat_id=chat_id, node_id=row.get("node_id"),
                                  tag=row.get("tag"), title=row.get("title"), status="open",
                                  draw_at=row.get("draw_at"), target_count=row.get("target_count"),
                                  params=cfg, state=state, created_at=row.get("created_at"))
                steps.append({"node": "抽奖报名", "type": "action.lottery", "id": row.get("node_id"),
                              "status": "ok", "detail": msg})
                res = _target_hit(row, cfg, state, reason) if joined else None
                if res:
                    notices.append(_notice(_lottery_desc_text(cfg, state, "drawn", reason),
                                           cfg, state, "drawn", reason))
                    steps.append({"node": "抽奖开奖", "type": "action.lottery",
                                  "id": row.get("node_id"), "status": "ok",
                                  "detail": "开奖：" + "、".join(res["winners"])[:120]})
                else:
                    notices.append(_notice(msg, cfg, state))
    return steps, notices, None


def ctx_admins(bot: Dict[str, Any]) -> List[str]:
    """当前 Bot 的全局管理员 ID 列表（用于抽奖手动开奖权限判断）。"""
    try:
        return [str(x["user_id"]) for x in list_bot_admins(str(bot.get("id") or ""))]
    except Exception:
        return []


def check_lottery_timers(bot: Optional[Dict[str, Any]] = None) -> None:
    """检查到期自动开奖的抽奖会话；在轮询线程与消息处理入口调用。"""
    try:
        bots = [bot] if bot else list_bots(include_token=True)
    except Exception:
        return
    for b in bots or []:
        if not b or not b.get("enabled", True):
            continue
        bid = str(b.get("id") or "")
        for row in _lot_sessions(bid, due=True):
            try:
                _lottery_finish(bid, row, "到时间自动开奖", False,
                                secret.decrypt(b.get("token", "")),
                                b.get("api_base") or "https://api.telegram.org",
                                b.get("proxy") or "")
            except Exception as e:
                _log.warning("抽奖定时开奖失败：%s", e)


# ---------------------------------------------------------------------------
# 「抽奖设置」交互向导：在真实 TG 聊天里用按钮 / 对话自定义抽奖条件并发起
# ---------------------------------------------------------------------------

_LSET_FIELDS = (
    "title", "desc", "join_mode", "keyword", "keyword_match", "min_messages",
    "join_btn", "draw_trigger", "target_count", "draw_time", "draw_btn",
    "admin_only_draw", "allow_rejoin", "count", "mode", "tag", "save_as",
)
_LSET_ASK_FIELDS = {
    "title": ("设置活动标题", "请直接发送新的活动标题（最多 120 字）", 120, "text"),
    "desc": ("设置活动说明 / 奖品", "请发送活动说明或奖品描述，发送「清空」可清除", 600, "text"),
    "keyword": ("设置参与关键词", "请发送参与关键词，多个用逗号/换行分隔（最多 200 字）", 200, "text"),
    "target_count": ("设置开奖人数", "请发送报名达到多少人自动开奖（1-100000 的整数）", 10, "int"),
    "draw_time": ("设置开奖时间", "请发送开奖时间，如 +30分钟 / 2小时 / 2026-12-31 20:00 / 20:00", 80, "text"),
    "min_messages": ("设置发言门槛", "请发送需要在本群发满多少条消息才获得参与资格（1-100000）", 10, "int"),
    "count": ("设置中奖名额", "请发送抽取几位中奖者（1-100 的整数）", 10, "int"),
    "join_btn": ("设置参与按钮文字", "请发送参与按钮文字（最多 60 字）", 60, "text"),
    "tag": ("设置活动标识", "请发送活动标识（同群并行多个抽奖时使用，留空为默认）", 10, "tag"),
}
_LSET_FIELD_LABELS = {
    "title": "活动标题", "desc": "活动说明", "join_mode": "参与方式", "keyword": "参与关键词",
    "keyword_match": "关键词匹配", "min_messages": "发言门槛", "draw_trigger": "开奖条件",
    "target_count": "开奖人数", "draw_time": "开奖时间", "count": "中奖名额",
    "admin_only_draw": "仅管理员开奖", "allow_rejoin": "允许重复报名", "tag": "活动标识",
    "mode": "抽奖算法", "save_as": "结果变量",
}
_LSET_JM_OPTS = ("点击按钮参与", "发送关键词参与", "按钮+关键词", "群消息计数参与", "按名单参与")
_LSET_DT_OPTS = ("满足人数开奖", "指定时间开奖", "时间或人数先到", "手动开奖")


def _lset_ensure_table(c) -> None:
    c.execute("CREATE TABLE IF NOT EXISTS tgbot_lottery_setup "
              "(k TEXT PRIMARY KEY, chat_id TEXT, user_id TEXT, node_id TEXT, "
              "cfg TEXT DEFAULT '{}', step TEXT DEFAULT 'menu', await_field TEXT DEFAULT '', "
              "updated_at REAL)")


def _lset_key(nid: str, chat_id: str, uid: str) -> str:
    return "lset|%s|%s|%s" % (nid, chat_id or "", uid or "")


def _lset_get(bid: str, k: str) -> Optional[Dict[str, Any]]:
    try:
        with _bot_tx(bid) as c:
            _lset_ensure_table(c)
            r = c.execute("SELECT * FROM tgbot_lottery_setup WHERE k=?", (k,)).fetchone()
            return dict(zip(r.keys(), r)) if r else None
    except Exception:
        return None


def _lset_save(bid: str, k: str, **kw: Any) -> None:
    try:
        with _bot_tx(bid) as c:
            _lset_ensure_table(c)
            old = _lset_get(bid, k) or {}
            raw_cfg = kw.get("cfg")
            if raw_cfg is None:
                raw_cfg = _json_loads(old.get("cfg"), {}) or {}
            c.execute("INSERT OR REPLACE INTO tgbot_lottery_setup "
                      "(k, chat_id, user_id, node_id, cfg, step, await_field, updated_at) "
                      "VALUES(?,?,?,?,?,?,?,?)",
                      (k, str(kw.get("chat_id", old.get("chat_id") or "")),
                       str(kw.get("user_id", old.get("user_id") or "")),
                       str(kw.get("node_id", old.get("node_id") or "")),
                       json.dumps(raw_cfg, ensure_ascii=False),
                       str(kw.get("step", old.get("step") or "menu")),
                       str(kw.get("await_field", old.get("await_field") or "")),
                       time.time()))
    except Exception as e:
        _log.warning("抽奖设置草稿保存失败：%s", e)


def _lset_del(bid: str, k: str) -> None:
    try:
        with _bot_tx(bid) as c:
            _lset_ensure_table(c)
            c.execute("DELETE FROM tgbot_lottery_setup WHERE k=?", (k,))
    except Exception:
        pass


def _lset_find_await(bid: str, chat_id: str, uid: str) -> Optional[Dict[str, Any]]:
    """查找该用户在该聊天里正在等待文本输入的设置草稿。"""
    try:
        with _bot_tx(bid) as c:
            _lset_ensure_table(c)
            r = c.execute("SELECT * FROM tgbot_lottery_setup "
                          "WHERE chat_id=? AND user_id=? AND await_field!='' "
                          "ORDER BY updated_at DESC LIMIT 1", (str(chat_id), str(uid))).fetchone()
            return dict(zip(r.keys(), r)) if r else None
    except Exception:
        return None


def _lset_cb(nid: str, act: str, val: str = "") -> str:
    s = "lset:%s:%s" % (nid, act)
    if val:
        s += ":" + str(val)
    return s[:64]


def _lset_summary(cfg: Dict[str, Any]) -> str:
    jm = cfg.get("join_mode") or "点击按钮参与"
    join_txt = {
        "点击按钮参与": "点「" + str(cfg.get("join_btn") or "🎉 我要参与") + "」报名",
        "发送关键词参与": "发送「" + str(cfg.get("keyword") or "我要抽奖") + "」报名",
        "按钮+关键词": "点按钮或发送「" + str(cfg.get("keyword") or "我要抽奖") + "」报名",
        "群消息计数参与": "本群发言满 " + str(cfg.get("min_messages") or 10) + " 条",
        "按名单参与": "按预设名单参与",
    }.get(jm, jm)
    dt = cfg.get("draw_trigger") or "满足人数开奖"
    draw_txt = {
        "满足人数开奖": "满 " + str(cfg.get("target_count") or 10) + " 人自动开奖",
        "指定时间开奖": (_lottery_fmt_time(cfg.get("draw_at")) or str(cfg.get("draw_time") or "指定时间")) + " 自动开奖",
        "时间或人数先到": "满 " + str(cfg.get("target_count") or 10) + " 人或到点先到即开奖",
        "手动开奖": "管理员手动开奖",
    }.get(dt, dt)
    return ("📌 参与：" + join_txt + "\n" +
            "⏰ 开奖：" + draw_txt + "\n" +
            "🎁 名额：抽取 " + str(cfg.get("count") or 1) + " 位中奖者\n" +
            "🔐 仅管理员开奖：" + ("是" if cfg.get("admin_only_draw") else "否"))


def _lset_panel(bid: str, row: Dict[str, Any], prompt: str = "") -> Dict[str, Any]:
    """生成当前设置步骤的文案与内联按钮。"""
    cfg = _json_loads(row.get("cfg"), {}) or {}
    step = str(row.get("step") or "menu")
    nid = str(row.get("node_id") or "")
    title = "⚙️ 抽奖设置"
    rows: List[List[Dict[str, str]]] = []
    body = _lset_summary(cfg)
    if step == "jm":
        title = "⚙️ 抽奖设置 · 选择参与方式"
        rows = [[_tg_btn(x, _lset_cb(nid, "set", "join_mode|" + x))] for x in _LSET_JM_OPTS]
        rows.append([_tg_btn("🔙 返回", _lset_cb(nid, "menu"))])
    elif step == "dt":
        title = "⚙️ 抽奖设置 · 选择开奖条件"
        rows = [[_tg_btn(x, _lset_cb(nid, "set", "draw_trigger|" + x))] for x in _LSET_DT_OPTS]
        rows.append([_tg_btn("🔙 返回", _lset_cb(nid, "menu"))])
    elif step == "more":
        title = "⚙️ 抽奖设置 · 更多选项"
        rows = [
            [_tg_btn("🔑 关键词：" + str(cfg.get("keyword") or "我要抽奖"), _lset_cb(nid, "ask", "keyword")),
             _tg_btn("✍️ 活动标题", _lset_cb(nid, "ask", "title"))],
            [_tg_btn("📝 活动说明", _lset_cb(nid, "ask", "desc")),
             _tg_btn("👥 开奖人数：" + str(cfg.get("target_count") or 10), _lset_cb(nid, "ask", "target_count"))],
            [_tg_btn("⏱ 开奖时间：" + str(cfg.get("draw_time") or "+30分钟"), _lset_cb(nid, "ask", "draw_time")),
             _tg_btn("🏆 中奖名额：" + str(cfg.get("count") or 1), _lset_cb(nid, "ask", "count"))],
            [_tg_btn("💬 发言门槛：" + str(cfg.get("min_messages") or 10), _lset_cb(nid, "ask", "min_messages")),
             _tg_btn("🔁 重复报名：" + ("允许" if cfg.get("allow_rejoin") else "禁止"),
                     _lset_cb(nid, "set", "allow_rejoin|" + ("是" if not cfg.get("allow_rejoin") else "否")))],
            [_tg_btn("🛡 仅管理员开奖：" + ("是" if cfg.get("admin_only_draw") else "否"),
                     _lset_cb(nid, "set", "admin_only_draw|" + ("否" if cfg.get("admin_only_draw") else "是"))),
             _tg_btn("🏷 活动标识", _lset_cb(nid, "ask", "tag"))],
            [_tg_btn("🔙 返回", _lset_cb(nid, "menu"))],
        ]
    else:
        # 主菜单：核心条件 + 一键发起
        jm = cfg.get("join_mode") or "点击按钮参与"
        dt = cfg.get("draw_trigger") or "满足人数开奖"
        rows = [
            [_tg_btn("👥 参与方式：" + jm, _lset_cb(nid, "jm")),
             _tg_btn("⏰ 开奖条件：" + dt, _lset_cb(nid, "dt"))],
            [_tg_btn("🎁 中奖名额：" + str(cfg.get("count") or 1), _lset_cb(nid, "ask", "count")),
             _tg_btn("⚙️ 更多设置", _lset_cb(nid, "more"))],
            [_tg_btn("✅ 立即发起抽奖", _lset_cb(nid, "go")),
             _tg_btn("❌ 取消", _lset_cb(nid, "cancel"))],
        ]
    return {"text": title + "\n" + body + ("\n\n" + prompt if prompt else ""),
            "markup": {"inline_keyboard": rows},
            "step": step, "cfg": cfg, "nid": nid}


def _lset_card(panel: Dict[str, Any]) -> Dict[str, Any]:
    """供模拟窗口渲染的结构化设置卡。"""
    return {"kind": "setup", "title": panel["text"].split("\n")[0],
            "step": panel["step"], "cfg": panel["cfg"],
            "text": panel["text"]}


def _lset_launch(bid: str, bot: Dict[str, Any], nid: str, cfg_raw: Dict[str, Any],
                 ctx: Dict[str, Any], dry_run: bool, token: str, api_base: str,
                 proxy: str) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """按当前草稿发起正式抽奖会话，返回 (steps, notices)。"""
    steps: List[Dict[str, Any]] = []
    notices: List[Dict[str, Any]] = []
    cfg = _lot_campaign_params(cfg_raw, ctx)
    chat_id = str(ctx.get("chat_id") or "")
    k = _lottery_session_key(nid, chat_id, cfg["tag"])
    state: Dict[str, Any] = {"participants": [], "msg_counts": {}}
    if cfg["join_mode"] == "按名单参与":
        for nm, wt in _lottery_entries(cfg["participants"], cfg["mode"] == "权重抽取"):
            state["participants"].append({"id": "", "name": nm, "w": wt, "n": 1})
    _lset_del(bid, _lset_key(nid, chat_id, str(ctx.get("user_id") or "")))
    _lot_session_save(bid, k, chat_id=chat_id, node_id=nid, tag=cfg["tag"],
                      title=cfg["title"], status="open", draw_at=cfg["draw_at"],
                      target_count=cfg["target_count"], params=cfg, state=state)
    txt = _lottery_desc_text(cfg, state, "open")
    kb = _lottery_markup(cfg, nid)
    card = _lottery_card(cfg, state, "open", nid=nid)
    notices.append({"text": txt, "kind": "lottery", "send": True,
                    "markup": kb, "lottery": card})
    _admin_note = ""
    if cfg.get("admin_only_draw") and not dry_run and token:
        _admin_kb = _lottery_markup(cfg, nid, admin=True, origin_chat=chat_id)
        _admin_txt = "🔧 抽奖管理卡（仅管理员可见）\n" + txt
        _admin_ids = ctx_admins(bot)
        for _aid in _admin_ids:
            try:
                _adm_res = call_api(token, "sendMessage",
                                    {"chat_id": _aid, "text": _admin_txt,
                                     "reply_markup": _admin_kb}, api_base, proxy)
                if not _adm_res.get("ok"):
                    _log.warning("抽奖管理卡发送失败(%s)：%s", _aid, _adm_res.get("error"))
            except Exception as _ae:
                _log.warning("抽奖管理卡发送异常(%s)：%s", _aid, _ae)
        _admin_note = " · 管理卡已私发 %d 位管理员" % len(_admin_ids)
    sv = cfg["save_as"]
    ctx.setdefault("vars", {})[sv] = k
    ctx["vars"][sv + ".id"] = k
    ctx["vars"][sv + ".title"] = cfg["title"]
    ctx["vars"][sv + ".status"] = "open"
    ctx["vars"][sv + ".key"] = cfg["tag"]
    ctx[sv] = k
    steps.append({"node": "抽奖设置 · 发起", "type": "action.lottery_setup", "id": nid,
                  "status": "ok", "detail": "发起抽奖：" + cfg["title"] + " · " +
                  cfg["join_mode"] + " · " + cfg["draw_trigger"] + _admin_note})
    return steps, notices


def _lottery_setup_handle_event(bot: Dict[str, Any], event: Dict[str, Any],
                                dry_run: bool = False,
                                ctx: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    """抽奖设置向导事件拦截；返回 consumed_result，非向导事件返回 None。"""
    bid = str(bot.get("id") or "")
    chat_id = str(event.get("chat_id") or "")
    uid = str(event.get("user_id") or "")
    name = str(event.get("first_name") or event.get("username") or "")
    if str(event.get("source") or "") in ("test", "sim") and not uid:
        uid = "sim:" + (name or "user")
    ev_type = str(event.get("type") or "")
    text = str(event.get("text") or "")
    cb = str(event.get("callback") or "")
    is_test = str(event.get("source") or "") in ("test", "sim")
    admins = set(ctx_admins(bot))

    def _res(steps, notices, message="", tip="", alert=False):
        cards = [{"text": n["text"], "kind": n.get("kind", "text"),
                  "markup": n.get("markup", {}), "lottery": n.get("lottery")}
                 for n in notices]
        if not tip:
            bad = any(s.get("status") in ("err", "blocked") for s in steps)
            tip = "⚠️ 操作失败，请重试" if bad else ("✅ 已处理" if ev_type == "callback" else "")
            alert = bad
        return {"ok": True, "matched": True, "steps": steps,
                "replies": [n["text"] for n in notices], "cards": cards,
                "menus": [], "message": message,
                "toast": tip[:190], "toast_alert": bool(alert)}

    def _panel_notice(panel):
        return {"text": panel["text"], "kind": "lottery", "send": True,
                "markup": panel["markup"], "lottery": _lset_card(panel)}

    # 1) 向导按钮回调：lset:<nid>:<act>[:<val>]
    if ev_type == "callback" and cb.startswith("lset:"):
        parts = cb.split(":", 3)
        if len(parts) < 3:
            return None
        nid, act = parts[1], parts[2]
        val = parts[3] if len(parts) >= 4 else ""
        k = _lset_key(nid, chat_id, uid)
        row = _lset_get(bid, k)
        pnode_cfg = _json_loads(row.get("cfg"), {}) if row else None
        if not isinstance(pnode_cfg, dict):
            # 草稿不存在时从节点参数取权限配置，避免非管理员绕过限制
            pnode_cfg = {}
            try:
                for _n in _clean_graph(bot.get("graph")).get("nodes", []):
                    if _n["id"] == nid:
                        pnode_cfg = _n.get("params") or {}
                        break
            except Exception:
                pass
        admin_only = str(pnode_cfg.get("_admin_only_setup") or pnode_cfg.get("admin_only_setup") or "否") == "是"
        if admin_only and not is_test and uid not in admins:
            return _res([{"node": "抽奖设置", "type": "action.lottery_setup", "id": nid,
                          "status": "blocked", "detail": "非管理员设置被拦截"}],
                        [{"text": "⛔ 仅管理员可以设置抽奖活动。", "kind": "text", "send": True}],
                        tip="⛔ 仅管理员可以设置抽奖活动", alert=True)
        if not row:
            return _res([{"node": "抽奖设置", "type": "action.lottery_setup", "id": nid,
                          "status": "err", "detail": "设置会话已过期"}],
                        [{"text": "⚠️ 设置会话已过期，请重新发送 /抽奖 开始设置。",
                          "kind": "text", "send": True}],
                        tip="⚠️ 设置会话已过期，请重新发起", alert=True)
        if act == "cancel":
            _lset_del(bid, k)
            return _res([{"node": "抽奖设置 · 取消", "type": "action.lottery_setup", "id": nid,
                          "status": "ok", "detail": "已取消设置"}],
                        [{"text": "✅ 已取消本次抽奖设置。", "kind": "text", "send": True}],
                        tip="✅ 已取消本次抽奖设置")
        if act == "go":
            launch_ctx = dict(ctx or {})
            launch_ctx.update({"chat_id": chat_id, "user_id": uid, "first_name": name})
            launch_ctx.setdefault("vars", {})
            steps, notices = _lset_launch(
                bid, bot, nid, pnode_cfg, launch_ctx,
                dry_run, secret.decrypt(bot.get("token", "")),
                bot.get("api_base") or "https://api.telegram.org", bot.get("proxy") or "")
            return _res(steps, notices, tip="🚀 抽奖活动已发起")
        if act == "menu":
            _lset_save(bid, k, step="menu", await_field="")
            return _res([], [_panel_notice(_lset_panel(bid, row))], tip="✅ 已返回抽奖设置")
        if act in ("jm", "dt", "more"):
            _lset_save(bid, k, step=act, await_field="")
            return _res([], [_panel_notice(_lset_panel(bid, _lset_get(bid, k) or row))],
                        tip="✅ 已切换设置项")
        if act == "set" and "|" in val:
            field, _, newv = val.partition("|")
            if field in _LSET_FIELDS:
                if field in ("admin_only_draw", "allow_rejoin"):
                    pnode_cfg[field] = newv == "是"
                else:
                    pnode_cfg[field] = newv[:600]
                if field == "draw_time":
                    pnode_cfg["draw_at"] = _lottery_parse_time(newv)
                if field == "draw_trigger" and newv == "指定时间开奖" and not pnode_cfg.get("draw_at"):
                    pnode_cfg["draw_at"] = _lottery_parse_time(pnode_cfg.get("draw_time") or "+30分钟")
                _lset_save(bid, k, cfg=pnode_cfg, step="menu", await_field="")
                tip = "✅ 已设置「" + _LSET_FIELD_LABELS.get(field, field) + "」：" + newv[:60]
                return _res([{"node": "抽奖设置", "type": "action.lottery_setup", "id": nid,
                              "status": "ok", "detail": tip}],
                            [_panel_notice(_lset_panel(bid, _lset_get(bid, k) or row, tip))],
                            tip=tip)
        if act == "ask" and val in _LSET_ASK_FIELDS:
            hd, prompt, _, _ = _LSET_ASK_FIELDS[val]
            _lset_save(bid, k, step="menu", await_field=val)
            return _res([], [{"text": "✍️ " + hd + "\n" + prompt + "\n（发送「取消」退出本次输入）",
                              "kind": "text", "send": True}], tip="✍️ 请发送新的" + hd)
        return _res([], [_panel_notice(_lset_panel(bid, row, "⚠️ 未识别的操作，请重新选择。"))],
                    tip="⚠️ 未识别的操作，请重新选择", alert=True)

    # 2) 等待文本输入：消费该条消息写入草稿
    if ev_type in ("message", "edited_message") and chat_id and uid and text:
        row = _lset_find_await(bid, chat_id, uid)
        if not row:
            return None
        field = str(row.get("await_field") or "")
        if field not in _LSET_ASK_FIELDS:
            return None
        nid = str(row.get("node_id") or "")
        k = row["k"]
        cfg = _json_loads(row.get("cfg"), {}) or {}
        admin_only = str(cfg.get("_admin_only_setup") or "否") == "是"
        if admin_only and not is_test and uid not in admins:
            return _res([{"node": "抽奖设置", "type": "action.lottery_setup", "id": nid,
                          "status": "blocked", "detail": "非管理员输入被拦截"}],
                        [{"text": "⛔ 仅管理员可以设置抽奖活动。", "kind": "text", "send": True}])
        val = text.strip()
        if val in ("取消", "/cancel", "❌ 取消"):
            _lset_save(bid, k, await_field="", step="menu")
            return _res([], [_panel_notice(_lset_panel(bid, _lset_get(bid, k) or row, "已取消本次输入。"))])
        _, _, limit, kind = _LSET_ASK_FIELDS[field]
        err = ""
        if kind == "int":
            try:
                n = int(float(val))
                if n < 1:
                    raise ValueError()
                val = str(min(n, 100000 if field != "count" else 100))
            except (ValueError, TypeError):
                err = "⚠️ 请输入 1 以上的整数，请重新发送："
        elif kind == "tag":
            val = _lottery_tag_key(val)
        else:
            val = val[:limit]
        if err:
            return _res([], [{"text": err, "kind": "text", "send": True}])
        if field == "desc" and val in ("清空", "无", "none"):
            val = ""
        cfg[field] = val
        if field == "draw_time":
            cfg["draw_at"] = _lottery_parse_time(val)
        if field == "title" and not val:
            cfg["title"] = "🎉 群抽奖活动"
        _lset_save(bid, k, cfg=cfg, await_field="", step="menu")
        tip = "✅ 已设置「" + _LSET_FIELD_LABELS.get(field, field) + "」：" + (val[:60] or "（空）")
        return _res([{"node": "抽奖设置", "type": "action.lottery_setup", "id": nid,
                      "status": "ok", "detail": tip}],
                    [_panel_notice(_lset_panel(bid, _lset_get(bid, k) or row, tip))])
    return None


def _urlopen(req, proxy: str = "", timeout: int = TG_TIMEOUT):
    proxy = (proxy or "").strip()
    if proxy:
        return proxyutil.build_opener(proxy).open(req, timeout=timeout)
    # 本机回环地址直连：避免进程环境变量 HTTP_PROXY / HTTPS_PROXY 把本机请求
    # 劫持到外网代理，从而误报「代理连接异常 / SSL 错误」。
    host = (urllib.parse.urlparse(req.full_url).hostname or "").lower()
    if host in ("127.0.0.1", "localhost", "::1", "[::1]", "0.0.0.0"):
        return proxyutil.build_opener("").open(req, timeout=timeout)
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


def _zh_err(e: Exception, fallback: str = "操作失败，请稍后重试", proxy: str = "") -> str:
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
    if "ssl" in text or "certificate" in text or "cert_verify" in text or "eof occurred" in text:
        if (proxy or "").strip():
            return "代理链路不稳定或证书校验失败，请更换代理节点 / 重启代理软件后重试（或清空代理直连）"
        return "接口安全证书异常，请检查 API 地址是否正确（或改用 https://api.telegram.org）"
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


def _is_transient_net_err(e: Exception) -> bool:
    """SSL 握手中断 / 读超时 / 连接被重置等瞬时抖动错误，适合自动重试。"""
    text = ((str(e) or "") + " " + str(getattr(e, "reason", "") or "")).lower()
    return any(k in text for k in (
        "unexpected_eof", "eof occurred", "handshake", "timed out", "timeout",
        "connection reset", "broken pipe", "remote end closed", "incomplete read",
        "ssl:", "sslerror", "remotedisconnected",
    ))


def call_api(token: str, method: str, payload: Optional[Dict[str, Any]] = None,
             api_base: str = "https://api.telegram.org", proxy: str = "",
             timeout: int = TG_TIMEOUT) -> Dict[str, Any]:
    """调用 Telegram Bot API，返回 {'ok': bool, 'result': ..., 'error': ...}。

    代理链路偶发 SSL EOF / 握手超时很常见，对这类瞬时网络错误自动重试 2 次，
    避免「验证 Token」或消息下发因一次抖动就失败。
    """
    raw_token = (token or "").strip()
    if not raw_token:
        return {"ok": False, "error": "未配置 Bot Token"}
    # get_bot(include_token=True) / 轮询 / 校验路由取到的都是密文，这里统一解密；
    # decrypt 对明文原样返回，故对已解密的调用也是幂等的。
    token = secret.decrypt(raw_token)
    if not token:
        return {"ok": False, "error": "Bot Token 解密失败，请重新填写 Token 并保存后再验证"}
    if any(ch in token for ch in ("/", "?", "#", " ", "\n", "\r", "\t")):
        return {"ok": False, "error": "Bot Token 格式有误（含空格或特殊字符），请重新填写"}
    base = (api_base or "https://api.telegram.org").strip().rstrip("/") or "https://api.telegram.org"
    url = "%s/bot%s/%s" % (base, token, method)
    data = json.dumps(payload or {}, ensure_ascii=False).encode("utf-8")
    last_exc: Optional[Exception] = None
    for attempt in range(3):
        req = urllib.request.Request(url, data=data, method="POST",
                                     headers={"Content-Type": "application/json; charset=utf-8"})
        # 首次给足超时；重试时收紧，避免代理握手卡死把一次校验拖到 45 秒
        attempt_timeout = timeout if attempt == 0 else min(timeout, 7)
        try:
            with _urlopen(req, proxy, attempt_timeout) as resp:
                raw = resp.read().decode("utf-8", "replace")
            try:
                obj = json.loads(raw) if raw else {}
            except ValueError:
                obj = {}
            if isinstance(obj, dict) and "ok" in obj:
                if obj.get("ok"):
                    return {"ok": True, "result": obj.get("result")}
                desc = obj.get("description") or ""
                return {"ok": False, "error": _proxy_hint(proxy, _tg_desc_zh(desc, raw))}
            # 返回了 HTML / 登录页等非 Telegram 协议内容：多半是把 API 地址填成了
            # 本系统网站地址或其它网页入口，而不是 Telegram Bot API（或其反代）。
            return {"ok": False, "error": "API 地址不是有效的 Telegram Bot API 接口（未返回 Telegram 格式数据），请填写 https://api.telegram.org 或自建 Telegram 反代地址，不要填本系统网站地址"}
        except urllib.error.HTTPError as e:
            detail = ""
            got_tg_json = False
            try:
                obj = json.loads(e.read().decode("utf-8", "replace"))
                got_tg_json = isinstance(obj, dict) and "ok" in obj
                detail = obj.get("description", "")
            except Exception:
                pass
            if got_tg_json:
                # 拿到了 Telegram 标准错误 JSON（如 401 Unauthorized）：说明链路已通，
                # 问题在 Token / 参数 / 频率，而不是代理节点或 API 地址。
                return {"ok": False, "error": "Telegram 已应答（HTTP %s）：%s" % (e.code, _tg_desc_zh(detail, status=e.code))}
            if e.code == 404:
                if (proxy or "").strip():
                    return {"ok": False, "error": "代理节点返回 404（HTTP 404），未转发到 Telegram：请更换代理节点 / 确认节点已放行 api.telegram.org，或清空代理直连重试；API 地址填 https://api.telegram.org 是正确的，不是地址写错"}
                return {"ok": False, "error": "API 地址返回 404（HTTP 404），未找到 Telegram 接口：请确认填写 https://api.telegram.org 或自建 Telegram 反代地址"}
            return {"ok": False, "error": _proxy_hint(proxy, _tg_desc_zh(detail, status=e.code))}
        except Exception as e:
            last_exc = e
            if attempt < 2 and _is_transient_net_err(e):
                time.sleep(0.35 * (attempt + 1))
                continue
            return {"ok": False, "error": _proxy_hint(proxy, _zh_err(e, "连接 Telegram 接口失败，请检查网络或代理设置后重试", proxy))}
    # 理论上不会走到这里，保留兜底
    return {"ok": False, "error": _proxy_hint(proxy, _zh_err(last_exc or Exception("连接失败"), "连接 Telegram 接口失败，请稍后重试", proxy))}


_MENU_SCOPES = {
    "": "", "所有聊天": "", "默认": "",
    "仅私聊": "all_private_chats", "all_private_chats": "all_private_chats",
    "仅群聊": "all_group_chats", "all_group_chats": "all_group_chats",
    "仅群管理员": "all_chat_administrators", "all_chat_administrators": "all_chat_administrators",
}


def _parse_bot_commands(raw: Any) -> List[Dict[str, str]]:
    """解析「菜单设置」卡片的命令列表：每行「/命令 说明」，也支持 : / | / - 分隔。

    自动去掉前导 /、统一小写、过滤非法字符，并遵循 Telegram 限制
    （命令 1-32 位 [a-z0-9_]、说明 ≤256 字符、最多 100 条）。
    """
    out: List[Dict[str, str]] = []
    seen = set()
    for line in str(raw or "").replace("\r", "").split("\n"):
        line = line.strip()
        if not line or line.startswith("#") or line.startswith("//"):
            continue
        m = re.match(r"^\s*/?([A-Za-z0-9_\-]+)(?:\s*[:：|]\s*|\s+)(.*)$", line)
        if m:
            cmd, desc = m.group(1), (m.group(2) or "").strip().strip(":：| ").strip()
        else:
            m2 = re.fullmatch(r"\s*/?([A-Za-z0-9_\-]+)\s*", line)
            if not m2:
                continue
            cmd, desc = m2.group(1), ""
        cmd = cmd.lower()[:32]
        if not cmd or cmd in seen:
            continue
        seen.add(cmd)
        out.append({"command": cmd, "description": desc[:256]})
        if len(out) >= 100:
            break
    return out


def collect_bot_menus(graph: Any) -> List[Dict[str, Any]]:
    """无需连线，直接从节点图中收集所有「菜单设置」卡片的命令列表（按菜单范围合并去重）。"""
    by_scope: Dict[str, Dict[str, Any]] = {}
    order: List[str] = []
    nodes = (graph or {}).get("nodes") if isinstance(graph, dict) else None
    for n in (nodes or []):
        if not isinstance(n, dict) or n.get("type") != "action.setmenu":
            continue
        p = n.get("params") or {}
        cmds = _parse_bot_commands(p.get("commands"))
        if not cmds:
            continue
        scope = str(p.get("scope") or "").strip()
        key = _MENU_SCOPES.get(scope, "")
        if key not in by_scope:
            by_scope[key] = {"scope": scope, "commands": [], "seen": set()}
            order.append(key)
        bucket = by_scope[key]
        for c in cmds:
            if c["command"] in bucket["seen"]:
                continue
            bucket["seen"].add(c["command"])
            bucket["commands"].append(c)
    return [{"scope": by_scope[k]["scope"], "commands": by_scope[k]["commands"],
             "count": len(by_scope[k]["commands"])} for k in order]


def register_menu(bot: Dict[str, Any], commands_raw: Any, scope: str = "") -> Dict[str, Any]:
    """把「菜单设置」卡片的命令列表注册为 Telegram 底部菜单（setMyCommands）。"""
    cmds = _parse_bot_commands(commands_raw) if not isinstance(commands_raw, list) else commands_raw
    if not cmds:
        return {"ok": False, "error": "命令列表为空，请按「/命令 说明」格式填写，每行一条"}
    payload: Dict[str, Any] = {"commands": cmds}
    sc = _MENU_SCOPES.get(str(scope or "").strip(), "")
    if sc:
        payload["scope"] = {"type": sc}
    res = call_api(bot.get("token", ""), "setMyCommands", payload,
                   bot.get("api_base") or "https://api.telegram.org", bot.get("proxy") or "")
    if not res.get("ok"):
        return {"ok": False, "commands": cmds, "error": res.get("error") or "设置命令菜单失败"}
    return {"ok": True, "commands": cmds, "count": len(cmds)}


_MENU_SIG: Dict[str, str] = {}   # bot_id -> 已成功注册的菜单签名，避免重复请求 Telegram
_MENU_LOCK = threading.Lock()


def auto_register_menus(bot_id: str) -> Dict[str, Any]:
    """自动创建底部菜单：扫描节点图全部「菜单设置」卡片，无需连线 / 无需手动点注册。

    未配置 Token、菜单为空或网络不通时静默返回原因，不影响保存 / 启用流程；
    模拟窗口的本地菜单始终按同一份节点图生成，连接 Token 后会自动同步到 Telegram。
    """
    bot = get_bot(bot_id, include_token=True)
    if not bot:
        return {"ok": False, "reason": "Bot 不存在", "registered": 0}
    menus = collect_bot_menus(bot.get("graph"))
    if not menus:
        return {"ok": True, "registered": 0, "menus": []}
    raw = "|".join([bot.get("token", ""), bot.get("api_base", ""), bot.get("proxy", "")] + [
        m["scope"] + ":" + ",".join(c["command"] + "=" + c["description"] for c in m["commands"])
        for m in menus])
    sig = hashlib.sha1(raw.encode("utf-8", "replace")).hexdigest()
    with _MENU_LOCK:
        if _MENU_SIG.get(bot_id) == sig:
            return {"ok": True, "registered": 0, "cached": True, "menus": menus}
    if not secret.decrypt(bot.get("token", "")):
        return {"ok": False, "reason": "未配置 Bot Token，已生成模拟窗口菜单，连接后自动注册",
                "registered": 0, "menus": menus}
    ok_cnt, errors = 0, []
    for m in menus:
        res = register_menu(bot, m["commands"], m["scope"])
        if res.get("ok"):
            ok_cnt += res.get("count") or len(m["commands"])
        else:
            errors.append(res.get("error") or "setMyCommands 失败")
    if errors:
        return {"ok": False, "reason": "；".join(errors), "registered": ok_cnt, "menus": menus}
    with _MENU_LOCK:
        _MENU_SIG[bot_id] = sig
    return {"ok": True, "registered": ok_cnt, "menus": menus}


def schedule_auto_register_menus(bot_id: str) -> None:
    """后台异步自动创建菜单，避免 Telegram 网络请求阻塞保存 / 启停接口。"""
    if not bot_id:
        return

    def _run():
        try:
            res = auto_register_menus(bot_id)
            if res.get("registered"):
                add_log(bot_id, "log", "已自动创建底部菜单（无需连线）：%d 条命令" % res["registered"],
                        "", "菜单设置")
            elif not res.get("ok") and res.get("reason") and "未配置 Bot Token" not in res["reason"]:
                _log.warning("TG Bot 自动创建菜单失败（bot=%s）：%s", bot_id, res["reason"])
        except Exception as e:
            _log.warning("TG Bot 自动创建菜单异常（bot=%s）：%s", bot_id, e)

    threading.Thread(target=_run, name="tgbot-menu-%s" % bot_id[:8], daemon=True).start()


def fetch_bot_avatar(bot: Dict[str, Any]) -> Optional[tuple]:
    """拉取 Telegram 上该 Bot 的真实头像（getMe → getUserProfilePhotos → getFile）。

    返回 (图片字节, MIME) 或 None（无头像 / 未配 Token / 网络不可用）。
    由后端代理转发图片，避免把 Bot Token 拼进 /file/bot<token>/... URL 暴露给前端。
    """
    raw_token = str(bot.get("token") or "").strip()
    if not raw_token:
        return None
    token = secret.decrypt(raw_token)
    if not token:
        return None
    api_base = (bot.get("api_base") or "https://api.telegram.org").strip().rstrip("/") or "https://api.telegram.org"
    proxy = bot.get("proxy") or ""
    me = call_api(token, "getMe", {}, api_base, proxy, timeout=8)
    if not me.get("ok"):
        return None
    uid = (me.get("result") or {}).get("id")
    if not uid:
        return None
    photos = call_api(token, "getUserProfilePhotos", {"user_id": uid, "offset": 0, "limit": 1},
                      api_base, proxy, timeout=8)
    if not photos.get("ok"):
        return None
    results = (photos.get("result") or {})
    sizes = ((results.get("photos") or [[]])[0] or [])
    if not sizes:
        return None
    # 取最大尺寸
    best = max(sizes, key=lambda s: int(s.get("file_size") or 0))
    fid = best.get("file_id")
    if not fid:
        return None
    finfo = call_api(token, "getFile", {"file_id": fid}, api_base, proxy, timeout=8)
    if not finfo.get("ok"):
        return None
    path = ((finfo.get("result") or {}).get("file_path") or "").strip()
    if not path:
        return None
    file_url = "%s/file/bot%s/%s" % (api_base, token, path.lstrip("/"))
    try:
        req = urllib.request.Request(file_url, headers={"User-Agent": "Mozilla/5.0"})
        with _urlopen(req, proxy, 10) as resp:
            data = resp.read()
            ctype = (resp.headers.get("Content-Type") or "image/jpeg").split(";")[0].strip()
        if data and ctype.startswith("image/"):
            return (data, ctype)
    except Exception:
        return None
    return None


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
    for key in ("msg_count", "fail_count", "enabled_at", "update_offset", "created_at", "updated_at", "last_run_at"):
        try:
            d[key] = float(d.get(key) or 0)
        except (ValueError, TypeError):
            d[key] = 0.0
    d["bot_type_name"] = next((t["name"] for t in BOT_TYPES if t["id"] == d.get("bot_type")), "自定义流程")
    d["avatar"] = str(d.get("avatar") or "").strip()
    # 自动菜单：无需连线，前端/接口可直接读取节点图中已配置的底部菜单
    d["menus"] = collect_bot_menus(graph)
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
                update_offset, status, last_error, msg_count, avatar, created_at, updated_at, last_run_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (bid, name, btype, token,
             str(data.get("api_base") or "https://api.telegram.org").strip()[:300],
             str(data.get("proxy") or "").strip()[:300],
             str(data.get("description") or "").strip()[:500],
             1 if data.get("enabled") else 0,
             json.dumps(graph, ensure_ascii=False), 0, "", "", 0,
             str(data.get("avatar") or "").strip()[:600], now, now, 0))
    # 每 Bot 独立数据文件：创建 Bot 即生成对应的 sqlite 文件
    _ensure_bot_data(bid)
    sync_workers()
    schedule_auto_register_menus(bid)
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
               description=?, graph=?, avatar=?, updated_at=? WHERE id=?""",
            (name, btype, token,
             str(data.get("api_base", old["api_base"]) or "").strip()[:300],
             str(data.get("proxy", old["proxy"]) or "").strip()[:300],
             str(data.get("description", old["description"]) or "").strip()[:500],
             json.dumps(graph, ensure_ascii=False),
             str(data.get("avatar", old.get("avatar", "")) or "").strip()[:600],
             time.time(), bot_id))
    sync_workers()
    schedule_auto_register_menus(bot_id)
    return get_bot(bot_id)


def delete_bot(bot_id: str) -> bool:
    with _MENU_LOCK:
        _MENU_SIG.pop(bot_id, None)
    with store_db.store_tx() as conn:
        cur = conn.execute("DELETE FROM tgbot_bots WHERE id=?", (bot_id,))
        deleted = cur.rowcount > 0
        conn.execute("DELETE FROM tgbot_logs WHERE bot_id=?", (bot_id,))
    # 同步删除该 Bot 的独立数据文件（消息 / 日志 / 保存记录 / 用户列表随 Bot 一并清除）
    try:
        bot_db.remove_bot_db(bot_id)
    except Exception as e:
        _log.warning("删除 Bot 数据文件失败（bot=%s）：%s", bot_id, e)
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
    now = time.time()
    with store_db.store_tx() as conn:
        cur = conn.execute(
            "UPDATE tgbot_bots SET enabled=?, status=?, last_error=?, enabled_at=?, fail_count=?, updated_at=? WHERE id=?",
            (1 if enabled else 0, "" if enabled else "已停用", "",
             now if enabled else 0, 0 if enabled else 0, now, bot_id))
        if cur.rowcount <= 0:
            return None
    sync_workers()
    if enabled:
        schedule_auto_register_menus(bot_id)
    workers = worker_status()
    bot = get_bot(bot_id)
    running = bool(bot and bot.get("id") in (workers.get("ids") or []))
    if enabled:
        if running:
            add_log(bot_id, "ok", "启动成功：后台 getUpdates 轮询已开启", "", "启用 Bot")
        else:
            add_log(bot_id, "log", "已启用，但未配置 Token 或轮询未启动，请先填写 Token 后重试", "", "启用 Bot")
    else:
        add_log(bot_id, "log", "已停用后台轮询", "", "停用 Bot")
    return bot


def set_offset(bot_id: str, offset: int) -> None:
    with store_db.store_tx() as conn:
        conn.execute("UPDATE tgbot_bots SET update_offset=? WHERE id=?", (int(offset), bot_id))


def add_log(bot_id: str, direction: str, text: str = "", chat_id: str = "", detail: str = "") -> None:
    try:
        _ensure_bot_data(bot_id)
        with _bot_tx(bot_id) as conn:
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


def record_bot_user(bot_id: str, event: Dict[str, Any], action: str = "", text: str = "") -> None:
    """登记真实使用过机器人的 Telegram 用户（模拟区 / 测试入口不调用此函数）。
    每个 bot + user_id 一行：首次插入，之后累计次数并刷新最近操作。"""
    uid = str(event.get("user_id") or "").strip()
    if not uid:
        return
    now = time.time()
    fname = str(event.get("first_name") or "")[:80]
    uname = str(event.get("username") or "")[:80]
    chat_id = str(event.get("chat_id") or "")[:80]
    chat_type = str(event.get("chat_type") or "")[:20]
    act = str(action or "")[:60]
    txt = str(text or "")[:200]
    try:
        _ensure_bot_data(bot_id)
        with _bot_tx(bot_id) as conn:
            old = conn.execute(
                "SELECT id FROM tgbot_users WHERE bot_id=? AND user_id=?", (bot_id, uid)).fetchone()
            if old:
                conn.execute(
                    """UPDATE tgbot_users SET first_name=?, username=?, chat_id=?, chat_type=?,
                       msg_count=msg_count+1, last_action=?, last_text=?, last_seen=? WHERE id=?""",
                    (fname, uname, chat_id, chat_type, act, txt, now, old[0]))
            else:
                conn.execute(
                    """INSERT INTO tgbot_users (bot_id, user_id, first_name, username, chat_id,
                       chat_type, msg_count, last_action, last_text, first_seen, last_seen)
                       VALUES (?,?,?,?,?,?,1,?,?,?,?)""",
                    (bot_id, uid[:80], fname, uname, chat_id, chat_type, act, txt, now, now))
            # 每 bot 最多保留 500 个用户（先查再删，兼容 MySQL）
            old_rows = conn.execute(
                "SELECT id FROM tgbot_users WHERE bot_id=? ORDER BY last_seen DESC LIMIT ? OFFSET ?",
                (bot_id, 500, 500)).fetchall()
            for r in old_rows:
                conn.execute("DELETE FROM tgbot_users WHERE id=?", (r[0],))
    except Exception as e:
        _log.warning("TG Bot 用户登记失败：%s", e)


def list_bot_users(bot_id: str = "", limit: int = 200) -> Dict[str, Any]:
    _ensure_bot_data(bot_id)
    conn = _bot_conn(bot_id)
    try:
        rows = conn.execute(
            """SELECT user_id, first_name, username, chat_id, chat_type, msg_count,
                      last_action, last_text, first_seen, last_seen
               FROM tgbot_users WHERE bot_id=? ORDER BY last_seen DESC LIMIT ?""",
            (bot_id, max(1, min(int(limit or 200), 1000)))).fetchall()
        total = conn.execute("SELECT COUNT(*) FROM tgbot_users WHERE bot_id=?", (bot_id,)).fetchone()[0]
    finally:
        conn.close()
    return {"users": [{"user_id": r[0], "first_name": r[1], "username": r[2], "chat_id": r[3],
                       "chat_type": r[4], "msg_count": r[5], "last_action": r[6], "last_text": r[7],
                       "first_seen": r[8], "last_seen": r[9]} for r in rows],
            "total": total}


# ---------------- 自定义管理员 / 黑名单（用户管理模块） ----------------
def list_bot_admins(bot_id: str) -> List[Dict[str, Any]]:
    _ensure_bot_data(bot_id)
    conn = _bot_conn(bot_id)
    try:
        rows = conn.execute(
            "SELECT user_id, first_name, username, added_at FROM tgbot_admins "
            "WHERE bot_id=? ORDER BY added_at DESC", (bot_id,)).fetchall()
    finally:
        conn.close()
    return [{"user_id": r[0], "first_name": r[1], "username": r[2], "added_at": r[3]} for r in rows]


def set_bot_admin(bot_id: str, user_id: str, first_name: str = "", username: str = "") -> bool:
    if not bot_id or not user_id:
        return False
    try:
        with _bot_tx(bot_id) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO tgbot_admins (bot_id, user_id, first_name, username, added_at) "
                "VALUES (?,?,?,?,?)",
                (bot_id, str(user_id)[:80], str(first_name or "")[:80],
                 str(username or "")[:80], time.time()))
        return True
    except Exception as e:
        _log.warning("TG Bot 设置管理员失败：%s", e)
        return False


def remove_bot_admin(bot_id: str, user_id: str) -> bool:
    if not bot_id or not user_id:
        return False
    try:
        with _bot_tx(bot_id) as conn:
            conn.execute("DELETE FROM tgbot_admins WHERE bot_id=? AND user_id=?", (bot_id, str(user_id)))
        return True
    except Exception as e:
        _log.warning("TG Bot 移除管理员失败：%s", e)
        return False


def is_bot_admin(bot_id: str, user_id: str) -> bool:
    if not bot_id or not user_id:
        return False
    try:
        conn = _bot_conn(bot_id)
        try:
            return conn.execute(
                "SELECT 1 FROM tgbot_admins WHERE bot_id=? AND user_id=? LIMIT 1",
                (bot_id, str(user_id))).fetchone() is not None
        finally:
            conn.close()
    except Exception:
        return False


def list_bot_blocks(bot_id: str) -> List[Dict[str, Any]]:
    _ensure_bot_data(bot_id)
    conn = _bot_conn(bot_id)
    try:
        rows = conn.execute(
            "SELECT user_id, first_name, username, reason, added_at FROM tgbot_blocks "
            "WHERE bot_id=? ORDER BY added_at DESC", (bot_id,)).fetchall()
    finally:
        conn.close()
    return [{"user_id": r[0], "first_name": r[1], "username": r[2],
             "reason": r[3], "added_at": r[4]} for r in rows]


def set_bot_block(bot_id: str, user_id: str, first_name: str = "", username: str = "",
                  reason: str = "") -> bool:
    if not bot_id or not user_id:
        return False
    try:
        with _bot_tx(bot_id) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO tgbot_blocks (bot_id, user_id, first_name, username, reason, added_at) "
                "VALUES (?,?,?,?,?,?)",
                (bot_id, str(user_id)[:80], str(first_name or "")[:80],
                 str(username or "")[:80], str(reason or "")[:200], time.time()))
        return True
    except Exception as e:
        _log.warning("TG Bot 拉黑用户失败：%s", e)
        return False


def remove_bot_block(bot_id: str, user_id: str) -> bool:
    if not bot_id or not user_id:
        return False
    try:
        with _bot_tx(bot_id) as conn:
            conn.execute("DELETE FROM tgbot_blocks WHERE bot_id=? AND user_id=?", (bot_id, str(user_id)))
        return True
    except Exception as e:
        _log.warning("TG Bot 解封用户失败：%s", e)
        return False


def is_bot_blocked(bot_id: str, user_id: str) -> bool:
    if not bot_id or not user_id:
        return False
    try:
        conn = _bot_conn(bot_id)
        try:
            return conn.execute(
                "SELECT 1 FROM tgbot_blocks WHERE bot_id=? AND user_id=? LIMIT 1",
                (bot_id, str(user_id))).fetchone() is not None
        finally:
            conn.close()
    except Exception:
        return False


def list_logs(bot_id: str = "", limit: int = 80) -> List[Dict[str, Any]]:
    limit = max(1, min(int(limit or 80), 300))
    if not bot_id:
        # bot_id 为空时合并所有 Bot 的数据文件
        merged = []
        for bid in bot_db.list_bot_db_ids():
            try:
                conn = bot_db.bot_conn(bid)
                try:
                    merged.extend([dict(r) for r in conn.execute(
                        "SELECT * FROM tgbot_logs ORDER BY created_at DESC LIMIT ?",
                        (limit,)).fetchall()])
                finally:
                    conn.close()
            except Exception as e:
                _log.warning("读取 Bot 日志失败（bot=%s）：%s", bid, e)
        merged.sort(key=lambda r: r.get("created_at") or 0, reverse=True)
        return merged[:limit]
    _ensure_bot_data(bot_id)
    conn = _bot_conn(bot_id)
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
              extra: Any = None, target: str = "", bot_name: str = "",
              dry_run: bool = False) -> str:
    """保存类节点的统一落库入口（内置 tgbot_saved 表）；推演落库时打 dry_run 标记以区分真实数据。"""
    sid = uuid.uuid4().hex[:12]
    if dry_run:
        meta: Any = {}
        if isinstance(extra, dict):
            meta = dict(extra)
        elif isinstance(extra, str) and extra.strip():
            try:
                parsed = json.loads(extra)
                meta = dict(parsed) if isinstance(parsed, dict) else {"raw": extra}
            except Exception:
                meta = {"raw": extra}
        meta["dry_run"] = True
        extra = json.dumps(meta, ensure_ascii=False)
    elif extra is not None and not isinstance(extra, str):
        extra = json.dumps(extra, ensure_ascii=False)
    try:
        _ensure_bot_data(bot_id)
        with _bot_tx(bot_id) as conn:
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


def list_messages(bot_id: str = "", limit: int = 100,
                  direction: str = "", q: str = "") -> List[Dict[str, Any]]:
    """消息查看列表：只取真实收发消息（in / out），支持方向、关键词筛选。"""
    limit = max(1, min(int(limit or 100), 300))
    where, args = [], []
    if bot_id:
        where.append("bot_id=?")
        args.append(bot_id)
    d = (direction or "").strip().lower()
    if d in ("in", "out"):
        where.append("direction=?")
        args.append(d)
    else:
        where.append("direction IN ('in','out')")
    kw = (q or "").strip()
    if kw:
        where.append("(text LIKE ? OR chat_id LIKE ? OR detail LIKE ?)")
        like = "%" + kw + "%"
        args.extend([like, like, like])
    sql = ("SELECT id, bot_id, bot_name, direction, chat_id, text, detail, created_at "
           "FROM tgbot_logs WHERE " + " AND ".join(where) +
           " ORDER BY created_at DESC LIMIT ?")
    args.append(limit)
    _ensure_bot_data(bot_id)
    conn = _bot_conn(bot_id)
    try:
        return [dict(r) for r in conn.execute(sql, args).fetchall()]
    finally:
        conn.close()


def count_messages(bot_id: str = "", after_ts: float = 0) -> int:
    """收发消息计数；after_ts>0 时只统计该时间点之后的新消息（供「消息列表」未读徽标）。"""
    where, args = ["direction IN ('in','out')"], []
    if bot_id:
        where.append("bot_id=?")
        args.append(bot_id)
    try:
        after_ts = float(after_ts or 0)
    except (TypeError, ValueError):
        after_ts = 0.0
    if after_ts > 0:
        where.append("created_at>?")
        args.append(after_ts)
    _ensure_bot_data(bot_id)
    conn = _bot_conn(bot_id)
    try:
        row = conn.execute(
            "SELECT COUNT(*) FROM tgbot_logs WHERE " + " AND ".join(where), args).fetchone()
        return int(row[0] if row else 0)
    finally:
        conn.close()


def clear_messages(bot_id: str = "") -> int:
    """只清空收发消息（in / out），保留 ok / log / err 等系统运行日志。"""
    if not bot_id:
        # 空 bot_id = 清理所有 Bot 的数据文件
        total = 0
        for bid in bot_db.list_bot_db_ids():
            try:
                with bot_db.bot_tx(bid) as conn:
                    total += conn.execute(
                        "DELETE FROM tgbot_logs WHERE direction IN ('in','out')").rowcount
            except Exception as e:
                _log.warning("清空 Bot 消息失败（bot=%s）：%s", bid, e)
        return total
    _ensure_bot_data(bot_id)
    with _bot_tx(bot_id) as conn:
        if bot_id:
            cur = conn.execute("DELETE FROM tgbot_logs WHERE bot_id=? AND direction IN ('in','out')",
                               (bot_id,))
        else:
            cur = conn.execute("DELETE FROM tgbot_logs WHERE direction IN ('in','out')")
        return cur.rowcount


def list_saved(bot_id: str = "", limit: int = 80) -> List[Dict[str, Any]]:
    limit = max(1, min(int(limit or 80), 300))
    if not bot_id:
        merged = []
        for bid in bot_db.list_bot_db_ids():
            try:
                conn = bot_db.bot_conn(bid)
                try:
                    merged.extend([dict(r) for r in conn.execute(
                        "SELECT * FROM tgbot_saved ORDER BY created_at DESC LIMIT ?",
                        (limit,)).fetchall()])
                finally:
                    conn.close()
            except Exception as e:
                _log.warning("读取 Bot 保存记录失败（bot=%s）：%s", bid, e)
        merged.sort(key=lambda r: r.get("created_at") or 0, reverse=True)
        return merged[:limit]
    _ensure_bot_data(bot_id)
    conn = _bot_conn(bot_id)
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

def _cb_values(raw: Any) -> List[str]:
    """按钮回调触发器支持多个回调值：换行 / 逗号 / 竖线 / 分号分隔。"""
    return [s.strip() for s in re.split(r"[\r\n,，;；|]+", str(raw or "")) if s.strip()]


def _cb_dynamic_vars(cb: Any) -> Dict[str, str]:
    """从 callback_data 提取动态参数：如 del:123 -> cb_key=del, cb_arg=123, cb_p1=123。"""
    out = {"cb_key": "", "cb_arg": "", "cb_p1": "", "cb_p2": "", "cb_p3": ""}
    s = str(cb or "").strip()
    if not s:
        return out
    parts = [x.strip() for x in re.split(r"[:|#\s]+", s) if x.strip()]
    if parts:
        out["cb_key"] = parts[0]
        out["cb_arg"] = s[len(parts[0]):].lstrip(":|# \t")
        for i in range(1, 4):
            out["cb_p%d" % i] = parts[i] if len(parts) > i else ""
    return out


def _match_callback(node: Dict[str, Any], event: Dict[str, Any]) -> Tuple[bool, Dict[str, str]]:
    """按钮回调匹配：多值任一命中即可；返回 (是否命中, 正则捕获变量)。"""
    if event.get("type") != "callback":
        return False, {}
    p = node.get("params") or {}
    pats = _cb_values(p.get("callback"))
    if not pats:
        return True, {}
    got = str(event.get("callback") or "")
    mode = str(p.get("mode") or "exact").strip().lower()
    for pat in pats:
        if mode == "starts":
            if got.startswith(pat):
                return True, {}
        elif mode == "contains":
            if pat.lower() in got.lower():
                return True, {}
        elif mode == "regex":
            try:
                m = re.search(pat, got)
            except re.error:
                continue
            if m:
                g = m.groups()
                return True, {"cb_m1": str(g[0] or "") if len(g) > 0 else "",
                              "cb_m2": str(g[1] or "") if len(g) > 1 else "",
                              "cb_m3": str(g[2] or "") if len(g) > 2 else ""}
        else:
            if got == pat:
                return True, {}
    return False, {}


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
        return _match_callback(node, event)[0]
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
    if t == "trigger.join_request":
        if event.get("type") != "join_request":
            return False
        cf = str(p.get("chat_filter") or "").strip()
        return (not cf) or cf == str(event.get("chat_id") or "")
    if t == "trigger.left_member":
        return event.get("type") == "left_member"
    if t in ("trigger.channel_post", "trigger.edited_message"):
        want_type = "channel_post" if t == "trigger.channel_post" else "edited_message"
        if event.get("type") != want_type:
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
    return False


def _trigger_denied(node: Dict[str, Any], event: Dict[str, Any], ctx: Dict[str, Any]) -> str:
    """触发器权限检查（命令触发节点的 使用权限 / 聊天类型 设置）。
    返回拒绝原因字符串；空字符串表示放行。"""
    p = node.get("params") or {}
    roles = str(p.get("allowed_roles") or "所有人").strip()
    chats = str(p.get("allowed_chats") or "全部").strip()
    if roles == "所有人" and chats == "全部":
        return ""
    src = str(event.get("source") or "")
    if src in ("test", "sim"):
        return ""  # 模拟区 / 测试入口按设计者身份放行
    # 聊天类型：private→私聊；group / supergroup / channel→群聊
    ct = str(event.get("chat_type") or "").strip().lower()
    if chats == "仅私聊" and ct != "private":
        return "该命令仅限私聊使用（当前为群聊）"
    if chats == "仅群聊" and ct in ("", "private"):
        return "该命令仅在群聊 / 频道中可用（当前为私聊）"
    if roles in ("仅管理员", "仅普通用户"):
        admins = _effective_admins(p, ctx)
        # 合并「用户管理」卡片登记的动态管理员（兼容未经过 run_graph 的直接调用）
        _bid = str(ctx.get("bot_id") or "")
        if _bid:
            admins |= set(str(x["user_id"]) for x in list_bot_admins(_bid))
        uid = str(event.get("user_id") or "")
        is_admin = bool(admins) and uid in admins
        if roles == "仅管理员" and not is_admin:
            return "该命令仅管理员可用"
        if roles == "仅普通用户" and is_admin:
            return "该命令仅普通用户可用（当前用户是管理员）"
    return ""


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


def _button_url(val: str) -> str:
    """把按钮的值识别为跳转链接（网址 / 群频道 / tg 深链）。

    支持：
    - 完整网址：https://...、http://...
    - Telegram 群 / 频道链接：https://t.me/xxx、t.me/xxx、telegram.me/xxx
    - 用户名简写：@channel / @group → https://t.me/channel
    - 应用内深链 / 邮件：tg://...、mailto:...
    - 显式前缀：url:链接、link:链接、链接:链接、网址:链接
    不是链接则返回空串（按普通回调按钮处理）。
    """
    s = str(val or "").strip()
    if not s:
        return ""
    low = s.lower()
    for pre in ("url:", "url=", "link:", "link=", "链接:", "链接=", "网址:", "网址="):
        if low.startswith(pre):
            s = s[len(pre):].strip()
            low = s.lower()
            break
    if not s:
        return ""
    if low.startswith("@"):
        name = s[1:].strip()
        return ("https://t.me/" + name) if re.fullmatch(r"[A-Za-z0-9_]{3,64}", name) else ""
    if low.startswith(("http://", "https://", "tg://", "mailto:")):
        return s[:256]
    if low.startswith(("t.me/", "telegram.me/", "telegram.dog/")):
        return ("https://" + s)[:256]
    return ""


def _layout_cols(layout: str) -> Any:
    """按钮布局 → 每行数量：auto/空 → 按输入分行；row/全部 → 全部单行；每行 N 个 → N。"""
    lay = str(layout or "").strip()
    if not lay or lay.lower() in ("auto", "自动"):
        return "auto"
    if lay.startswith("全部") or lay.lower() in ("row", "single"):
        return "row"
    m = re.search(r"(\d+)", lay)
    return int(m.group(1)) if m else "auto"


def _parse_keyboard(raw: str, inline: bool = True, layout: str = "auto") -> Dict[str, Any]:
    """多按钮 + 多种排列布局 → Telegram keyboard 结构。

    按钮写法：
    - 每行一组（同组多个按钮并排），组内用英文/中文逗号分隔；
    - 换行、竖线「|」或分号「;」分组为多行；
    - 单个按钮为「标签:回调值」（也支持中文冒号），只有标签时回调值=标签；
    - 值写成链接（https://...、t.me/xxx、@群或频道用户名、tg://...、mailto:...，
      或显式 url:链接）时生成跳转链接按钮（仅内联键盘有效，显示 ↗，点击打开链接/群/频道）。
    布局 layout：
    - auto：保持输入分行；
    - 每行 N 个：把所有按钮按 N 个一行重新排列（自动换行）；
    - row/全部：所有按钮排成一行。
    """
    rows = []
    for line in str(raw or "").replace("|", "\n").replace(";", "\n").replace("；", "\n").splitlines():
        line = line.strip()
        if not line:
            continue
        row = []
        for item in re.split(r"[,，]", line):
            item = item.strip()
            if not item:
                continue
            if ":" in item:
                label, cb = item.split(":", 1)
            elif "：" in item:
                label, cb = item.split("：", 1)
            else:
                label, cb = item, item
            label = label.strip()[:60]
            if not label:
                continue
            url = _button_url(cb) if inline else ""
            cell = {"text": label}
            if url:
                cell["url"] = url
            elif inline:
                cell["callback_data"] = (cb.strip() or label)[:60]
            elif label == "📱":
                cell["request_contact"] = True
            row.append(cell)
        if row:
            rows.append(row)
    if not rows:
        return {}
    cols = _layout_cols(layout)
    if cols == "row":
        rows = [[c for r in rows for c in r]]
    elif isinstance(cols, int) and cols > 0:
        cells = [c for r in rows for c in r]
        rows = [cells[i:i + cols] for i in range(0, len(cells), cols)]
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


# ---------------------------------------------------------------------------
# 媒体节点辅助：目录扫描 / 本地文件上传 / 管理员解析 / 加群待审批队列
# ---------------------------------------------------------------------------

_VIDEO_EXTS = {".mp4", ".mkv", ".avi", ".mov", ".webm", ".ts", ".flv", ".wmv",
               ".m4v", ".mpg", ".mpeg", ".3gp"}
_PHOTO_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"}
_TG_UPLOAD_CAP = 50 * 1024 * 1024  # Telegram 普通机器人 multipart 上传上限 50MB

# 手动审批模式的待审批队列（内存态）：bot_id -> {"chat_id:user_id": info}
_join_pending: Dict[str, Dict[str, Dict[str, str]]] = {}


def _fhash(s: str) -> str:
    return hashlib.sha1(s.encode("utf-8", "replace")).hexdigest()[:8]


def _fmt_size(n: int) -> str:
    f = float(n or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if f < 1024 or unit == "TB":
            return ("%d" % f if unit == "B" else "%.1f" % f) + unit
        f /= 1024.0
    return "?"


def _media_card_items(bot_id: str, kind: str, media: Any) -> List[Dict[str, Any]]:
    """为模拟聊天窗口生成媒体预览条目：本地文件走受控 media 接口，http(s) 链接直接使用；
    file_id / 不存在 / 模板未解析的路径不生成（前端退回文本占位）。"""
    vals = media if isinstance(media, (list, tuple)) else ([media] if media else [])
    out: List[Dict[str, Any]] = []
    k = str(kind or "")
    for m in vals[:12]:
        s = str(m or "").strip()
        if not s:
            continue
        if s.startswith(("http://", "https://")):
            name = s.rsplit("/", 1)[-1].split("?")[0] or k or "媒体"
            out.append({"kind": k, "name": name[:80], "size": 0, "url": s})
            continue
        if os.path.isabs(s) and os.path.isfile(s):
            try:
                size = os.path.getsize(s)
            except OSError:
                size = 0
            out.append({
                "kind": k, "name": os.path.basename(s), "size": size,
                "url": "/api/tgbot/bots/%s/media?path=%s" % (
                    urllib.parse.quote(str(bot_id or ""), safe=""),
                    urllib.parse.quote(os.path.realpath(s), safe=""))})
    return out


def bot_media_roots(bot: Dict[str, Any]) -> List[str]:
    """该 Bot 允许被模拟窗口预览的媒体目录：节点里配置的媒体目录与单文件所在目录。"""
    roots: List[str] = []
    graph = _clean_graph(bot.get("graph"))
    for n in graph.get("nodes") or []:
        p = n.get("params") or {}
        dp = str(p.get("dir_path") or "").strip()
        if dp and os.path.isabs(dp) and os.path.isdir(dp):
            roots.append(os.path.realpath(dp))
        for key in ("photo", "video", "audio", "document"):
            raw = str(p.get(key) or "")
            for seg in re.split(r"[\r\n,，;；]+", raw):
                s = seg.strip()
                if not s or "{{" in s or not os.path.isabs(s):
                    continue
                if os.path.isfile(s):
                    roots.append(os.path.realpath(os.path.dirname(s)))
                elif os.path.isdir(s):
                    roots.append(os.path.realpath(s))
    return list(dict.fromkeys(roots))


def resolve_bot_media(bot: Dict[str, Any], path: str) -> str:
    """校验请求的文件是否位于该 Bot 媒体目录内，返回真实路径；越界或不存在返回空串。"""
    if not path:
        return ""
    try:
        real = os.path.realpath(path)
    except (OSError, ValueError):
        return ""
    if not os.path.isfile(real):
        return ""
    for root in bot_media_roots(bot):
        try:
            if os.path.commonpath([root, real]) == root:
                return real
        except ValueError:
            continue
    return ""


def _scan_dir(dp: str, exts: Optional[set] = None) -> Tuple[List[Tuple[str, str, int]], str]:
    """扫描目录下的文件，返回 ([(文件名, 完整路径, 大小)], 错误信息)。按文件名排序。"""
    if not dp:
        return [], "未填写媒体目录"
    if not os.path.isdir(dp):
        return [], "目录不存在或不可读：" + dp
    out: List[Tuple[str, str, int]] = []
    try:
        for name in sorted(os.listdir(dp)):
            fp = os.path.join(dp, name)
            if not os.path.isfile(fp):
                continue
            if exts is not None and os.path.splitext(name)[1].lower() not in exts:
                continue
            try:
                size = os.path.getsize(fp)
            except OSError:
                size = 0
            out.append((name, fp, size))
    except OSError as e:
        return [], "读取目录失败：" + str(e)
    return out, ""


def _tg_admin_ids(raw: Any) -> set:
    out = set()
    for x in str(raw or "").replace("，", ",").split(","):
        x = x.strip()
        if x:
            out.add(x)
    return out


def _effective_admins(params: Any, ctx: Dict[str, Any]) -> set:
    """节点「允许操作的管理员 ID」∪ 当前机器人全局管理员账号（run_graph 注入的 _global_admins）。

    在「Bot 连接设置」里配置的全局管理员对所有管理类节点始终放行，无需在每个节点重复填写。
    """
    admins = _tg_admin_ids(render_vars(str((params or {}).get("admin_ids") or ""), ctx))
    admins |= set(str(x) for x in (ctx.get("_global_admins") or ()))
    return admins


def _tg_pages(total: int, per_page: int) -> int:
    return max(1, (total + per_page - 1) // per_page)


def _tg_btn(text: str, data: str) -> Dict[str, str]:
    return {"text": str(text)[:60], "callback_data": str(data)[:64]}


def call_api_upload(token: str, method: str, payload: Dict[str, Any],
                    file_field: str, file_path: str,
                    api_base: str = "https://api.telegram.org", proxy: str = "",
                    timeout: int = TG_TIMEOUT) -> Dict[str, Any]:
    """multipart/form-data 上传本地文件调用 Telegram Bot API（sendVideo / sendPhoto / sendDocument）。"""
    token = secret.decrypt((token or "").strip())
    if not token:
        return {"ok": False, "error": "未配置 Bot Token"}
    base = (api_base or "https://api.telegram.org").strip().rstrip("/") or "https://api.telegram.org"
    url = "%s/bot%s/%s" % (base, token, method)
    boundary = uuid.uuid4().hex
    parts: List[bytes] = []
    for k, v in (payload or {}).items():
        parts.append(("--%s\r\nContent-Disposition: form-data; name=\"%s\"\r\n\r\n%s"
                      % (boundary, k, v)).encode("utf-8"))
    try:
        with open(file_path, "rb") as f:
            fdata = f.read()
    except OSError as e:
        return {"ok": False, "error": "读取本地文件失败：" + str(e)}
    parts.append(("--%s\r\nContent-Disposition: form-data; name=\"%s\"; filename=\"%s\"\r\n"
                  "Content-Type: application/octet-stream\r\n\r\n"
                  % (boundary, file_field, os.path.basename(file_path))).encode("utf-8"))
    parts.append(fdata)
    parts.append(("\r\n--%s--\r\n" % boundary).encode("utf-8"))
    body = b"".join(parts)
    last_exc: Optional[Exception] = None
    for attempt in range(2):
        req = urllib.request.Request(url, data=body, method="POST",
                                     headers={"Content-Type": "multipart/form-data; boundary=" + boundary})
        try:
            with _urlopen(req, proxy, timeout if attempt == 0 else min(timeout, 20)) as resp:
                raw = resp.read().decode("utf-8", "replace")
            obj = json.loads(raw) if raw else {}
            if isinstance(obj, dict) and "ok" in obj:
                if obj.get("ok"):
                    return {"ok": True, "result": obj.get("result")}
                return {"ok": False, "error": _tg_desc_zh(obj.get("description") or "", raw)}
            return {"ok": False, "error": "API 返回非 Telegram 协议内容，请检查 API 地址"}
        except urllib.error.HTTPError as e:
            detail = ""
            try:
                obj = json.loads(e.read().decode("utf-8", "replace"))
                if isinstance(obj, dict):
                    detail = obj.get("description") or ""
            except Exception:
                pass
            return {"ok": False, "error": _tg_desc_zh(detail, status=e.code)}
        except Exception as e:
            last_exc = e
            if attempt < 1 and _is_transient_net_err(e):
                time.sleep(0.4)
                continue
            return {"ok": False, "error": _zh_err(e, "上传文件失败，请检查网络或代理设置", proxy)}
    return {"ok": False, "error": _zh_err(last_exc or Exception("上传失败"), "上传文件失败，请稍后重试", proxy)}


def _tg_send_local(token: str, field: str, method: str, path: str, chat_id: str,
                   caption: str, api_base: str, proxy: str, dry: bool) -> str:
    """发送服务器本地文件；返回错误信息（空串表示成功 / 推演通过）。"""
    try:
        size = os.path.getsize(path)
    except OSError:
        size = 0
    if size > _TG_UPLOAD_CAP:
        return "文件 %s（%s）超过 Telegram 普通机器人 50MB 上传限制，无法发送" % (
            os.path.basename(path), _fmt_size(size))
    if dry:
        return ""
    payload = {"chat_id": chat_id or ""}
    if caption:
        payload["caption"] = caption[:1000]
    res = call_api_upload(token, method, payload, field, path, api_base, proxy)
    if not res.get("ok"):
        return res.get("error", "文件发送失败")
    return ""


def _media_nav_run(node: Dict[str, Any], event: Dict[str, Any], ctx: Dict[str, Any],
                   dry: bool, token: str, api_base: str, proxy: str,
                   add_reply, step: Dict[str, Any]) -> None:
    """媒体导航节点：分类 + 分页按钮菜单，点击条目直接发送文件。"""
    p = node.get("params") or {}
    nid = node["id"]
    prefix = "mnav:" + nid + ":"
    dp = render_vars(p.get("dir_path", ""), ctx).strip()
    mode = p.get("mode") or "按子目录分类"
    try:
        per_page = max(1, min(int(float(p.get("per_page") or 8) or 8), 30))
    except (ValueError, TypeError):
        per_page = 8
    title = render_vars(p.get("title", ""), ctx) or "🎬 媒体导航"
    kind = p.get("send_kind") or "发送视频"
    caption_tpl = str(p.get("caption") or "")
    cb = str(event.get("callback") or "")
    rest = cb[len(prefix):] if cb.startswith(prefix) else ""

    if not dp:
        step["status"] = "err"; step["detail"] = "未填写媒体根目录"; return
    if not os.path.isdir(dp):
        step["status"] = "err"; step["detail"] = "目录不存在：" + dp; return

    # 构建分类：[(分类名, [(文件名, 路径, 大小)])]
    cats: List[Tuple[str, List[Tuple[str, str, int]]]] = []
    if mode == "按子目录分类":
        try:
            subs = sorted(d for d in os.listdir(dp)
                          if os.path.isdir(os.path.join(dp, d)) and not d.startswith("."))
        except OSError as e:
            step["status"] = "err"; step["detail"] = "读取目录失败：" + str(e); return
        for d in subs:
            items, _ = _scan_dir(os.path.join(dp, d))
            if items:
                cats.append((d, items))
        root_items, _ = _scan_dir(dp)
        if root_items:
            cats.append(("（根目录）", root_items))
    elif mode == "按扩展名分类":
        items, err = _scan_dir(dp)
        if err:
            step["status"] = "err"; step["detail"] = err; return
        groups: Dict[str, List[Tuple[str, str, int]]] = {}
        for name, fp, size in items:
            groups.setdefault(os.path.splitext(name)[1].lower().lstrip(".") or "无扩展名", []).append((name, fp, size))
        cats = [(k, groups[k]) for k in sorted(groups)]
    else:
        items, err = _scan_dir(dp)
        if err:
            step["status"] = "err"; step["detail"] = err; return
        cats = [("", items)]

    def cat_by_hash(h: str) -> Optional[Tuple[str, List[Tuple[str, str, int]]]]:
        for cname, items in cats:
            if _fhash(cname) == h:
                return (cname, items)
        return None

    def items_kb(cat_name: str, items: List[Tuple[str, str, int]], page: int) -> Dict[str, Any]:
        rows = []
        gseg = ("g:" + _fhash(cat_name) + ":") if cat_name else "g::"
        for name, fp, size in items[page * per_page:(page + 1) * per_page]:
            rows.append([_tg_btn(name[:40], prefix + "s:" + _fhash(fp))])
        total_pages = _tg_pages(len(items), per_page)
        nav = []
        if total_pages > 1:
            if page > 0:
                nav.append(_tg_btn("◀ 上一页", prefix + gseg + str(page - 1)))
            nav.append(_tg_btn("%d / %d 页" % (page + 1, total_pages), prefix + "noop"))
            if page < total_pages - 1:
                nav.append(_tg_btn("下一页 ▶", prefix + gseg + str(page + 1)))
        if cat_name:
            nav.append(_tg_btn("⬅ 分类", prefix + "root"))
        if nav:
            rows.append(nav)
        return {"inline_keyboard": rows}

    def cats_kb() -> Dict[str, Any]:
        rows = []
        row = []
        for cname, items in cats:
            row.append(_tg_btn("%s（%d）" % (cname[:24], len(items)), prefix + "g:" + _fhash(cname) + ":0"))
            if len(row) == 2:
                rows.append(row)
                row = []
        if row:
            rows.append(row)
        return {"inline_keyboard": rows}

    if rest == "" or rest == "root":
        # 入口：显示分类（无分类 / 单分类时直接进列表）
        if len(cats) <= 1:
            cname, items = cats[0] if cats else ("", [])
            text = title + "\n共 %d 个文件" % len(items)
            step["detail"] = "媒体导航（%s）：%d 个文件" % (mode, len(items))
            add_reply(text, markup=items_kb(cname, items, 0), send=True)
            return
        text = title + "\n选择分类浏览（共 %d 个分类）" % len(cats)
        step["detail"] = "媒体导航：%d 个分类" % len(cats)
        add_reply(text, markup=cats_kb(), send=True)
        return
    if rest == "noop":
        step["detail"] = "页码提示（无操作）"
        return
    if rest.startswith("g:"):
        seg = rest[2:].split(":")
        gh, page_s = (seg[0], seg[1] if len(seg) > 1 else "0")
        try:
            page = max(0, int(page_s or 0))
        except ValueError:
            page = 0
        hit = cat_by_hash(gh)
        if not hit:
            step["status"] = "err"; step["detail"] = "分类不存在（目录可能已变化），请重新从菜单进入"
            add_reply("⚠️ 分类已失效，请重新发送导航命令查看", send=True)
            return
        cname, items = hit
        total_pages = _tg_pages(len(items), per_page)
        page = min(page, total_pages - 1)
        text = "%s · %s\n共 %d 个文件 · 第 %d/%d 页" % (title, cname or "全部", len(items), page + 1, total_pages)
        step["detail"] = "媒体导航「%s」第 %d/%d 页" % (cname or "全部", page + 1, total_pages)
        add_reply(text, markup=items_kb(cname, items, page), send=True)
        return
    if rest.startswith("s:"):
        fh = rest[2:]
        target = None
        for cname, items in cats:
            for name, fp, size in items:
                if _fhash(fp) == fh:
                    target = (name, fp, size)
                    break
            if target:
                break
        if not target:
            step["status"] = "err"; step["detail"] = "文件不存在或已被移动"
            add_reply("⚠️ 文件不存在或已被移动，请重新发送导航命令", send=True)
            return
        name, fp, size = target
        wctx = dict(ctx)
        wctx["file_name"] = name
        wctx["file_size"] = _fmt_size(size)
        caption = render_vars(caption_tpl, wctx) if caption_tpl else ""
        field, method = {"发送视频": ("video", "sendVideo"),
                         "发送图片": ("photo", "sendPhoto"),
                         "发送文件": ("document", "sendDocument")}.get(kind, ("video", "sendVideo"))
        step["detail"] = "%s：%s（%s）" % (kind, name, _fmt_size(size))
        add_reply(caption or ("%s %s（%s）" % ({"video": "📹", "photo": "🖼", "document": "📎"}.get(field, "📎"), name, _fmt_size(size))),
                  {"video": "video", "photo": "photo", "document": "document"}.get(field, "document"), fp)
        err = _tg_send_local(token, field, method, fp, ctx.get("chat_id", ""), caption, api_base, proxy, dry)
        if err:
            step["status"] = "err"; step["detail"] = err
        return
    step["status"] = "err"; step["detail"] = "无效的导航回调数据"


def _video_manage_run(node: Dict[str, Any], event: Dict[str, Any], ctx: Dict[str, Any],
                      dry: bool, token: str, api_base: str, proxy: str,
                      add_reply, step: Dict[str, Any]) -> None:
    """单个视频管理节点：分页列出视频，点击发送；管理员可删除文件。"""
    p = node.get("params") or {}
    nid = node["id"]
    prefix = "vman:" + nid + ":"
    dp = render_vars(p.get("dir_path", ""), ctx).strip()
    title = render_vars(p.get("title", ""), ctx) or "📹 视频管理"
    try:
        per_page = max(1, min(int(float(p.get("per_page") or 6) or 6), 30))
    except (ValueError, TypeError):
        per_page = 6
    admins = _effective_admins(p, ctx)
    user_id = str(ctx.get("user_id") or "")
    is_admin = (not admins) or (user_id in admins)
    # 模拟测试区（source=test/sim）视为设计者本人：放开管理员操作，便于测试删除按钮
    if event.get("source") in ("test", "sim"):
        is_admin = True
    cb = str(event.get("callback") or "")
    rest = cb[len(prefix):] if cb.startswith(prefix) else ""

    files, err = _scan_dir(dp, _VIDEO_EXTS)
    if err:
        step["status"] = "err"; step["detail"] = err; return
    if not files:
        step["detail"] = "目录中没有视频文件：" + dp
        add_reply(title + "\n目录中没有视频文件：" + dp, send=True)
        return

    def find(h: str):
        for name, fp, size in files:
            if _fhash(fp) == h:
                return (name, fp, size)
        return None

    def list_page(page: int) -> None:
        total_pages = _tg_pages(len(files), per_page)
        page = max(0, min(page, total_pages - 1))
        rows = []
        for name, fp, size in files[page * per_page:(page + 1) * per_page]:
            row = [_tg_btn("▶ " + name[:36], prefix + "s:" + _fhash(fp))]
            if admins:
                row.append(_tg_btn("🗑", prefix + "d:" + _fhash(fp)))
            rows.append(row)
        nav = []
        if total_pages > 1:
            if page > 0:
                nav.append(_tg_btn("◀ 上一页", prefix + "p:%d" % (page - 1)))
            nav.append(_tg_btn("%d / %d 页" % (page + 1, total_pages), prefix + "noop"))
            if page < total_pages - 1:
                nav.append(_tg_btn("下一页 ▶", prefix + "p:%d" % (page + 1)))
        if nav:
            rows.append(nav)
        text = "%s\n共 %d 个视频 · 第 %d/%d 页%s" % (
            title, len(files), page + 1, total_pages,
            ("\n管理员：" + user_id) if admins and is_admin else "")
        step["detail"] = "视频列表第 %d/%d 页（共 %d 个）" % (page + 1, total_pages, len(files))
        add_reply(text, markup={"inline_keyboard": rows}, send=True)

    if rest == "" or rest.startswith("p:"):
        try:
            page = int(rest[2:].split(":")[0] or 0) if rest.startswith("p:") else 0
        except ValueError:
            page = 0
        list_page(page)
        return
    if rest == "noop":
        step["detail"] = "页码提示（无操作）"
        return
    if rest.startswith("s:"):
        hit = find(rest[2:])
        if not hit:
            step["status"] = "err"; step["detail"] = "视频不存在或已被删除"
            add_reply("⚠️ 视频不存在或已被删除，请重新打开列表", send=True)
            return
        name, fp, size = hit
        step["detail"] = "发送视频：%s（%s）" % (name, _fmt_size(size))
        add_reply("📹 " + name + "（" + _fmt_size(size) + "）", "video", fp)
        err2 = _tg_send_local(token, "video", "sendVideo", fp, ctx.get("chat_id", ""),
                              name[:200], api_base, proxy, dry)
        if err2:
            step["status"] = "err"; step["detail"] = err2
        return
    if rest.startswith("d:"):
        if not admins:
            step["detail"] = "未配置管理员 ID，删除功能已禁用"
            add_reply("⛔ 未配置管理员 ID，删除功能已禁用", send=True)
            return
        if not is_admin:
            step["detail"] = "非管理员尝试删除文件，已拒绝"
            add_reply("⛔ 仅管理员可以删除文件", send=True)
            return
        hit = find(rest[2:])
        if not hit:
            step["status"] = "err"; step["detail"] = "视频不存在或已被删除"
            return
        name, fp, size = hit
        if dry:
            step["detail"] = "推演删除文件：" + name
            return
        try:
            os.remove(fp)
            step["detail"] = "已删除文件：" + name
            add_reply("🗑 已删除：" + name, send=True)
        except OSError as e:
            step["status"] = "err"; step["detail"] = "删除失败：" + str(e)
        return
    step["status"] = "err"; step["detail"] = "无效的管理回调数据"


def _channel_manage_run(node: Dict[str, Any], bot: Dict[str, Any], event: Dict[str, Any],
                        ctx: Dict[str, Any], dry: bool, token: str, api_base: str, proxy: str,
                        add_reply, step: Dict[str, Any]) -> None:
    """频道与加群管理节点：自动 / 手动审批加群申请，命令流程展示频道信息与待审批列表。"""
    p = node.get("params") or {}
    nid = node["id"]
    prefix = "chan:" + nid + ":"
    mode = p.get("mode") or "自动批准"
    admins = _effective_admins(p, ctx)
    welcome_tpl = str(p.get("welcome") or "")
    chat_filter = [x.strip() for x in str(p.get("chat_ids") or "").replace("，", ",").split(",") if x.strip()]
    bot_id = str(bot.get("id") or "")
    ev_type = str(event.get("type") or "")
    cb = str(event.get("callback") or "")
    rest = cb[len(prefix):] if cb.startswith(prefix) else ""

    def _uid_int(u: str):
        return int(u) if str(u).lstrip("-").isdigit() else u

    if ev_type == "join_request":
        chat_id, user_id = ctx.get("chat_id", ""), str(ctx.get("user_id") or "")
        if chat_filter and chat_id not in chat_filter:
            step["detail"] = "频道 " + chat_id + " 不在适用范围，跳过"
            return
        key = chat_id + ":" + user_id
        info = {"chat_id": chat_id, "user_id": user_id,
                "first_name": str(ctx.get("first_name") or ""),
                "username": str(ctx.get("username") or ""),
                "ts": str(int(time.time()))}
        if mode == "自动批准":
            if dry:
                step["detail"] = "推演自动批准 " + (info["first_name"] or user_id) + " 加入 " + chat_id
                return
            res = call_api(token, "approveChatJoinRequest",
                           {"chat_id": chat_id, "user_id": _uid_int(user_id)}, api_base, proxy)
            if not res.get("ok"):
                step["status"] = "err"; step["detail"] = "批准失败：" + res.get("error", "")
                return
            _join_pending.setdefault(bot_id, {}).pop(key, None)
            step["detail"] = "已自动批准 " + (info["first_name"] or user_id) + " 加入 " + chat_id
            add_log(bot_id, "log", step["detail"], chat_id)
            if welcome_tpl:
                w = render_vars(welcome_tpl, ctx)
                add_reply(w)
                call_api(token, "sendMessage", {"chat_id": user_id, "text": w or " "}, api_base, proxy)
            return
        # 手动审批：登记待审批
        if not dry:
            _join_pending.setdefault(bot_id, {})[key] = info
        step["detail"] = "已登记待审批：" + (info["first_name"] or user_id) + "（频道 " + chat_id + "）"
        return

    if rest.startswith(("ok:", "no:")):
        act, _, req_rest = rest.partition(":")
        req_chat, _, req_uid = req_rest.partition(":")
        user_id = str(ctx.get("user_id") or "")
        if admins and user_id not in admins and event.get("source") not in ("test", "sim"):
            step["detail"] = "非管理员尝试审批，已拒绝"
            add_reply("⛔ 仅管理员可以审批", send=True)
            return
        key = req_chat + ":" + req_uid
        info = _join_pending.get(bot_id, {}).pop(key, None) if not dry else None
        verb = "批准" if act == "ok" else "拒绝"
        method = "approveChatJoinRequest" if act == "ok" else "rejectChatJoinRequest"
        if dry:
            step["detail"] = "推演" + verb + "用户 " + req_uid + " 的加群申请（频道 " + req_chat + "）"
            return
        res = call_api(token, method, {"chat_id": req_chat, "user_id": _uid_int(req_uid)}, api_base, proxy)
        if not res.get("ok"):
            step["status"] = "err"; step["detail"] = verb + "失败：" + res.get("error", "")
            return
        step["detail"] = "已" + verb + "用户 " + ((info or {}).get("first_name") or req_uid) + "（频道 " + req_chat + "）"
        if act == "ok" and welcome_tpl:
            wctx = dict(ctx)
            wctx["first_name"] = (info or {}).get("first_name") or ""
            wctx["username"] = (info or {}).get("username") or ""
            w = render_vars(welcome_tpl, wctx)
            add_reply(w)
            call_api(token, "sendMessage", {"chat_id": req_uid, "text": w or " "}, api_base, proxy)
        return

    # 命令流程 / 刷新：展示频道信息与待审批列表
    pend = {k: v for k, v in (_join_pending.get(bot_id) or {}).items()
            if (not chat_filter) or v.get("chat_id") in chat_filter}
    text = "📢 频道与加群管理\n审批模式：" + mode + "\n待审批申请：" + str(len(pend)) + " 条"
    if chat_filter and not dry:
        for c in chat_filter[:5]:
            r = call_api(token, "getChatMemberCount", {"chat_id": c}, api_base, proxy)
            if r.get("ok"):
                text += "\n频道 " + c + " 成员数：" + str(r.get("result"))
    rows = []
    for key, info in list(pend.items())[:20]:
        nm = info.get("first_name") or info.get("username") or info.get("user_id") or "?"
        if mode == "手动审批":
            rows.append([_tg_btn("✅ 批准 " + str(nm)[:20], prefix + "ok:" + key),
                         _tg_btn("❌ 拒绝", prefix + "no:" + key)])
        else:
            rows.append([_tg_btn("✅ " + str(nm)[:20] + "（已自动批准）", prefix + "noop")])
    rows.append([_tg_btn("🔄 刷新", prefix + "list")])
    step["detail"] = "频道管理：%s · 待审批 %d 条" % (mode, len(pend))
    add_reply(text, markup={"inline_keyboard": rows}, send=True)


def _user_manage_run(node: Dict[str, Any], bot: Dict[str, Any], event: Dict[str, Any],
                     ctx: Dict[str, Any], dry: bool, token: str, api_base: str, proxy: str,
                     add_reply, step: Dict[str, Any]) -> None:
    """用户管理卡片：用户统计/列表分页、自定义管理员、拉黑/解封、群发通知（回调自动接管）。"""
    p = node.get("params") or {}
    nid = node["id"]
    prefix = "uman:" + nid + ":"
    bot_id = str(bot.get("id") or "")
    title = render_vars(str(p.get("title") or "👥 用户管理"), ctx)
    try:
        per_page = max(1, min(int(p.get("per_page") or 8), 20))
    except (ValueError, TypeError):
        per_page = 8
    allow_broadcast = str(p.get("allow_broadcast") or "允许") != "禁止"
    super_admins = _effective_admins(p, ctx)
    cb = str(event.get("callback") or "")
    rest = cb[len(prefix):] if cb.startswith(prefix) else ""
    src = str(event.get("source") or "")
    sim = src in ("test", "sim")
    uid = str(ctx.get("user_id") or "")

    def _is_admin(u: str) -> bool:
        return sim or (bool(u) and (u in super_admins or is_bot_admin(bot_id, u)))

    def _uname(u: str, fn: str = "", un: str = "") -> str:
        return (fn or un or u or "?")[:20]

    def _tabs(active: str, total: int, n_admins: int, n_blocks: int) -> List:
        """统计页 / 用户 / 管理员 / 黑名单 切换栏，当前项以 ● 高亮。"""
        def _b(key: str, label: str, act: str):
            return _tg_btn(("● " if active == key else "") + label, prefix + act)
        return [_b("users", "👤 用户 (%d)" % total, "list:0"),
                _b("admins", "🛡 管理员 (%d)" % n_admins, "admins"),
                _b("blocks", "⛔ 黑名单 (%d)" % n_blocks, "blocks")]

    def _counts():
        info = list_bot_users(bot_id, limit=1000)
        return info.get("total", 0), len(list_bot_admins(bot_id)), len(list_bot_blocks(bot_id))

    def _home(page: int = 0, notice: str = "") -> None:
        users_info = list_bot_users(bot_id, limit=1000)
        admins = list_bot_admins(bot_id)
        blocks = list_bot_blocks(bot_id)
        total = users_info.get("total", 0)
        msgs = sum(int(u.get("msg_count") or 0) for u in users_info.get("users", []))
        txt = ("📊 " + title + " · 统计\n用户总数：%d　累计消息：%d\n管理员：%d　黑名单：%d" %
               (total, msgs, len(admins), len(blocks)))
        if notice:
            txt += "\n" + notice
        rows = [_tabs("stats", total, len(admins), len(blocks))]
        foot = [_tg_btn("🔄 刷新", prefix + "home")]
        if allow_broadcast:
            foot.append(_tg_btn("📢 群发通知", prefix + "bcast"))
        rows.append(foot)
        step["detail"] = "用户管理首页：%d 用户 / %d 管理员 / %d 黑名单" % (total, len(admins), len(blocks))
        add_reply(txt, markup={"inline_keyboard": rows}, send=True)

    def _list(page: int) -> None:
        info = list_bot_users(bot_id, limit=1000)
        users = info.get("users", [])
        total = len(users)
        pages = _tg_pages(total, per_page)
        page = max(0, min(page, pages - 1))
        chunk = users[page * per_page:(page + 1) * per_page]
        admins = set(x["user_id"] for x in list_bot_admins(bot_id))
        blocks = set(x["user_id"] for x in list_bot_blocks(bot_id))
        txt = title + " · 用户列表\n共 %d 人 · 第 %d/%d 页" % (total, page + 1, pages)
        rows = [_tabs("users", total, len(admins), len(blocks))]
        for u in chunk:
            uu = str(u.get("user_id") or "")
            flag = ("🛡" if uu in admins else "") + ("⛔" if uu in blocks else "")
            rows.append([_tg_btn("👤 %s %s" % (_uname(uu, u.get("first_name"), u.get("username")), flag),
                                 prefix + "info:" + uu)])
            rows.append([_tg_btn("🛡 取消管理员" if uu in admins else "⭐ 设为管理员",
                                 prefix + ("demote:" if uu in admins else "promo:") + uu),
                         _tg_btn("✅ 解封" if uu in blocks else "⛔ 拉黑",
                                 prefix + ("unban:" if uu in blocks else "ban:") + uu)])
        nav = []
        if page > 0:
            nav.append(_tg_btn("◀ 上一页", prefix + "list:%d" % (page - 1)))
        if page + 1 < pages:
            nav.append(_tg_btn("下一页 ▶", prefix + "list:%d" % (page + 1)))
        nav.append(_tg_btn("🏠 统计", prefix + "home"))
        rows.append(nav)
        step["detail"] = "用户列表第 %d/%d 页（共 %d 人）" % (page + 1, pages, total)
        add_reply(txt, markup={"inline_keyboard": rows}, send=True)

    def _admins() -> None:
        admins = list_bot_admins(bot_id)
        _nt, _na, _nb = _counts()
        rows = [_tabs("admins", _nt, _na, _nb)]
        for a in admins[:20]:
            uu = str(a["user_id"])
            rows.append([_tg_btn("🛡 %s (%s)" % (_uname(uu, a["first_name"], a["username"]), uu),
                                 prefix + "info:" + uu),
                         _tg_btn("➖ 移除", prefix + "demote:" + uu)])
        if super_admins:
            rows.append([_tg_btn("👑 超级管理员：" + ", ".join(sorted(super_admins))[:40], prefix + "noop")])
        rows.append([_tg_btn("🏠 统计", prefix + "home")])
        step["detail"] = "管理员列表：%d 人" % len(admins)
        add_reply(title + " · 管理员（%d 人）" % len(admins),
                  markup={"inline_keyboard": rows}, send=True)

    def _blocks() -> None:
        blocks = list_bot_blocks(bot_id)
        _nt, _na, _nb = _counts()
        rows = [_tabs("blocks", _nt, _na, _nb)]
        for b in blocks[:20]:
            uu = str(b["user_id"])
            rows.append([_tg_btn("⛔ %s (%s)" % (_uname(uu, b["first_name"], b["username"]), uu),
                                 prefix + "info:" + uu),
                         _tg_btn("✅ 解封", prefix + "unban:" + uu)])
        rows.append([_tg_btn("🏠 统计", prefix + "home")])
        step["detail"] = "黑名单：%d 人" % len(blocks)
        add_reply(title + " · 黑名单（%d 人）" % len(blocks),
                  markup={"inline_keyboard": rows}, send=True)

    def _info(target: str) -> None:
        info = list_bot_users(bot_id, limit=1000)
        hit = next((u for u in info.get("users", []) if str(u.get("user_id")) == target), None)
        admins = set(x["user_id"] for x in list_bot_admins(bot_id))
        blocks = set(x["user_id"] for x in list_bot_blocks(bot_id))
        _nt, _na, _nb = _counts()
        txt = (title + " · 用户详情\nID：" + target +
               "\n姓名：" + str((hit or {}).get("first_name") or "-") +
               "\n用户名：@" + str((hit or {}).get("username") or "-") +
               "\n聊天：" + str((hit or {}).get("chat_id") or "-") +
               "\n消息数：" + str((hit or {}).get("msg_count") or 0) +
               "\n最近操作：" + str((hit or {}).get("last_action") or "-") +
               "\n权限：" + ("🛡 管理员 " if target in admins else "普通用户 ") +
               ("⛔ 已拉黑" if target in blocks else "正常"))
        rows = [_tabs("", _nt, _na, _nb),
                [_tg_btn("🛡 取消管理员" if target in admins else "⭐ 设为管理员",
                         prefix + ("demote:" if target in admins else "promo:") + target),
                 _tg_btn("✅ 解封" if target in blocks else "⛔ 拉黑",
                         prefix + ("unban:" if target in blocks else "ban:") + target)],
                [_tg_btn("◀ 返回列表", prefix + "list:0"), _tg_btn("🏠 统计", prefix + "home")]]
        step["detail"] = "用户详情：" + target
        add_reply(txt, markup={"inline_keyboard": rows}, send=True)

    def _broadcast(text: str) -> None:
        if not allow_broadcast:
            step["detail"] = "群发通知已禁用"
            add_reply("⛔ 群发通知已被禁用", send=True)
            return
        info = list_bot_users(bot_id, limit=1000)
        blocked = set(x["user_id"] for x in list_bot_blocks(bot_id))
        targets = []
        seen = set()
        for u in info.get("users", []):
            c = str(u.get("chat_id") or "")
            if c and str(u.get("user_id")) not in blocked and c not in seen:
                seen.add(c)
                targets.append(c)
        if not text:
            step["detail"] = "群发提示：等待 /broadcast 内容"
            add_reply("📢 请发送命令 /broadcast 要群发的内容（仅管理员可用，将发送给全部 %d 位未拉黑用户）" %
                      len(targets), send=True)
            return
        ok = 0
        if not dry:
            for c in targets:
                r = call_api(token, "sendMessage", {"chat_id": c, "text": text}, api_base, proxy)
                if r.get("ok"):
                    ok += 1
            add_log(bot_id, "log", "群发通知：成功 %d/%d 人" % (ok, len(targets)), "", "用户管理")
        step["detail"] = ("推演群发给 %d 位用户" if dry else "群发通知：成功 %d/%d 人" % (ok, len(targets))) % len(targets)
        add_reply("📢 群发完成：成功 %d/%d 人" % (ok if not dry else len(targets), len(targets)), send=True)

    # 群发命令：/broadcast 内容（命令触发连线到本节点时进入）
    cmd = str(event.get("command") or "")
    if cmd.lower() == "/broadcast" and not cb:
        if not _is_admin(uid):
            step["detail"] = "非管理员尝试群发，已拒绝"
            add_reply("⛔ 仅管理员可以群发通知", send=True)
            return
        _broadcast(str(event.get("args") or "").strip())
        return

    if not rest or rest == "home":
        _home()
        return

    act, _, arg = rest.partition(":")
    # 管理类操作需管理员权限
    if act in ("promo", "demote", "ban", "unban", "bcast"):
        if not _is_admin(uid):
            step["detail"] = "非管理员尝试管理操作：" + act
            add_reply("⛔ 仅管理员可以执行此操作", send=True)
            return
    if act == "list":
        try:
            _list(int(arg or 0))
        except (ValueError, TypeError):
            _list(0)
    elif act == "admins":
        _admins()
    elif act == "blocks":
        _blocks()
    elif act == "info" and arg:
        _info(arg)
    elif act == "promo" and arg:
        if not dry:
            set_bot_admin(bot_id, arg, str(ctx.get("first_name") or ""), str(ctx.get("username") or ""))
        step["detail"] = "设为管理员：" + arg
        add_reply("⭐ 已将 " + arg + " 设为管理员", send=True)
    elif act == "demote" and arg:
        if not dry:
            remove_bot_admin(bot_id, arg)
        step["detail"] = "取消管理员：" + arg
        add_reply("➖ 已取消 " + arg + " 的管理员权限", send=True)
    elif act == "ban" and arg:
        if not dry:
            set_bot_block(bot_id, arg, str(ctx.get("first_name") or ""), str(ctx.get("username") or ""))
        step["detail"] = "拉黑用户：" + arg
        add_reply("⛔ 已拉黑 " + arg, send=True)
    elif act == "unban" and arg:
        if not dry:
            remove_bot_block(bot_id, arg)
        step["detail"] = "解封用户：" + arg
        add_reply("✅ 已解封 " + arg, send=True)
    elif act == "bcast":
        _broadcast("")
    else:
        _home()


def run_graph(bot: Dict[str, Any], event: Dict[str, Any], dry_run: bool = False) -> Dict[str, Any]:
    """执行 bot 的可视化节点图；dry_run=True 时只推演流程，不实际调用 Telegram 发送接口。"""
    graph = _clean_graph(bot.get("graph"))
    nodes = {n["id"]: n for n in graph["nodes"]}
    outgoing: Dict[str, List[Dict[str, Any]]] = {}
    for e in graph["edges"]:
        outgoing.setdefault(e["from"], []).append(e)

    ctx = {"bot_name": bot.get("name", ""), "bot_id": str(bot.get("id") or ""),
           "vars": {}, "http_response": ""}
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
    ctx["user_id"] = str(event.get("user_id") or "")
    for extra in ("media_type", "file_id", "file_name", "caption", "member_names", "message_id"):
        ctx[extra] = str(event.get(extra) or "")
    ctx.update(_cb_dynamic_vars(ctx["callback"]))
    # 注入当前机器人全局管理员账号（Bot 连接设置中配置，与「用户列表」管理员同一份数据）
    try:
        _bid = str(bot.get("id") or "")
        ctx["_global_admins"] = [str(x["user_id"]) for x in list_bot_admins(_bid)] if _bid else []
    except Exception:
        ctx["_global_admins"] = []

    # bot 来自 get_bot(include_token=True) 时 token 为密文；decrypt 对明文原样返回
    token = secret.decrypt(bot.get("token", ""))
    api_base = bot.get("api_base") or "https://api.telegram.org"
    proxy = bot.get("proxy") or ""

    steps: List[Dict[str, Any]] = []
    replies: List[str] = []
    cards: List[Dict[str, Any]] = []
    menus: List[Dict[str, Any]] = []
    error = ""

    def add_reply(text: str, kind: str = "text", media: Any = None,
                  markup: Optional[Dict[str, Any]] = None, send: bool = False,
                  poll: Optional[Dict[str, Any]] = None,
                  lottery: Optional[Dict[str, Any]] = None) -> None:
        """同步记录纯文本 replies（兼容旧调用）与结构化 cards（供模拟聊天窗口渲染）。
        send=True 用于自接管节点的用户可见提示 / 菜单（节点内没有自行调 API 发送），
        真实模式下补发 sendMessage；模拟推演只记录不发送。
        poll=结构化投票数据，lottery=结构化抽奖数据，供模拟窗口渲染可交互卡片。"""
        replies.append(text)
        card: Dict[str, Any] = {"text": text, "kind": kind, "media": media or "",
                                "markup": markup or {}}
        if poll:
            card["poll"] = poll
        if lottery:
            card["lottery"] = lottery
        if media:
            items = _media_card_items(str(bot.get("id") or ""), kind, media)
            if items:
                card["media_items"] = items
        cards.append(card)
        if send and not dry_run:
            payload: Dict[str, Any] = {"chat_id": ctx["chat_id"] or "", "text": text or " "}
            if markup:
                payload["reply_markup"] = markup
            res = call_api(token, "sendMessage", payload, api_base, proxy)
            if not res.get("ok"):
                _log.warning("TG Bot 自接管节点消息发送失败：%s", res.get("error"))

    # 抽奖会话拦截：活动按钮回调直接消费；群关键词 / 消息计数报名追加通知后继续走节点流
    try:
        _lot_steps, _lot_notices, _lot_res = _lottery_handle_event(bot, event, dry_run)
    except Exception as _e:
        _log.warning("抽奖事件拦截异常：%s", _e)
        _lot_steps, _lot_notices, _lot_res = [], [], None
    if _lot_res:
        # 真实 Telegram 必须把自接管通知实际发送出去，否则按钮点击「没反应」
        steps.extend(_lot_steps)
        for _n in _lot_notices:
            add_reply(_n["text"], kind=_n["kind"], markup=_n.get("markup"),
                      send=_n.get("send"), lottery=_n.get("lottery"))
        return _lot_res
    steps.extend(_lot_steps)
    for _n in _lot_notices:
        add_reply(_n["text"], kind=_n["kind"], markup=_n.get("markup"),
                  send=_n.get("send"), lottery=_n.get("lottery"))

    # 抽奖设置向导拦截：向导按钮与文本输入自接管，不经过常规节点流
    try:
        _lset_res = _lottery_setup_handle_event(bot, event, dry_run, ctx)
    except Exception as _e:
        _log.warning("抽奖设置事件拦截异常：%s", _e)
        _lset_res = None
    if _lset_res:
        for _c in _lset_res.get("cards") or []:
            add_reply(_c.get("text", ""), kind=_c.get("kind", "text"),
                      markup=_c.get("markup"), send=True, lottery=_c.get("lottery"))
        return _lset_res

    triggers = [n for n in nodes.values() if n["type"].startswith("trigger.")]
    matched = [n for n in triggers if _match_trigger(n, event)]
    # 权限拦截：命中触发器但被「使用权限 / 聊天类型」设置拒绝
    denied_steps = []
    _kept = []
    for _n in matched:
        _why = _trigger_denied(_n, event, ctx)
        if _why:
            denied_steps.append({"node": _n.get("label") or _n["type"], "type": _n["type"],
                                 "id": _n["id"], "status": "blocked", "detail": "权限拦截：" + _why})
        else:
            _kept.append(_n)
    matched = _kept
    # 正则模式命中时把捕获组注入上下文（{{cb_m1}} / {{cb_m2}} / {{cb_m3}}）
    for _n in matched:
        if _n["type"] == "trigger.callback":
            _hit, _cap = _match_callback(_n, event)
            if _hit and _cap:
                ctx.update(_cap)
                break
    # 三类自接管节点：按钮回调 / 加群申请事件不经过常规触发器连线，
    # 直接由对应节点（按回调前缀里的节点 id 匹配）作为入口执行
    _cb_evt = str(event.get("callback") or "")
    _self_nodes = []
    for _n in nodes.values():
        _nt = _n["type"]
        if _nt == "action.media_nav" and _cb_evt.startswith("mnav:" + _n["id"] + ":"):
            _self_nodes.append(_n)
        elif _nt == "action.video_manage" and _cb_evt.startswith("vman:" + _n["id"] + ":"):
            _self_nodes.append(_n)
        elif _nt == "action.channel_manage" and (
                _cb_evt.startswith("chan:" + _n["id"] + ":") or event.get("type") == "join_request"):
            _self_nodes.append(_n)
        elif _nt == "action.user_manage" and _cb_evt.startswith("uman:" + _n["id"] + ":"):
            _self_nodes.append(_n)
    if _self_nodes and not (event.get("type") == "join_request" and matched):
        matched = _self_nodes
    if not matched:
        all_steps = steps + denied_steps
        return {"ok": True, "matched": False, "steps": all_steps, "replies": replies,
                "cards": cards, "menus": [],
                "message": "触发节点被权限设置拦截" if denied_steps else "没有匹配的触发节点"}

    base_ctx = dict(ctx)
    base_ctx["vars"] = dict(ctx.get("vars") or {})
    q = deque([(n["id"], "", base_ctx, {}) for n in matched])
    seen = set()
    steps.extend(denied_steps)  # 被权限拦截的触发节点也记录，便于模拟区排查

    while q and len(steps) < MAX_STEPS:
        nid, via_branch, parent_ctx, edge_vars = q.popleft()
        node = nodes.get(nid)
        if not node:
            continue
        key = (nid, via_branch)
        if key in seen:
            continue
        seen.add(key)
        # 每个节点持有独立上下文快照：连线自定义数据写入 vars，分支间互不污染
        ctx = dict(parent_ctx)
        ctx["vars"] = dict(parent_ctx.get("vars") or {})
        ctx["edge_data"] = dict(edge_vars)
        if edge_vars:
            ctx["vars"].update(edge_vars)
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
                pm = (p.get("parse_mode") or "").strip()
                tkey = {"HTML": "text_html", "Markdown": "text_md", "MarkdownV2": "text_md2"}.get(pm, "text")
                text = render_vars(p.get(tkey, p.get("text", "")), ctx)
                payload: Dict[str, Any] = {"chat_id": ctx["chat_id"] or p.get("chat_id") or "",
                                           "text": text or " "}
                if pm:
                    payload["parse_mode"] = pm
                kb = _parse_keyboard(render_vars(p.get("keyboard", ""), ctx),
                                     layout=p.get("layout", "auto"))
                if kb:
                    payload["reply_markup"] = kb
                step["detail"] = "发送：" + text[:120]
                add_reply(text, markup=kb)
                if not dry_run:
                    res = call_api(token, "sendMessage", payload, api_base, proxy)
                    if not res.get("ok"):
                        step["status"] = "err"
                        step["detail"] = res.get("error", "发送失败")
                        error = step["detail"]
            elif ntype == "action.keyboard":
                text = render_vars(p.get("text", ""), ctx)
                kb = _parse_keyboard(render_vars(p.get("buttons", ""), ctx),
                                     inline=(p.get("inline", "inline") != "reply"),
                                     layout=p.get("layout", "auto"))
                payload = {"chat_id": ctx["chat_id"] or "", "text": text or " "}
                if kb:
                    payload["reply_markup"] = kb
                step["detail"] = "菜单：" + text[:120]
                add_reply(text, markup=kb)
                if not dry_run:
                    res = call_api(token, "sendMessage", payload, api_base, proxy)
                    if not res.get("ok"):
                        step["status"] = "err"
                        step["detail"] = res.get("error", "发送失败")
                        error = step["detail"]
            elif ntype == "action.setmenu":
                raw = render_vars(p.get("commands", ""), ctx)
                cmds = _parse_bot_commands(raw)
                scope = str(p.get("scope") or "").strip()
                if not cmds:
                    step["status"] = "err"
                    step["detail"] = "菜单命令列表为空，请按「/命令 说明」格式填写，每行一条"
                    error = step["detail"]
                else:
                    menus.append({"commands": cmds, "scope": scope})
                    step["detail"] = "设置底部菜单（%d 条）：%s" % (
                        len(cmds), "、".join("/" + c["command"] for c in cmds[:6]))
                    if not dry_run:
                        reg = register_menu(bot, raw, scope)
                        if not reg.get("ok"):
                            step["status"] = "err"
                            step["detail"] = "设置命令菜单失败：" + reg.get("error", "接口调用失败")
                            error = step["detail"]
            elif ntype == "action.ai":
                content = _ai_reply(p, ctx)
                save_as = str(p.get("save_as") or "").strip()
                if save_as:
                    ctx.setdefault("vars", {})[save_as] = content
                    step["detail"] = "写入 vars." + save_as + "：" + content[:100]
                else:
                    step["detail"] = "AI 回复：" + content[:120]
                    add_reply(content)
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
                    add_reply(content)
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
                    add_reply(caption or "[图片] " + items[0][:80], "photo", items[0])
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
                    add_reply(caption or ("[图片×%d] " % len(items) + ", ".join(items[:3])[:80]),
                              "photo", items[:10])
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
                    add_reply(caption if idx == 0 and caption else "[视频] " + url[:80],
                              "video", url)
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
                    add_reply(caption if idx == 0 and caption else "[音频] " + url[:80],
                              "audio", url)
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
                    add_reply(caption or "[文件] " + doc[:80], "document", doc)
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
                sid = add_saved(bot.get("id", ""), "user_message", tag, content,
                                ctx["chat_id"], ctx["first_name"], ctx["username"], extra,
                                bot_name=ctx.get("bot_name", ""), dry_run=dry_run)
                if not sid:
                    step["status"] = "err"
                    step["detail"] = "保存用户消息失败，请检查数据库状态"
                    error = step["detail"]
                else:
                    step["detail"] = ("推演保存（已记入保存记录）" if dry_run else "已保存用户消息") + \
                                     " [" + tag + "]：" + content[:120]
            elif ntype == "action.save_custom":
                content = render_vars(p.get("content", ""), ctx)
                tag = render_vars(p.get("tag", ""), ctx) or "自定义信息"
                extra = _parse_kv(render_vars(p.get("extra", ""), ctx)) or None
                sid = add_saved(bot.get("id", ""), "custom", tag, content,
                                ctx["chat_id"], ctx["first_name"], ctx["username"], extra,
                                bot_name=ctx.get("bot_name", ""), dry_run=dry_run)
                if not sid:
                    step["status"] = "err"
                    step["detail"] = "保存信息失败，请检查数据库状态"
                    error = step["detail"]
                else:
                    step["detail"] = ("推演保存（已记入保存记录）" if dry_run else "已保存信息") + \
                                     " [" + tag + "]：" + content[:120]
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
                            # 推演不写外部业务库，但记入本 Bot 保存记录供预览
                            add_saved(bot.get("id", ""), "database", tag,
                                      columns.get("content") or columns.get("text") or
                                      json.dumps(columns, ensure_ascii=False)[:MAX_TEXT],
                                      ctx["chat_id"], ctx["first_name"], ctx["username"],
                                      {"table": table, "fields": list(columns.keys()), "auto": True},
                                      "dryrun/" + conn_id + "/" + table,
                                      bot_name=ctx.get("bot_name", ""), dry_run=True)
                            step["detail"] = "推演按字段名写入 " + conn_id + "." + table + \
                                             "（%d 个字段，已记入保存记录，未写外部库）" % len(columns)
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
                    sid = add_saved(bot.get("id", ""), "database", tag,
                                    columns.get("content") or
                                    json.dumps(columns, ensure_ascii=False)[:MAX_TEXT],
                                    columns.get("chat_id", ""), columns.get("first_name", ""),
                                    columns.get("username", ""),
                                    {"table": table, "fields": list(columns.keys()), "auto": True},
                                    "builtin/" + table, bot_name=ctx.get("bot_name", ""),
                                    dry_run=dry_run)
                    if not sid:
                        step["status"] = "err"
                        step["detail"] = "写入内置数据库失败，请检查数据库状态"
                        error = step["detail"]
                    else:
                        step["detail"] = ("推演按字段名写入内置表 " if dry_run else "已按字段名自动写入内置表 ") + \
                                         table + "（%d 个字段%s）" % (
                                             len(columns), "，已记入保存记录" if dry_run else "")
            elif ntype == "action.media_nav":
                _media_nav_run(node, event, ctx, dry_run, token, api_base, proxy, add_reply, step)
                if step.get("status") == "err":
                    error = step.get("detail", "")
            elif ntype == "action.video_manage":
                _video_manage_run(node, event, ctx, dry_run, token, api_base, proxy, add_reply, step)
                if step.get("status") == "err":
                    error = step.get("detail", "")
            elif ntype == "action.channel_manage":
                _channel_manage_run(node, bot, event, ctx, dry_run, token, api_base, proxy, add_reply, step)
                if step.get("status") == "err":
                    error = step.get("detail", "")
            elif ntype == "action.user_manage":
                _user_manage_run(node, bot, event, ctx, dry_run, token, api_base, proxy, add_reply, step)
                if step.get("status") == "err":
                    error = step.get("detail", "")
            elif ntype == "action.edit_message":
                mid = render_vars(str(p.get("message_id") or ""), ctx).strip() or str(ctx.get("message_id") or "")
                if not mid and dry_run:
                    mid = "测试消息"
                new_text = render_vars(p.get("text", ""), ctx)
                kb_raw = render_vars(p.get("keyboard", ""), ctx)
                markup = _parse_keyboard(kb_raw, inline=True) if kb_raw.strip() else {}
                if not mid:
                    step["status"] = "err"; step["detail"] = "缺少消息 ID，请先触发一条消息或在节点中填写消息 ID"
                    error = step["detail"]
                elif not new_text.strip() and not markup:
                    step["status"] = "err"; step["detail"] = "请填写新的消息内容或新内联按钮"
                    error = step["detail"]
                else:
                    method = "editMessageText" if new_text.strip() else "editMessageReplyMarkup"
                    payload = {"chat_id": ctx["chat_id"] or "", "message_id": int(mid) if mid.isdigit() else mid}
                    if new_text.strip():
                        payload["text"] = new_text or " "
                        if markup:
                            payload["reply_markup"] = markup
                    else:
                        payload["reply_markup"] = markup
                    step["detail"] = "编辑消息 #" + mid + ("：" + new_text[:120] if new_text.strip() else "（更新按钮）")
                    if dry_run:
                        add_reply("✏️ " + step["detail"])
                    else:
                        res = call_api(token, method, payload, api_base, proxy)
                        if not res.get("ok"):
                            step["status"] = "err"; step["detail"] = res.get("error", "编辑消息失败")
                            error = step["detail"]
            elif ntype == "action.delete_message":
                mid = render_vars(str(p.get("message_id") or ""), ctx).strip() or str(ctx.get("message_id") or "")
                if not mid and dry_run:
                    mid = "测试消息"
                if not mid:
                    step["status"] = "err"; step["detail"] = "缺少消息 ID，请先触发一条消息或在节点中填写消息 ID"
                    error = step["detail"]
                else:
                    step["detail"] = "删除消息 #" + mid
                    if dry_run:
                        add_reply("🗑 " + step["detail"])
                    else:
                        res = call_api(token, "deleteMessage",
                                       {"chat_id": ctx["chat_id"] or "",
                                        "message_id": int(mid) if mid.isdigit() else mid},
                                       api_base, proxy)
                        if not res.get("ok"):
                            step["status"] = "err"; step["detail"] = res.get("error", "删除消息失败")
                            error = step["detail"]
            elif ntype == "action.answer_callback":
                alert = str(p.get("show_alert") or "否") == "是"
                tip = render_vars(p.get("text", ""), ctx) or "已处理"
                cb_id = ""
                try:
                    upd = event.get("update") if isinstance(event.get("update"), dict) else {}
                    cb_id = str((upd.get("callback_query") or {}).get("id") or "")
                except Exception:
                    cb_id = ""
                step["detail"] = "回调应答：" + tip[:120] + ("（弹窗）" if alert else "")
                if not dry_run and cb_id:
                    res = call_api(token, "answerCallbackQuery",
                                   {"callback_query_id": cb_id, "text": tip, "show_alert": alert},
                                   api_base, proxy)
                    if not res.get("ok"):
                        step["status"] = "err"; step["detail"] = res.get("error", "回调应答失败")
                        error = step["detail"]
            elif ntype == "action.poll":
                question = render_vars(p.get("question", ""), ctx).strip()
                opts = [x.strip() for x in render_vars(p.get("options", ""), ctx).splitlines() if x.strip()]
                if not question or len(opts) < 2 or len(opts) > 10:
                    step["status"] = "err"; step["detail"] = "投票需要填写问题和 2-10 个选项（每行一个）"
                    error = step["detail"]
                else:
                    anon = str(p.get("anonymous") or "匿名") != "实名"
                    multi = str(p.get("multiple") or "单选") == "多选"
                    text = "📊 投票：" + question + "\n" + "\n".join(
                        "%d. %s" % (i + 1, o) for i, o in enumerate(opts))
                    add_reply(text, kind="poll", poll={
                        "question": question, "options": opts,
                        "anonymous": anon, "multiple": multi,
                    })
                    step["detail"] = "发送投票：" + question[:80] + "（%d 个选项）" % len(opts)
                    if not dry_run:
                        res = call_api(token, "sendPoll",
                                       {"chat_id": ctx["chat_id"] or "", "question": question,
                                        "options": opts, "is_anonymous": anon,
                                        "allows_multiple_answers": multi}, api_base, proxy)
                        if not res.get("ok"):
                            step["status"] = "err"; step["detail"] = res.get("error", "投票发送失败")
                            error = step["detail"]
            elif ntype == "action.lottery_setup":
                bid = str(bot.get("id") or "")
                is_test = str(event.get("source") or "") in ("test", "sim")
                admin_only_setup = str(p.get("admin_only_setup") or "是") == "是"
                if admin_only_setup and not is_test and str(ctx.get("user_id") or "") not in set(ctx_admins(bot)):
                    msg = "⛔ 仅管理员可以设置抽奖活动。"
                    step["status"] = "blocked"
                    step["detail"] = "非管理员设置被拦截"
                    add_reply(msg, kind="text", send=True)
                else:
                    seed = _lot_campaign_params(dict(p, flow="发起抽奖"), ctx)
                    seed["_admin_only_setup"] = "是" if admin_only_setup else "否"
                    k = _lset_key(nid, str(ctx.get("chat_id") or ""), str(ctx.get("user_id") or ""))
                    _lset_del(bid, k)
                    _lset_save(bid, k, chat_id=str(ctx.get("chat_id") or ""),
                               user_id=str(ctx.get("user_id") or ""), node_id=nid,
                               cfg=seed, step="menu", await_field="")
                    row = _lset_get(bid, k) or {}
                    panel = _lset_panel(bid, row, "请点选下方按钮自定义抽奖条件，或点「✅ 立即发起抽奖」按当前设置开始。")
                    add_reply(panel["text"], kind="lottery", markup=panel["markup"],
                              lottery=_lset_card(panel), send=True)
                    step["detail"] = "打开抽奖设置向导：" + seed["title"]
            elif ntype == "action.lottery":
                bid = str(bot.get("id") or "")
                if str(p.get("flow") or "即时开奖") == "发起抽奖":
                    cfg = _lot_campaign_params(p, ctx)
                    k = _lottery_session_key(nid, ctx.get("chat_id", ""), cfg["tag"])
                    state = {"participants": [], "msg_counts": {}}
                    if cfg["join_mode"] == "按名单参与":
                        for nm, wt in _lottery_entries(cfg["participants"], cfg["mode"] == "权重抽取"):
                            state["participants"].append({"id": "", "name": nm, "w": wt, "n": 1})
                    _lot_session_save(bid, k, chat_id=ctx.get("chat_id", ""), node_id=nid,
                                      tag=cfg["tag"], title=cfg["title"], status="open",
                                      draw_at=cfg["draw_at"], target_count=cfg["target_count"],
                                      params=cfg, state=state)
                    txt = _lottery_desc_text(cfg, state, "open")
                    kb = _lottery_markup(cfg, nid)
                    card = _lottery_card(cfg, state, "open", nid=nid)
                    add_reply(txt, kind="lottery", markup=kb, lottery=card, send=True)
                    # 仅管理员可点开奖时：群公告不显示开奖/进度按钮，另给管理员私聊发管理卡
                    _admin_note = ""
                    if cfg.get("admin_only_draw") and not dry_run and token:
                        _admin_kb = _lottery_markup(cfg, nid, admin=True,
                                                    origin_chat=str(ctx.get("chat_id") or ""))
                        _admin_txt = "🔧 抽奖管理卡（仅管理员可见）\n" + txt
                        _admin_ids = ctx_admins(bot)
                        for _aid in _admin_ids:
                            try:
                                _adm_res = call_api(
                                    token, "sendMessage",
                                    {"chat_id": _aid, "text": _admin_txt,
                                     "reply_markup": _admin_kb}, api_base, proxy)
                                if not _adm_res.get("ok"):
                                    _log.warning("抽奖管理卡发送失败(%s)：%s", _aid,
                                                 _adm_res.get("error"))
                            except Exception as _ae:
                                _log.warning("抽奖管理卡发送异常(%s)：%s", _aid, _ae)
                        _admin_note = " · 管理卡已私发 %d 位管理员" % len(_admin_ids)
                    sv = cfg["save_as"]
                    ctx["vars"][sv] = k
                    ctx["vars"][sv + ".id"] = k
                    ctx["vars"][sv + ".title"] = cfg["title"]
                    ctx["vars"][sv + ".status"] = "open"
                    ctx["vars"][sv + ".key"] = cfg["tag"]
                    ctx[sv] = k
                    step["detail"] = "发起抽奖：" + cfg["title"] + " · " + cfg["join_mode"] + \
                                     " · " + cfg["draw_trigger"] + _admin_note
                else:
                    ckey = str(nid) + "|" + str(ctx.get("chat_id") or "")
                    _cur_mode = str(p.get("mode") or "随机抽取") == "顺序轮流"

                    def _cget(k):
                        try:
                            with _bot_tx(bid) as c:
                                c.execute("CREATE TABLE IF NOT EXISTS tgbot_lottery_cursor "
                                          "(k TEXT PRIMARY KEY, v INTEGER, updated_at REAL)")
                                row = c.execute("SELECT v FROM tgbot_lottery_cursor WHERE k=?", (k,)).fetchone()
                                return int(row[0]) if row else 0
                        except Exception:
                            return 0

                    def _cset(k, v):
                        try:
                            with _bot_tx(bid) as c:
                                c.execute("CREATE TABLE IF NOT EXISTS tgbot_lottery_cursor "
                                          "(k TEXT PRIMARY KEY, v INTEGER, updated_at REAL)")
                                c.execute("INSERT INTO tgbot_lottery_cursor(k,v,updated_at) VALUES(?,?,?) "
                                          "ON CONFLICT(k) DO UPDATE SET v=excluded.v, updated_at=excluded.updated_at",
                                          (k, int(v), time.time()))
                        except Exception:
                            pass

                    cur = _cget(ckey) if (_cur_mode and not dry_run) else 0
                    lres = _lottery_run(p, ctx, cur)
                    ltxt = _lottery_text(lres)
                    sv = lres["save_as"]
                    if lres["ok"]:
                        joined = "、".join(lres["winners"])
                        ctx["vars"][sv] = joined
                        ctx["vars"][sv + ".winners"] = joined
                        ctx["vars"][sv + ".winner"] = lres["winners"][0]
                        ctx["vars"][sv + ".count"] = str(len(lres["winners"]))
                        ctx["vars"][sv + ".total"] = str(lres["total"])
                        ctx["vars"][sv + ".mode"] = lres["mode"]
                        ctx[sv] = joined
                        if _cur_mode and not dry_run:
                            _cset(ckey, lres["next_cursor"])
                        step["detail"] = "抽奖：" + lres["mode"] + " · " + joined[:120]
                    else:
                        step["status"] = "err"; step["detail"] = lres["error"]
                        error = step["detail"]
                    add_reply(ltxt, kind="lottery", lottery=lres, send=lres["ok"])
            elif ntype == "action.location":
                try:
                    lat = float(render_vars(p.get("latitude") or "0", ctx) or 0)
                    lng = float(render_vars(p.get("longitude") or "0", ctx) or 0)
                    bad_geo = not (-90 <= lat <= 90 and -180 <= lng <= 180)
                except (ValueError, TypeError):
                    lat, lng, bad_geo = 0.0, 0.0, True
                if bad_geo:
                    step["status"] = "err"; step["detail"] = "经纬度格式不正确（纬度 -90~90，经度 -180~180）"
                    error = step["detail"]
                else:
                    title = render_vars(p.get("title", ""), ctx).strip()
                    text = "📍 位置" + ("：" + title if title else "") + "\n纬度 %.6f · 经度 %.6f" % (lat, lng)
                    add_reply(text)
                    step["detail"] = "发送位置：" + (title or "%.5f, %.5f" % (lat, lng))
                    if not dry_run:
                        res = call_api(token, "sendLocation",
                                       {"chat_id": ctx["chat_id"] or "", "latitude": lat, "longitude": lng},
                                       api_base, proxy)
                        if not res.get("ok"):
                            step["status"] = "err"; step["detail"] = res.get("error", "位置发送失败")
                            error = step["detail"]
            elif ntype == "action.contact":
                phone = render_vars(p.get("phone_number", ""), ctx).strip()
                fn = render_vars(p.get("first_name", ""), ctx).strip() or "联系人"
                ln = render_vars(p.get("last_name", ""), ctx).strip()
                if not phone:
                    step["status"] = "err"; step["detail"] = "请填写联系人电话号码"
                    error = step["detail"]
                else:
                    full_name = (fn + " " + ln).strip()
                    add_reply("👤 联系人：" + full_name + "\n📞 " + phone)
                    step["detail"] = "发送联系人：" + full_name + " " + phone
                    if not dry_run:
                        res = call_api(token, "sendContact",
                                       {"chat_id": ctx["chat_id"] or "", "phone_number": phone,
                                        "first_name": fn, "last_name": ln}, api_base, proxy)
                        if not res.get("ok"):
                            step["status"] = "err"; step["detail"] = res.get("error", "联系人发送失败")
                            error = step["detail"]
            elif ntype == "action.member_manage":
                act = str(p.get("action") or "禁言").strip()
                chat = render_vars(p.get("chat_id", ""), ctx).strip() or str(ctx.get("chat_id") or "") or ("测试群" if dry_run else "")
                uid = render_vars(p.get("user_id", ""), ctx).strip() or str(ctx.get("user_id") or "") or ("测试用户" if dry_run else "")
                admins = _effective_admins(p, ctx)
                if admins and event.get("source") not in ("test", "sim") and \
                        str(ctx.get("user_id") or "") not in admins:
                    step["status"] = "blocked"; step["detail"] = "权限拦截：仅管理员可操作群成员"
                    add_reply("⛔ 仅管理员可执行该操作", send=True)
                elif not chat or not uid:
                    step["status"] = "err"; step["detail"] = "缺少群 / 频道 ID 或目标用户 ID"
                    error = step["detail"]
                else:
                    try:
                        minutes = max(0, int(float(p.get("minutes") or 10)))
                    except (ValueError, TypeError):
                        minutes = 10
                    chat_v = int(chat) if chat.lstrip("-").isdigit() else chat
                    uid_v = int(uid) if uid.lstrip("-").isdigit() else uid
                    until = 0 if minutes <= 0 else int(time.time()) + minutes * 60
                    step["detail"] = "群成员管理：" + act + " · 用户 " + uid + "（群 " + chat + "）"
                    if dry_run:
                        add_reply("🛡 " + step["detail"])
                    elif act == "移出群聊":
                        r1 = call_api(token, "banChatMember",
                                      {"chat_id": chat_v, "user_id": uid_v, "until_date": 0}, api_base, proxy)
                        if not r1.get("ok"):
                            step["status"] = "err"; step["detail"] = r1.get("error", "移出群聊失败")
                            error = step["detail"]
                        else:
                            call_api(token, "unbanChatMember",
                                     {"chat_id": chat_v, "user_id": uid_v, "only_if_banned": True},
                                     api_base, proxy)
                    else:
                        if act == "禁言":
                            method = "restrictChatMember"
                            payload = {"chat_id": chat_v, "user_id": uid_v,
                                       "permissions": {"can_send_messages": False},
                                       "until_date": until}
                        elif act == "解除禁言":
                            method = "restrictChatMember"
                            payload = {"chat_id": chat_v, "user_id": uid_v, "permissions": {
                                "can_send_messages": True, "can_send_audios": True,
                                "can_send_documents": True, "can_send_photos": True,
                                "can_send_videos": True, "can_send_video_notes": True,
                                "can_send_voice_notes": True, "can_send_polls": True,
                                "can_send_other_messages": True, "can_add_web_page_previews": True}}
                        elif act == "封禁":
                            method = "banChatMember"
                            payload = {"chat_id": chat_v, "user_id": uid_v, "until_date": 0}
                        elif act == "解除封禁":
                            method = "unbanChatMember"
                            payload = {"chat_id": chat_v, "user_id": uid_v, "only_if_banned": True}
                        elif act == "设为管理员":
                            method = "promoteChatMember"
                            payload = {"chat_id": chat_v, "user_id": uid_v,
                                       "can_manage_chat": True, "can_delete_messages": True,
                                       "can_manage_video_chats": True, "can_restrict_members": True,
                                       "can_promote_members": False, "can_change_info": True,
                                       "can_invite_users": True, "can_pin_messages": True,
                                       "can_manage_topics": True}
                        else:
                            method = "promoteChatMember"
                            payload = {"chat_id": chat_v, "user_id": uid_v,
                                       "can_manage_chat": False, "can_delete_messages": False,
                                       "can_manage_video_chats": False, "can_restrict_members": False,
                                       "can_promote_members": False, "can_change_info": False,
                                       "can_invite_users": False, "can_pin_messages": False,
                                       "can_manage_topics": False}
                        res = call_api(token, method, payload, api_base, proxy)
                        if not res.get("ok"):
                            step["status"] = "err"; step["detail"] = res.get("error", act + "失败")
                            error = step["detail"]
            elif ntype == "action.pin_message":
                act = str(p.get("action") or "置顶").strip()
                chat = render_vars(p.get("chat_id", ""), ctx).strip() or str(ctx.get("chat_id") or "") or ("测试群" if dry_run else "")
                mid = render_vars(str(p.get("message_id") or ""), ctx).strip() or str(ctx.get("message_id") or "") or ("测试消息" if dry_run else "")
                if not chat or not mid:
                    step["status"] = "err"; step["detail"] = "缺少群 / 频道 ID 或消息 ID"
                    error = step["detail"]
                else:
                    chat_v = int(chat) if chat.lstrip("-").isdigit() else chat
                    mid_v = int(mid) if mid.isdigit() else mid
                    step["detail"] = ("置顶消息 #" if act == "置顶" else "取消置顶消息 #") + mid
                    if dry_run:
                        add_reply("📌 " + step["detail"])
                    else:
                        if act == "置顶":
                            res = call_api(token, "pinChatMessage",
                                           {"chat_id": chat_v, "message_id": mid_v,
                                            "disable_notification": str(p.get("silent") or "否") == "是"},
                                           api_base, proxy)
                        else:
                            res = call_api(token, "unpinChatMessage",
                                           {"chat_id": chat_v, "message_id": mid_v}, api_base, proxy)
                        if not res.get("ok"):
                            step["status"] = "err"; step["detail"] = res.get("error", act + "失败")
                            error = step["detail"]
            elif ntype == "action.chat_info":
                chat = render_vars(p.get("chat_id", ""), ctx).strip() or str(ctx.get("chat_id") or "") or ("测试群" if dry_run else "")
                uid = render_vars(p.get("user_id", ""), ctx).strip()
                save_as = str(p.get("save_as") or "chat_info").strip() or "chat_info"
                if not chat:
                    step["status"] = "err"; step["detail"] = "缺少群 / 频道 ID"
                    error = step["detail"]
                else:
                    chat_v = int(chat) if chat.lstrip("-").isdigit() else chat
                    if dry_run:
                        info = ("群 %s 成员 %s 身份：member（模拟）" % (chat, uid)) if uid else \
                            ("群 / 频道 %s 信息：title=（模拟） · 成员数=0" % chat)
                    elif uid:
                        uid_v = int(uid) if uid.lstrip("-").isdigit() else uid
                        r = call_api(token, "getChatMember",
                                     {"chat_id": chat_v, "user_id": uid_v}, api_base, proxy)
                        if not r.get("ok"):
                            step["status"] = "err"; step["detail"] = r.get("error", "查询成员身份失败")
                            error = step["detail"]; info = ""
                        else:
                            info = "群 %s 成员 %s 身份：%s" % (
                                chat, uid, (r.get("result") or {}).get("status") or "unknown")
                    else:
                        r = call_api(token, "getChat", {"chat_id": chat_v}, api_base, proxy)
                        r2 = call_api(token, "getChatMemberCount", {"chat_id": chat_v}, api_base, proxy)
                        title = ((r.get("result") or {}).get("title") or
                                 (r.get("result") or {}).get("username") or chat) if r.get("ok") else chat
                        cnt = r2.get("result") if r2.get("ok") else "未知"
                        info = "群 / 频道 %s：%s · 成员数 %s" % (chat, title, cnt)
                    if not step.get("status") == "err" and info:
                        ctx.setdefault("vars", {})[save_as] = info
                        add_reply("ℹ️ " + info)
                        step["detail"] = "信息写入 vars." + save_as + "：" + info[:120]
            elif ntype == "action.group_settings":
                act = str(p.get("action") or "修改群名称").strip()
                chat = render_vars(p.get("chat_id", ""), ctx).strip() or str(ctx.get("chat_id") or "") or ("测试群" if dry_run else "")
                admins = _effective_admins(p, ctx)
                save_as = str(p.get("save_as") or "group_settings").strip() or "group_settings"
                if admins and event.get("source") not in ("test", "sim") and \
                        str(ctx.get("user_id") or "") not in admins:
                    step["status"] = "blocked"; step["detail"] = "权限拦截：仅管理员可修改群设置"
                    add_reply("⛔ 仅管理员可执行该操作", send=True)
                elif not chat:
                    step["status"] = "err"; step["detail"] = "缺少群 ID"
                    error = step["detail"]
                else:
                    val = render_vars(p.get("value", ""), ctx).strip()
                    uid = render_vars(p.get("user_id", ""), ctx).strip()
                    chat_v = int(chat) if chat.lstrip("-").isdigit() else chat
                    result_txt = ""
                    method = ""
                    payload = {"chat_id": chat_v}
                    if act == "修改群名称":
                        if not val:
                            step["status"] = "err"; step["detail"] = "请填写新的群名称"
                            error = step["detail"]
                        else:
                            method, payload["title"] = "setChatTitle", val[:128]
                            result_txt = "✏️ 群名称已修改为：" + val[:128]
                    elif act == "修改群简介":
                        method, payload["description"] = "setChatDescription", val[:255]
                        result_txt = "✏️ 群简介已修改为：" + (val[:255] or "（清空）")
                    elif act == "生成邀请链接":
                        method = "exportChatInviteLink"
                    elif act == "全员禁言":
                        method = "setChatPermissions"
                        payload["permissions"] = {"can_send_messages": False}
                        result_txt = "🔇 已开启全员禁言"
                    elif act == "解除全员禁言":
                        method = "setChatPermissions"
                        payload["permissions"] = {
                            "can_send_messages": True, "can_send_audios": True,
                            "can_send_documents": True, "can_send_photos": True,
                            "can_send_videos": True, "can_send_video_notes": True,
                            "can_send_voice_notes": True, "can_send_polls": True,
                            "can_send_other_messages": True, "can_add_web_page_previews": True}
                        result_txt = "🔊 已解除全员禁言"
                    elif act == "设置管理员头衔":
                        if not uid or not val:
                            step["status"] = "err"; step["detail"] = "请填写目标管理员 ID 与头衔"
                            error = step["detail"]
                        else:
                            method = "setChatAdministratorCustomTitle"
                            payload["user_id"] = int(uid) if uid.lstrip("-").isdigit() else uid
                            payload["custom_title"] = val[:16]
                            result_txt = "🏷 已设置管理员 %s 的头衔为：%s" % (uid, val[:16])
                    elif act == "管理员列表":
                        method = "getChatAdministrators"
                    else:
                        step["status"] = "err"; step["detail"] = "未知的群设置操作：" + act
                        error = step["detail"]
                    if not step.get("status") == "err":
                        if dry_run:
                            if act == "生成邀请链接":
                                result_txt = "🔗 邀请链接（模拟）：https://t.me/+EXAMPLE_" + str(chat)
                            elif act == "管理员列表":
                                result_txt = "👑 管理员列表（模拟）：群主、管理员（当前为推演模式）"
                            add_reply("⚙ " + (result_txt or ("群设置：" + act)))
                            step["detail"] = "群设置：" + act + ((" · " + val[:40]) if val else "")
                        else:
                            res = call_api(token, method, payload, api_base, proxy)
                            if not res.get("ok"):
                                step["status"] = "err"; step["detail"] = res.get("error", act + "失败")
                                error = step["detail"]
                            else:
                                data = res.get("result")
                                if act == "生成邀请链接":
                                    result_txt = "🔗 群邀请链接：" + str(data or "")
                                elif act == "管理员列表":
                                    arr = data if isinstance(data, list) else []
                                    lines = []
                                    for ad in arr:
                                        au = ad.get("user") or {}
                                        anm = str(au.get("first_name") or au.get("username") or au.get("id") or "")
                                        role = "群主" if ad.get("status") == "creator" else \
                                            ("管理员" + (" · " + str(ad.get("custom_title")) if ad.get("custom_title") else ""))
                                        lines.append("• " + anm + "（" + role + "）")
                                    result_txt = "👑 管理员列表（%d 人）：\n" % len(arr) + ("\n".join(lines) if lines else "暂无")
                                add_reply(result_txt or ("⚙ " + act + "已完成"))
                                step["detail"] = "群设置：" + act
                        if not step.get("status") == "err" and result_txt:
                            ctx.setdefault("vars", {})[save_as] = result_txt
            elif ntype == "action.query_messages":
                bid = str(bot.get("id") or "")
                kw = render_vars(p.get("keyword", ""), ctx).strip()
                direction = {"收到": "in", "发出": "out"}.get(
                    str(p.get("direction") or "全部").strip(), "")
                try:
                    limit = max(1, min(int(float(p.get("limit") or 10)), 50))
                except (ValueError, TypeError):
                    limit = 10
                rows = list_messages(bid, limit, direction, kw)
                lines = []
                for r in rows:
                    mark = "⇦" if r.get("direction") == "in" else "⇧"
                    try:
                        tm = time.strftime("%H:%M", time.localtime(float(r.get("created_at") or 0)))
                    except (ValueError, TypeError, OSError):
                        tm = "--:--"
                    lines.append("%s %s [%s] %s" % (
                        mark, tm, r.get("chat_id") or "-", (r.get("text") or "")[:120]))
                summary = ("共 %d 条匹配消息\n" % len(rows) + "\n".join(lines)) if rows else "没有匹配的消息记录"
                save_as = str(p.get("save_as") or "").strip()
                if save_as:
                    ctx.setdefault("vars", {})[save_as] = summary
                add_reply("🔎 " + summary[:3600])
                step["detail"] = "消息查询：命中 %d 条" % len(rows)
            elif ntype == "action.query_logs":
                bid = str(bot.get("id") or "")
                kw = render_vars(p.get("keyword", ""), ctx).strip().lower()
                try:
                    limit = max(1, min(int(float(p.get("limit") or 10)), 50))
                except (ValueError, TypeError):
                    limit = 10
                logs = list_logs(bid, 200)
                if kw:
                    logs = [l for l in logs if kw in (
                        str(l.get("text") or "") + " " + str(l.get("detail") or "") + " " +
                        str(l.get("direction") or "")).lower()]
                logs = logs[:limit]
                lines = []
                for l in logs:
                    try:
                        tm = time.strftime("%m-%d %H:%M", time.localtime(float(l.get("created_at") or 0)))
                    except (ValueError, TypeError, OSError):
                        tm = "--"
                    lines.append("%s [%s] %s" % (tm, l.get("direction") or "-",
                                                 (l.get("text") or l.get("detail") or "")[:120]))
                summary = ("共 %d 条匹配日志\n" % len(logs) + "\n".join(lines)) if logs else "没有匹配的运行日志"
                save_as = str(p.get("save_as") or "").strip()
                if save_as:
                    ctx.setdefault("vars", {})[save_as] = summary
                add_reply("📋 " + summary[:3600])
                step["detail"] = "日志查询：命中 %d 条" % len(logs)
            elif ntype == "action.db_query":
                bid = str(bot.get("id") or "")
                sql = render_vars(p.get("sql", ""), ctx).strip()
                try:
                    qlimit = max(1, min(int(float(p.get("limit") or 20)), 100))
                except (ValueError, TypeError):
                    qlimit = 20
                if not sql:
                    step["status"] = "err"; step["detail"] = "请填写只读 SQL 查询语句"
                    error = step["detail"]
                elif not re.match(r"^\s*(select|with|pragma)\b", sql, re.I):
                    step["status"] = "err"; step["detail"] = "只允许只读查询（SELECT / WITH / PRAGMA）"
                    error = step["detail"]
                else:
                    try:
                        _ensure_bot_data(bid)
                        conn = _bot_conn(bid)
                        try:
                            sql = sql[:2000]
                            if "limit" not in sql.lower():
                                sql += " LIMIT %d" % (qlimit + 1)
                            cur = conn.execute(sql)
                            cols = [d[0] for d in (cur.description or [])]
                            rows = cur.fetchmany(qlimit)
                        finally:
                            conn.close()
                        lines = [" | ".join(str(c) for c in cols)] if cols else []
                        for r in rows:
                            lines.append(" | ".join(str(x) for x in tuple(r))[:300])
                        summary = ("查询返回 %d 行\n" % len(rows) + "\n".join(lines)) if rows else "查询没有返回数据"
                        save_as = str(p.get("save_as") or "").strip()
                        if save_as:
                            ctx.setdefault("vars", {})[save_as] = summary
                        add_reply("🗄 " + summary[:3600])
                        step["detail"] = "数据库查询：返回 %d 行" % len(rows)
                    except Exception as ex:
                        step["status"] = "err"; step["detail"] = "SQL 执行失败：" + str(ex)[:120]
                        error = step["detail"]
            if edge_vars:
                _ed = "，".join(str(k) + "=" + str(v)[:40] for k, v in edge_vars.items())
                step["detail"] = (str(step.get("detail") or "") + " · 连线数据 {" + _ed[:200] + "}").lstrip(" ·")
            steps.append(step)
            # 分支推进：条件 / 概率 / 时间段节点只走命中的 yes/no；其余节点走所有出边
            snap = dict(ctx)
            snap["vars"] = dict(ctx.get("vars") or {})
            for e in outgoing.get(nid, []):
                child_vars = _edge_data(e.get("data"), ctx)
                if branch:
                    b = e.get("branch") or "yes"
                    if b != branch:
                        continue
                    q.append((e["to"], b, snap, child_vars))
                else:
                    q.append((e["to"], "", snap, child_vars))
        except Exception as e:
            step["status"] = "err"
            step["detail"] = _zh_err(e, "节点执行出错，请检查该节点参数配置")
            error = step["detail"]
            steps.append(step)
    return {"ok": not error, "matched": True, "steps": steps, "replies": replies,
            "cards": cards, "menus": menus, "error": error, "truncated": len(steps) >= MAX_STEPS}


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
        cb_data = str(cq.get("data") or "")
        # 内联按钮的 callback_data 写成 /命令（如「帮助:/help」）时视同发送该命令，
        # 这样命令触发节点能响应真实 Telegram 的按钮点击（与模拟区 /test 行为一致）。
        cmd, args = "", ""
        if cb_data.startswith("/"):
            parts = cb_data.split(None, 1)
            cmd = parts[0].split("@")[0].lower()
            args = parts[1] if len(parts) > 1 else ""
        return {"type": "callback", "source": "telegram",
                "callback": cb_data,
                "text": str(msg.get("text") or cb_data or ""),
                "message_id": str(msg.get("message_id") or cq.get("message_id") or ""),
                "chat_id": str(chat.get("id") or ""),
                "chat_type": str(chat.get("type") or ""),
                "user_id": str(frm.get("id") or ""),
                "first_name": str(frm.get("first_name") or ""),
                "username": str(frm.get("username") or ""),
                "command": cmd, "args": args, "update": upd}
    # 加群 / 入频道申请（频道与加群管理节点消费）
    if "chat_join_request" in upd:
        jr = upd.get("chat_join_request") or {}
        frm = jr.get("from") or {}
        chat = jr.get("chat") or {}
        nm = str(frm.get("first_name") or frm.get("username") or "")
        return {"type": "join_request", "source": "telegram",
                "chat_id": str(chat.get("id") or ""),
                "user_id": str(frm.get("id") or ""),
                "message_id": "",
                "first_name": str(frm.get("first_name") or ""),
                "username": str(frm.get("username") or ""),
                "command": "", "args": "",
                "text": "加群申请：" + nm,
                "media_type": "", "file_id": "", "file_name": "", "caption": "",
                "member_names": "", "update": upd}
    if isinstance(upd.get("message"), dict):
        msg, upd_type = upd["message"], "message"
    elif isinstance(upd.get("edited_message"), dict):
        msg, upd_type = upd["edited_message"], "edited_message"
    elif isinstance(upd.get("channel_post"), dict):
        msg, upd_type = upd["channel_post"], "channel_post"
    else:
        msg, upd_type = {}, "message"
    frm = msg.get("from") or msg.get("sender_chat") or {}
    chat = msg.get("chat") or {}
    base = {"source": "telegram",
            "chat_id": str(chat.get("id") or ""),
            "chat_type": str(chat.get("type") or ""),
            "message_id": str(msg.get("message_id") or ""),
            "user_id": str(frm.get("id") or ""),
            "first_name": str(frm.get("first_name") or frm.get("title") or ""),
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
    # 成员退群
    left = msg.get("left_chat_member")
    if isinstance(left, dict):
        nm = str(left.get("first_name") or left.get("username") or "成员").strip()
        base.update({"type": "left_member",
                     "user_id": str(left.get("id") or base.get("user_id") or ""),
                     "first_name": str(left.get("first_name") or "").strip() or nm,
                     "username": str(left.get("username") or ""),
                     "text": "成员退群：" + nm})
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
    base.update({"type": upd_type, "text": text, "caption": caption})
    return base


def handle_update(bot: Dict[str, Any], upd: Dict[str, Any]) -> Dict[str, Any]:
    ev = event_from_update(upd)
    if not ev:
        return {"ok": False, "error": "无效 Update"}
    # 顺带检查到期的定时抽奖（低开销索引查询），避免空闲时开奖延迟
    try:
        check_lottery_timers(bot)
    except Exception:
        pass
    label = ev["text"] or ("[按钮] " + ev["callback"])
    add_log(bot["id"], "in", label, ev["chat_id"], "来自 Telegram getUpdates")
    # 黑名单用户：直接忽略，不执行任何流程
    if is_bot_blocked(bot["id"], ev.get("user_id") or ""):
        return {"ok": True, "matched": False, "blocked": True, "message": "黑名单用户已忽略"}
    # 用户列表登记：归纳操作类型（仅真实 Telegram 事件走这里，模拟区不经 handle_update）
    if ev.get("type") == "callback":
        _act = "点击按钮"
    elif ev.get("type") == "join_request":
        _act = "申请加群"
    elif ev.get("type") == "newmember":
        _act = "加入群聊"
    elif ev.get("command"):
        _act = "命令 " + str(ev["command"])
    elif ev.get("media_type"):
        _act = {"photo": "发送图片", "video": "发送视频", "document": "发送文件",
                "audio": "发送音频", "voice": "发送语音", "sticker": "发送表情"}.get(
            str(ev["media_type"]), "发送媒体")
    else:
        _act = "发送消息"
    record_bot_user(bot["id"], ev, _act, (ev["text"] or ev["callback"] or "")[:200])
    res = run_graph(bot, ev)
    # 真实 Telegram 内联按钮点击后需要 answerCallbackQuery，否则客户端一直转圈；
    # 附带成功/失败提示文字（失败用 show_alert 弹窗），让每次点击都有明确反馈。
    # 若流程里已有「回调应答」节点则以其为准，避免重复应答 / 覆盖提示。
    if ev.get("type") == "callback":
        cb_id = str(((upd.get("callback_query") or {}).get("id") or ""))
        if cb_id and not any(s.get("type") == "action.answer_callback"
                             for s in (res.get("steps") or [])):
            tip = str(res.get("toast") or "").strip()
            alert = bool(res.get("toast_alert"))
            if not tip:
                bad = [s for s in (res.get("steps") or [])
                       if s.get("status") in ("err", "blocked")]
                if res.get("error") or bad:
                    tip = "⚠️ " + str(res.get("error") or
                                     (bad[0].get("detail") if bad else "操作失败"))[:175]
                    alert = True
                else:
                    tip = "✅ 操作成功"
            cb_payload: Dict[str, Any] = {"callback_query_id": cb_id, "text": tip[:190]}
            if alert:
                cb_payload["show_alert"] = True
            try:
                call_api(bot.get("token", ""), "answerCallbackQuery", cb_payload,
                         bot.get("api_base") or "https://api.telegram.org",
                         bot.get("proxy") or "")
            except Exception:
                pass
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
    if "update_id" in body and ("message" in body or "callback_query" in body
                                or "chat_join_request" in body):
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
            check_lottery_timers(bot)
        except Exception:
            pass
        try:
            res = call_api(secret.decrypt(bot["token"]), "getUpdates",
                           {"offset": int(bot.get("update_offset") or 0), "timeout": 10,
                            "allowed_updates": ["message", "edited_message", "channel_post",
                                                "callback_query", "chat_join_request"]},
                           bot.get("api_base"), bot.get("proxy"), timeout=15)
            if not res.get("ok"):
                err_streak += 1
                err = str(res.get("error") or "连接异常，请检查网络或 Token 配置")
                with store_db.store_tx() as conn:
                    conn.execute("UPDATE tgbot_bots SET status=?, last_error=?, fail_count=fail_count+1 WHERE id=?",
                                 ("连接异常", err[:300], bot_id))
                    row = conn.execute("SELECT fail_count FROM tgbot_bots WHERE id=?", (bot_id,)).fetchone()
                    fails = int(row[0]) if row else 0
                if err_streak == 1:
                    add_log(bot_id, "err", err[:300] + "（累计第 %d 次失败）" % fails, "", "getUpdates 失败")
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
                conn.execute("UPDATE tgbot_bots SET status=?, last_error=?, fail_count=fail_count+1 WHERE id=?",
                             ("连接异常", err, bot_id))
                row = conn.execute("SELECT fail_count FROM tgbot_bots WHERE id=?", (bot_id,)).fetchone()
                fails = int(row[0]) if row else 0
            if err_streak == 1:
                add_log(bot_id, "err", err + "（累计第 %d 次失败）" % fails, "", "getUpdates 异常")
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
            schedule_auto_register_menus(bid)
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
