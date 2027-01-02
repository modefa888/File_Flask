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
import ast
import base64
import collections
import datetime
import decimal
import hashlib
import html
import itertools
import json
import math
import os
import random
import re
import statistics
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
MAX_CANVASES = 20
MAX_STEPS = 120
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
     "desc": "私聊从机器人被拉入的群/频道里选择目标，群内 /group 管理当前群；含公告、话题、邀请链接、批量删除、成员管理与入群欢迎/审批"},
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
         {"key": "chat_filter", "label": "限定群 / 频道 ID", "type": "text", "placeholder": "留空匹配全部群；多个用逗号分隔"},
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
         {"key": "chat_filter", "label": "限定群 / 频道 ID", "type": "text", "placeholder": "留空匹配全部群；多个用逗号分隔"},
     ]},
    {"type": "trigger.chat_member", "name": "成员变动", "group": "trigger", "icon": "bi-people", "color": "#22d3ee",
     "desc": "群成员加入 / 退出 / 被移出 / 设为管理员 / 禁言等变动时触发（接收 chat_member 更新，需机器人有管理员权限）",
     "fields": [
         {"key": "change", "label": "变动类型", "type": "select",
          "options": ["任意变动", "加入群组", "退出群组", "被移出群组", "设为管理员", "取消管理员", "被禁言", "解除禁言"],
          "value": "任意变动"},
         {"key": "chat_filter", "label": "限定群 / 频道 ID", "type": "text", "placeholder": "留空匹配全部群；多个用逗号分隔"},
     ]},
    {"type": "trigger.my_chat_member", "name": "机器人状态", "group": "trigger", "icon": "bi-robot", "color": "#34d399",
     "desc": "机器人被加入 / 移出群组、被设为或取消管理员、被禁言时触发（接收 my_chat_member 更新）",
     "fields": [
         {"key": "change", "label": "变动类型", "type": "select",
          "options": ["任意变动", "机器人被加入", "机器人退出群组", "机器人被移出", "机器人被设为管理员", "机器人被取消管理员", "机器人被禁言", "机器人被解除禁言"],
          "value": "任意变动"},
         {"key": "chat_filter", "label": "限定群 / 频道 ID", "type": "text", "placeholder": "留空匹配全部群；多个用逗号分隔"},
     ]},
    {"type": "trigger.chat_change", "name": "群资料变更", "group": "trigger", "icon": "bi-pencil-square", "color": "#818cf8",
     "desc": "群名称或群头像被修改 / 删除时触发，可用 {{new_title}} 读取新群名",
     "fields": [
         {"key": "change", "label": "变更类型", "type": "select",
          "options": ["任意变更", "群名称变更", "群头像变更", "群头像删除"], "value": "任意变更"},
         {"key": "chat_filter", "label": "限定群 / 频道 ID", "type": "text", "placeholder": "留空匹配全部群；多个用逗号分隔"},
     ]},
    {"type": "trigger.pinned_message", "name": "消息置顶", "group": "trigger", "icon": "bi-pin-angle", "color": "#fbbf24",
     "desc": "群内有消息被置顶时触发，可用 {{pinned_text}} 读取被置顶内容",
     "fields": [
         {"key": "note", "label": "说明", "type": "text", "placeholder": "可用 {{pinned_text}} / {{pinned_message_id}}"},
         {"key": "chat_filter", "label": "限定群 / 频道 ID", "type": "text", "placeholder": "留空匹配全部群；多个用逗号分隔"},
     ]},
    {"type": "trigger.group_migrate", "name": "群组升级", "group": "trigger", "icon": "bi-arrow-up-right-square", "color": "#94a3b8",
     "desc": "普通群升级为超级群时触发，可用 {{new_chat_id}} 获取新群 Chat ID",
     "fields": [
         {"key": "note", "label": "说明", "type": "text", "placeholder": "可用 {{old_chat_id}} / {{new_chat_id}}"},
     ]},
    {"type": "trigger.video_chat", "name": "视频聊天", "group": "trigger", "icon": "bi-camera-video", "color": "#f472b6",
     "desc": "群视频聊天开始 / 结束 / 预约 / 邀请成员时触发",
     "fields": [
         {"key": "change", "label": "事件类型", "type": "select",
          "options": ["任意事件", "聊天开始", "聊天结束", "聊天预约", "邀请成员"], "value": "任意事件"},
         {"key": "chat_filter", "label": "限定群 / 频道 ID", "type": "text", "placeholder": "留空匹配全部群；多个用逗号分隔"},
     ]},
    {"type": "trigger.forum_topic", "name": "话题变动", "group": "trigger", "icon": "bi-chat-square-text", "color": "#38bdf8",
     "desc": "论坛群组的话题创建 / 编辑 / 关闭 / 重开 / 隐藏时触发，可用 {{topic_name}} 读取话题名",
     "fields": [
         {"key": "change", "label": "事件类型", "type": "select",
          "options": ["任意事件", "话题创建", "话题编辑", "话题关闭", "话题重开", "话题隐藏", "话题显示"], "value": "任意事件"},
         {"key": "chat_filter", "label": "限定群 / 频道 ID", "type": "text", "placeholder": "留空匹配全部群；多个用逗号分隔"},
     ]},
    {"type": "trigger.inline_query", "name": "内联查询", "group": "trigger", "icon": "bi-search-heart", "color": "#60a5fa",
     "desc": "用户在任何聊天输入 @机器人 查询时触发（inline_query），可用 {{query}} 读取查询词",
     "fields": [
         {"key": "mode", "label": "匹配方式", "type": "select",
          "options": ["all", "contains", "starts", "regex"], "value": "all"},
         {"key": "keyword", "label": "关键字 / 正则", "type": "text", "placeholder": "留空匹配全部内联查询"},
     ]},
    {"type": "trigger.chosen_inline_result", "name": "内联结果选择", "group": "trigger", "icon": "bi-hand-thumbs-up", "color": "#818cf8",
     "desc": "用户在内联查询结果中点选某一项时触发（chosen_inline_result），可用 {{result_id}} / {{query}}",
     "fields": [
         {"key": "result_id", "label": "结果 ID", "type": "text", "placeholder": "留空匹配全部结果"},
     ]},
    {"type": "trigger.poll_answer", "name": "投票回答", "group": "trigger", "icon": "bi-bar-chart-line", "color": "#f59e0b",
     "desc": "用户提交或更改投票选项时触发（poll_answer），可用 {{poll_id}} / {{option_ids}}",
     "fields": [
         {"key": "poll_id", "label": "投票 ID", "type": "text", "placeholder": "留空匹配全部投票；多个用逗号分隔"},
     ]},
    {"type": "trigger.message_reaction", "name": "表情回应", "group": "trigger", "icon": "bi-emoji-smile", "color": "#f472b6",
     "desc": "消息被添加或移除表情回应时触发（message_reaction），可用 {{emojis}} 读取表情",
     "fields": [
         {"key": "change", "label": "回应变动", "type": "select",
          "options": ["任意变动", "添加表情", "移除表情"], "value": "任意变动"},
         {"key": "emoji", "label": "表情过滤", "type": "text", "placeholder": "只匹配包含该表情的回应，留空不限"},
         {"key": "chat_filter", "label": "限定群 / 频道 ID", "type": "text", "placeholder": "留空匹配全部群；多个用逗号分隔"},
     ]},
    {"type": "trigger.web_app_data", "name": "WebApp 数据", "group": "trigger", "icon": "bi-window-stack", "color": "#38bdf8",
     "desc": "用户点击 Web App 按钮并向机器人回传数据时触发，可用 {{web_app_data}}",
     "fields": [
         {"key": "keyword", "label": "数据包含", "type": "text", "placeholder": "留空匹配全部 WebApp 数据"},
     ]},
    {"type": "trigger.users_shared", "name": "用户共享", "group": "trigger", "icon": "bi-person-vcard", "color": "#2dd4bf",
     "desc": "用户通过键盘按钮分享一个或多个用户时触发，可用 {{user_ids}}",
     "fields": [
         {"key": "note", "label": "说明", "type": "text", "placeholder": "可用 {{user_ids}} / {{request_id}}"},
     ]},
    {"type": "trigger.chat_shared", "name": "群组共享", "group": "trigger", "icon": "bi-people-fill", "color": "#34d399",
     "desc": "用户通过键盘按钮分享群组 / 频道时触发，可用 {{shared_chat_id}}",
     "fields": [
         {"key": "note", "label": "说明", "type": "text", "placeholder": "可用 {{shared_chat_id}} / {{request_id}}"},
     ]},
    {"type": "trigger.pre_checkout_query", "name": "支付预结算", "group": "trigger", "icon": "bi-credit-card", "color": "#fbbf24",
     "desc": "用户确认支付前触发（pre_checkout_query），可用 {{total_amount}} / {{currency}} / {{invoice_payload}}",
     "fields": [
         {"key": "note", "label": "说明", "type": "text", "placeholder": "可用 {{invoice_payload}} / {{total_amount}} {{currency}}"},
     ]},
    {"type": "trigger.shipping_query", "name": "配送查询", "group": "trigger", "icon": "bi-truck", "color": "#fb923c",
     "desc": "用户提交配送地址时触发（shipping_query），可用 {{invoice_payload}} / {{shipping_country}}",
     "fields": [
         {"key": "note", "label": "说明", "type": "text", "placeholder": "可用 {{invoice_payload}} / {{shipping_country}}"},
     ]},
    {"type": "trigger.edited_channel_post", "name": "编辑频道帖子", "group": "trigger", "icon": "bi-pencil-square", "color": "#38bdf8",
     "desc": "频道编辑已发布的帖子后触发，可按编辑后的文字过滤",
     "fields": [
         {"key": "mode", "label": "匹配方式", "type": "select",
          "options": ["all", "contains", "starts", "regex"], "value": "all"},
         {"key": "keyword", "label": "关键字 / 正则", "type": "text", "placeholder": "留空匹配全部"},
     ]},
    {"type": "trigger.business_connection", "name": "商业连接", "group": "trigger", "icon": "bi-briefcase", "color": "#f59e0b",
     "desc": "Telegram 商业账号连接 / 断开机器人时触发（business_connection）",
     "fields": [
         {"key": "change", "label": "连接状态", "type": "select",
          "options": ["任意状态", "已连接", "已断开"], "value": "任意状态"},
     ]},
    {"type": "trigger.business_message", "name": "商业消息", "group": "trigger", "icon": "bi-chat-left-text", "color": "#22d3ee",
     "desc": "通过 Telegram 商业账号收到客户消息时触发（business_message）",
     "fields": [
         {"key": "mode", "label": "匹配方式", "type": "select",
          "options": ["all", "contains", "starts", "regex"], "value": "all"},
         {"key": "keyword", "label": "关键字 / 正则", "type": "text", "placeholder": "留空匹配全部商业消息"},
     ]},
    {"type": "trigger.edited_business_message", "name": "编辑商业消息", "group": "trigger", "icon": "bi-pencil-square", "color": "#94a3b8",
     "desc": "商业账号收到的客户消息被编辑后触发，可按编辑后的文字过滤",
     "fields": [
         {"key": "mode", "label": "匹配方式", "type": "select",
          "options": ["all", "contains", "starts", "regex"], "value": "all"},
         {"key": "keyword", "label": "关键字 / 正则", "type": "text", "placeholder": "留空匹配全部"},
     ]},
    {"type": "trigger.deleted_business_messages", "name": "删除商业消息", "group": "trigger", "icon": "bi-trash3", "color": "#fb7185",
     "desc": "商业账号聊天中的消息被批量删除时触发，可用 {{message_ids}}",
     "fields": [
         {"key": "note", "label": "说明", "type": "text", "placeholder": "可用 {{message_ids}}"},
     ]},
    {"type": "trigger.message_reaction_count", "name": "表情计数", "group": "trigger", "icon": "bi-emoji-heart-eyes", "color": "#f472b6",
     "desc": "频道 / 匿名表情回应的计数变化时触发（message_reaction_count），可用 {{emojis}}",
     "fields": [
         {"key": "emoji", "label": "表情过滤", "type": "text", "placeholder": "只匹配包含该表情的回应，留空不限"},
         {"key": "chat_filter", "label": "限定群 / 频道 ID", "type": "text", "placeholder": "留空匹配全部群；多个用逗号分隔"},
     ]},
    {"type": "trigger.poll", "name": "投票状态", "group": "trigger", "icon": "bi-bar-chart-steps", "color": "#f59e0b",
     "desc": "机器人发送的投票状态更新或投票结束时触发（poll），可用 {{poll_id}} / {{poll_question}}",
     "fields": [
         {"key": "poll_id", "label": "投票 ID", "type": "text", "placeholder": "留空匹配全部投票；多个用逗号分隔"},
     ]},
    {"type": "trigger.purchased_paid_media", "name": "付费媒体购买", "group": "trigger", "icon": "bi-currency-dollar", "color": "#fbbf24",
     "desc": "用户购买付费媒体后触发（purchased_paid_media），可用 {{paid_media_payload}}",
     "fields": [
         {"key": "note", "label": "说明", "type": "text", "placeholder": "可用 {{paid_media_payload}}"},
     ]},
    {"type": "trigger.chat_boost", "name": "群组助力", "group": "trigger", "icon": "bi-rocket-takeoff", "color": "#a78bfa",
     "desc": "群组收到新的助力（Boost）时触发（chat_boost），可用 {{boost_id}}",
     "fields": [
         {"key": "note", "label": "说明", "type": "text", "placeholder": "可用 {{boost_id}} / {{chat_id}}"},
     ]},
    {"type": "trigger.removed_chat_boost", "name": "助力移除", "group": "trigger", "icon": "bi-rocket", "color": "#94a3b8",
     "desc": "群组助力被移除时触发（removed_chat_boost），可用 {{boost_id}}",
     "fields": [
         {"key": "note", "label": "说明", "type": "text", "placeholder": "可用 {{boost_id}} / {{chat_id}}"},
     ]},
    # ---------- 逻辑 ----------
    {"type": "logic.condition", "name": "条件分支", "group": "logic", "icon": "bi-bezier2", "color": "#fbbf24",
     "desc": "满足条件走「是」端口，否则走「否」端口",
     "fields": [
         {"key": "field", "label": "判断字段", "type": "select",
          "options": ["text", "command", "username", "chat_id", "vars", "http_response"], "value": "text"},
         {"key": "op", "label": "运算符", "type": "select",
          "options": ["contains", "not_contains", "equals", "not_equals", "starts", "ends", "regex",
                      "nonempty", "empty", "gt", "gte", "lt", "lte"], "value": "contains"},
         {"key": "value", "label": "比较值", "type": "text", "placeholder": "支持 {{变量}}"},
         {"key": "var_name", "label": "变量名", "type": "text", "placeholder": "field=vars 时填写，如 level"},
     ]},
    {"type": "logic.combo", "name": "组合条件", "group": "logic", "icon": "bi-diagram-3", "color": "#f59e0b",
     "desc": "多条条件「且 / 或 / 非」组合判断，走「是 / 否」分支",
     "fields": [
         {"key": "logic", "label": "组合方式", "type": "select",
          "options": ["全部满足（且）", "任一满足（或）", "全部不满足（非）"], "value": "全部满足（且）"},
         {"key": "conditions", "label": "条件列表（每行：字段|运算符|值）", "type": "textarea", "rows": 4,
          "value": "text|contains|关键词",
          "placeholder": "每行一条，字段支持 text / command / username / chat_id / http_response / vars.变量名；\n"
                         "运算符：contains、not_contains、equals、not_equals、starts、ends、regex、nonempty、empty、gt、gte、lt、lte\n"
                         "如：vars.level|gte|3"},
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
    {"type": "logic.loop", "name": "循环", "group": "logic", "icon": "bi-arrow-repeat", "color": "#fb923c",
     "desc": "遍历列表或按次数循环：走「循环体」端口执行，循环体末尾连回本卡片继续下一轮；走「结束」端口继续后续流程。"
             "列表可直接填变量数组（如 {{vars.db_rows_list}}）；当前项是对象时用 {{vars.item.字段}} 取字段；"
             "循环体内可放「退出循环」卡片中途结束",
     "fields": [
         {"key": "mode", "label": "循环方式", "type": "select",
          "options": ["遍历列表", "按次数"], "value": "遍历列表"},
         {"key": "items", "label": "列表内容（每行一项，或变量数组）", "type": "textarea", "rows": 3,
          "value": "第一项\n第二项\n第三项",
          "placeholder": "每行一项，支持 {{vars.xxx}}；若整段只填一个数组变量（如 {{vars.db_rows_list}}）"
                         "或 JSON 数组文本，则直接按数组元素循环，对象项可用 {{vars.item.字段}}"},
         {"key": "count", "label": "循环次数（按次数模式）", "type": "text", "value": "3",
          "placeholder": "支持数字或 {{vars.xxx}}"},
         {"key": "var_item", "label": "当前项存入变量名", "type": "text", "value": "item",
          "placeholder": "循环体内用 {{vars.item}} 引用；对象项自动展开 {{vars.item.字段}}"},
         {"key": "var_index", "label": "当前序号存入变量名", "type": "text", "value": "index",
          "placeholder": "从 1 开始，循环体内用 {{vars.index}} 引用"},
         {"key": "max_loop", "label": "最大循环次数", "type": "number", "value": "20",
          "placeholder": "防止死循环，默认 20，上限 100"},
     ]},
    {"type": "logic.break", "name": "退出循环", "group": "logic", "icon": "bi-box-arrow-right", "color": "#fb923c",
     "desc": "放在循环体内：满足退出条件（留空=总是退出）时立即结束当前循环，转到循环卡片的「结束」分支继续后续流程；"
             "不满足条件时从输出端口继续往下连线执行",
     "fields": [
         {"key": "when", "label": "退出条件（可选）", "type": "text",
          "placeholder": "留空=总是退出；可填 字段|运算符|值，如 vars.sum|gte|100"},
     ]},
    {"type": "logic.array", "name": "数组处理", "group": "logic", "icon": "bi-bar-chart-steps", "color": "#fb923c",
     "desc": "对数组做排序、去重、反转、筛选、取前 N 项、求和、平均、最值、拼接或追加元素，结果存入变量供循环 / 模板使用",
     "fields": [
         {"key": "source", "label": "数组来源", "type": "text", "value": "{{vars.db_rows_list}}",
          "placeholder": "数组变量（如 {{vars.db_rows_list}}）、JSON 数组文本，或每行一项文本"},
         {"key": "op", "label": "处理方式", "type": "select",
          "options": ["排序（升序）", "排序（降序）", "去重", "反转", "随机打乱", "筛选包含", "筛选不包含",
                      "取前 N 项", "取后 N 项", "计数", "求和", "平均值", "最大值", "最小值", "拼接文本", "追加元素"],
          "value": "排序（升序）"},
         {"key": "field", "label": "取字段（可选）", "type": "text",
          "placeholder": "元素是对象时按字段排序 / 统计 / 筛选，如 name、score"},
         {"key": "param", "label": "参数（筛选词 / N / 分隔符 / 追加值）", "type": "text",
          "placeholder": "取前 N 项的 N、拼接分隔符（默认逗号）、追加元素的值；筛选可用 | 分隔多个关键词"},
         {"key": "name", "label": "结果存入变量名", "type": "text", "value": "result",
          "placeholder": "数组类操作存为数组，统计 / 拼接类存为文本"},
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
    {"type": "logic.math", "name": "数值计算", "group": "logic", "icon": "bi-calculator", "color": "#f59e0b",
     "desc": "对数字做加减乘除、取余、取整等运算并存入变量",
     "fields": [
         {"key": "a", "label": "数值 A", "type": "text", "value": "{{vars.count}}", "placeholder": "支持 {{vars.名称}} 或数字"},
         {"key": "op", "label": "运算", "type": "select",
          "options": ["加", "减", "乘", "除", "取余", "取绝对值", "四舍五入", "向下取整", "向上取整"], "value": "加"},
         {"key": "b", "label": "数值 B", "type": "text", "value": "1", "placeholder": "取绝对值 / 取整时可不填"},
         {"key": "name", "label": "结果存入变量名", "type": "text", "value": "result"},
     ]},
    {"type": "logic.randomin", "name": "随机取值", "group": "logic", "icon": "bi-dice-5", "color": "#f472b6",
     "desc": "生成随机整数 / 小数，或从列表中随机抽取一项存入变量",
     "fields": [
         {"key": "kind", "label": "类型", "type": "select",
          "options": ["随机整数", "随机小数", "随机列表项"], "value": "随机整数"},
         {"key": "min", "label": "最小值", "type": "text", "value": "1"},
         {"key": "max", "label": "最大值", "type": "text", "value": "100"},
         {"key": "decimals", "label": "小数位数", "type": "number", "value": "2"},
         {"key": "items", "label": "候选列表（每行或逗号分隔）", "type": "textarea", "rows": 3,
          "value": "选项A\n选项B\n选项C"},
         {"key": "name", "label": "结果存入变量名", "type": "text", "value": "random"},
     ]},
    {"type": "logic.textop", "name": "文本处理", "group": "logic", "icon": "bi-card-text", "color": "#c084fc",
     "desc": "截取、分段、替换、大小写、URL 编解码等文本处理并存为变量",
     "fields": [
         {"key": "source", "label": "源文本", "type": "text", "value": "{{text}}", "placeholder": "支持 {{变量}}"},
         {"key": "mode", "label": "处理方式", "type": "select",
          "options": ["截取", "取第 N 段", "正则替换", "普通替换", "转大写", "转小写", "去首尾空格", "取长度", "URL 编码", "URL 解码"],
          "value": "截取"},
         {"key": "param1", "label": "参数 1（起始位置/分隔符/查找内容/正则）", "type": "text",
          "placeholder": "截取起始位置；分段分隔符；替换查找内容"},
         {"key": "param2", "label": "参数 2（结束位置/第几段/替换为）", "type": "text",
          "placeholder": "留空截取到末尾；分段序号从 1 开始"},
         {"key": "name", "label": "结果存入变量名", "type": "text", "value": "result"},
     ]},
    {"type": "logic.timecalc", "name": "时间计算", "group": "logic", "icon": "bi-calendar-event", "color": "#38bdf8",
     "desc": "对当前时间或指定时间做加减并格式化 / 转 Unix 时间戳存入变量",
     "fields": [
         {"key": "source", "label": "基准时间", "type": "text", "placeholder": "留空=当前时间，可填时间戳或 {{vars.ts}}"},
         {"key": "format", "label": "格式 / 解析格式", "type": "text", "value": "%Y-%m-%d %H:%M:%S"},
         {"key": "offset", "label": "偏移量（可为负数）", "type": "text", "value": "0"},
         {"key": "unit", "label": "偏移单位", "type": "select",
          "options": ["秒", "分钟", "小时", "天"], "value": "天"},
         {"key": "output", "label": "输出格式", "type": "select",
          "options": ["格式化文本", "Unix 时间戳"], "value": "格式化文本"},
         {"key": "name", "label": "结果存入变量名", "type": "text", "value": "time"},
     ]},
    {"type": "logic.jget", "name": "JSON 取值", "group": "logic", "icon": "bi-braces-asterisk", "color": "#a78bfa",
     "desc": "从 JSON 文本或接口返回中按路径取值存入变量",
     "fields": [
         {"key": "source", "label": "JSON 来源", "type": "text", "value": "{{http_response}}",
          "placeholder": "支持 {{http_response}} / {{vars.xxx}} 或直接填 JSON"},
         {"key": "path", "label": "字段路径", "type": "text", "placeholder": "如 data.items.0.name"},
         {"key": "default", "label": "未找到默认值", "type": "text", "placeholder": "留空则为空"},
         {"key": "name", "label": "结果存入变量名", "type": "text", "value": "json_value"},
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
         {"key": "commands", "label": "命令列表（每行：/命令,说明,作用范围,是否管理员）", "type": "textarea", "rows": 5,
          "value": "/start,开始使用,所有聊天,否\n/help,查看帮助,所有聊天,否\n"
                   "/ban,封禁用户,仅群聊,是",
          "placeholder": "/命令,说明,作用范围,是否管理员\n例：/ban,封禁用户,仅群聊,是\n"
                         "作用范围：所有聊天/仅私聊/仅群聊/仅群管理员；是否管理员：是/否\n"
                         "兼容旧写法：/start 开始使用（每行一条）"},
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
         {"key": "table", "label": "目标数据表", "type": "select", "options_key": "bot_tables",
          "value": "tgbot_saved"},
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
         {"key": "table", "label": "目标数据表", "type": "select", "options_key": "bot_tables",
          "value": "tgbot_saved"},
         {"key": "tag", "label": "信息标签", "type": "text", "value": "自定义信息",
          "placeholder": "如 订单 / 反馈 / AI 回复"},
         {"key": "content", "label": "保存内容", "type": "textarea", "rows": 3,
          "value": "{{first_name}}：{{text}}", "placeholder": "支持 {{变量}}，可来自设置变量 / AI / HTTP 节点"},
         {"key": "extra", "label": "附加字段（JSON 或 键=值，可选）", "type": "textarea", "rows": 2,
          "placeholder": '如 {"score":"{{vars.score}}"} 或 score={{vars.score}}'},
     ]},
    {"type": "action.save_db", "name": "数据库保存信息", "group": "action",
     "icon": "bi-database-add", "color": "#22d3ee",
     "desc": "按目标表字段名自动匹配消息变量并 INSERT（支持中英文列名，无需手填映射），可用消息模板生成写入内容",
     "fields": [
         {"key": "conn", "label": "目标数据库", "type": "select", "options_key": "db_conns", "value": "",
          "placeholder": "留空写入内置 tgbot_saved 表"},
         {"key": "table", "label": "目标表名", "type": "text", "value": "tgbot_saved", "datalist": "bot_tables",
          "placeholder": "内置库选已有表或点下方「新建数据表」；外部库填实际表名"},
         {"key": "template", "label": "消息模板", "type": "textarea", "rows": 4,
          "placeholder": "留空 = 保存用户消息正文。支持 {{text}} {{first_name}} {{vars.xxx}} 等变量；渲染结果作为入库内容（content / 文本类列）",
          "value": ""},
         {"key": "parse_mode", "label": "消息格式", "type": "select",
          "options": ["", "HTML", "Markdown", "MarkdownV2"], "value": ""},
         {"key": "override", "label": "额外 / 覆盖字段（可选，每行 字段名=值）", "type": "textarea", "rows": 2,
          "value": "", "placeholder": "留空即全自动按字段名匹配；如 score={{vars.score}}"},
         {"key": "tag", "label": "备注标签", "type": "text", "value": "数据库写入",
          "placeholder": "仅用于内置留痕，可留空"},
     ]},
    {"type": "action.create_table", "name": "创建数据表", "group": "action", "cat": "data",
     "icon": "bi-table", "color": "#22d3ee",
     "desc": "在本 Bot 独立库创建自定义固定字段数据表（表已存在可跳过），供保存类节点按字段名自动写入",
     "fields": [
         {"key": "table", "label": "数据表名", "type": "text", "value": "",
          "placeholder": "如 wish_records（字母 / 数字 / 下划线 / 中文，不能以 tgbot_ 开头）"},
         {"key": "columns", "label": "字段定义", "type": "textarea", "rows": 5,
          "value": "content TEXT\nchat_id TEXT\nfirst_name TEXT\nusername TEXT\ncreated_at TEXT",
          "placeholder": "在下方表格中填写各字段：字段名 / 类型 / 主键 / 非空"},
         {"key": "auto_id", "label": "自动添加自增主键 id", "type": "select",
          "options": ["是", "否"], "value": "是"},
         {"key": "if_exists", "label": "表已存在时", "type": "select",
          "options": ["跳过并继续", "报错中止"], "value": "跳过并继续"},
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
         {"key": "template", "label": "消息模板", "type": "textarea", "rows": 4,
          "placeholder": "留空 = 默认版式。占位符：{{title}} 标题、{{view}} 视图（分类总览/文件列表）、{{category}} 当前分类、{{total}} 总数、{{count}} 本页数、{{page}}/{{pages}} 页码、{{list}} 每行一项、{{names}} 名称顿号分隔；支持 {{vars.xxx}}",
          "value": ""},
         {"key": "parse_mode", "label": "消息格式", "type": "select",
          "options": ["", "HTML", "Markdown", "MarkdownV2"], "value": ""},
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
         {"key": "template", "label": "消息模板", "type": "textarea", "rows": 4,
          "placeholder": "留空 = 默认版式。占位符：{{title}} 标题、{{total}} 视频总数、{{count}} 本页数、{{page}}/{{pages}} 页码、{{list}} 每行一个视频（名称+大小）、{{names}} 名称顿号分隔、{{admin}} 管理员提示；支持 {{vars.xxx}}",
          "value": ""},
         {"key": "parse_mode", "label": "消息格式", "type": "select",
          "options": ["", "HTML", "Markdown", "MarkdownV2"], "value": ""},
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
         {"key": "template", "label": "消息模板", "type": "textarea", "rows": 4,
          "placeholder": "留空 = 默认版式。占位符：{{mode}} 审批模式、{{total}} 待审批数、{{list}} 每行一条待审批申请、{{names}} 申请人顿号分隔、{{channels}} 频道成员数行；支持 {{vars.xxx}}",
          "value": ""},
         {"key": "parse_mode", "label": "消息格式", "type": "select",
          "options": ["", "HTML", "Markdown", "MarkdownV2"], "value": ""},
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
         {"key": "tpl_home", "label": "统计页消息模板", "type": "textarea", "rows": 4,
          "placeholder": "留空 = 默认版式。占位符：{{title}} 菜单标题、{{total}} 用户总数、{{msgs}} 累计消息、{{admins}} 管理员数、{{blocks}} 黑名单数、{{notice}} 操作提示",
          "value": ""},
         {"key": "tpl_list", "label": "列表页消息模板", "type": "textarea", "rows": 3,
          "placeholder": "用户列表 / 管理员 / 黑名单三个视图共用；留空 = 默认版式。占位符：{{title}}、{{view}} 页面名、{{count}} 人数、{{page}} 当前页、{{pages}} 总页数、{{list}} 每行一位用户、{{names}} 顿号分隔",
          "value": ""},
         {"key": "parse_mode", "label": "面板消息格式", "type": "select",
          "options": ["", "HTML", "Markdown", "MarkdownV2"], "value": "",
          "placeholder": "统计页 / 列表页模板共用的解析格式，纯文本留空"},
         {"key": "keyboard", "label": "附加按钮（可选）", "type": "textarea", "rows": 2,
          "placeholder": "追加在面板功能按钮下方。每行一组（同组并排）：\n官网:https://example.com、群组:t.me/mygroup\n帮助:cb_help"},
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
     "desc": "发送投票卡片（问题 + 多个选项，支持匿名 / 多选）；支持自定义消息模板",
     "fields": [
         {"key": "question", "label": "投票问题", "type": "text", "placeholder": "今天吃什么？"},
         {"key": "options", "label": "选项（每行一个）", "type": "textarea", "rows": 4, "value": "选项一\n选项二"},
         {"key": "anonymous", "label": "匿名投票", "type": "select", "options": ["匿名", "实名"], "value": "匿名"},
         {"key": "multiple", "label": "多选", "type": "select", "options": ["单选", "多选"], "value": "单选"},
         {"key": "template", "label": "消息模板", "type": "textarea", "rows": 4,
          "placeholder": "留空 = 默认版式。占位符：{{question}} 投票问题、{{list}} 每行一个选项（带序号）、{{options}} 原始选项（每行一个）、{{count}} 选项数、{{anonymous}} 匿名/实名、{{multiple}} 单选/多选；也支持 {{vars.xxx}}",
          "value": ""},
         {"key": "parse_mode", "label": "消息格式", "type": "select",
          "options": ["", "HTML", "Markdown", "MarkdownV2"], "value": ""},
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
         {"key": "prizes", "label": "奖项设置（每行：奖项,价值,数量）", "type": "textarea", "rows": 3,
          "value": "一等奖,100元,1",
          "placeholder": "每行一个奖项，如：\n一等奖,100元,1\n二等奖,50元,2\n三等奖,20元,3",
          "when": [{"flow": ["发起抽奖"]}]},
         {"key": "count", "label": "中奖人数 / 个数", "type": "number", "value": "1"},
         {"key": "range", "label": "数字范围（随机数字算法）", "type": "text", "value": "1-100",
          "placeholder": "如 1-100 或 1~100",
          "when": [{"mode": ["随机数字"]}]},
         {"key": "shuffle", "label": "打乱中奖顺序", "type": "select", "options": ["否", "是"], "value": "否"},
         {"key": "template", "label": "消息模板", "type": "textarea", "rows": 4,
          "placeholder": "留空 = 默认版式。即时开奖占位符：{{title}} {{mode}} {{total}} {{count}} {{winners}}（顿号分隔）{{list}}（每行一位）{{range}} {{error}}；发起抽奖占位符：{{title}} {{desc}} {{join}} {{draw}} {{prizes}}（每行一个奖项）{{total}} {{winners}} {{list}} {{count}} {{reason}}；也支持 {{vars.xxx}}",
          "value": ""},
         {"key": "parse_mode", "label": "消息格式", "type": "select",
          "options": ["", "HTML", "Markdown", "MarkdownV2"], "value": ""},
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
         {"key": "prizes", "label": "默认奖项设置（每行：奖项,价值,数量）", "type": "textarea", "rows": 3,
          "value": "一等奖,100元,1",
          "placeholder": "每行一个奖项，如：\n一等奖,100元,1\n二等奖,50元,2\n三等奖,20元,3"},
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
     "desc": "查询群组 / 频道信息（名称、类型、成员数、简介、邀请链接、置顶消息、默认发言权限）或成员身份，可存入变量供后续判断",
     "fields": [
         {"key": "chat_id", "label": "群 / 频道 ID", "type": "text", "placeholder": "留空 = 当前聊天"},
         {"key": "user_id", "label": "查询成员 ID", "type": "text", "placeholder": "可选，填写后查询该成员身份"},
         {"key": "template", "label": "消息模板", "type": "textarea", "rows": 4,
          "placeholder": "留空 = 默认 6 行版式；占位符：{{chat_id}} {{title}} {{type}} {{member_count}} {{description}} {{invite_link}} {{pinned}} {{permissions}}；查询成员时可加 {{user_id}} {{user_status}}；也支持 {{vars.xxx}}",
          "value": ""},
         {"key": "parse_mode", "label": "消息格式", "type": "select",
          "options": ["", "HTML", "Markdown", "MarkdownV2"], "value": ""},
         {"key": "keyboard", "label": "内联按钮（可选）", "type": "textarea", "rows": 2,
          "placeholder": "每行一组（同组并排），例：查看:cb_view、官网:https://example.com；支持 {{变量}}"},
         {"key": "save_as", "label": "存入变量名", "type": "text", "value": "chat_info"},
     ]},
    {"type": "action.group_settings", "name": "群设置", "group": "action", "icon": "bi-gear-wide-connected", "color": "#f59e0b",
     "desc": "修改群名称 / 群简介、生成邀请链接、默认发言权限预设（正常 / 仅文字 / 全员禁言）、设置管理员头衔、查看管理员列表（需机器人为群管理员且有对应权限）",
     "fields": [
         {"key": "action", "label": "操作", "type": "select",
          "options": ["修改群名称", "修改群简介", "生成邀请链接", "全员禁言", "解除全员禁言",
                      "允许正常发言", "仅允许文字", "设置管理员头衔", "管理员列表",
                      "查看当前权限", "同步群设置"], "value": "修改群名称"},
         {"key": "chat_id", "label": "群 ID", "type": "text", "placeholder": "留空 = 当前聊天"},
         {"key": "value", "label": "名称 / 简介 / 头衔", "type": "text",
          "placeholder": "修改群名称、群简介或管理员头衔时填写，支持 {{变量}}"},
         {"key": "user_id", "label": "目标管理员 ID", "type": "text",
          "placeholder": "设置管理员头衔时填写该管理员的用户 ID"},
         {"key": "admin_ids", "label": "允许操作的管理员 ID", "type": "text",
          "placeholder": "可选，逗号分隔；填写后仅这些 ID 可执行本节点"},
         {"key": "admins_template", "label": "管理员列表模板", "type": "textarea", "rows": 4,
          "placeholder": "操作=管理员列表时生效；留空 = 默认版式。占位符：{{count}} 人数、{{list}} 每行「• 名称（身份）」、{{names}} 顿号分隔名单、{{chat_id}}；也支持 {{vars.xxx}}",
          "value": ""},
         {"key": "parse_mode", "label": "消息格式", "type": "select",
          "options": ["", "HTML", "Markdown", "MarkdownV2"], "value": ""},
         {"key": "keyboard", "label": "内联按钮（可选）", "type": "textarea", "rows": 2,
          "placeholder": "每行一组（同组并排），例：查看:cb_view、官网:https://example.com；支持 {{变量}}"},
         {"key": "save_as", "label": "结果存入变量名", "type": "text", "value": "group_settings",
          "placeholder": "邀请链接 / 管理员列表等结果存入 {{vars.名称}}"},
     ]},
    {"type": "action.group_members", "name": "群成员列表", "group": "action", "icon": "bi-people", "color": "#f59e0b",
     "desc": "读取群已知成员（群消息记录 + 群主 / 管理员表），支持昵称 / 用户名 / ID 搜索、身份筛选与人数限制，结果可存入变量或直接回复",
     "fields": [
         {"key": "chat_id", "label": "群 / 频道 ID", "type": "text", "placeholder": "留空 = 当前聊天"},
         {"key": "q", "label": "搜索关键词", "type": "text",
          "placeholder": "昵称 / 用户名 / 用户 ID，留空 = 全部"},
         {"key": "role", "label": "身份筛选", "type": "select",
          "options": ["全部", "群主", "管理员", "机器人", "普通用户"], "value": "全部"},
         {"key": "limit", "label": "显示人数（最多 200）", "type": "number", "value": "50"},
         {"key": "reply", "label": "直接回复列表", "type": "select", "options": ["是", "否"], "value": "是"},
         {"key": "admin_ids", "label": "允许操作的管理员 ID", "type": "text",
          "placeholder": "可选，逗号分隔；填写后仅这些 ID 可执行本节点"},
         {"key": "template", "label": "消息模板", "type": "textarea", "rows": 4,
          "placeholder": "留空 = 默认版式。占位符：{{total}} 总人数、{{roles}} 身份统计、{{list}} 每行一条名单、{{chat_id}}；也支持 {{vars.xxx}}",
          "value": ""},
         {"key": "parse_mode", "label": "消息格式", "type": "select",
          "options": ["", "HTML", "Markdown", "MarkdownV2"], "value": ""},
         {"key": "keyboard", "label": "内联按钮（可选）", "type": "textarea", "rows": 2,
          "placeholder": "每行一组（同组并排），例：查看:cb_view、官网:https://example.com；支持 {{变量}}"},
         {"key": "save_as", "label": "结果存入变量名", "type": "text", "value": "group_members",
          "placeholder": "列表文本存入 {{vars.名称}}"},
     ]},
    {"type": "action.input", "name": "等待用户输入", "group": "action", "icon": "bi-keyboard", "color": "#38bdf8",
     "desc": "发送提示语并等待用户下一条文本消息，把动态输入存入变量后从后续节点继续执行（/cancel 或点取消按钮放弃）",
     "fields": [
         {"key": "prompt", "label": "提示语", "type": "textarea", "rows": 2,
          "value": "请输入内容：", "placeholder": "支持 {{变量}}，如：请输入要修改的群名称"},
         {"key": "save_as", "label": "输入存入变量名", "type": "text", "value": "user_input"},
         {"key": "cancel_text", "label": "取消提示", "type": "text", "value": "发送 /cancel 或点击取消按钮放弃"},
         {"key": "placeholder", "label": "输入框占位提示", "type": "text", "value": "",
          "placeholder": "可选，例如：请输入数字 ID；留空则按提示语输入"},
     ]},
    {"type": "action.chat_picker", "name": "已加入群组列表", "group": "action", "icon": "bi-list-ul", "color": "#f59e0b",
     "desc": "列出机器人被用户拉入的群组 / 频道并生成选择按钮（仅能操作这些群 / 频道）；点击按钮回调为「前缀:chat_id」，后续节点可用 {{cb_p1}} 作为目标群 ID",
     "fields": [
         {"key": "prefix", "label": "按钮回调前缀", "type": "text", "value": "gm_sel",
          "placeholder": "点击后回调数据为 前缀:chat_id，如 gm_sel:-1001234567890"},
         {"key": "title", "label": "面板标题", "type": "text", "value": "🤖 机器人已加入的群组 / 频道"},
         {"key": "mode", "label": "列表范围", "type": "select",
          "options": ["我拉入的", "全部已加入"], "value": "我拉入的"},
         {"key": "template", "label": "消息模板", "type": "textarea", "rows": 4,
          "placeholder": "占位符：{{title}} 面板标题、{{total}} 群组 / 频道数、{{list}} 每行一个群组 / 频道、{{tip}} 底部提示；也支持 {{vars.xxx}}",
          "value": "{{title}}\n\n{{list}}\n\n{{tip}}"},
         {"key": "parse_mode", "label": "消息格式", "type": "select",
          "options": ["", "HTML", "Markdown", "MarkdownV2"], "value": ""},
         {"key": "save_as", "label": "列表存入变量名", "type": "text", "value": "bot_chats"},
     ]},
    {"type": "action.query_messages", "name": "消息查询", "group": "action", "icon": "bi-search", "color": "#818cf8",
     "desc": "查询本 Bot 收发消息记录，支持关键词 / 方向筛选，可存入变量或直接回复列表",
     "fields": [
         {"key": "keyword", "label": "关键词", "type": "text", "placeholder": "留空 = 全部消息"},
         {"key": "direction", "label": "方向", "type": "select", "options": ["全部", "收到", "发出"], "value": "全部"},
         {"key": "limit", "label": "条数", "type": "number", "value": "10"},
         {"key": "template", "label": "消息模板", "type": "textarea", "rows": 3,
          "placeholder": "留空 = 默认版式。占位符：{{count}} 命中条数、{{list}} 每行一条记录；也支持 {{vars.xxx}}",
          "value": ""},
         {"key": "parse_mode", "label": "消息格式", "type": "select",
          "options": ["", "HTML", "Markdown", "MarkdownV2"], "value": ""},
         {"key": "keyboard", "label": "内联按钮（可选）", "type": "textarea", "rows": 2,
          "placeholder": "每行一组（同组并排），例：查看:cb_view、官网:https://example.com；支持 {{变量}}"},
         {"key": "save_as", "label": "存入变量名", "type": "text", "value": "messages"},
     ]},
    {"type": "action.query_logs", "name": "日志查询", "group": "action", "icon": "bi-journal-text", "color": "#94a3b8",
     "desc": "查询本 Bot 运行日志，可按关键词筛选并回复或存入变量",
     "fields": [
         {"key": "keyword", "label": "关键词", "type": "text", "placeholder": "留空 = 全部日志"},
         {"key": "limit", "label": "条数", "type": "number", "value": "10"},
         {"key": "template", "label": "消息模板", "type": "textarea", "rows": 3,
          "placeholder": "留空 = 默认版式。占位符：{{count}} 命中条数、{{list}} 每行一条日志；也支持 {{vars.xxx}}",
          "value": ""},
         {"key": "parse_mode", "label": "消息格式", "type": "select",
          "options": ["", "HTML", "Markdown", "MarkdownV2"], "value": ""},
         {"key": "keyboard", "label": "内联按钮（可选）", "type": "textarea", "rows": 2,
          "placeholder": "每行一组（同组并排），例：查看:cb_view、官网:https://example.com；支持 {{变量}}"},
         {"key": "save_as", "label": "存入变量名", "type": "text", "value": "logs"},
     ]},
    {"type": "action.db_query", "name": "数据库查询", "group": "action", "icon": "bi-database", "color": "#22d3ee",
     "desc": "只读 SQL 查询本 Bot 独立 sqlite 数据库，可存入变量供后续使用；支持自定义消息模板展示结果",
     "fields": [
         {"key": "sql", "label": "只读 SQL", "type": "textarea", "rows": 3,
          "placeholder": "SELECT * FROM tgbot_saved ORDER BY created_at DESC LIMIT 20"},
         {"key": "limit", "label": "最多行数", "type": "number", "value": "20"},
         {"key": "template", "label": "消息模板", "type": "textarea", "rows": 4,
          "placeholder": "留空 = 默认版式。占位符：{{count}} 行数、{{header}} 表头、{{list}} 每行一条；逐行版式用块：{{#rows}}<b>{{i}}. {{row.列名}}</b>{{/rows}}（块内 {{i}} 行号、{{row.列名}} 取值，每行重复渲染）；也支持 {{vars.xxx}}",
          "value": ""},
         {"key": "parse_mode", "label": "消息格式", "type": "select",
          "options": ["", "HTML", "Markdown", "MarkdownV2"], "value": ""},
         {"key": "save_as", "label": "存入变量名", "type": "text", "value": "db_rows"},
     ]},
    {"type": "action.copy_message", "name": "复制消息", "group": "action", "icon": "bi-files", "color": "#34d399",
     "desc": "按消息 ID 复制消息（保留媒体、按钮等）到当前或指定聊天，可多个目标",
     "fields": [
         {"key": "chat_id", "label": "目标 Chat ID", "type": "text",
          "placeholder": "留空 = 当前聊天；多个用逗号分隔"},
         {"key": "from_chat_id", "label": "来源 Chat ID", "type": "text",
          "placeholder": "留空 = 当前聊天"},
         {"key": "message_id", "label": "消息 ID", "type": "text", "placeholder": "留空 = 当前消息"},
     ]},
    {"type": "action.edit_caption", "name": "编辑媒体说明", "group": "action", "icon": "bi-card-heading", "color": "#38bdf8",
     "desc": "修改已发送图片 / 视频 / 文件的说明文字或按钮，留空消息 ID 表示编辑当前消息",
     "fields": [
         {"key": "message_id", "label": "消息 ID", "type": "text", "placeholder": "留空 = 当前消息"},
         {"key": "caption", "label": "新的说明文字", "type": "textarea", "rows": 2,
          "placeholder": "支持 {{变量}}；留空则只更新按钮"},
         {"key": "keyboard", "label": "新内联按钮（可选）", "type": "textarea", "rows": 3,
          "placeholder": "每行一组，例：查看:cb_view"},
     ]},
    {"type": "action.voice", "name": "发送语音", "group": "action", "icon": "bi-mic", "color": "#c084fc",
     "desc": "发送语音消息（ogg/opus 格式地址或 Telegram file_id，可多个）",
     "fields": [
         {"key": "voice", "label": "语音地址 / file_id（多行可发多个）", "type": "textarea", "rows": 3,
          "placeholder": "每行一个，或用逗号分隔"},
         {"key": "caption", "label": "语音说明", "type": "textarea", "rows": 2, "placeholder": "支持 {{变量}}"},
     ]},
    {"type": "action.sticker", "name": "发送贴纸", "group": "action", "icon": "bi-emoji-smile", "color": "#f472b6",
     "desc": "发送贴纸（Telegram file_id 或公开 .webp 链接，可多个）",
     "fields": [
         {"key": "sticker", "label": "贴纸 file_id / 地址（多行可发多个）", "type": "textarea", "rows": 3,
          "placeholder": "每行一个，或用逗号分隔"},
     ]},
    {"type": "action.venue", "name": "发送地点", "group": "action", "icon": "bi-geo", "color": "#34d399",
     "desc": "发送带名称和详细地址的地点卡片（sendVenue）",
     "fields": [
         {"key": "latitude", "label": "纬度", "type": "text", "value": "39.9087"},
         {"key": "longitude", "label": "经度", "type": "text", "value": "116.3975"},
         {"key": "title", "label": "地点名称", "type": "text", "value": "天安门"},
         {"key": "address", "label": "详细地址", "type": "text", "value": "北京市东城区"},
     ]},
    {"type": "action.answer_inline", "name": "内联查询应答", "group": "action", "icon": "bi-lightning-charge", "color": "#f59e0b",
     "desc": "响应内联查询（inline_query），按输入的关键词返回结果列表（每行：标题|内容|描述）",
     "fields": [
         {"key": "results", "label": "内联结果（每行一条：标题|发送内容|描述）", "type": "textarea", "rows": 4,
          "value": "帮助|这是帮助内容|点击发送帮助信息",
          "placeholder": "每行一条，如：\n价格表|价格：100 元|查看价格表\n贴图|🎉 嗨起来|发送表情"},
         {"key": "cache_time", "label": "缓存秒数", "type": "number", "value": "300"},
     ]},
    {"type": "action.react", "name": "消息回应", "group": "action", "icon": "bi-emoji-wink", "color": "#f59e0b",
     "desc": "给指定消息添加表情回应（setMessageReaction），留空表情表示清除全部回应",
     "fields": [
         {"key": "emoji", "label": "表情（留空=清除回应）", "type": "text", "value": "👍",
          "placeholder": "如 👍 ❤ 🔥 🎉 😁 😢 😡 👀 🙏；留空清除回应"},
         {"key": "chat_id", "label": "群 / 频道 ID", "type": "text", "placeholder": "留空 = 当前聊天"},
         {"key": "message_id", "label": "消息 ID", "type": "text", "placeholder": "留空 = 当前消息"},
     ]},
    {"type": "action.stop_poll", "name": "结束投票", "group": "action", "icon": "bi-stop-circle", "color": "#f59e0b",
     "desc": "立即结束已发送的投票 / 测验，并把投票结果存入变量；支持自定义消息模板",
     "fields": [
         {"key": "message_id", "label": "投票消息 ID", "type": "text", "placeholder": "留空 = 当前消息"},
         {"key": "template", "label": "消息模板", "type": "textarea", "rows": 4,
          "placeholder": "留空 = 默认版式。占位符：{{question}} 投票问题、{{list}} 每行一个选项得票、{{options}} 同 {{list}}、{{count}} 选项数、{{total}} 总投票人数；也支持 {{vars.xxx}}",
          "value": ""},
         {"key": "parse_mode", "label": "消息格式", "type": "select",
          "options": ["", "HTML", "Markdown", "MarkdownV2"], "value": ""},
         {"key": "save_as", "label": "结果存入变量名", "type": "text", "value": "poll_result"},
     ]},
    {"type": "action.quiz", "name": "发送测验", "group": "action", "icon": "bi-patch-question", "color": "#f59e0b",
     "desc": "发送测验卡片（quiz 类型投票，指定正确答案与解析）；支持自定义消息模板",
     "fields": [
         {"key": "question", "label": "测验题目", "type": "text", "placeholder": "1 + 1 = ?"},
         {"key": "options", "label": "选项（每行一个，2-10 个）", "type": "textarea", "rows": 4,
          "value": "1\n2\n3"},
         {"key": "correct", "label": "正确答案序号（从 1 开始）", "type": "number", "value": "2"},
         {"key": "explanation", "label": "答案解析（可选）", "type": "text", "placeholder": "答错时显示"},
         {"key": "template", "label": "消息模板", "type": "textarea", "rows": 4,
          "placeholder": "留空 = 默认版式。占位符：{{question}} 测验题目、{{list}} 每行一个选项（带序号）、{{options}} 原始选项（每行一个）、{{count}} 选项数、{{correct}} 正确答案序号、{{answer}} 正确答案文本、{{explanation}} 答案解析；也支持 {{vars.xxx}}",
          "value": ""},
         {"key": "parse_mode", "label": "消息格式", "type": "select",
          "options": ["", "HTML", "Markdown", "MarkdownV2"], "value": ""},
     ]},
    {"type": "action.dice", "name": "发送骰子", "group": "action", "icon": "bi-dice-6", "color": "#f59e0b",
     "desc": "发送随机骰子 / 飞镖 / 篮球等动画表情，结果点数可存入变量",
     "fields": [
         {"key": "emoji", "label": "类型", "type": "select",
          "options": ["🎲", "🎯", "🏀", "⚽", "🎳", "🎰"], "value": "🎲"},
         {"key": "save_as", "label": "点数存入变量名", "type": "text", "value": "dice"},
     ]},
    {"type": "action.pre_checkout", "name": "支付预结算应答", "group": "action", "icon": "bi-credit-card", "color": "#f59e0b",
     "desc": "响应支付预结算查询（pre_checkout_query），通过或拒绝订单",
     "fields": [
         {"key": "ok", "label": "处理结果", "type": "select", "options": ["通过", "拒绝"], "value": "通过"},
         {"key": "error_message", "label": "拒绝原因（拒绝时显示）", "type": "text",
          "placeholder": "如：商品已售罄，订单无法完成"},
     ]},
    {"type": "action.forum_topic", "name": "话题管理", "group": "action", "icon": "bi-chat-square-dots", "color": "#f59e0b",
     "desc": "创建 / 编辑 / 关闭 / 重开 / 删除群话题（需开启话题模式的群组，机器人需有管理话题权限）",
     "fields": [
         {"key": "action", "label": "操作", "type": "select",
          "options": ["创建话题", "编辑话题", "关闭话题", "重开话题", "删除话题"], "value": "创建话题"},
         {"key": "chat_id", "label": "群 ID", "type": "text", "placeholder": "留空 = 当前聊天"},
         {"key": "topic_id", "label": "话题 ID（message_thread_id）", "type": "text",
          "placeholder": "编辑 / 关闭 / 重开 / 删除话题时填写"},
         {"key": "name", "label": "话题名称", "type": "text", "placeholder": "创建或编辑话题时填写"},
         {"key": "admin_ids", "label": "允许操作的管理员 ID", "type": "text", "placeholder": "可选，逗号分隔"},
         {"key": "save_as", "label": "结果存入变量名", "type": "text", "value": "topic"},
     ]},
    {"type": "action.purge_messages", "name": "批量删除消息", "group": "action", "icon": "bi-trash", "color": "#fb7185",
     "desc": "一次性删除多条消息（deleteMessages，最多 100 条），支持变量填入消息 ID",
     "fields": [
         {"key": "chat_id", "label": "群 / 频道 ID", "type": "text", "placeholder": "留空 = 当前聊天"},
         {"key": "message_ids", "label": "消息 ID 列表（换行 / 逗号 / 空格分隔）", "type": "textarea", "rows": 3,
          "placeholder": "如：101,102,103 或 {{vars.msg_id}}"},
         {"key": "admin_ids", "label": "允许操作的管理员 ID", "type": "text", "placeholder": "可选，逗号分隔"},
     ]},
    {"type": "action.invite_link", "name": "邀请链接管理", "group": "action", "icon": "bi-link-45deg", "color": "#f59e0b",
     "desc": "创建 / 编辑 / 撤销群邀请链接（可设名称、有效期、人数上限、需审批）并存为变量",
     "fields": [
         {"key": "action", "label": "操作", "type": "select",
          "options": ["创建邀请链接", "编辑邀请链接", "撤销邀请链接"], "value": "创建邀请链接"},
         {"key": "chat_id", "label": "群 / 频道 ID", "type": "text", "placeholder": "留空 = 当前聊天"},
         {"key": "link", "label": "邀请链接（编辑 / 撤销时填写）", "type": "text",
          "placeholder": "https://t.me/+... 或 {{vars.invite_link}}"},
         {"key": "name", "label": "链接名称", "type": "text", "placeholder": "可选，便于识别"},
         {"key": "expire_seconds", "label": "有效期秒数（0=永久）", "type": "number", "value": "0"},
         {"key": "member_limit", "label": "人数上限（0=不限）", "type": "number", "value": "0"},
         {"key": "creates_join_request", "label": "需管理员审批", "type": "select",
          "options": ["否", "是"], "value": "否"},
         {"key": "template", "label": "消息模板", "type": "textarea", "rows": 3,
          "placeholder": "留空 = 默认版式；占位符：{{link}} 链接、{{action}} 操作、{{name}} 链接名称、{{chat_id}}；也支持 {{vars.xxx}}",
          "value": ""},
         {"key": "parse_mode", "label": "消息格式", "type": "select",
          "options": ["", "HTML", "Markdown", "MarkdownV2"], "value": ""},
         {"key": "keyboard", "label": "内联按钮（可选）", "type": "textarea", "rows": 2,
          "placeholder": "每行一组（同组并排），例：查看:cb_view、官网:https://example.com；支持 {{变量}}"},
         {"key": "admin_ids", "label": "允许操作的管理员 ID", "type": "text", "placeholder": "可选，逗号分隔"},
         {"key": "save_as", "label": "链接存入变量名", "type": "text", "value": "invite_link"},
     ]},
    {"type": "action.leave_chat", "name": "退出群组/频道", "group": "action", "icon": "bi-box-arrow-left", "color": "#fb7185",
     "desc": "让机器人退出指定的群组 / 频道（leaveChat），操作不可撤销",
     "fields": [
         {"key": "chat_id", "label": "群 / 频道 ID", "type": "text", "placeholder": "留空 = 当前聊天"},
         {"key": "admin_ids", "label": "允许操作的管理员 ID", "type": "text", "placeholder": "可选，逗号分隔"},
     ]},
    {"type": "action.announce", "name": "发布公告", "group": "action", "icon": "bi-megaphone-fill", "color": "#f59e0b",
     "desc": "向当前群 / 频道或指定多个目标发布文字公告，支持格式、内联按钮、静默发送与发布后自动置顶",
     "fields": [
         {"key": "chat_id", "label": "目标群 / 频道 ID", "type": "text",
          "placeholder": "留空 = 当前聊天；支持 @频道用户名；多个用逗号分隔"},
         {"key": "text", "label": "公告内容", "type": "textarea", "rows": 3,
          "value": "📢 公告：{{text}}", "placeholder": "支持 HTML / Markdown 与 {{变量}}"},
         {"key": "parse_mode", "label": "格式", "type": "select",
          "options": ["", "HTML", "Markdown", "MarkdownV2"], "value": ""},
         {"key": "keyboard", "label": "内联按钮（可选）", "type": "textarea", "rows": 3,
          "placeholder": "每行一组，例：查看详情:ann_detail\n加入我们:https://t.me/xxx"},
         {"key": "layout", "label": "按钮布局", "type": "select",
          "options": ["自动（按输入分行）", "每行 1 个（竖排）", "每行 2 个", "每行 3 个", "每行 4 个", "全部排成一行"],
          "value": "自动（按输入分行）"},
         {"key": "silent", "label": "静默发布", "type": "select", "options": ["否", "是"], "value": "否"},
         {"key": "pin", "label": "发布后置顶", "type": "select", "options": ["置顶", "不置顶"], "value": "置顶"},
         {"key": "save_as", "label": "消息 ID 存入变量名", "type": "text", "value": "announce_msg_id"},
     ]},
    {"type": "action.announce_media", "name": "发布图文公告", "group": "action", "icon": "bi-images", "color": "#f59e0b",
     "desc": "向群 / 频道发布带图片、视频或文件的图文公告，支持说明格式、内联按钮、静默发送与发布后自动置顶",
     "fields": [
         {"key": "chat_id", "label": "目标群 / 频道 ID", "type": "text",
          "placeholder": "留空 = 当前聊天；支持 @频道用户名；多个用逗号分隔"},
         {"key": "media_type", "label": "媒体类型", "type": "select",
          "options": ["图片", "视频", "文件"], "value": "图片"},
         {"key": "media", "label": "媒体地址 / file_id", "type": "text",
          "placeholder": "https://... 或 Telegram file_id"},
         {"key": "caption", "label": "公告说明", "type": "textarea", "rows": 3,
          "value": "📢 公告：{{text}}", "placeholder": "支持 {{变量}}"},
         {"key": "parse_mode", "label": "说明格式", "type": "select",
          "options": ["", "HTML", "Markdown", "MarkdownV2"], "value": ""},
         {"key": "keyboard", "label": "内联按钮（可选）", "type": "textarea", "rows": 3,
          "placeholder": "每行一组，例：查看详情:ann_detail"},
         {"key": "layout", "label": "按钮布局", "type": "select",
          "options": ["自动（按输入分行）", "每行 1 个（竖排）", "每行 2 个", "每行 3 个", "每行 4 个", "全部排成一行"],
          "value": "自动（按输入分行）"},
         {"key": "silent", "label": "静默发布", "type": "select", "options": ["否", "是"], "value": "否"},
         {"key": "pin", "label": "发布后置顶", "type": "select", "options": ["置顶", "不置顶"], "value": "置顶"},
         {"key": "save_as", "label": "消息 ID 存入变量名", "type": "text", "value": "announce_msg_id"},
     ]},
    {"type": "action.media_stats", "name": "媒体目录统计", "group": "action", "icon": "bi-bar-chart-steps", "color": "#38bdf8",
     "desc": "统计服务器目录中的图片 / 视频 / 音频 / 其他文件数量与大小，可存入变量",
     "fields": [
         {"key": "dir_path", "label": "目录路径", "type": "text", "placeholder": "如 /media/文件卷/电影"},
         {"key": "recursive", "label": "包含子目录", "type": "select", "options": ["是", "否"], "value": "是"},
         {"key": "template", "label": "消息模板", "type": "textarea", "rows": 3,
          "placeholder": "留空 = 默认版式。占位符：{{dir}} 目录、{{total}} 文件总数、{{size}} 总大小(MB)、{{photo}}/{{video}}/{{audio}}/{{other}} 各类数量；也支持 {{vars.xxx}}",
          "value": ""},
         {"key": "parse_mode", "label": "消息格式", "type": "select",
          "options": ["", "HTML", "Markdown", "MarkdownV2"], "value": ""},
         {"key": "keyboard", "label": "内联按钮（可选）", "type": "textarea", "rows": 2,
          "placeholder": "每行一组（同组并排），例：查看:cb_view、官网:https://example.com；支持 {{变量}}"},
         {"key": "save_as", "label": "结果存入变量名", "type": "text", "value": "media_stats"},
     ]},
    {"type": "action.data_stats", "name": "数据统计", "group": "action", "icon": "bi-pie-chart", "color": "#22d3ee",
     "desc": "统计本 Bot 的用户数、消息数、保存记录数与日志数并回复 / 存入变量",
     "fields": [
         {"key": "template", "label": "消息模板", "type": "textarea", "rows": 3,
          "placeholder": "留空 = 默认版式。占位符：{{users}} 用户数、{{messages}} 消息数、{{saved}} 保存记录数、{{logs}} 日志数；也支持 {{vars.xxx}}",
          "value": ""},
         {"key": "parse_mode", "label": "消息格式", "type": "select",
          "options": ["", "HTML", "Markdown", "MarkdownV2"], "value": ""},
         {"key": "keyboard", "label": "内联按钮（可选）", "type": "textarea", "rows": 2,
          "placeholder": "每行一组（同组并排），例：查看:cb_view、官网:https://example.com；支持 {{变量}}"},
         {"key": "save_as", "label": "结果存入变量名", "type": "text", "value": "data_stats"},
     ]},
    {"type": "action.translate", "name": "智能翻译", "group": "action", "icon": "bi-translate", "color": "#f472b6",
     "desc": "调用 OpenAI 兼容接口把文本翻译成指定语言，可选直接发送或存入变量",
     "fields": [
         {"key": "text", "label": "待翻译文本", "type": "textarea", "rows": 2, "value": "{{text}}",
          "placeholder": "支持 {{变量}}"},
         {"key": "target_lang", "label": "目标语言", "type": "select",
          "options": ["中文", "英文", "日文", "韩文", "法文", "德文", "西班牙文", "俄文"], "value": "英文"},
         {"key": "api_base", "label": "API 地址", "type": "text", "placeholder": "https://api.openai.com/v1"},
         {"key": "api_key", "label": "API Key", "type": "password", "placeholder": "留空则返回提示文本"},
         {"key": "model", "label": "模型", "type": "text", "placeholder": "gpt-4o-mini"},
         {"key": "send", "label": "翻译结果直接发送", "type": "select", "options": ["否", "是"], "value": "否"},
         {"key": "save_as", "label": "结果存入变量名", "type": "text", "value": "translate"},
     ]},
    {"type": "action.code", "name": "万能代码卡片", "group": "action", "cat": "code",
     "icon": "bi-code-slash", "color": "#a78bfa",
     "desc": "用 Python 代码实现任意逻辑、数据处理与第三方库调用；可读写变量、调 Telegram API、发消息（仅受信任的管理员编写，带超时保护）",
     "fields": [
         {"key": "code", "label": "Python 代码", "type": "textarea", "rows": 10,
          "value": "# 可用：vars（自定义变量）、ctx（text / first_name / chat_id…）、event、bot、result、log()、reply()、tg()\n"
                   "name = ctx.get('first_name') or '访客'\n"
                   "result = '你好，' + name + '！'\n"
                   "log('已处理用户：' + name)\n",
          "placeholder": "设置 result 作为输出；可直接 import 第三方库，print / log() 写入日志"},
         {"key": "timeout", "label": "超时秒数（1-30）", "type": "number", "value": "5"},
         {"key": "save_as", "label": "输出存入变量名", "type": "text", "value": "code_result"},
         {"key": "send", "label": "把输出作为消息发送", "type": "select", "options": ["否", "是"], "value": "否"},
         {"key": "parse_mode", "label": "消息格式", "type": "select",
          "options": ["", "HTML", "Markdown", "MarkdownV2"], "value": ""},
         {"key": "keyboard", "label": "内联按钮（可选）", "type": "textarea", "rows": 2,
          "placeholder": "send=是 时生效，每行一组：查看:cb_view、官网:https://example.com；支持 {{变量}}"},
     ]},
]

NODE_MAP = {n["type"]: n for n in NODE_CATALOG}
TRIGGER_TYPES = tuple(n["type"] for n in NODE_CATALOG if n["type"].startswith("trigger."))
# 群默认发言权限：与后台「允许正常发言 / 仅允许文字 / 全员禁言」预设保持一致
_GRAPH_FULL_SEND_PERMS = {
    "can_send_messages": True, "can_send_audios": True, "can_send_documents": True,
    "can_send_photos": True, "can_send_videos": True, "can_send_video_notes": True,
    "can_send_voice_notes": True, "can_send_polls": True,
    "can_send_other_messages": True, "can_add_web_page_previews": True,
}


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
    """群管理机器人子图：只管理「机器人被拉入的群组 / 频道」，面板功能支持在聊天里动态输入参数。
    * 私聊 /group → 已加入群组列表（action.chat_picker）→ 选择后进入管理面板；
    * 群内 /group → 直接打开当前群管理面板；
    * 面板按钮统一携带目标群 ID（回调 gm_xxx:chat_id），动作节点用 {{cb_p1}} / {{vars.target_chat}}；
    * 公告内容、图文公告媒体与说明、话题名称 / ID、置顶消息 ID、成员用户 ID、群名称 / 简介、
      批量删除消息 ID 等均先经「等待用户输入」节点在聊天里动态填写，再执行对应动作。"""
    def N(nid, ntype, x, y, label=None, **params):
        n = _node(nid, ntype, x, y, **params)
        if label:
            n["label"] = label
        return n

    t = "{{vars.target_chat}}"
    c = "{{cb_p1}}"
    panel_kb = (
        "ℹ️ 群信息:gm_info:%s,👑 管理员列表:gm_admins:%s\n"
        "🔗 邀请链接:gm_invite:%s,📢 发布公告:gm_announce:%s\n"
        "🖼 图文公告:gm_announce_media:%s,📌 置顶消息:gm_pin:%s\n"
        "📍 取消置顶:gm_unpin:%s,✉️ 发送消息:gm_send:%s\n"
        "💬 创建话题:gm_topic:%s,🔒 关闭话题:gm_topicclose:%s\n"
        "🔇 全员禁言:gm_muteall:%s,🔊 解除全员禁言:gm_unmuteall:%s\n"
        "🛡 成员管理:gm_modmenu:%s,⚙️ 群设置:gm_setmenu:%s\n"
        "🗑 批量删除:gm_purgemenu:%s,👥 用户管理:gm_users:%s\n"
        "🔙 返回群组列表:gm_sel_back" % ((t,) * 16)
    )
    mod_kb = (
        "🔇 禁言 10 分钟:gm_mute:%s,🔊 解除禁言:gm_unmute:%s\n"
        "👢 移出群聊:gm_kick:%s,🚫 封禁:gm_ban:%s\n"
        "🛡 设为管理员:gm_promote:%s,👑 取消管理员:gm_demote:%s\n"
        "✅ 解除封禁:gm_unban:%s,🔙 返回面板:gm_back:%s" % ((c,) * 8)
    )
    set_kb = (
        "✏️ 修改群名称:gm_settitle:%s,📝 修改群简介:gm_setdesc:%s\n"
        "🔗 邀请链接:gm_invite:%s,👑 管理员列表:gm_admins:%s\n"
        "🔙 返回面板:gm_back:%s" % ((c,) * 5)
    )
    nodes = [
        # ---------------- 入口命令：/start、/group（按聊天类型分支） ----------------
        N("gm_start", "trigger.command", 60, 60, "命令 · /start 欢迎", command="/start"),
        N("gm_start_reply", "action.reply", 380, 60, "启动欢迎",
          text=("👋 你好 {{first_name}}！我是群管理助手 {{bot_name}}。\n"
                "把我拉进群聊 / 频道并设为管理员后：\n"
                "• 群内发送 /group 打开本群管理面板\n"
                "• 私聊发送 /group 选择你拉我加入的群组 / 频道\n"
                "仅能管理机器人已被拉入的群组 / 频道。"),
          keyboard="📋 选择要管理的群组:/group"),
        N("gm_cmd", "trigger.command", 60, 240, "命令 · /group 管理面板", command="/group"),
        N("gm_cmd_branch", "logic.condition", 360, 240, "判断私聊 / 群聊",
          field="chat_type", op="equals", value="private"),
        N("gm_private_picker", "action.chat_picker", 700, 140, "已加入群组列表",
          prefix="gm_sel", mode="我拉入的",
          title="🤖 选择要管理的群组 / 频道",
          save_as="bot_chats"),
        N("gm_set_target_group", "logic.setvar", 700, 380, "设目标群 = 当前群",
          name="target_chat", value="{{chat_id}}"),
        N("gm_panel", "action.reply", 1020, 380, "群管理面板",
          parse_mode="HTML",
          text=("🛡 <b>{{bot_name}} · 群管理面板</b>\n"
                "当前管理群组：{{vars.target_chat}}\n"
                "仅可操作已将机器人拉入的群组 / 频道；点击按钮后在聊天里按提示输入内容即可设置。"),
          keyboard=panel_kb),
        # ---------------- 私聊选择群组 / 面板返回 ----------------
        N("gm_cb_sel", "trigger.callback", 60, 520, "回调 · 选择群组",
          callback="gm_sel:", mode="starts"),
        N("gm_cb_back", "trigger.callback", 60, 640, "回调 · 返回面板",
          callback="gm_back:", mode="starts"),
        N("gm_set_target_cb", "logic.setvar", 360, 580, "设目标群 = 所选群",
          name="target_chat", value="{{cb_p1}}"),
        N("gm_cb_sel_back", "trigger.callback", 60, 760, "回调 · 返回群组列表",
          callback="gm_sel_back"),
        N("gm_sel_back_node", "action.chat_picker", 360, 760, "重新列出群组",
          prefix="gm_sel", mode="我拉入的",
          title="🤖 选择要管理的群组 / 频道", save_as="bot_chats"),
        # ---------------- 机器人被拉入群 / 频道 ----------------
        N("gm_mychat", "trigger.my_chat_member", 60, 920, "触发 · 机器人被加入",
          change="机器人被加入"),
        N("gm_mychat_reply", "action.reply", 380, 920, "入群欢迎与使用提示",
          text=("✅ {{bot_name}} 已加入本群 / 频道。\n"
                "管理员发送 /group 或点击下方按钮打开群管理面板。"),
          keyboard="🛡 打开群管理面板:/group"),
        N("gm_newmember", "trigger.newmember", 60, 1080, "触发 · 入群欢迎", note="新成员入群时欢迎"),
        N("gm_welcome", "action.reply", 380, 1080, "入群欢迎语",
          text="🎉 欢迎 {{member_names}} 加入本群！\n请阅读群规，文明交流～"),
        N("gm_joinreq", "trigger.join_request", 60, 1240, "触发 · 加群申请", note="用户申请入群"),
        N("gm_approve", "action.channel_manage", 380, 1240, "自动批准加群申请",
          mode="自动批准", welcome="欢迎 {{first_name}} 加入！"),
        N("gm_left", "trigger.left_member", 60, 1400, "触发 · 成员退群", note="成员退出时记录"),
        N("gm_left_reply", "action.reply", 380, 1400, "退群提示",
          text="👋 {{first_name}} 已离开群聊。"),
        # ---------------- 群信息 / 管理员列表 ----------------
        N("gm_cb_info", "trigger.callback", 1020, 40, "回调 · 群信息",
          callback="gm_info:", mode="starts"),
        N("gm_act_info", "action.chat_info", 1340, 40, "查询群信息与成员数",
          chat_id=c, save_as="group_info"),
        N("gm_cb_admins", "trigger.callback", 1020, 160, "回调 · 管理员列表",
          callback="gm_admins:", mode="starts"),
        N("gm_act_admins", "action.group_settings", 1340, 160, "查看管理员列表",
          action="管理员列表", chat_id=c, save_as="admin_list"),
        # ---------------- 动态输入：邀请链接 / 公告 / 图文公告 ----------------
        N("gm_cb_invite", "trigger.callback", 1020, 280, "回调 · 邀请链接",
          callback="gm_invite:", mode="starts"),
        N("gm_in_invite", "action.input", 1340, 280, "输入邀请链接名称",
          prompt="请发送邀请链接名称（直接发送 - 表示不命名）：", save_as="invite_name"),
        N("gm_act_invite", "action.invite_link", 1660, 280, "创建群邀请链接",
          action="创建邀请链接", name="{{vars.invite_name}}", chat_id=c,
          save_as="invite_link"),
        N("gm_cb_announce", "trigger.callback", 1020, 400, "回调 · 发布公告",
          callback="gm_announce:", mode="starts"),
        N("gm_in_announce", "action.input", 1340, 400, "输入公告内容",
          prompt="请发送公告内容：", save_as="announce_text"),
        N("gm_act_announce", "action.announce", 1660, 400, "发布并置顶公告",
          chat_id=c, silent="否", pin="置顶",
          text="{{vars.announce_text}}", save_as="announce_msg_id"),
        N("gm_cb_send", "trigger.callback", 1020, 464, "回调 · 发送消息",
          callback="gm_send:", mode="starts"),
        N("gm_in_send", "action.input", 1340, 464, "输入要发送的消息内容",
          prompt="请发送要发到群 / 频道里的消息内容：", save_as="send_text"),
        N("gm_act_send", "action.announce", 1660, 464, "发送消息到群 / 频道",
          chat_id=c, silent="否", pin="不置顶",
          text="{{vars.send_text}}", save_as="send_msg_id"),
        N("gm_cb_unpin", "trigger.callback", 1020, 580, "回调 · 取消置顶",
          callback="gm_unpin:", mode="starts"),
        N("gm_in_unpin", "action.input", 1340, 580, "输入要取消置顶的消息 ID",
          prompt="请发送要取消置顶的消息 ID（数字）：", save_as="unpin_msg_id"),
        N("gm_act_unpin", "action.pin_message", 1660, 580, "取消置顶指定消息",
          action="取消置顶", chat_id=c, message_id="{{vars.unpin_msg_id}}"),
        N("gm_cb_announce_media", "trigger.callback", 1020, 520, "回调 · 发布图文公告",
          callback="gm_announce_media:", mode="starts"),
        N("gm_in_ann_media", "action.input", 1340, 520, "输入图片 / 视频 / 文件地址",
          prompt="请发送图片 / 视频 / 文件的地址或 file_id：", save_as="announce_media"),
        N("gm_in_ann_caption", "action.input", 1660, 520, "输入图文说明",
          prompt="请发送图文公告的说明文字（直接发送 - 表示不带说明）：", save_as="announce_caption"),
        N("gm_act_announce_media", "action.announce_media", 1980, 520, "发布图文公告",
          chat_id=c, media_type="图片", media="{{vars.announce_media}}",
          caption="{{vars.announce_caption}}", silent="否", pin="不置顶",
          save_as="announce_media_id"),
        # ---------------- 动态输入：置顶消息 / 话题 ----------------
        N("gm_cb_pin", "trigger.callback", 1020, 640, "回调 · 置顶消息",
          callback="gm_pin:", mode="starts"),
        N("gm_in_pin", "action.input", 1340, 640, "输入要置顶的消息 ID",
          prompt="请发送要置顶的消息 ID（数字）：", save_as="pin_msg_id"),
        N("gm_act_pin", "action.pin_message", 1660, 640, "置顶指定消息",
          action="置顶", chat_id=c, message_id="{{vars.pin_msg_id}}"),
        N("gm_cb_topic", "trigger.callback", 1020, 760, "回调 · 创建话题",
          callback="gm_topic:", mode="starts"),
        N("gm_in_topic", "action.input", 1340, 760, "输入新话题名称",
          prompt="请发送新话题名称：", save_as="topic_name"),
        N("gm_act_topic", "action.forum_topic", 1660, 760, "创建话题",
          action="创建话题", name="{{vars.topic_name}}", chat_id=c, save_as="topic"),
        N("gm_cb_topicclose", "trigger.callback", 1020, 880, "回调 · 关闭话题",
          callback="gm_topicclose:", mode="starts"),
        N("gm_in_topicclose", "action.input", 1340, 880, "输入要关闭的话题 ID",
          prompt="请发送要关闭的话题 ID（创建话题返回的数字）：", save_as="topic_id"),
        N("gm_act_topicclose", "action.forum_topic", 1660, 880, "关闭指定话题",
          action="关闭话题", topic_id="{{vars.topic_id}}", chat_id=c, save_as="topic"),
        # ---------------- 全员禁言 / 群设置（动态输入群名称、简介） ----------------
        N("gm_cb_muteall", "trigger.callback", 1020, 1000, "回调 · 全员禁言",
          callback="gm_muteall:", mode="starts"),
        N("gm_act_muteall", "action.group_settings", 1340, 1000, "开启全员禁言",
          action="全员禁言", chat_id=c),
        N("gm_cb_unmuteall", "trigger.callback", 1020, 1120, "回调 · 解除全员禁言",
          callback="gm_unmuteall:", mode="starts"),
        N("gm_act_unmuteall", "action.group_settings", 1340, 1120, "解除全员禁言",
          action="解除全员禁言", chat_id=c),
        N("gm_cb_setmenu", "trigger.callback", 1020, 1240, "回调 · 群设置菜单",
          callback="gm_setmenu:", mode="starts"),
        N("gm_act_setmenu", "action.reply", 1340, 1240, "群设置菜单",
          text=("⚙️ 群设置（目标群：{{cb_p1}}）\n"
                "点击下方按钮后按提示输入群名称 / 简介，或直接生成邀请链接、查看管理员列表。"),
          keyboard=set_kb),
        N("gm_cb_settitle", "trigger.callback", 1020, 1360, "回调 · 修改群名称",
          callback="gm_settitle:", mode="starts"),
        N("gm_in_settitle", "action.input", 1340, 1360, "输入新的群名称",
          prompt="请发送新的群名称：", save_as="new_title"),
        N("gm_act_settitle", "action.group_settings", 1660, 1360, "修改群名称",
          action="修改群名称", value="{{vars.new_title}}", chat_id=c),
        N("gm_cb_setdesc", "trigger.callback", 1020, 1480, "回调 · 修改群简介",
          callback="gm_setdesc:", mode="starts"),
        N("gm_in_setdesc", "action.input", 1340, 1480, "输入新的群简介",
          prompt="请发送新的群简介：", save_as="new_desc"),
        N("gm_act_setdesc", "action.group_settings", 1660, 1480, "修改群简介",
          action="修改群简介", value="{{vars.new_desc}}", chat_id=c),
        # ---------------- 成员管理：面板按钮动态输入用户 ID + 群内命令 ----------------
        N("gm_cb_modmenu", "trigger.callback", 1020, 1600, "回调 · 成员管理菜单",
          callback="gm_modmenu:", mode="starts"),
        N("gm_act_modmenu", "action.reply", 1340, 1600, "成员管理菜单",
          text=("🛡 成员管理（目标群：{{cb_p1}}）\n"
                "点击下方按钮后按提示输入用户 ID；也可在群内发送 /mute 用户ID 等命令。"),
          keyboard=mod_kb),
        N("gm_cb_mute", "trigger.callback", 1020, 1720, "回调 · 禁言",
          callback="gm_mute:", mode="starts"),
        N("gm_in_mute", "action.input", 1340, 1720, "输入要禁言的用户 ID",
          prompt="请发送要禁言的用户 ID（数字）：", save_as="member_uid"),
        N("gm_pm_mute", "action.member_manage", 1660, 1720, "禁言 10 分钟",
          action="禁言", minutes="10", chat_id=c, user_id="{{vars.member_uid}}"),
        N("gm_cb_unmute", "trigger.callback", 1020, 1840, "回调 · 解除禁言",
          callback="gm_unmute:", mode="starts"),
        N("gm_in_unmute", "action.input", 1340, 1840, "输入解除禁言的用户 ID",
          prompt="请发送要解除禁言的用户 ID（数字）：", save_as="member_uid"),
        N("gm_pm_unmute", "action.member_manage", 1660, 1840, "解除禁言",
          action="解除禁言", chat_id=c, user_id="{{vars.member_uid}}"),
        N("gm_cb_kick", "trigger.callback", 1020, 1960, "回调 · 移出群聊",
          callback="gm_kick:", mode="starts"),
        N("gm_in_kick", "action.input", 1340, 1960, "输入要移出的用户 ID",
          prompt="请发送要移出群聊的用户 ID（数字）：", save_as="member_uid"),
        N("gm_pm_kick", "action.member_manage", 1660, 1960, "移出群聊",
          action="移出群聊", chat_id=c, user_id="{{vars.member_uid}}"),
        N("gm_cb_ban", "trigger.callback", 1020, 2080, "回调 · 封禁",
          callback="gm_ban:", mode="starts"),
        N("gm_in_ban", "action.input", 1340, 2080, "输入要封禁的用户 ID",
          prompt="请发送要封禁的用户 ID（数字）：", save_as="member_uid"),
        N("gm_pm_ban", "action.member_manage", 1660, 2080, "封禁用户",
          action="封禁", chat_id=c, user_id="{{vars.member_uid}}"),
        N("gm_cb_promote", "trigger.callback", 1020, 2200, "回调 · 设为管理员",
          callback="gm_promote:", mode="starts"),
        N("gm_in_promote", "action.input", 1340, 2200, "输入要设为管理员的用户 ID",
          prompt="请发送要设为管理员的用户 ID（数字）：", save_as="member_uid"),
        N("gm_pm_promote", "action.member_manage", 1660, 2200, "设为管理员",
          action="设为管理员", chat_id=c, user_id="{{vars.member_uid}}"),
        N("gm_cb_demote", "trigger.callback", 1020, 2320, "回调 · 取消管理员",
          callback="gm_demote:", mode="starts"),
        N("gm_in_demote", "action.input", 1340, 2320, "输入要取消管理员的用户 ID",
          prompt="请发送要取消管理员的用户 ID（数字）：", save_as="member_uid"),
        N("gm_pm_demote", "action.member_manage", 1660, 2320, "取消管理员",
          action="取消管理员", chat_id=c, user_id="{{vars.member_uid}}"),
        N("gm_cb_unban", "trigger.callback", 1020, 2380, "回调 · 解除封禁",
          callback="gm_unban:", mode="starts"),
        N("gm_in_unban", "action.input", 1340, 2380, "输入要解除封禁的用户 ID",
          prompt="请发送要解除封禁的用户 ID（数字）：", save_as="member_uid"),
        N("gm_pm_unban", "action.member_manage", 1660, 2380, "解除封禁",
          action="解除封禁", chat_id=c, user_id="{{vars.member_uid}}"),
        # ---------------- 批量删除（面板动态输入 + 群内 /purge 命令） ----------------
        N("gm_cb_purgemenu", "trigger.callback", 1020, 2440, "回调 · 批量删除",
          callback="gm_purgemenu:", mode="starts"),
        N("gm_in_purge", "action.input", 1340, 2440, "输入要删除的消息 ID",
          prompt="请发送要删除的消息 ID（多个用空格 / 逗号分隔，最多 100 条）：",
          save_as="purge_ids"),
        N("gm_pm_purge", "action.purge_messages", 1660, 2440, "批量删除指定消息",
          chat_id=c, message_ids="{{vars.purge_ids}}"),
        N("gm_pm_purge_done", "action.reply", 1980, 2440, "批量删除提示",
          text="🗑 已提交批量删除请求：{{vars.purge_ids}}"),
        # ---------------- 用户管理 ----------------
        N("gm_cb_users", "trigger.callback", 1020, 2560, "回调 · 用户管理",
          callback="gm_users:", mode="starts"),
        N("gm_act_users", "action.user_manage", 1340, 2560, "用户管理面板",
          title="👥 用户管理"),
        # ---------------- 群内命令工具：/purge、/pin、/invite、成员管理 ----------------
        N("gm_cmd_purge", "trigger.command", 60, 1560, "命令 · /purge 批量删除",
          command="/purge", allowed_chats="仅群聊"),
        N("gm_act_purge", "action.purge_messages", 380, 1560, "批量删除指定消息",
          chat_id="", message_ids="{{args}}"),
        N("gm_purge_done", "action.reply", 700, 1560, "批量删除提示",
          text="🗑 已提交批量删除请求：{{args}}"),
        N("gm_cmd_pin", "trigger.command", 60, 1700, "命令 · /pin 置顶消息",
          command="/pin", allowed_chats="仅群聊"),
        N("gm_act_cmd_pin", "action.pin_message", 380, 1700, "置顶指定消息",
          action="置顶", message_id="{{args}}"),
        N("gm_pin_done", "action.reply", 700, 1700, "置顶提示",
          text="📌 已置顶消息：{{args}}"),
        N("gm_cmd_invite", "trigger.command", 60, 1840, "命令 · /invite 邀请链接",
          command="/invite", allowed_chats="仅群聊"),
        N("gm_act_cmd_invite", "action.invite_link", 380, 1840, "生成本群邀请链接",
          action="创建邀请链接", name="群邀请", save_as="invite_link"),
        N("gm_cmd_mute", "trigger.command", 60, 1980, "命令 · /mute 禁言",
          command="/mute", allowed_chats="仅群聊"),
        N("gm_act_mute", "action.member_manage", 380, 1980, "禁言 10 分钟",
          action="禁言", minutes="10", chat_id="", user_id="{{args}}"),
        N("gm_cmd_unmute", "trigger.command", 60, 2120, "命令 · /unmute 解除禁言",
          command="/unmute", allowed_chats="仅群聊"),
        N("gm_act_unmute", "action.member_manage", 380, 2120, "解除禁言",
          action="解除禁言", chat_id="", user_id="{{args}}"),
        N("gm_cmd_kick", "trigger.command", 60, 2260, "命令 · /kick 移出群聊",
          command="/kick", allowed_chats="仅群聊"),
        N("gm_act_kick", "action.member_manage", 380, 2260, "移出群聊",
          action="移出群聊", chat_id="", user_id="{{args}}"),
        N("gm_cmd_ban", "trigger.command", 60, 2400, "命令 · /ban 封禁",
          command="/ban", allowed_chats="仅群聊"),
        N("gm_act_ban", "action.member_manage", 380, 2400, "永久封禁",
          action="封禁", chat_id="", user_id="{{args}}"),
        N("gm_cmd_promote", "trigger.command", 60, 2540, "命令 · /promote 设为管理员",
          command="/promote", allowed_chats="仅群聊"),
        N("gm_act_promote", "action.member_manage", 380, 2540, "设为管理员",
          action="设为管理员", chat_id="", user_id="{{args}}"),
        N("gm_cmd_demote", "trigger.command", 60, 2680, "命令 · /demote 取消管理员",
          command="/demote", allowed_chats="仅群聊"),
        N("gm_act_demote", "action.member_manage", 380, 2680, "取消管理员",
          action="取消管理员", chat_id="", user_id="{{args}}"),
        # ---------------- 关键词过滤：广告词删消息 + 禁言 ----------------
        N("gm_ad", "trigger.message", 60, 2820, "消息 · 广告词过滤",
          mode="contains", keyword="加微信"),
        N("gm_ad_del", "action.delete_message", 380, 2820, "删除广告消息"),
        N("gm_ad_mute", "action.member_manage", 700, 2820, "禁言发广告者",
          action="禁言", minutes="60"),
    ]
    edges = [
        _edge("gm_start", "gm_start_reply"),
        _edge("gm_cmd", "gm_cmd_branch"),
        _edge("gm_cmd_branch", "gm_private_picker", "yes"),
        _edge("gm_cmd_branch", "gm_set_target_group", "no"),
        _edge("gm_set_target_group", "gm_panel"),
        _edge("gm_cb_sel", "gm_set_target_cb"),
        _edge("gm_cb_back", "gm_set_target_cb"),
        _edge("gm_set_target_cb", "gm_panel"),
        _edge("gm_cb_sel_back", "gm_sel_back_node"),
        _edge("gm_mychat", "gm_mychat_reply"),
        _edge("gm_newmember", "gm_welcome"),
        _edge("gm_joinreq", "gm_approve"),
        _edge("gm_left", "gm_left_reply"),
        _edge("gm_cb_info", "gm_act_info"),
        _edge("gm_cb_admins", "gm_act_admins"),
        _edge("gm_cb_invite", "gm_in_invite"),
        _edge("gm_in_invite", "gm_act_invite"),
        _edge("gm_cb_announce", "gm_in_announce"),
        _edge("gm_in_announce", "gm_act_announce"),
        _edge("gm_cb_send", "gm_in_send"),
        _edge("gm_in_send", "gm_act_send"),
        _edge("gm_cb_unpin", "gm_in_unpin"),
        _edge("gm_in_unpin", "gm_act_unpin"),
        _edge("gm_cb_announce_media", "gm_in_ann_media"),
        _edge("gm_in_ann_media", "gm_in_ann_caption"),
        _edge("gm_in_ann_caption", "gm_act_announce_media"),
        _edge("gm_cb_pin", "gm_in_pin"),
        _edge("gm_in_pin", "gm_act_pin"),
        _edge("gm_cb_topic", "gm_in_topic"),
        _edge("gm_in_topic", "gm_act_topic"),
        _edge("gm_cb_topicclose", "gm_in_topicclose"),
        _edge("gm_in_topicclose", "gm_act_topicclose"),
        _edge("gm_cb_muteall", "gm_act_muteall"),
        _edge("gm_cb_unmuteall", "gm_act_unmuteall"),
        _edge("gm_cb_setmenu", "gm_act_setmenu"),
        _edge("gm_cb_settitle", "gm_in_settitle"),
        _edge("gm_in_settitle", "gm_act_settitle"),
        _edge("gm_cb_setdesc", "gm_in_setdesc"),
        _edge("gm_in_setdesc", "gm_act_setdesc"),
        _edge("gm_cb_modmenu", "gm_act_modmenu"),
        _edge("gm_cb_mute", "gm_in_mute"),
        _edge("gm_in_mute", "gm_pm_mute"),
        _edge("gm_cb_unmute", "gm_in_unmute"),
        _edge("gm_in_unmute", "gm_pm_unmute"),
        _edge("gm_cb_kick", "gm_in_kick"),
        _edge("gm_in_kick", "gm_pm_kick"),
        _edge("gm_cb_ban", "gm_in_ban"),
        _edge("gm_in_ban", "gm_pm_ban"),
        _edge("gm_cb_promote", "gm_in_promote"),
        _edge("gm_in_promote", "gm_pm_promote"),
        _edge("gm_cb_demote", "gm_in_demote"),
        _edge("gm_in_demote", "gm_pm_demote"),
        _edge("gm_cb_unban", "gm_in_unban"),
        _edge("gm_in_unban", "gm_pm_unban"),
        _edge("gm_cb_purgemenu", "gm_in_purge"),
        _edge("gm_in_purge", "gm_pm_purge"),
        _edge("gm_pm_purge", "gm_pm_purge_done"),
        _edge("gm_cb_users", "gm_act_users"),
        _edge("gm_cmd_purge", "gm_act_purge"),
        _edge("gm_act_purge", "gm_purge_done"),
        _edge("gm_cmd_pin", "gm_act_cmd_pin"),
        _edge("gm_act_cmd_pin", "gm_pin_done"),
        _edge("gm_cmd_invite", "gm_act_cmd_invite"),
        _edge("gm_cmd_mute", "gm_act_mute"),
        _edge("gm_cmd_unmute", "gm_act_unmute"),
        _edge("gm_cmd_kick", "gm_act_kick"),
        _edge("gm_cmd_ban", "gm_act_ban"),
        _edge("gm_cmd_promote", "gm_act_promote"),
        _edge("gm_cmd_demote", "gm_act_demote"),
        _edge("gm_ad", "gm_ad_del"),
        _edge("gm_ad_del", "gm_ad_mute"),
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
            if ntype == "action.chat_picker" and not str(clean_p.get("template") or "").strip():
                clean_p["template"] = "{{title}}\n\n{{list}}\n\n{{tip}}"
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


def _clean_canvases(raw: Any, fallback_graph: Any = None) -> List[Dict[str, Any]]:
    """规范化同一 Bot 的多个画布 [{id, name, graph}]；为空时由 graph 生成默认主画布。"""
    items = _json_loads(raw, [])
    out: List[Dict[str, Any]] = []
    seen = set()
    if isinstance(items, list):
        for c in items[:MAX_CANVASES]:
            if not isinstance(c, dict):
                continue
            cid = str(c.get("id") or "").strip()[:40]
            if not cid or cid in seen:
                cid = uuid.uuid4().hex[:10]
            seen.add(cid)
            name = str(c.get("name") or "").strip()[:60] or ("画布 %d" % (len(out) + 1))
            out.append({"id": cid, "name": name, "graph": _clean_graph(c.get("graph"))})
    if not out:
        out.append({"id": "main", "name": "主画布", "graph": _clean_graph(fallback_graph)})
    return out


def _bot_canvases(bot: Dict[str, Any]) -> List[Dict[str, Any]]:
    """取 Bot 的全部画布；兼容只有 graph 的旧数据 / 直接构造的 bot 字典。"""
    raw = bot.get("canvases") if isinstance(bot, dict) else None
    if isinstance(raw, list) and raw:
        out: List[Dict[str, Any]] = []
        seen = set()
        for i, c in enumerate(raw[:MAX_CANVASES]):
            if not isinstance(c, dict):
                continue
            cid = str(c.get("id") or "").strip()[:40] or ("canvas%d" % (i + 1))
            if cid in seen:
                cid = uuid.uuid4().hex[:10]
            seen.add(cid)
            g = c.get("graph") if isinstance(c.get("graph"), dict) else {}
            out.append({"id": cid, "name": str(c.get("name") or "").strip()[:60] or ("画布 %d" % (i + 1)),
                        "graph": _clean_graph(g)})
        if out:
            return out
    fallback = bot.get("graph") if isinstance(bot, dict) else None
    return [{"id": "main", "name": "主画布", "graph": _clean_graph(fallback)}]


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


_LOTTERY_TPL_KEYS = (
    "title", "desc", "mode", "total", "count", "winners", "list", "range",
    "error", "join", "draw", "prizes", "reason", "status",
)


def _lottery_tpl_resolve(tpl: Any, ctx: Dict[str, Any]) -> str:
    """渲染抽奖模板里的上下文变量，但保留 {{title}} 等抽奖占位符。"""
    def _rep(m):
        key = m.group(1).strip()
        if key in _LOTTERY_TPL_KEYS:
            return m.group(0)
        if key.startswith("vars."):
            v = (ctx.get("vars") or {}).get(key[5:], "")
        else:
            v = ctx.get(key, "")
        if v is None:
            v = ""
        return v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
    return _VAR_RE.sub(_rep, str(tpl or ""))[:MAX_TEXT]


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
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S",
                "%Y-%m-%dT%H:%M", "%Y/%m/%d %H:%M", "%Y-%m-%d"):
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


def _lottery_prizes(raw: Any) -> List[Dict[str, Any]]:
    """解析奖项设置：支持列表 [{name,value,qty}] 或文本行「一等奖,100元,1」。"""
    items: List[Dict[str, Any]] = []
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            return []
        if s.startswith("["):
            try:
                raw = json.loads(s)
            except Exception:
                raw = None
        if isinstance(raw, str) or raw is None:
            parsed: List[Any] = []
            for line in re.split(r"[\r\n;；]+", s):
                line = line.strip().strip("-•*").strip()
                if not line:
                    continue
                cols = [x.strip() for x in re.split(r"[|｜\t,，、:：]+", line) if x.strip()]
                if not cols:
                    continue
                parsed.append({"name": cols[0],
                               "value": cols[1] if len(cols) > 1 else "",
                               "qty": cols[2] if len(cols) > 2 else 1})
            raw = parsed
    if isinstance(raw, dict):
        raw = [raw]
    if not isinstance(raw, list):
        return []
    for it in raw:
        if isinstance(it, dict):
            name = str(it.get("name") or it.get("title") or it.get("label") or "").strip()[:40]
            value = str(it.get("value") or it.get("worth") or "").strip()[:60]
            qraw: Any = it.get("qty", it.get("count", it.get("num", 1)))
        elif isinstance(it, (list, tuple)) and it:
            name = str(it[0] or "").strip()[:40]
            value = str(it[1] or "").strip()[:60] if len(it) > 1 else ""
            qraw = it[2] if len(it) > 2 else 1
        else:
            continue
        try:
            qty = int(float(qraw))
        except (TypeError, ValueError):
            qty = 1
        qty = max(1, min(qty, 100000))
        if not name and not value:
            continue
        items.append({"name": name or "奖品", "value": value, "qty": qty})
        if len(items) >= 20:
            break
    return items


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
    raw_prizes = p.get("prizes")
    if isinstance(raw_prizes, str):
        raw_prizes = render_vars(raw_prizes, ctx)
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
        "prizes": _lottery_prizes(raw_prizes),
        "template": _lottery_tpl_resolve(_tpl_by_mode(p, "template")[0], ctx),
        "parse_mode": _tpl_by_mode(p, "template")[1],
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
    prize_lines = []
    for pz in (cfg.get("prizes") or []):
        if not isinstance(pz, dict):
            continue
        try:
            pq = max(1, int(pz.get("qty") or 1))
        except (TypeError, ValueError):
            pq = 1
        pval = str(pz.get("value") or "").strip()
        pz_line = "🏅 " + str(pz.get("name") or "奖品") + " ×" + str(pq) + \
                  (("（价值 " + pval + "）") if pval else "")
        prize_lines.append(pz_line)
        parts.append(pz_line)
    entries = state.get("participants") or []
    parts.append("👥 当前报名：" + str(len(entries)) + " 人" +
                 (("（满 " + str(cfg.get("target_count")) + " 人）") if dt in ("满足人数开奖", "时间或人数先到") else ""))
    winners = []
    if status == "drawn":
        winners = state.get("winners") or []
        parts.append("🏆 开奖结果：" + ("、".join(winners) if winners else "无人参与，本次抽奖已结束"))
        if reason:
            parts.append("（" + reason + "）")
    tpl_lt = str(cfg.get("template") or "")
    if tpl_lt.strip():
        return _chat_info_apply_tpl(tpl_lt, {
            "title": str(cfg.get("title") or "🎉 抽奖活动"),
            "desc": str(cfg.get("desc") or ""),
            "mode": str(cfg.get("mode") or "随机抽取"),
            "total": str(len(entries)),
            "count": str(cfg.get("count", 1)),
            "winners": "、".join(winners),
            "list": "\n".join("• " + str(w) for w in winners),
            "prizes": "\n".join(prize_lines),
            "join": join_txt,
            "draw": draw_txt,
            "reason": str(reason or ""),
            "status": str(status or "open"),
            "range": str(cfg.get("range") or "1-100"),
            "error": "",
        })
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
        "prizes": cfg.get("prizes") or [],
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
            _pl_payload = {"chat_id": row.get("chat_id") or "", "text": text}
            if str(cfg.get("template") or "").strip() and cfg.get("parse_mode"):
                _pl_payload["parse_mode"] = cfg.get("parse_mode")
            call_api(token, "sendMessage", _pl_payload, api_base, proxy)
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
                "parse_mode": (cfg.get("parse_mode") if str(cfg.get("template") or "").strip() else ""),
                "lottery": _lottery_card(cfg, state, status, reason, nid)}

    def _done(nts, tip="", alert=False):
        """构造自接管结果，附带 Telegram 按钮点击后的成功/失败提示。"""
        return {"ok": True, "matched": True, "steps": steps,
                "replies": [n["text"] for n in nts],
                "cards": [{"text": n["text"], "kind": n["kind"], "markup": {},
                           "parse_mode": n.get("parse_mode", ""),
                           "lottery": n["lottery"], "node_id": nid} for n in nts],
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
                            _origin_payload = {"chat_id": origin, "text": _result_txt}
                            if str(cfg.get("template") or "").strip() and cfg.get("parse_mode"):
                                _origin_payload["parse_mode"] = cfg.get("parse_mode")
                            call_api(token, "sendMessage", _origin_payload, api_base, proxy)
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
                    "parse_mode": (cfg.get("parse_mode") if str(cfg.get("template") or "").strip() else ""),
                    "markup": kb, "lottery": card})
    _admin_note = ""
    if cfg.get("admin_only_draw") and not dry_run and token:
        _admin_kb = _lottery_markup(cfg, nid, admin=True, origin_chat=chat_id)
        _admin_txt = "🔧 抽奖管理卡（仅管理员可见）\n" + txt
        _admin_ids = ctx_admins(bot)
        for _aid in _admin_ids:
            try:
                _adm_payload = {"chat_id": _aid, "text": _admin_txt,
                                "reply_markup": _admin_kb}
                if str(cfg.get("template") or "").strip() and cfg.get("parse_mode"):
                    _adm_payload["parse_mode"] = cfg.get("parse_mode")
                _adm_res = call_api(token, "sendMessage", _adm_payload, api_base, proxy)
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
                  "markup": n.get("markup", {}), "parse_mode": n.get("parse_mode", ""),
                  "lottery": n.get("lottery")}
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
                for _cv in _bot_canvases(bot):
                    for _n in (_cv.get("graph") or {}).get("nodes", []):
                        if _n["id"] == nid:
                            pnode_cfg = _n.get("params") or {}
                            break
                    if pnode_cfg:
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
    ("not a forum", "该群未开启「话题」功能：请在群设置中开启「话题」，再让机器人管理话题"),
    ("chat not modified", "设置未发生变化（内容与当前一致，或群未开启对应功能）"),
    ("not enough rights", "机器人权限不足：请把机器人设为管理员并授予对应操作权限（如管理话题 / 删除消息 / 封禁用户 / 置顶消息）"),
    ("chat_admin_required", "需要群管理员权限：请把机器人设为群管理员"),
    ("user not found", "找不到该用户，请核对用户 ID"),
    ("user_admin_invalid", "不能对群主或管理员执行该操作"),
    ("can't remove chat owner", "不能对群主执行该操作"),
    ("can't restrict self", "不能对机器人自己执行该操作"),
    ("message to delete not found", "找不到要删除的消息（可能已被删除或 ID 有误）"),
    ("message can't be deleted", "无法删除该消息（请确认机器人有删除消息权限）"),
    ("message_id_invalid", "消息 ID 无效，请核对后重试"),
    ("message to edit not found", "找不到要编辑的消息"),
    ("topic_not_modified", "话题内容未发生变化"),
    ("topic_deleted", "话题已删除"),
    ("topic_closed", "话题已关闭"),
    ("chat_write_forbidden", "群内禁止发言或机器人没有发言权限"),
    ("chat_send_media_messages", "群内禁止发送媒体或机器人没有发送媒体权限"),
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


_MENU_SCOPE_OPTIONS = [
    {"label": "所有聊天", "key": "", "desc": "所有私聊、群聊与频道的默认菜单"},
    {"label": "仅私聊", "key": "all_private_chats", "desc": "仅在私聊窗口显示（Telegram scope：all_private_chats）"},
    {"label": "仅群聊", "key": "all_group_chats", "desc": "仅在群组 / 超级群显示（Telegram scope：all_group_chats）"},
    {"label": "仅群管理员", "key": "all_chat_administrators", "desc": "仅在群组 / 频道的管理员身份下显示（Telegram scope：all_chat_administrators）"},
]
_MENU_SCOPES = {
    "": "", "所有聊天": "", "默认": "", "default": "",
    "仅私聊": "all_private_chats", "all_private_chats": "all_private_chats",
    "仅群聊": "all_group_chats", "all_group_chats": "all_group_chats",
    "仅群管理员": "all_chat_administrators", "all_chat_administrators": "all_chat_administrators",
}
_MENU_SCOPE_LABELS = {o["key"]: o["label"] for o in _MENU_SCOPE_OPTIONS}


def menu_scope_key(scope: Any) -> str:
    """把中文范围 / scope 类型规范成 Telegram scope type（"" = 默认所有聊天）。"""
    return _MENU_SCOPES.get(str(scope or "").strip(), "")


def menu_scope_label(scope: Any) -> str:
    """把中文范围 / scope 类型规范成中文展示名。"""
    return _MENU_SCOPE_LABELS.get(menu_scope_key(scope), "所有聊天")


def menu_scope_options() -> List[Dict[str, str]]:
    return [dict(o) for o in _MENU_SCOPE_OPTIONS]


_MENU_ADMIN_TRUE = {"是", "管理员", "仅管理员", "管理员可用", "仅管理员使用", "管理员专用",
                    "admin", "admin_only", "true", "yes", "1", "y"}
_MENU_ADMIN_FALSE = {"否", "普通", "普通用户", "普通人", "所有人", "非管理员", "所有人可用",
                     "no", "false", "0", "n"}


def _menu_admin_flag(v: Any) -> Optional[bool]:
    s = str(v or "").strip().lower()
    if s in _MENU_ADMIN_TRUE:
        return True
    if s in _MENU_ADMIN_FALSE:
        return False
    return None


def _parse_bot_commands(raw: Any) -> List[Dict[str, Any]]:
    """解析「菜单设置」卡片的命令列表。

    推荐一行一个命令（逗号分隔，支持中英文逗号）：
        /命令,说明,作用范围,是否管理员
    例：/ban,封禁用户,仅群聊,是
    · 作用范围：所有聊天 / 仅私聊 / 仅群聊 / 仅群管理员（留空跟随卡片「生效范围」）
    · 是否管理员：是 / 否（管理员使用标记）；从右向左识别，可只写其中部分字段
    同时兼容旧写法「/命令 说明」「/命令:说明」「/命令|说明」。
    自动去掉前导 /、统一小写、过滤非法字符，并遵循 Telegram 限制
    （命令 1-32 位 [a-z0-9_]、说明 ≤256 字符、最多 100 条）。
    """
    out: List[Dict[str, Any]] = []
    seen = set()
    for raw_line in str(raw or "").replace("\r", "").split("\n"):
        line = raw_line.strip()
        if not line or line.startswith("#") or line.startswith("//"):
            continue
        cmd, desc, scope, admin_only = "", "", "", False
        if "," in line or "，" in line:
            parts = [x.strip() for x in re.split(r"[,，]", line)]
            m0 = re.fullmatch(r"/?([A-Za-z0-9_\-]+)", parts[0] or "")
            if not m0:
                continue
            cmd = m0.group(1)
            rest = parts[1:]
            if len(rest) >= 2 and rest[-1] and _menu_admin_flag(rest[-1]) is not None:
                admin_only = bool(_menu_admin_flag(rest[-1]))
                rest = rest[:-1]
            if len(rest) >= 2 and rest[-1] and rest[-1] in _MENU_SCOPES:
                scope = menu_scope_label(rest[-1])
                rest = rest[:-1]
            if len(rest) >= 1:
                desc = "、".join([x for x in rest if x != ""])
        else:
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
        out.append({"command": cmd, "description": desc[:256],
                    "scope": scope,
                    "scope_key": menu_scope_key(scope) if scope else "",
                    "admin_only": bool(admin_only)})
        if len(out) >= 100:
            break
    return out


def _tg_bot_commands(cmds: Any) -> List[Dict[str, str]]:
    """剥离作用范围 / 管理员等扩展字段，只保留 Telegram setMyCommands 接受的 command / description。"""
    out: List[Dict[str, str]] = []
    for c in (cmds or []):
        if not isinstance(c, dict):
            continue
        name = str(c.get("command") or "").strip().lower()[:32]
        if not name:
            continue
        out.append({"command": name, "description": str(c.get("description") or "")[:256]})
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
        card_scope_raw = str(p.get("scope") or "").strip()
        for c in cmds:
            # 命令行自带作用范围时优先于卡片「生效范围」
            eff_raw = str(c.get("scope") or "").strip() or card_scope_raw
            key = menu_scope_key(eff_raw)
            if key not in by_scope:
                by_scope[key] = {"scope": menu_scope_label(eff_raw), "scope_key": key,
                                 "commands": [], "seen": set()}
                order.append(key)
            bucket = by_scope[key]
            if c["command"] in bucket["seen"]:
                continue
            bucket["seen"].add(c["command"])
            cc = dict(c)
            cc["scope_key"] = key
            bucket["commands"].append(cc)
    return [{"scope": by_scope[k]["scope"], "scope_key": by_scope[k]["scope_key"],
             "commands": by_scope[k]["commands"],
             "count": len(by_scope[k]["commands"])} for k in order]


def collect_canvas_menus(canvases: Any) -> List[Dict[str, Any]]:
    """合并同一 Bot 全部画布里的「菜单设置」卡片（按范围合并去重）。"""
    nodes: List[Dict[str, Any]] = []
    if isinstance(canvases, dict):
        canvases = [{"graph": canvases}]
    if isinstance(canvases, list):
        for c in canvases:
            g = c.get("graph") if isinstance(c, dict) else None
            if isinstance(g, dict) and isinstance(g.get("nodes"), list):
                nodes.extend(g["nodes"])
    return collect_bot_menus({"nodes": nodes})


def _menu_command_rules(canvases: Any) -> Dict[str, List[Dict[str, Any]]]:
    """汇总菜单设置卡片中每个命令的权限规则：作用范围 / 是否管理员。"""
    rules: Dict[str, List[Dict[str, Any]]] = {}
    if isinstance(canvases, dict):
        canvases = [{"graph": canvases}]
    if not isinstance(canvases, list):
        return rules
    for c in canvases:
        g = c.get("graph") if isinstance(c, dict) else None
        nodes = g.get("nodes") if isinstance(g, dict) else None
        for n in (nodes or []):
            if not isinstance(n, dict) or n.get("type") != "action.setmenu":
                continue
            p = n.get("params") or {}
            card_scope = str(p.get("scope") or "").strip()
            for cmd in _parse_bot_commands(p.get("commands")):
                eff_scope = str(cmd.get("scope") or "").strip() or card_scope
                rules.setdefault("/" + cmd["command"], []).append({
                    "scope": menu_scope_label(eff_scope),
                    "scope_key": menu_scope_key(eff_scope),
                    "admin_only": bool(cmd.get("admin_only")),
                })
    return rules


def _menu_event_admin(event: Dict[str, Any], ctx: Dict[str, Any]) -> bool:
    """判断事件发送者是否为本 Bot 管理员（全局管理员 / 用户管理卡片登记的管理员）。"""
    admins = _effective_admins({}, ctx)
    _bid = str(ctx.get("bot_id") or "")
    if _bid:
        try:
            admins |= set(str(x["user_id"]) for x in list_bot_admins(_bid))
        except Exception:
            pass
    uid = str(event.get("user_id") or "")
    return bool(admins) and uid in admins


def _menu_rule_denied(rules: Dict[str, List[Dict[str, Any]]], event: Dict[str, Any],
                      ctx: Dict[str, Any], command: Any) -> str:
    """按「菜单设置」命令行里的作用范围 / 是否管理员校验事件权限。
    返回拒绝原因；空字符串表示放行。同命令多条规则时任一规则放行即可。"""
    cmd = str(command or "").strip().lower()
    if cmd and not cmd.startswith("/"):
        cmd = "/" + cmd
    entries = rules.get(cmd) or []
    if not entries:
        return ""
    if str(event.get("source") or "") in ("test", "sim"):
        return ""  # 模拟区 / 测试入口按设计者身份放行（与触发器使用权限一致）
    ct = str(event.get("chat_type") or "").strip().lower()
    reasons: List[str] = []
    for r in entries:
        why = ""
        sc = str(r.get("scope_key") or "")
        if sc == "all_private_chats" and ct != "private":
            why = "该命令仅限私聊使用（当前为群聊）"
        elif sc == "all_group_chats" and ct in ("", "private"):
            why = "该命令仅在群聊 / 频道中可用（当前为私聊）"
        elif sc == "all_chat_administrators":
            if ct in ("", "private"):
                why = "该命令仅在群聊管理员中可用（当前为私聊）"
            elif not _menu_event_admin(event, ctx):
                why = "该命令仅群管理员可用"
        if not why and r.get("admin_only") and not _menu_event_admin(event, ctx):
            why = "该命令仅管理员可用"
        if not why:
            return ""
        reasons.append(why)
    return reasons[0] if reasons else ""


def register_menu(bot: Dict[str, Any], commands_raw: Any, scope: str = "") -> Dict[str, Any]:
    """把「菜单设置」卡片的命令列表注册为 Telegram 底部菜单（setMyCommands）。"""
    cmds = _parse_bot_commands(commands_raw) if not isinstance(commands_raw, list) else commands_raw
    if not cmds:
        return {"ok": False, "error": "命令列表为空，请按「/命令,说明,作用范围,是否管理员」格式填写，每行一条"}
    payload: Dict[str, Any] = {"commands": _tg_bot_commands(cmds)}
    scope_raw = str(scope or "").strip()
    sc = menu_scope_key(scope_raw)
    if sc:
        payload["scope"] = {"type": sc}
    res = call_api(bot.get("token", ""), "setMyCommands", payload,
                   bot.get("api_base") or "https://api.telegram.org", bot.get("proxy") or "")
    if not res.get("ok"):
        return {"ok": False, "commands": cmds, "scope": menu_scope_label(scope_raw),
                "scope_key": sc, "error": res.get("error") or "设置命令菜单失败"}
    return {"ok": True, "commands": cmds, "count": len(cmds),
            "scope": menu_scope_label(scope_raw), "scope_key": sc}


def delete_menu(bot: Dict[str, Any], scope: Any = "") -> Dict[str, Any]:
    """清除指定生效范围的底部命令菜单（deleteMyCommands；scope 为空 = 默认所有聊天）。"""
    scope_raw = str(scope or "").strip()
    sc = menu_scope_key(scope_raw)
    payload: Dict[str, Any] = {}
    if sc:
        payload["scope"] = {"type": sc}
    res = call_api(bot.get("token", ""), "deleteMyCommands", payload,
                   bot.get("api_base") or "https://api.telegram.org", bot.get("proxy") or "")
    if not res.get("ok"):
        return {"ok": False, "scope": menu_scope_label(scope_raw), "scope_key": sc,
                "error": res.get("error") or "清除命令菜单失败"}
    return {"ok": True, "scope": menu_scope_label(scope_raw), "scope_key": sc}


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
    menus = collect_canvas_menus(bot.get("canvases") or bot.get("graph"))
    if not menus:
        return {"ok": True, "registered": 0, "menus": [], "scopes": []}
    raw = "|".join([bot.get("token", ""), bot.get("api_base", ""), bot.get("proxy", "")] + [
        m.get("scope_key", "") + ":" + ",".join(c["command"] + "=" + c["description"] for c in m["commands"])
        for m in menus])
    sig = hashlib.sha1(raw.encode("utf-8", "replace")).hexdigest()
    with _MENU_LOCK:
        if _MENU_SIG.get(bot_id) == sig:
            return {"ok": True, "registered": 0, "cached": True, "menus": menus}
    if not secret.decrypt(bot.get("token", "")):
        return {"ok": False, "reason": "未配置 Bot Token，已生成模拟窗口菜单，连接后自动注册",
                "registered": 0, "menus": menus,
                "scopes": [{"scope": m.get("scope", ""), "scope_key": m.get("scope_key", ""),
                            "count": len(m["commands"]), "ok": False, "error": "未配置 Bot Token"}
                           for m in menus]}
    ok_cnt, errors, scopes = 0, [], []
    for m in menus:
        res = register_menu(bot, m["commands"], m.get("scope") or "")
        item: Dict[str, Any] = {"scope": m.get("scope", ""), "scope_key": m.get("scope_key", ""),
                                "count": len(m["commands"]), "ok": bool(res.get("ok"))}
        if res.get("ok"):
            ok_cnt += res.get("count") or len(m["commands"])
        else:
            err = res.get("error") or "setMyCommands 失败"
            errors.append(err)
            item["error"] = err
        scopes.append(item)
    if errors:
        return {"ok": False, "reason": "；".join(errors), "registered": ok_cnt,
                "menus": menus, "scopes": scopes}
    with _MENU_LOCK:
        _MENU_SIG[bot_id] = sig
    return {"ok": True, "registered": ok_cnt, "menus": menus, "scopes": scopes}


def sync_all_menus(bot_id: str) -> Dict[str, Any]:
    """强制把全部范围的菜单重新注册到 Telegram（忽略签名缓存）。"""
    with _MENU_LOCK:
        _MENU_SIG.pop(bot_id, None)
    return auto_register_menus(bot_id)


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

def bot_self_id(bot: Any) -> str:
    """机器人自身的 Telegram 数字 ID（Token 格式为 <bot_user_id>:<密钥>）。"""
    if not isinstance(bot, dict):
        return ""
    sid = str(bot.get("self_user_id") or "").strip()
    if sid.isdigit():
        return sid
    try:
        raw = secret.decrypt(str(bot.get("token") or "").strip())
        prefix = raw.split(":", 1)[0].strip()
        return prefix if prefix.isdigit() else ""
    except Exception:
        return ""


def _row_to_dict(row, include_token: bool = False) -> Dict[str, Any]:
    d = dict(row)
    graph = _clean_graph(d.get("graph"))
    canvases = _clean_canvases(d.get("canvases"), graph)
    d["canvases"] = canvases
    # graph 列始终保留主画布，兼容旧逻辑 / 导出 / 独立运行包
    graph = canvases[0]["graph"]
    d["graph"] = graph
    raw_token = d.get("token") or ""
    plain_token = secret.decrypt(raw_token)
    d["token"] = raw_token if include_token else secret.mask(plain_token)
    d["has_token"] = bool(raw_token)
    _self_prefix = plain_token.split(":", 1)[0].strip()
    d["self_user_id"] = _self_prefix if _self_prefix.isdigit() else ""
    d["enabled"] = bool(d.get("enabled"))
    for key in ("msg_count", "fail_count", "enabled_at", "update_offset", "created_at", "updated_at", "last_run_at"):
        try:
            d[key] = float(d.get(key) or 0)
        except (ValueError, TypeError):
            d[key] = 0.0
    d["bot_type_name"] = next((t["name"] for t in BOT_TYPES if t["id"] == d.get("bot_type")), "自定义流程")
    d["avatar"] = str(d.get("avatar") or "").strip()
    # 自动菜单：无需连线，前端/接口可直接读取节点图中已配置的底部菜单
    d["menus"] = collect_canvas_menus(canvases)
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
    if data.get("canvases") is not None:
        canvases = _clean_canvases(
            data.get("canvases"),
            data.get("graph") if data.get("graph") is not None else template_graph(btype))
    elif data.get("graph") is not None:
        canvases = _clean_canvases(None, data.get("graph"))
    else:
        canvases = _clean_canvases(None, template_graph(btype))
    graph = canvases[0]["graph"]
    with store_db.store_tx() as conn:
        conn.execute(
            """INSERT INTO tgbot_bots
               (id, name, bot_type, token, api_base, proxy, description, enabled, graph, canvases,
                update_offset, status, last_error, msg_count, avatar, created_at, updated_at, last_run_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (bid, name, btype, token,
             str(data.get("api_base") or "https://api.telegram.org").strip()[:300],
             str(data.get("proxy") or "").strip()[:300],
             str(data.get("description") or "").strip()[:500],
             1 if data.get("enabled") else 0,
             json.dumps(graph, ensure_ascii=False),
             json.dumps(canvases, ensure_ascii=False), 0, "", "", 0,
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
    old_canvases = _bot_canvases(old)
    if "canvases" in data and data.get("canvases") is not None:
        canvases = _clean_canvases(
            data.get("canvases"),
            data.get("graph") if data.get("graph") is not None else old.get("graph"))
    elif "graph" in data:
        # 旧客户端只传 graph：更新主画布，其余画布保持不变
        canvases = [dict(c) for c in old_canvases]
        canvases[0] = dict(canvases[0], graph=_clean_graph(data["graph"]))
    else:
        canvases = old_canvases
    graph = canvases[0]["graph"]
    with store_db.store_tx() as conn:
        conn.execute(
            """UPDATE tgbot_bots SET name=?, bot_type=?, token=?, api_base=?, proxy=?,
               description=?, graph=?, canvases=?, avatar=?, updated_at=? WHERE id=?""",
            (name, btype, token,
             str(data.get("api_base", old["api_base"]) or "").strip()[:300],
             str(data.get("proxy", old["proxy"]) or "").strip()[:300],
             str(data.get("description", old["description"]) or "").strip()[:500],
             json.dumps(graph, ensure_ascii=False),
             json.dumps(canvases, ensure_ascii=False),
             str(data.get("avatar", old.get("avatar", "")) or "").strip()[:600],
             time.time(), bot_id))
    sync_workers()
    schedule_auto_register_menus(bot_id)
    return get_bot(bot_id)


def update_menu_node(bot_id: str, node_id: str, commands: Any = None,
                     scope: Any = None) -> Optional[Dict[str, Any]]:
    """后台网页修改「菜单设置」卡片的命令与生效范围（写回画布并触发菜单同步）。"""
    bot = get_bot(bot_id, include_token=True)
    if not bot:
        return None
    canvases = _bot_canvases(bot)
    node = None
    for c in canvases:
        for n in c["graph"].get("nodes") or []:
            if str(n.get("id") or "") == str(node_id or "") and n.get("type") == "action.setmenu":
                node = n
                break
        if node is not None:
            break
    if node is None:
        return None
    p = node.setdefault("params", {})
    old_scope = str(p.get("scope") or "")
    if commands is not None:
        raw = str(commands)
        if not _parse_bot_commands(raw):
            return {"ok": False, "error": "命令列表为空，请按「/命令,说明,作用范围,是否管理员」格式填写，每行一条"}
        p["commands"] = raw[:4000]
    if scope is not None:
        p["scope"] = menu_scope_label(scope)
    new_scope = str(p.get("scope") or "")
    updated = update_bot(bot_id, {"canvases": canvases})
    if not updated:
        return {"ok": False, "error": "保存菜单设置失败"}
    # 范围变化后，旧范围若已没有任何卡片使用，清掉 Telegram 上旧范围的菜单
    cleanup_error = ""
    old_key, new_key = menu_scope_key(old_scope), menu_scope_key(new_scope)
    if old_key != new_key:
        try:
            remain = collect_canvas_menus(updated.get("canvases") or [])
            if not any(menu_scope_key(m.get("scope")) == old_key for m in remain) and \
                    secret.decrypt(bot.get("token", "")):
                dl = delete_menu(bot, old_scope)
                if not dl.get("ok"):
                    cleanup_error = dl.get("error") or ""
        except Exception as e:
            _log.warning("清理旧范围命令菜单失败（bot=%s）：%s", bot_id, e)
    return {"ok": True, "node_id": str(node_id),
            "scope": menu_scope_label(new_scope), "scope_key": new_key,
            "commands": _parse_bot_commands(p.get("commands")),
            "cleanup_error": cleanup_error}


def add_menu_node(bot_id: str, commands: Any, scope: Any = "",
                  label: Any = "") -> Optional[Dict[str, Any]]:
    """在 Bot 主画布新增一张「菜单设置」卡片（后台网页配置私聊 / 群聊 / 管理员菜单）。"""
    bot = get_bot(bot_id, include_token=True)
    if not bot:
        return None
    raw = str(commands or "")
    cmds = _parse_bot_commands(raw)
    if not cmds:
        return {"ok": False, "error": "命令列表为空，请按「/命令,说明,作用范围,是否管理员」格式填写，每行一条"}
    canvases = _bot_canvases(bot)
    graph = canvases[0]["graph"]
    nodes = graph.setdefault("nodes", [])
    if len(nodes) >= MAX_NODES:
        return {"ok": False, "error": "主画布节点已达上限（%d 个）" % MAX_NODES}
    scope_label = menu_scope_label(scope)
    label_s = str(label or "").strip()[:60] or ("菜单设置 · " + scope_label)
    try:
        y = max([float(x.get("y") or 0) for x in nodes if isinstance(x, dict)] or [40.0]) + 180.0
    except (ValueError, TypeError):
        y = 220.0
    nid = "menu_" + uuid.uuid4().hex[:8]
    nodes.append({"id": nid, "type": "action.setmenu", "x": 60.0, "y": round(y, 1),
                  "label": label_s,
                  "params": {"commands": raw[:4000], "scope": scope_label}})
    updated = update_bot(bot_id, {"canvases": canvases})
    if not updated:
        return {"ok": False, "error": "新增菜单卡片失败"}
    return {"ok": True, "node_id": nid, "label": label_s,
            "scope": scope_label, "scope_key": menu_scope_key(scope), "commands": cmds}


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
                       "graph": src["graph"], "canvases": src.get("canvases") or []})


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


def add_log(bot_id: str, direction: str, text: str = "", chat_id: str = "", detail: str = "",
            media_type: str = "", file_id: str = "", thumb_file_id: str = "",
            file_name: str = "", media_group_id: str = "", message_id: str = "",
            media_url: str = "", chat_type: str = "", chat_title: str = "",
            user_id: str = "", user_name: str = "", username: str = "",
            forward_from: str = "", buttons: str = "", callback_data: str = "") -> str:
    """写一条消息 / 运行日志，成功返回新记录 ID（失败返回空串）。"""
    new_id = uuid.uuid4().hex[:12]
    try:
        _ensure_bot_data(bot_id)
        with _bot_tx(bot_id) as conn:
            conn.execute(
                """INSERT INTO tgbot_logs (id, bot_id, bot_name, direction, chat_id, text, detail,
                   media_type, file_id, thumb_file_id, file_name, media_group_id, message_id,
                   media_url, chat_type, chat_title, user_id, user_name, username,
                   forward_from, buttons, callback_data, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (new_id, bot_id, "", str(direction)[:20], str(chat_id)[:80],
                 str(text)[:MAX_TEXT], str(detail)[:2000],
                 str(media_type or "")[:30], str(file_id or "")[:2000],
                 str(thumb_file_id or "")[:2000], str(file_name or "")[:160],
                 str(media_group_id or "")[:80], str(message_id or "")[:80],
                 str(media_url or "")[:8000], str(chat_type or "")[:20],
                 str(chat_title or "")[:200], str(user_id or "")[:80], str(user_name or "")[:120],
                 str(username or "")[:80], str(forward_from or "")[:160],
                 str(buttons or "")[:8000], str(callback_data or "")[:200],
                 time.time()))
            # MySQL 不支持 DELETE ... WHERE id NOT IN (SELECT ... LIMIT ...)，
            # 先查再删在 SQLite / MySQL 下均兼容
            old = conn.execute(
                "SELECT id FROM tgbot_logs WHERE bot_id=? ORDER BY created_at DESC LIMIT ? OFFSET ?",
                (bot_id, 1000, LOG_KEEP)).fetchall()
            for r in old:
                conn.execute("DELETE FROM tgbot_logs WHERE id=?", (r[0],))
        return new_id
    except Exception as e:
        _log.warning("TG Bot 写日志失败：%s", e)
        return ""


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


# ---------------- 群组 / 频道消息记录（后台群管理：批量删除消息页） ----------------
_GROUP_MSG_TYPES = ("message", "edited_message", "channel_post", "edited_channel_post")
_GROUP_MEDIA_LABELS = {"photo": "图片", "video": "视频", "document": "文件",
                       "audio": "音频", "voice": "语音", "sticker": "表情"}


def record_group_message(bot_id: str, ev: Dict[str, Any]) -> bool:
    """记录机器人所在群组 / 频道收到的用户消息（供后台分页查看并选择批量删除）。
    仅记录真实 Telegram 群 / 频道消息；编辑消息按 (chat_id, message_id) 更新内容。"""
    if not bot_id or not isinstance(ev, dict):
        return False
    et = str(ev.get("type") or "")
    chat_type = str(ev.get("chat_type") or "")
    if et not in _GROUP_MSG_TYPES or chat_type not in ("group", "supergroup", "channel"):
        return False
    chat_id = str(ev.get("chat_id") or "").strip()[:80]
    mid = str(ev.get("message_id") or "").strip()[:80]
    if not chat_id or not mid:
        return False
    text = str(ev.get("text") or ev.get("caption") or "").strip()
    media_type = str(ev.get("media_type") or "").strip()[:30]
    if not text and media_type:
        text = "[" + _GROUP_MEDIA_LABELS.get(media_type, media_type) + "]"
    uid = str(ev.get("user_id") or "").strip()[:80]
    fname = str(ev.get("first_name") or "").strip()[:80]
    uname = str(ev.get("username") or "").strip()[:80]
    file_id = str(ev.get("file_id") or "").strip()
    thumb_fid = str(ev.get("thumb_file_id") or "").strip()
    file_name = str(ev.get("file_name") or "").strip()[:160]
    forward_from = str(ev.get("forward_from") or "").strip()[:120]
    media_group_id = str(ev.get("media_group_id") or "").strip()[:80]
    is_bot_flag = 1 if (ev.get("is_bot") is True or str(ev.get("is_bot") or "") in ("1", "true", "True")) else 0
    try:
        _ensure_bot_data(bot_id)
        with _bot_tx(bot_id) as conn:
            old = conn.execute(
                "SELECT id FROM tgbot_group_messages WHERE bot_id=? AND chat_id=? AND message_id=?",
                (bot_id, chat_id, mid)).fetchone()
            if old:
                conn.execute(
                    "UPDATE tgbot_group_messages SET user_id=?, first_name=?, username=?, "
                    "text=?, media_type=?, file_id=?, thumb_file_id=?, file_name=?, "
                    "forward_from=?, media_group_id=COALESCE(NULLIF(?, ''), media_group_id), "
                    "is_bot=? WHERE id=?",
                    (uid, fname, uname, text[:MAX_TEXT], media_type, file_id, thumb_fid,
                     file_name, forward_from, media_group_id, is_bot_flag, old[0]))
            else:
                conn.execute(
                    "INSERT INTO tgbot_group_messages (bot_id, chat_id, message_id, user_id, "
                    "first_name, username, text, media_type, file_id, thumb_file_id, file_name, "
                    "forward_from, media_group_id, is_bot, created_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (bot_id, chat_id, mid, uid, fname, uname, text[:MAX_TEXT], media_type,
                     file_id, thumb_fid, file_name, forward_from, media_group_id, is_bot_flag,
                     time.time()))
        return True
    except Exception as e:
        _log.warning("TG Bot 群消息记录失败：%s", e)
        return False


def mark_group_messages_deleted(bot_id: str, chat_id: str, message_ids: Any) -> int:
    """后台批量删除 Telegram 消息成功后，对本地群消息记录做软删除（deleted=1）。
    记录保留在库中但不计入列表；返回本次标记的记录数。"""
    if not bot_id or not chat_id:
        return 0
    raw = message_ids if isinstance(message_ids, (list, tuple, set)) else [message_ids]
    ids: List[str] = []
    for x in raw:
        s = str(x or "").strip()[:80]
        if s and s not in ids:
            ids.append(s)
    if not ids:
        return 0
    try:
        _ensure_bot_data(bot_id)
        with _bot_tx(bot_id) as conn:
            marks = ",".join("?" for _ in ids)
            cur = conn.execute(
                "UPDATE tgbot_group_messages SET deleted=1 WHERE bot_id=? AND chat_id=? "
                "AND COALESCE(deleted,0)=0 AND message_id IN (" + marks + ")",
                [bot_id, str(chat_id).strip()] + ids)
            return int(cur.rowcount or 0)
    except Exception as e:
        _log.warning("标记群消息已删除失败：%s", e)
        return 0


def list_group_messages(bot_id: str, chat_id: str, limit: int = 10,
                        offset: int = 0) -> Dict[str, Any]:
    """分页读取某群组 / 频道的用户消息记录（按时间倒序，最新在前）。
    同一相册（media_group_id）的多条消息合并为一个条目返回（items 内按消息顺序列出），
    分页单位同样是「组合后的条目」。"""
    cid = str(chat_id or "").strip()
    try:
        limit = max(1, min(int(limit or 10), 100))
    except Exception:
        limit = 10
    try:
        offset = max(0, int(offset or 0))
    except Exception:
        offset = 0
    if not bot_id or not cid:
        return {"items": [], "total": 0, "limit": limit, "offset": offset}
    try:
        _ensure_bot_data(bot_id)
        conn = _bot_conn(bot_id)
        try:
            gkey = ("CASE WHEN COALESCE(media_group_id,'')<>'' "
                    "THEN 'g:'||media_group_id ELSE 'm:'||message_id END")
            total = int(conn.execute(
                "SELECT COUNT(*) FROM (SELECT 1 FROM tgbot_group_messages "
                "WHERE bot_id=? AND chat_id=? AND COALESCE(deleted,0)=0 GROUP BY " + gkey + ")",
                (bot_id, cid)).fetchone()[0])
            keys = conn.execute(
                "SELECT " + gkey + " AS gkey, MAX(created_at) AS mx_time, MAX(id) AS mx_id "
                "FROM tgbot_group_messages WHERE bot_id=? AND chat_id=? "
                "AND COALESCE(deleted,0)=0 GROUP BY gkey "
                "ORDER BY mx_time DESC, mx_id DESC LIMIT ? OFFSET ?",
                (bot_id, cid, limit, offset)).fetchall()
            sel_cols = ("message_id, user_id, first_name, username, text, media_type, created_at, "
                        "file_id, thumb_file_id, forward_from, media_group_id, is_bot")
            grouped_rows = []
            for k in keys:
                gk = str(k[0] or "")
                if gk.startswith("g:"):
                    rows = conn.execute(
                        "SELECT " + sel_cols + " FROM tgbot_group_messages "
                        "WHERE bot_id=? AND chat_id=? AND media_group_id=? "
                        "AND COALESCE(deleted,0)=0 "
                        "ORDER BY CAST(message_id AS INTEGER) ASC, id ASC",
                        (bot_id, cid, gk[2:])).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT " + sel_cols + " FROM tgbot_group_messages "
                        "WHERE bot_id=? AND chat_id=? AND message_id=? "
                        "AND COALESCE(deleted,0)=0 ORDER BY id ASC",
                        (bot_id, cid, gk[2:])).fetchall()
                grouped_rows.append((gk, rows))
        finally:
            conn.close()
        placeholder_re = re.compile(r"^\[(图片|视频|文件|音频|语音|表情)\]$")

        def _row_item(r) -> Dict[str, Any]:
            mtype = str(r[5] or "")
            has_full = bool(str(r[7] or ""))
            return {
                "message_id": str(r[0] or ""), "user_id": str(r[1] or ""),
                "first_name": str(r[2] or ""), "username": str(r[3] or ""),
                "text": str(r[4] or ""), "media_type": mtype,
                "created_at": float(r[6] or 0),
                "has_full": has_full,
                "has_thumb": bool(str(r[8] or "")) or (mtype in ("photo", "sticker") and has_full),
                "forward_from": str(r[9] or ""),
                "media_group_id": str(r[10] or ""),
                "is_bot": bool(int(r[11] or 0)),
            }

        items = []
        for gk, rows in grouped_rows:
            subs = [_row_item(r) for r in rows]
            if not subs:
                continue
            first = dict(subs[0])
            is_album = len(subs) > 1 or bool(first.get("media_group_id"))
            if is_album:
                mids = [x["message_id"] for x in subs]
                # 相册只有一条消息带说明文字，其余是 [视频] 之类的占位，合并时取真实文案
                cap = ""
                for x in subs:
                    tx = str(x.get("text") or "").strip()
                    if tx and not placeholder_re.match(tx):
                        cap = tx
                        break
                if cap:
                    first["text"] = cap
                if not first.get("media_group_id") and gk.startswith("g:"):
                    first["media_group_id"] = gk[2:]
                first["message_id"] = mids[0]
                first["message_ids"] = mids
                first["media_count"] = len(subs)
                first["items"] = subs
            else:
                first["message_ids"] = [first["message_id"]]
            items.append(first)
        return {"items": items, "total": total, "limit": limit, "offset": offset}
    except Exception as e:
        _log.warning("TG Bot 群消息记录读取失败：%s", e)
        return {"items": [], "total": 0, "limit": limit, "offset": offset}


_grp_role_cache: Dict[Tuple[str, str], Tuple[float, Dict[str, Dict[str, Any]]]] = {}
_grp_role_lock = threading.Lock()
_GRP_ROLE_TTL = 300.0
_GRP_ROLE_RETRY = 45.0


def _save_group_admins(bot_id: str, chat_id: str,
                       admins: Dict[str, Dict[str, Any]]) -> None:
    """把群主 / 管理员表快照写入 Bot 独立数据文件（供接口失败时回退）。"""
    if not bot_id or not chat_id or not admins:
        return
    try:
        _ensure_bot_data(bot_id)
        now = time.time()
        with _bot_tx(bot_id) as conn:
            conn.execute("DELETE FROM tgbot_group_admins WHERE bot_id=? AND chat_id=?",
                         (bot_id, chat_id))
            for uid, ad in admins.items():
                conn.execute(
                    "INSERT OR REPLACE INTO tgbot_group_admins (bot_id, chat_id, user_id, role, "
                    "name, username, is_bot, title, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                    (bot_id, chat_id, str(uid), str(ad.get("role") or "admin"),
                     str(ad.get("name") or ""), str(ad.get("username") or ""),
                     1 if ad.get("is_bot") else 0, str(ad.get("title") or ""), now))
    except Exception as e:
        _log.warning("保存群管理员快照失败：%s", e)


def _load_group_admins(bot_id: str, chat_id: str) -> Dict[str, Dict[str, Any]]:
    """读取本地保存的群主 / 管理员快照；没有则返回空表。"""
    if not bot_id or not chat_id:
        return {}
    try:
        _ensure_bot_data(bot_id)
        conn = _bot_conn(bot_id)
        try:
            rows = conn.execute(
                "SELECT user_id, role, name, username, is_bot, title FROM tgbot_group_admins "
                "WHERE bot_id=? AND chat_id=?", (bot_id, chat_id)).fetchall()
        finally:
            conn.close()
        out: Dict[str, Dict[str, Any]] = {}
        for r in rows:
            uid = str(r[0] or "")
            role = str(r[1] or "")
            if not uid or role not in ("owner", "admin"):
                continue
            out[uid] = {
                "role": role,
                "name": str(r[2] or uid),
                "username": str(r[3] or ""),
                "is_bot": bool(int(r[4] or 0)),
                "title": str(r[5] or ""),
            }
        return out
    except Exception as e:
        _log.warning("读取群管理员快照失败：%s", e)
        return {}


def record_group_admins(bot_id: str, chat_id: str,
                        admins: Dict[str, Dict[str, Any]]) -> None:
    """外部已获取到管理员表（如后台「管理员列表」）时写入内存缓存与本地快照。"""
    cid = str(chat_id or "").strip()
    if not bot_id or not cid or not isinstance(admins, dict):
        return
    clean: Dict[str, Dict[str, Any]] = {}
    for uid, ad in admins.items():
        uid_s = str(uid or "").strip()
        if not uid_s or not isinstance(ad, dict):
            continue
        role = str(ad.get("role") or "admin")
        if role not in ("owner", "admin"):
            continue
        clean[uid_s] = {
            "role": role,
            "name": str(ad.get("name") or uid_s),
            "username": str(ad.get("username") or ""),
            "is_bot": bool(ad.get("is_bot")),
            "title": str(ad.get("title") or ""),
        }
    if not clean:
        return
    with _grp_role_lock:
        _grp_role_cache[(bot_id, cid)] = (time.time(), clean)
    _save_group_admins(bot_id, cid, clean)


def _group_admins_cached(bot_id: str, chat_id: str) -> Dict[str, Dict[str, Any]]:
    """读取群管理员表（含群主），按 bot+chat 缓存 5 分钟；uid -> {role,name,username,is_bot,title}。
    接口失败 / 返回空时不缓存空结果，优先回退本地快照，并 45 秒后再重试实时查询。"""
    cid = str(chat_id or "").strip()
    if not bot_id or not cid:
        return {}
    now = time.time()
    key = (bot_id, cid)
    with _grp_role_lock:
        ent = _grp_role_cache.get(key)
    if ent and (now - float(ent[0] or 0)) < _GRP_ROLE_TTL:
        return ent[1]
    live: Optional[Dict[str, Dict[str, Any]]] = None
    bot = get_bot(bot_id, include_token=True)
    if bot:
        token = secret.decrypt(str(bot.get("token") or ""))
        if token:
            try:
                api_base = (str(bot.get("api_base") or "https://api.telegram.org")).strip().rstrip("/") \
                    or "https://api.telegram.org"
                proxy = str(bot.get("proxy") or "")
                ref: Any = int(cid) if re.match(r"^-?\d+$", cid) else cid
                r = call_api(token, "getChatAdministrators", {"chat_id": ref},
                             api_base, proxy, timeout=5)
                if r.get("ok"):
                    admins: Dict[str, Dict[str, Any]] = {}
                    for m in (r.get("result") or []):
                        if not isinstance(m, dict):
                            continue
                        u = m.get("user") or {}
                        uid = str(u.get("id") or "")
                        st = str(m.get("status") or "")
                        if uid and st in ("creator", "administrator"):
                            nm = " ".join(x for x in (str(u.get("first_name") or "").strip(),
                                                     str(u.get("last_name") or "").strip()) if x).strip()
                            admins[uid] = {
                                "role": "owner" if st == "creator" else "admin",
                                "name": nm or str(u.get("username") or uid),
                                "username": str(u.get("username") or ""),
                                "is_bot": bool(u.get("is_bot")),
                                "title": str(m.get("custom_title") or ""),
                            }
                    if admins:
                        live = admins
            except Exception as e:
                _log.warning("查询群管理员列表失败：%s", e)
    if live is not None:
        with _grp_role_lock:
            _grp_role_cache[key] = (now, live)
        _save_group_admins(bot_id, cid, live)
        return live
    # 实时查询失败 / 空结果：回退本地快照，并在较短时间内避免重复阻塞请求
    snap = _load_group_admins(bot_id, cid)
    with _grp_role_lock:
        _grp_role_cache[key] = (now - _GRP_ROLE_TTL + _GRP_ROLE_RETRY, snap or {})
    return snap or {}


def group_admins_info(bot_id: str, chat_id: str) -> Dict[str, Dict[str, Any]]:
    """返回缓存的群主 / 管理员信息（uid -> {role,name,username,is_bot,title}）。"""
    return dict(_group_admins_cached(bot_id, chat_id))


def resolve_group_roles(bot_id: str, chat_id: str, user_ids: Any) -> Dict[str, str]:
    """解析群消息发送者身份：owner 群主 / admin 管理员 / bot 机器人 / member 普通用户。
    通过 getChatAdministrators 一次性取管理员表（按 bot+chat 缓存 5 分钟）；
    普通成员与机器人由调用方结合记录的 is_bot 判断。查询失败时返回空表。"""
    admins = _group_admins_cached(bot_id, chat_id)
    out: Dict[str, str] = {}
    if not admins:
        return out
    raw_ids = user_ids if isinstance(user_ids, (list, tuple, set)) else [user_ids]
    for uid in raw_ids:
        s = str(uid or "")
        if s and s in admins:
            out[s] = str(admins[s].get("role") or "admin")
    return out


def list_group_members(bot_id: str, chat_id: str) -> List[Dict[str, Any]]:
    """从群消息记录中归纳已知成员（按 user_id 聚合）：昵称、用户名、是否机器人、消息数、最近发言时间。"""
    cid = str(chat_id or "").strip()
    if not bot_id or not cid:
        return []
    try:
        _ensure_bot_data(bot_id)
        conn = _bot_conn(bot_id)
        try:
            rows = conn.execute(
                "SELECT user_id, MAX(first_name), MAX(username), MAX(is_bot), COUNT(*), "
                "MAX(created_at) FROM tgbot_group_messages "
                "WHERE bot_id=? AND chat_id=? AND user_id<>'' GROUP BY user_id",
                (bot_id, cid)).fetchall()
        finally:
            conn.close()
        out: List[Dict[str, Any]] = []
        for r in rows:
            out.append({
                "user_id": str(r[0] or ""),
                "first_name": str(r[1] or ""),
                "username": str(r[2] or ""),
                "is_bot": bool(int(r[3] or 0)),
                "messages": int(r[4] or 0),
                "last_time": float(r[5] or 0),
            })
        return out
    except Exception as e:
        _log.warning("读取群成员列表失败：%s", e)
        return []


def group_members_query(bot_id: str, chat_id: str, q: str = "", role: str = "",
                        limit: Any = 50, offset: Any = 0) -> Dict[str, Any]:
    """合并群管理员表与群消息记录，返回筛选 / 排序 / 分页后的已知成员列表。
    role 可填 owner / admin / bot / member，其余值表示不筛选。"""
    cid = str(chat_id or "").strip()
    q = str(q or "").strip().lower()
    role_f = str(role or "").strip()
    try:
        limit = max(1, min(int(limit or 50), 200))
    except (TypeError, ValueError):
        limit = 50
    try:
        offset = max(0, int(offset or 0))
    except (TypeError, ValueError):
        offset = 0
    admins_map = group_admins_info(bot_id, cid)
    merged: Dict[str, Dict[str, Any]] = {}
    for uid, ad in admins_map.items():
        merged[uid] = {
            "user_id": uid,
            "first_name": str(ad.get("name") or uid),
            "username": str(ad.get("username") or ""),
            "is_bot": bool(ad.get("is_bot")),
            "role": str(ad.get("role") or "admin"),
            "messages": 0,
            "last_time": 0.0,
        }
    for m in list_group_members(bot_id, cid):
        uid = str(m.get("user_id") or "")
        if not uid:
            continue
        cur = merged.get(uid)
        if cur is not None:
            if m.get("first_name"):
                cur["first_name"] = str(m.get("first_name") or "")
            if m.get("username"):
                cur["username"] = str(m.get("username") or "")
            cur["is_bot"] = bool(cur.get("is_bot") or m.get("is_bot"))
            cur["messages"] = int(m.get("messages") or 0)
            cur["last_time"] = float(m.get("last_time") or 0)
        else:
            merged[uid] = {
                "user_id": uid,
                "first_name": str(m.get("first_name") or ""),
                "username": str(m.get("username") or ""),
                "is_bot": bool(m.get("is_bot")),
                "role": "bot" if m.get("is_bot") else "member",
                "messages": int(m.get("messages") or 0),
                "last_time": float(m.get("last_time") or 0),
            }
    all_items = list(merged.values())
    role_counts = {"owner": 0, "admin": 0, "bot": 0, "member": 0}
    for x in all_items:
        rr = str(x.get("role") or "member")
        if rr in role_counts:
            role_counts[rr] += 1
    items = all_items
    if q:
        items = [x for x in all_items
                 if q in str(x.get("first_name") or "").lower()
                 or q in str(x.get("username") or "").lower()
                 or q in str(x.get("user_id") or "")]
    if role_f in role_counts:
        items = [x for x in items if x.get("role") == role_f]
    rank = {"owner": 0, "admin": 1, "bot": 2, "member": 3}
    items.sort(key=lambda x: (rank.get(str(x.get("role")), 9),
                              -float(x.get("last_time") or 0)))
    total = len(items)
    page = items[offset:offset + limit]
    return {"items": page, "total": total, "limit": limit, "offset": offset,
            "role_counts": role_counts, "admins_known": bool(admins_map)}


def group_message_media(bot_id: str, chat_id: str, message_id: str,
                        kind: str = "full") -> Tuple[Optional[str], str, str]:
    """下载并缓存群消息里的图片 / 视频文件，返回 (本地路径, MIME, 错误信息)。
    仅允许读取该 Bot 独立库中记录的 chat_id + message_id 对应的媒体，避免任意 file_id 下载。"""
    import mimetypes
    cid = str(chat_id or "").strip()
    mid = str(message_id or "").strip()
    kind = "thumb" if str(kind or "").strip().lower() == "thumb" else "full"
    if not bot_id or not cid or not mid:
        return None, "", "缺少群组或消息 ID"
    try:
        _ensure_bot_data(bot_id)
        conn = _bot_conn(bot_id)
        try:
            row = conn.execute(
                "SELECT media_type, file_id, thumb_file_id FROM tgbot_group_messages "
                "WHERE bot_id=? AND chat_id=? AND message_id=? AND COALESCE(deleted,0)=0",
                (bot_id, cid, mid)).fetchone()
        finally:
            conn.close()
    except Exception as e:
        _log.warning("读取群消息媒体失败：%s", e)
        return None, "", "读取消息记录失败"
    if not row:
        return None, "", "消息记录不存在"
    media_type = str(row[0] or "")
    file_id = str(row[1] or "")
    thumb_fid = str(row[2] or "")
    fid = thumb_fid if kind == "thumb" else file_id
    if not fid and kind == "thumb" and media_type in ("photo", "sticker"):
        fid = file_id
    if not fid:
        return None, "", ("该消息没有可用的缩略图" if kind == "thumb" else "该消息没有可预览的媒体文件")
    return _download_tg_media(bot_id, fid, "该消息没有可预览的媒体文件")


_MEDIA_LOCKS: Dict[Tuple[str, str], threading.Lock] = {}
_MEDIA_LOCKS_GUARD = threading.Lock()
_MEDIA_OK_CACHE: Dict[Tuple[str, str], Tuple[str, str]] = {}
_MEDIA_FAIL_CACHE: Dict[Tuple[str, str], Tuple[float, str]] = {}
_MEDIA_CACHE_LOCK = threading.RLock()


def _media_key(bot_id: str, fid: str) -> Tuple[str, str]:
    return str(bot_id or ""), str(fid or "")


def _media_key_lock(key: Tuple[str, str]) -> threading.Lock:
    with _MEDIA_LOCKS_GUARD:
        lk = _MEDIA_LOCKS.get(key)
        if lk is None:
            lk = _MEDIA_LOCKS[key] = threading.Lock()
        return lk


def _media_fail_ttl(err: str) -> float:
    low = str(err or "").lower()
    if ("20mb" in low or "过大" in low or "过期" in low or "invalid" in low
            or "没有可" in low or "未返回文件路径" in low or "没有可预览" in low):
        return 3600.0
    return 60.0


def _media_fail_get(key: Tuple[str, str]) -> str:
    with _MEDIA_CACHE_LOCK:
        ent = _MEDIA_FAIL_CACHE.get(key)
        if not ent:
            return ""
        if ent[0] <= time.time():
            _MEDIA_FAIL_CACHE.pop(key, None)
            return ""
        return ent[1]


def _media_fail_set(key: Tuple[str, str], err: str) -> None:
    with _MEDIA_CACHE_LOCK:
        if len(_MEDIA_FAIL_CACHE) > 1000:
            now = time.time()
            for k in [k for k, v in _MEDIA_FAIL_CACHE.items() if v[0] <= now]:
                _MEDIA_FAIL_CACHE.pop(k, None)
            if len(_MEDIA_FAIL_CACHE) > 1000:
                _MEDIA_FAIL_CACHE.clear()
        _MEDIA_FAIL_CACHE[key] = (time.time() + _media_fail_ttl(err), str(err or ""))


def _media_ok_get(key: Tuple[str, str]) -> Optional[Tuple[str, str]]:
    with _MEDIA_CACHE_LOCK:
        ent = _MEDIA_OK_CACHE.get(key)
    if not ent:
        return None
    path, mime = ent
    try:
        if os.path.exists(path) and os.path.getsize(path) > 0:
            return path, mime
    except OSError:
        pass
    with _MEDIA_CACHE_LOCK:
        _MEDIA_OK_CACHE.pop(key, None)
    return None


def _media_ok_set(key: Tuple[str, str], path: str, mime: str) -> None:
    with _MEDIA_CACHE_LOCK:
        if len(_MEDIA_OK_CACHE) > 1000:
            _MEDIA_OK_CACHE.clear()
        _MEDIA_OK_CACHE[key] = (path, mime)


def _download_tg_media(bot_id: str, fid: str, missing_err: str = "该消息没有可预览的媒体文件"
                       ) -> Tuple[Optional[str], str, str]:
    """按 Telegram file_id 下载并缓存媒体文件，返回 (本地路径, MIME, 错误信息)。
    成功结果与失败原因都会缓存，并做同 file_id 并发去重，避免浏览器重试 / 页面刷新反复请求 Telegram。"""
    import mimetypes
    fid = str(fid or "").strip()
    if not fid:
        return None, "", missing_err
    key = _media_key(bot_id, fid)
    hit = _media_ok_get(key)
    if hit:
        return hit[0], hit[1], ""
    cached_err = _media_fail_get(key)
    if cached_err:
        return None, "", cached_err
    lock = _media_key_lock(key)
    with lock:
        hit = _media_ok_get(key)
        if hit:
            return hit[0], hit[1], ""
        cached_err = _media_fail_get(key)
        if cached_err:
            return None, "", cached_err

        def _fail(msg: str) -> Tuple[Optional[str], str, str]:
            _media_fail_set(key, msg)
            return None, "", msg

        bot = get_bot(bot_id, include_token=True)
        if not bot:
            return _fail("Bot 不存在")
        token = secret.decrypt(str(bot.get("token") or ""))
        if not token:
            return _fail("该 Bot 未配置 Token")
        api_base = (str(bot.get("api_base") or "https://api.telegram.org")).strip().rstrip("/") or \
            "https://api.telegram.org"
        proxy = str(bot.get("proxy") or "")
        finfo = call_api(token, "getFile", {"file_id": fid}, api_base, proxy, timeout=10)
        if not finfo.get("ok"):
            err = str(finfo.get("error") or "获取文件信息失败")
            low = err.lower()
            if "too big" in low or "too large" in low:
                err = "文件过大，无法在线预览（Telegram getFile 仅支持 20MB 以内文件）"
            return _fail(err)
        fpath = str((finfo.get("result") or {}).get("file_path") or "").strip()
        if not fpath:
            return _fail("Telegram 未返回文件路径")
        ext = os.path.splitext(fpath)[1].lower()
        if not ext or len(ext) > 8:
            ext = ".bin"
        cache_dir = os.path.join(bot_db.BOT_DATA_DIR, "media_cache", str(bot_id))
        cached = os.path.join(cache_dir, hashlib.sha1(fid.encode("utf-8", "ignore")).hexdigest() + ext)
        if os.path.exists(cached) and os.path.getsize(cached) > 0:
            mime = mimetypes.guess_type(cached)[0] or "application/octet-stream"
            _media_ok_set(key, cached, mime)
            return cached, mime, ""
        try:
            os.makedirs(cache_dir, exist_ok=True)
        except Exception:
            pass
        file_url = "%s/file/bot%s/%s" % (api_base, token, fpath.lstrip("/"))
        try:
            req = urllib.request.Request(file_url, headers={"User-Agent": "Mozilla/5.0"})
            with _urlopen(req, proxy, 25) as resp:
                data = resp.read()
                ctype = (resp.headers.get("Content-Type") or "").split(";")[0].strip()
        except Exception as e:
            return _fail(_zh_err(e, "下载媒体文件失败，请检查网络或代理设置", proxy))
        if not data:
            return _fail("媒体文件为空或已过期")
        try:
            tmp = cached + ".tmp"
            with open(tmp, "wb") as f:
                f.write(data)
            os.replace(tmp, cached)
        except Exception as e:
            _log.warning("缓存群消息媒体失败：%s", e)
            return _fail("缓存媒体文件失败")
        if not ctype or ctype == "application/octet-stream":
            ctype = mimetypes.guess_type(cached)[0] or "application/octet-stream"
        _media_ok_set(key, cached, ctype)
        return cached, ctype, ""


def log_message_media(bot_id: str, log_id: str, kind: str = "full"
                      ) -> Tuple[Optional[str], str, str]:
    """消息列表里的图片 / 视频预览代理：按日志记录取 file_id 并下载缓存。
    仅允许读取该 Bot 独立库中该条日志对应的媒体，避免任意 file_id 下载。"""
    import mimetypes
    kind = "thumb" if str(kind or "").strip().lower() == "thumb" else "full"
    if not bot_id or not log_id:
        return None, "", "缺少 Bot 或消息 ID"
    try:
        _ensure_bot_data(bot_id)
        conn = _bot_conn(bot_id)
        try:
            row = conn.execute(
                "SELECT media_type, file_id, thumb_file_id, media_url FROM tgbot_logs "
                "WHERE bot_id=? AND id=?", (bot_id, str(log_id))).fetchone()
        finally:
            conn.close()
    except Exception as e:
        _log.warning("读取消息媒体失败：%s", e)
        return None, "", "读取消息记录失败"
    if not row:
        return None, "", "消息记录不存在"
    media_type = str(row[0] or "")
    file_id = str(row[1] or "")
    thumb_fid = str(row[2] or "")
    media_url = str(row[3] or "").strip()
    if media_url:
        # 发出消息的媒体：本地路径直接返回；http(s) 由前端直接加载
        if media_url.startswith(("http://", "https://")):
            return None, "", "该媒体使用外部链接，请直接访问"
        first = media_url.split("\n")[0].strip()
        if first and os.path.isabs(first) and os.path.isfile(first):
            return first, (mimetypes.guess_type(first)[0] or "application/octet-stream"), ""
    fid = thumb_fid if kind == "thumb" else file_id
    if not fid and kind == "thumb" and media_type in ("photo", "sticker"):
        fid = file_id
    if not fid:
        return None, "", ("该消息没有可用的缩略图" if kind == "thumb" else "该消息没有可预览的媒体文件")
    return _download_tg_media(bot_id, fid)


# ---------------- 机器人所在群组 / 频道（群管目标白名单） ----------------
def _bot_chat_row(r) -> Dict[str, Any]:
    return {
        "chat_id": str(r[0] or ""), "title": str(r[1] or ""), "username": str(r[2] or ""),
        "chat_type": str(r[3] or ""), "status": str(r[4] or ""), "is_member": bool(r[5]),
        "added_by": str(r[6] or ""), "added_by_name": str(r[7] or ""),
        "added_at": float(r[8] or 0), "updated_at": float(r[9] or 0),
    }


def record_bot_chat(bot_id: str, chat_id: str, title: str = "", username: str = "",
                    chat_type: str = "", status: str = "", is_member: bool = True,
                    added_by: str = "", added_by_name: str = "") -> bool:
    """登记 / 更新机器人群组或频道（被拉入、提升为管理员、收到群消息时调用）。
    新增字段为空时保留原有标题 / 拉入者信息，避免群消息覆盖 my_chat_member 记录。"""
    if not bot_id or not chat_id:
        return False
    cid = str(chat_id).strip()[:80]
    now = time.time()
    try:
        _ensure_bot_data(bot_id)
        with _bot_tx(bot_id) as conn:
            old = conn.execute(
                "SELECT title, username, chat_type, status, is_member, added_by, added_by_name, added_at "
                "FROM tgbot_bot_chats WHERE bot_id=? AND chat_id=?", (bot_id, cid)).fetchone()
            t = str(title or "").strip()[:160] or (str(old[0] or "") if old else "")
            un = str(username or "").strip()[:80] or (str(old[1] or "") if old else "")
            ct = str(chat_type or "").strip()[:30] or (str(old[2] or "") if old else "")
            st = str(status or "").strip()[:30] or (str(old[3] or "") if old else "member") or "member"
            mem = 1 if is_member else 0
            ab = str(added_by or "").strip()[:80] or (str(old[5] or "") if old else "")
            abn = str(added_by_name or "").strip()[:80] or (str(old[6] or "") if old else "")
            at = float(old[7] or 0) if old else (now if is_member else 0)
            if old:
                conn.execute(
                    "UPDATE tgbot_bot_chats SET title=?, username=?, chat_type=?, status=?, "
                    "is_member=?, added_by=?, added_by_name=?, added_at=?, updated_at=? "
                    "WHERE bot_id=? AND chat_id=?",
                    (t, un, ct, st, mem, ab, abn, at, now, bot_id, cid))
            else:
                conn.execute(
                    "INSERT INTO tgbot_bot_chats (bot_id, chat_id, title, username, chat_type, "
                    "status, is_member, added_by, added_by_name, added_at, updated_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (bot_id, cid, t, un, ct, st, mem, ab, abn, at, now))
        return True
    except Exception as e:
        _log.warning("TG Bot 群组登记失败：%s", e)
        return False


def mark_bot_chat_left(bot_id: str, chat_id: str, status: str = "left") -> bool:
    """机器人退出 / 被移出群组或频道：标记为非成员，不再允许群管操作。"""
    if not bot_id or not chat_id:
        return False
    try:
        _ensure_bot_data(bot_id)
        with _bot_tx(bot_id) as conn:
            conn.execute(
                "UPDATE tgbot_bot_chats SET is_member=0, status=?, updated_at=? "
                "WHERE bot_id=? AND chat_id=?",
                (str(status or "left")[:30], time.time(), bot_id, str(chat_id).strip()[:80]))
        return True
    except Exception as e:
        _log.warning("TG Bot 群组退出标记失败：%s", e)
        return False


def list_bot_chats(bot_id: str, only_member: bool = True, limit: int = 100) -> List[Dict[str, Any]]:
    """列出机器人被拉入的群组 / 频道（only_member=True 只返回当前仍在的）。"""
    if not bot_id:
        return []
    try:
        _ensure_bot_data(bot_id)
        conn = _bot_conn(bot_id)
        try:
            sql = ("SELECT chat_id, title, username, chat_type, status, is_member, added_by, "
                   "added_by_name, added_at, updated_at FROM tgbot_bot_chats "
                   "WHERE bot_id=? AND chat_type IN ('group','supergroup','channel')")
            args: List[Any] = [bot_id]
            if only_member:
                sql += " AND is_member=1"
            sql += " ORDER BY added_at DESC, updated_at DESC LIMIT ?"
            args.append(max(1, min(int(limit or 100), 500)))
            rows = conn.execute(sql, args).fetchall()
        finally:
            conn.close()
        return [_bot_chat_row(r) for r in rows]
    except Exception as e:
        _log.warning("TG Bot 群组列表读取失败：%s", e)
        return []


def bot_chat_allowed(bot_id: str, target: Any) -> Optional[Dict[str, Any]]:
    """校验目标群 / 频道是否属于机器人已被拉入的群组（支持数字 ID 与 @username）。"""
    t = str(target or "").strip()
    if not bot_id or not t:
        return None
    try:
        _ensure_bot_data(bot_id)
        conn = _bot_conn(bot_id)
        try:
            if t.startswith("@") and not t.lstrip("-").isdigit():
                row = conn.execute(
                    "SELECT chat_id, title, username, chat_type, status, is_member, added_by, "
                    "added_by_name, added_at, updated_at FROM tgbot_bot_chats "
                    "WHERE bot_id=? AND is_member=1 AND chat_type IN ('group','supergroup','channel') "
                    "AND lower(username)=lower(?) LIMIT 1",
                    (bot_id, t[1:])).fetchone()
            else:
                row = conn.execute(
                    "SELECT chat_id, title, username, chat_type, status, is_member, added_by, "
                    "added_by_name, added_at, updated_at FROM tgbot_bot_chats "
                    "WHERE bot_id=? AND is_member=1 AND chat_type IN ('group','supergroup','channel') "
                    "AND chat_id=? LIMIT 1",
                    (bot_id, t)).fetchone()
        finally:
            conn.close()
        return _bot_chat_row(row) if row else None
    except Exception as e:
        _log.warning("TG Bot 群组校验失败：%s", e)
        return None


def sync_bot_chat_from_event(bot_id: str, ev: Dict[str, Any]) -> None:
    """按 Telegram 更新维护「机器人所在群组 / 频道」：
    my_chat_member 被拉入 / 提升记录拉入者，被移出 / 退出标记离开；群 / 频道消息与
    按钮回调自动登记，避免机器人早已在群里但没收到入群事件时列表为空。"""
    if not bot_id or not isinstance(ev, dict):
        return
    upd = ev.get("update") if isinstance(ev.get("update"), dict) else {}
    et = str(ev.get("type") or "")

    def _chat_obj(key: str) -> Dict[str, Any]:
        obj = upd.get(key)
        if isinstance(obj, dict):
            c = obj.get("chat")
            if isinstance(c, dict):
                return c
            if key == "callback_query":
                m = obj.get("message") or {}
                if isinstance(m, dict) and isinstance(m.get("chat"), dict):
                    return m["chat"]
        return {}

    if et == "my_chat_member":
        cm = upd.get("my_chat_member") or {}
        chat = cm.get("chat") if isinstance(cm.get("chat"), dict) else {}
        cid = str(chat.get("id") or ev.get("chat_id") or "")
        if not cid:
            return
        new_st = str(ev.get("new_status") or
                     ((cm.get("new_chat_member") or {}).get("status") if isinstance(cm, dict) else "") or "")
        change = str(ev.get("change") or "")
        ct = str(chat.get("type") or ev.get("chat_type") or "")
        # 私聊也会推 my_chat_member（/start、解除屏蔽等），只登记群 / 超级群 / 频道
        if ct not in ("group", "supergroup", "channel"):
            return
        if change in ("leave", "kicked") or new_st in ("left", "kicked"):
            mark_bot_chat_left(bot_id, cid, "kicked" if change == "kicked" or new_st == "kicked" else "left")
            return
        record_bot_chat(
            bot_id, cid, title=str(chat.get("title") or ""),
            username=str(chat.get("username") or ""),
            chat_type=ct,
            status=new_st or "member", is_member=True,
            added_by=str(ev.get("operator_id") or ""),
            added_by_name=str(ev.get("operator_name") or ""))
        return
    if et == "group_migrate":
        old_id = str(ev.get("old_chat_id") or "")
        new_id = str(ev.get("new_chat_id") or "")
        if old_id:
            mark_bot_chat_left(bot_id, old_id, "migrated")
        if new_id:
            record_bot_chat(bot_id, new_id, title=str(ev.get("new_title") or ""),
                            chat_type="supergroup", status="member", is_member=True)
        return
    cid = str(ev.get("chat_id") or "")
    ct = str(ev.get("chat_type") or "")
    chat = _chat_obj("chat_join_request" if et == "join_request" else "chat_member")
    if not chat:
        for key in ("message", "edited_message", "channel_post", "edited_channel_post",
                    "callback_query", "my_chat_member", "chat_join_request", "chat_member",
                    "chat_change", "forum_topic"):
            chat = _chat_obj(key)
            if chat:
                break
    if not chat and isinstance(upd.get("message"), dict):
        chat = upd["message"].get("chat") if isinstance(upd["message"].get("chat"), dict) else {}
    if chat:
        cid = cid or str(chat.get("id") or "")
        ct = ct or str(chat.get("type") or "")
    if cid and ct in ("group", "supergroup", "channel"):
        record_bot_chat(bot_id, cid, title=str((chat or {}).get("title") or ""),
                        username=str((chat or {}).get("username") or ""),
                        chat_type=ct, status="", is_member=True)


def _group_target_ok(bot: Dict[str, Any], chat: Any, event: Dict[str, Any],
                     dry_run: bool) -> Tuple[bool, str]:
    """群管动作目标校验：真实运行时只能操作机器人已被拉入的群组 / 频道。"""
    if dry_run or str(event.get("source") or "") in ("test", "sim"):
        return True, ""
    rec = bot_chat_allowed(str(bot.get("id") or ""), chat)
    if rec:
        return True, ""
    target = str(chat or "").strip() or "（空）"
    return False, "仅可操作已将机器人拉入的群组 / 频道（%s 不在机器人所在的群组 / 频道列表中）" % target


def _group_effective_admins(bot: Dict[str, Any], chat: Any, params: Any,
                            ctx: Dict[str, Any]) -> set:
    """群管节点管理员集合：节点 admin_ids / 全局管理员 ∪ 将该机器人拉入目标群的用户。"""
    admins = set(_effective_admins(params, ctx))
    rec = bot_chat_allowed(str(bot.get("id") or ""), chat)
    if rec and str(rec.get("added_by") or "").strip():
        admins.add(str(rec["added_by"]).strip())
    return admins


def _chat_perm_state(perm: Any) -> str:
    """根据 getChat 返回的 permissions 归纳默认发言权限状态。"""
    if not isinstance(perm, dict) or "can_send_messages" not in perm:
        return "未知"
    if perm.get("can_send_messages") is False:
        return "已开启全员禁言（普通成员不可发言）"
    blocked = [k for k in ("can_send_photos", "can_send_videos", "can_send_documents",
                           "can_send_polls", "can_send_other_messages")
               if perm.get(k) is False]
    if perm.get("can_add_web_page_previews") is False:
        blocked.append("can_add_web_page_previews")
    if blocked:
        if len(blocked) >= 5:
            return "仅允许文字消息（媒体 / 链接 / 投票等已关闭）"
        return "未开启全员禁言（部分媒体 / 链接 / 投票受限）"
    return "未开启全员禁言（允许正常发言）"


def _chat_info_vals(chat: str, info: Any, cnt: Any = None) -> Dict[str, str]:
    """把 getChat 结果整理成模板占位符字典（chat_id / title / type / member_count /
    description / invite_link / pinned / permissions），供默认版式与自定义消息模板共用。"""
    c = info if isinstance(info, dict) else {}
    type_lbl = {"group": "群组", "supergroup": "超级群", "channel": "频道",
                "private": "私聊"}.get(str(c.get("type") or ""), str(c.get("type") or "会话"))
    title = str(c.get("title") or c.get("first_name") or c.get("username") or chat)
    pm = c.get("pinned_message") if isinstance(c.get("pinned_message"), dict) else None
    pinned = "（无）"
    if pm:
        ptext = str(pm.get("text") or pm.get("caption") or "")
        if not ptext:
            if pm.get("photo"):
                ptext = "[图片]"
            elif pm.get("video"):
                ptext = "[视频]"
            elif pm.get("document"):
                ptext = "[文件]"
            elif pm.get("poll"):
                ptext = "[投票]"
        pinned = "#%s%s" % (str(pm.get("message_id") or ""),
                            (" " + ptext[:120]) if ptext else "")
    return {
        "chat_id": chat,
        "title": title,
        "type": type_lbl,
        "member_count": str(cnt) if cnt is not None and cnt != "" else "未知",
        "description": str(c.get("description") or "") or "（无）",
        "invite_link": str(c.get("invite_link") or "") or "（无）",
        "pinned": pinned,
        "permissions": _chat_perm_state(c.get("permissions")),
    }


def _chat_info_text(chat: str, info: Any, cnt: Any = None) -> str:
    """把 getChat 结果整理成群资料文本（名称 / 类型 / 成员数 / 简介 / 邀请链接 / 置顶 / 默认权限）。"""
    v = _chat_info_vals(chat, info, cnt)
    lines = [
        "群 / 频道 %s：%s（%s）" % (v["chat_id"], v["title"], v["type"]),
        "成员数：%s" % v["member_count"],
        "简介：" + v["description"],
        "邀请链接：" + v["invite_link"],
        "置顶消息：" + v["pinned"],
        "默认发言权限：" + v["permissions"],
    ]
    return "\n".join(lines)[:MAX_TEXT]


def _norm_parse_mode(v: Any) -> str:
    """归一化消息解析模式参数：仅接受 HTML / Markdown / MarkdownV2，其余视为纯文本。"""
    m = str(v or "").strip()
    return m if m in ("HTML", "Markdown", "MarkdownV2") else ""


# 四格式编辑模块的格式 → 内容键后缀（<base>、<base>_html、<base>_md、<base>_md2）
_TPL_MODE_SUFS = {"HTML": "_html", "Markdown": "_md", "MarkdownV2": "_md2"}


def _tpl_by_mode(p: Dict[str, Any], base: str) -> Tuple[str, str]:
    """按 parse_mode 读取模板内容：优先 <base><后缀> 键，回退 <base> 键（兼容旧数据）。

    返回 (模板文本, 解析模式)。与 action.reply 的 text/text_html/text_md/text_md2 机制一致。"""
    pm = _norm_parse_mode(p.get("parse_mode"))
    key = base + _TPL_MODE_SUFS.get(pm, "")
    return str(p.get(key) or p.get(base) or ""), pm


def _run_custom_code(code: str, env: Dict[str, Any], timeout: Any = 5) -> None:
    """在守护线程中执行管理员自定义 Python 代码，超时立即返回，避免卡死节点流。

    变量与辅助函数通过 env 注入；设置 result / output 即输出，print / log() 写入 _logs。
    注意：Python 无法强杀线程，超时后该守护线程会自行结束，故限制超时上限为 30 秒。
    """
    import queue
    import threading as _threading

    try:
        tmo = max(1.0, min(float(timeout or 5), 30.0))
    except (TypeError, ValueError):
        tmo = 5.0
    done = queue.Queue(maxsize=1)

    def _exec() -> None:
        try:
            exec(compile(code, "<万能代码卡片>", "exec"), env, env)
            done.put(None)
        except BaseException as e:
            done.put(e)

    t = _threading.Thread(target=_exec, daemon=True, name="tgbot-code")
    t.start()
    try:
        err = done.get(timeout=tmo)
    except queue.Empty:
        raise TimeoutError("代码执行超时（>%gs），请检查死循环或慢速请求" % tmo)
    if err is not None:
        raise err


def _chat_info_apply_tpl(tpl: str, vals: Dict[str, str]) -> str:
    """按自定义消息模板渲染群信息：{{key}} 占位符替换，未识别的占位符原样保留。"""
    out = str(tpl or "")
    for k, v in (vals or {}).items():
        out = out.replace("{{" + k + "}}", str(v if v is not None else ""))
    return out[:MAX_TEXT]


# 数据库查询模板的逐行块：{{#rows}}...{{/rows}}，块内可用 {{i}} 行号、{{row.列名}} 单元格
_ROWS_SEC_RE = re.compile(r"\{\{#\s*rows\s*\}\}(.*?)\{\{/\s*rows\s*\}\}", re.S)
_ROW_CELL_RE = re.compile(r"\{\{\s*row\.([^}]+?)\s*\}\}")


def expand_db_rows_tpl(tpl: str, cols: List[str], rows: List[Any], parse_mode: str = "") -> str:
    """展开数据库查询消息模板里的 {{#rows}} 逐行块。

    块内占位符：{{i}} 行号（从 1 开始）、{{row.列名}} / {{row.列序号}} 单元格值；
    HTML 模式下单元格值做转义，避免查询结果里的 < > & 破坏 Telegram 实体导致发送失败。
    没有 rows 块时原样返回；查询无结果时整个块塌缩为空（块外文字保留）。"""
    s = str(tpl or "")
    m = _ROWS_SEC_RE.search(s)
    if not m:
        return s
    pm_html = (parse_mode or "").strip().lower() == "html"

    def _cell(col_key: str, row: Any) -> str:
        val = ""
        cols_l = [str(c) for c in (cols or [])]
        if isinstance(row, str):          # 单列字符串行，防止 tuple(row) 被拆成字符
            vals = [row]
        elif isinstance(row, dict):
            vals = [row.get(c) for c in cols_l]
        else:
            vals = list(tuple(row))
        if col_key in cols_l:
            val = vals[cols_l.index(col_key)]
        elif col_key.isdigit() and int(col_key) < len(vals):
            val = vals[int(col_key)]
        val = "" if val is None else str(val)
        if pm_html:
            val = (val.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))
        return val

    def _render_row(idx: int, row: Any, body: str) -> str:
        out = _ROW_CELL_RE.sub(lambda mm: _cell(mm.group(1), row), body)
        out = out.replace("{{i}}", str(idx))
        return out

    def _sec_rep(mm: re.Match) -> str:
        body = mm.group(1)
        if not rows:
            return ""
        return "\n".join(_render_row(i + 1, r, body) for i, r in enumerate(rows))

    out = _ROWS_SEC_RE.sub(_sec_rep, s)
    # 整条消息只剩空白（只有 rows 块且无结果）时给一句兜底，避免发出空消息
    if not out.strip():
        out = "查询没有返回数据"
    return out[:MAX_TEXT]


def test_db_query(bot: Dict, params: Dict, sample: Optional[Dict] = None) -> Dict:
    """单独试运行「数据库查询」节点（不发送任何消息，不影响画布状态）：
    用示例事件上下文渲染 SQL 与消息模板，真实执行查询，返回列、行与模板渲染结果。"""
    p = dict(params or {})
    bid = str((bot or {}).get("id") or "")
    s = dict(sample or {})
    t0 = time.time()
    ctx: Dict[str, Any] = {
        "type": "message", "source": "node_test", "text": str(s.get("text") or ""),
        "chat_id": str(s.get("chat_id") or "888001"),
        "chat_type": str(s.get("chat_type") or "private"),
        "chat_title": str(s.get("chat_title") or ""),
        "message_id": "", "first_name": str(s.get("first_name") or "测试用户"),
        "last_name": "", "username": str(s.get("username") or "tester"),
        "user_id": str(s.get("user_id") or "10001"),
        "command": str(s.get("command") or ""), "args": str(s.get("args") or ""),
        "callback": str(s.get("callback") or ""),
        "bot_name": (bot or {}).get("name") or "", "bot_id": bid,
        "cb_key": "", "cb_arg": "", "cb_p1": "", "cb_p2": "", "cb_p3": "",
        "http_response": "", "vars": {},
    }
    try:
        if bid:
            ctx["vars"] = dict(get_bot_vars(bid))
    except Exception:
        pass
    if isinstance(s.get("vars"), dict):
        ctx["vars"].update({str(k): str(v) for k, v in (s.get("vars") or {}).items()})
    sql = render_vars(p.get("sql", ""), ctx).strip()
    if not sql:
        return {"ok": False, "error": "请填写只读 SQL 查询语句"}
    if not re.match(r"^\s*(select|with|pragma)\b", sql, re.I):
        return {"ok": False, "error": "只允许只读查询（SELECT / WITH / PRAGMA）"}
    try:
        qlimit = max(1, min(int(float(p.get("limit") or 20)), 100))
    except (ValueError, TypeError):
        qlimit = 20
    try:
        _ensure_bot_data(bid)
        conn = _bot_conn(bid)
        try:
            sql_q = sql[:2000]
            if "limit" not in sql_q.lower():
                sql_q += " LIMIT %d" % (qlimit + 1)
            cur = conn.execute(sql_q)
            cols = [d[0] for d in (cur.description or [])]
            rows = cur.fetchmany(qlimit)
        finally:
            conn.close()
    except Exception as ex:
        return {"ok": False, "error": "SQL 执行失败：" + str(ex)[:200]}
    header_line = " | ".join(str(c) for c in cols) if cols else ""
    row_lines = [" | ".join(str(x) for x in tuple(r))[:300] for r in rows]
    summary = ("查询返回 %d 行\n" % len(rows) + "\n".join(
        ([header_line] if header_line else []) + row_lines)) if rows else "查询没有返回数据"
    tpl_dq, pm_dq = _tpl_by_mode(p, "template")
    rendered = ""
    if tpl_dq.strip():
        rendered = render_vars(expand_db_rows_tpl(
            _chat_info_apply_tpl(tpl_dq, {
                "count": str(len(rows)), "columns": header_line,
                "header": header_line,
                "list": "\n".join(row_lines),
            }), cols, rows, pm_dq), ctx)
    return {
        "ok": True, "row_count": len(rows),
        "columns": [str(c) for c in cols],
        "rows": [[("" if x is None else str(x))[:200] for x in tuple(r)] for r in rows],
        "summary": summary,
        "rendered": rendered,
        "parse_mode": pm_dq if tpl_dq.strip() else "",
        "sql": sql[:2000],
        "elapsed_ms": int((time.time() - t0) * 1000),
    }


def _chat_sync_text(chat: str, info: Dict[str, Any]) -> str:
    """把 _fetch_chat_live 同步结果整理成群设置摘要文本。"""
    info = info if isinstance(info, dict) else {}
    muted = info.get("muted_all")
    muted_txt = "已开启（普通成员不可发言）" if muted is True else ("未开启" if muted is False else "未知")
    pin = ""
    if info.get("pinned_message_id"):
        pin = "#%s %s" % (info.get("pinned_message_id"),
                          str(info.get("pinned_text") or "")[:120])
    lines = [
        "🔄 群设置已同步（群 %s）" % chat,
        "名称：" + str(info.get("title") or chat) +
        (("（" + str(info.get("type_label"))) + "）" if info.get("type_label") else ""),
        "简介：" + (str(info.get("description") or "") or "（无）"),
        "邀请链接：" + (str(info.get("invite_link") or "") or "（无）"),
        "置顶消息：" + (pin.strip() or "（无）"),
        "全员禁言：" + muted_txt,
        "机器人身份：" + str(info.get("bot_role") or "未知"),
    ]
    if info.get("error"):
        lines.append("提示：" + str(info.get("error")))
    return "\n".join(lines)[:MAX_TEXT]


# ---------------- 「等待用户输入」挂起会话 ----------------
_INPUT_TTL = 600


def _input_key(chat_id: Any, user_id: Any, dry_run: bool = False) -> str:
    key = "%s|%s" % (str(chat_id or "").strip()[:80], str(user_id or "").strip()[:80])
    return ("dry:" + key) if dry_run else key


def _input_save(bot_id: str, chat_id: str, user_id: str, node_id: str, next_node: str,
                var_name: str, snapshot: Dict[str, Any], vars_map: Dict[str, Any],
                dry_run: bool = False) -> bool:
    if not bot_id:
        return False
    try:
        _ensure_bot_data(bot_id)
        key = _input_key(chat_id, user_id, dry_run)
        ctx_json = json.dumps(snapshot or {}, ensure_ascii=False)[:20000]
        vars_json = json.dumps(vars_map or {}, ensure_ascii=False)[:20000]
        with _bot_tx(bot_id) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO tgbot_input_pending (bot_id, chat_key, chat_id, user_id, "
                "node_id, next_node, var_name, ctx_json, vars_json, created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?)",
                (bot_id, key, str(chat_id or "")[:80], str(user_id or "")[:80],
                 str(node_id or "")[:80], str(next_node or "")[:80],
                 str(var_name or "input")[:60], ctx_json, vars_json, time.time()))
        return True
    except Exception as e:
        _log.warning("TG Bot 保存等待输入失败：%s", e)
        return False


def _input_get(bot_id: str, chat_id: str, user_id: str,
               dry_run: bool = False) -> Optional[Dict[str, Any]]:
    if not bot_id:
        return None
    try:
        _ensure_bot_data(bot_id)
        conn = _bot_conn(bot_id)
        try:
            row = conn.execute(
                "SELECT node_id, next_node, var_name, ctx_json, vars_json, created_at "
                "FROM tgbot_input_pending WHERE bot_id=? AND chat_key=?",
                (bot_id, _input_key(chat_id, user_id, dry_run))).fetchone()
        finally:
            conn.close()
        if not row:
            return None
        if time.time() - float(row[5] or 0) > _INPUT_TTL:
            _input_del(bot_id, chat_id, user_id, dry_run)
            return None
        try:
            snap = json.loads(row[3] or "{}")
        except (ValueError, TypeError):
            snap = {}
        try:
            vmap = json.loads(row[4] or "{}")
        except (ValueError, TypeError):
            vmap = {}
        return {"node_id": row[0], "next_node": row[1], "var_name": row[2] or "input",
                "ctx": snap if isinstance(snap, dict) else {},
                "vars": vmap if isinstance(vmap, dict) else {},
                "created_at": row[5]}
    except Exception as e:
        _log.warning("TG Bot 读取等待输入失败：%s", e)
        return None


def _input_del(bot_id: str, chat_id: str, user_id: str, dry_run: bool = False) -> None:
    if not bot_id:
        return
    try:
        _ensure_bot_data(bot_id)
        with _bot_tx(bot_id) as conn:
            conn.execute("DELETE FROM tgbot_input_pending WHERE bot_id=? AND chat_key=?",
                         (bot_id, _input_key(chat_id, user_id, dry_run)))
    except Exception as e:
        _log.warning("TG Bot 删除等待输入失败：%s", e)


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
    sql = ("SELECT id, bot_id, bot_name, direction, chat_id, text, detail, created_at, "
           "media_type, file_id, thumb_file_id, file_name, media_group_id, message_id, media_url, "
           "chat_type, chat_title, user_id, user_name, username, forward_from "
           "FROM tgbot_logs WHERE " + " AND ".join(where) +
           " ORDER BY created_at DESC LIMIT ?")
    args.append(limit)
    _ensure_bot_data(bot_id)
    conn = _bot_conn(bot_id)
    try:
        rows = [dict(r) for r in conn.execute(sql, args).fetchall()]
    finally:
        conn.close()
    # 旧记录没存群名时，从该 Bot 的群组列表 / 群详情缓存补全群名
    title_map: Dict[str, str] = {}
    need_title = [str(d.get("chat_id") or "") for d in rows
                  if not str(d.get("chat_title") or "") and str(d.get("chat_id") or "")]
    if need_title:
        try:
            conn2 = _bot_conn(bot_id)
            try:
                cid2 = str(rows[0].get("bot_id") or bot_id or "")
                for r2 in conn2.execute(
                        "SELECT chat_id, title FROM tgbot_bot_chats WHERE bot_id=? "
                        "AND COALESCE(title, '') != ''", (cid2,)).fetchall():
                    title_map[str(r2[0] or "")] = str(r2[1] or "")
                for r2 in conn2.execute(
                        "SELECT chat_id, info_json FROM tgbot_bot_chat_cache WHERE bot_id=?",
                        (cid2,)).fetchall():
                    cid_k = str(r2[0] or "")
                    if title_map.get(cid_k):
                        continue
                    try:
                        info = json.loads(str(r2[1] or "{}"))
                        ttl = str(info.get("title") or "").strip()
                        if ttl:
                            title_map[cid_k] = ttl
                    except Exception:
                        pass
            finally:
                conn2.close()
        except Exception:
            pass
    for d in rows:
        if not str(d.get("chat_title") or ""):
            d["chat_title"] = title_map.get(str(d.get("chat_id") or ""), "")
        mt = str(d.get("media_type") or "")
        raw = str(d.get("media_url") or "")
        if raw:
            d["media_src"] = raw
            d["media_thumb_src"] = raw
        elif mt:
            base = ("/api/tgbot/messages/media?bot_id=%s&log_id=%s" % (
                urllib.parse.quote(str(d.get("bot_id") or ""), safe=""),
                urllib.parse.quote(str(d.get("id") or ""), safe="")))
            if d.get("file_id"):
                d["media_src"] = base + "&kind=full"
            if d.get("thumb_file_id") or (mt in ("photo", "sticker") and d.get("file_id")):
                d["media_thumb_src"] = base + "&kind=thumb"
    return rows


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


_VAR_NAME_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.]*$")

# 通用模板变量：任何节点 / 消息模板里都能写（运行时由事件上下文自动填充）
COMMON_TEMPLATE_VARS: List[Dict[str, str]] = [
    {"name": "vars.名称", "desc": "自定义变量（变量管理维护）或上游节点 / 连线存入的变量"},
    {"name": "text", "desc": "用户发送的文本 / 命令参数"},
    {"name": "first_name", "desc": "发送者昵称"},
    {"name": "username", "desc": "发送者用户名（@ 后部分）"},
    {"name": "user_id", "desc": "发送者 Telegram 用户 ID"},
    {"name": "chat_id", "desc": "当前会话 / 群 ID"},
    {"name": "command", "desc": "触发的命令"},
    {"name": "args", "desc": "命令参数"},
    {"name": "callback", "desc": "按钮回调数据 callback_data"},
    {"name": "cb_key", "desc": "回调数据第一段（冒号前）"},
    {"name": "cb_arg", "desc": "回调数据冒号后的参数"},
    {"name": "cb_p1", "desc": "回调数据第 1 段参数"},
    {"name": "cb_p2", "desc": "回调数据第 2 段参数"},
    {"name": "cb_p3", "desc": "回调数据第 3 段参数"},
    {"name": "message_id", "desc": "当前消息 ID"},
    {"name": "media_type", "desc": "媒体类型（photo / video / …）"},
    {"name": "file_id", "desc": "媒体 file_id"},
    {"name": "file_name", "desc": "媒体文件名"},
    {"name": "caption", "desc": "媒体说明文字"},
    {"name": "member_names", "desc": "成员名单"},
    {"name": "bot_name", "desc": "Bot 名称"},
    {"name": "http_response", "desc": "HTTP 请求节点返回内容"},
]

# 卡片模板占位符目录：列出每张卡片的模板字段及其可用 {{占位符}} 与含义（只读，运行时由节点填充）
TEMPLATE_VAR_CARDS: List[Dict[str, Any]] = [
    {"type": "action.save_db", "fields": [
        {"key": "template", "label": "消息模板", "vars": [
            {"name": "text", "desc": "用户消息正文（模板渲染结果写入 content / 文本类列）"},
            {"name": "first_name", "desc": "发送者昵称"},
            {"name": "vars.名称", "desc": "自定义变量 / 节点变量"},
        ]},
    ]},
    {"type": "action.media_nav", "fields": [
        {"key": "template", "label": "消息模板", "vars": [
            {"name": "title", "desc": "标题"},
            {"name": "view", "desc": "视图（分类总览 / 文件列表）"},
            {"name": "category", "desc": "当前分类"},
            {"name": "total", "desc": "条目总数"},
            {"name": "count", "desc": "本页条目数"},
            {"name": "page", "desc": "当前页码"},
            {"name": "pages", "desc": "总页数"},
            {"name": "list", "desc": "列表内容，每行一项"},
            {"name": "names", "desc": "名称，顿号分隔"},
        ]},
    ]},
    {"type": "action.video_manage", "fields": [
        {"key": "template", "label": "消息模板", "vars": [
            {"name": "title", "desc": "标题"},
            {"name": "total", "desc": "视频总数"},
            {"name": "count", "desc": "本页视频数"},
            {"name": "page", "desc": "当前页码"},
            {"name": "pages", "desc": "总页数"},
            {"name": "list", "desc": "视频列表，每行一个（名称+大小）"},
            {"name": "names", "desc": "视频名称，顿号分隔"},
            {"name": "admin", "desc": "管理员提示"},
        ]},
    ]},
    {"type": "action.channel_manage", "fields": [
        {"key": "template", "label": "消息模板", "vars": [
            {"name": "mode", "desc": "审批模式"},
            {"name": "total", "desc": "待审批数"},
            {"name": "list", "desc": "待审批申请列表，每行一条"},
            {"name": "names", "desc": "申请人，顿号分隔"},
            {"name": "channels", "desc": "频道成员数行"},
        ]},
    ]},
    {"type": "action.user_manage", "fields": [
        {"key": "tpl_home", "label": "统计页消息模板", "vars": [
            {"name": "title", "desc": "菜单标题"},
            {"name": "total", "desc": "用户总数"},
            {"name": "msgs", "desc": "累计消息数"},
            {"name": "admins", "desc": "管理员数"},
            {"name": "blocks", "desc": "黑名单数"},
            {"name": "notice", "desc": "操作提示"},
        ]},
        {"key": "tpl_list", "label": "列表页消息模板", "vars": [
            {"name": "title", "desc": "菜单标题"},
            {"name": "view", "desc": "页面名（用户列表 / 管理员 / 黑名单）"},
            {"name": "count", "desc": "当前视图人数"},
            {"name": "page", "desc": "当前页码"},
            {"name": "pages", "desc": "总页数"},
            {"name": "list", "desc": "名单，每行一位用户"},
            {"name": "names", "desc": "名单，顿号分隔"},
        ]},
    ]},
    {"type": "action.poll", "fields": [
        {"key": "template", "label": "消息模板", "vars": [
            {"name": "question", "desc": "投票问题"},
            {"name": "list", "desc": "选项列表，每行一个（带序号）"},
            {"name": "options", "desc": "原始选项，每行一个"},
            {"name": "count", "desc": "选项数"},
            {"name": "anonymous", "desc": "匿名 / 实名"},
            {"name": "multiple", "desc": "单选 / 多选"},
        ]},
    ]},
    {"type": "action.lottery", "fields": [
        {"key": "template", "label": "消息模板", "vars": [
            {"name": "title", "desc": "活动标题 / 抽奖结果标题"},
            {"name": "mode", "desc": "抽奖算法（随机抽取 / 顺序轮流 / 随机数字）"},
            {"name": "total", "desc": "参与 / 报名人数"},
            {"name": "count", "desc": "中奖人数 / 开奖个数"},
            {"name": "winners", "desc": "中奖名单，顿号分隔"},
            {"name": "list", "desc": "中奖名单，每行一位"},
            {"name": "range", "desc": "随机数字范围（即时开奖）"},
            {"name": "error", "desc": "错误信息（即时开奖失败时）"},
            {"name": "desc", "desc": "活动说明（发起抽奖）"},
            {"name": "join", "desc": "参与方式说明（发起抽奖）"},
            {"name": "draw", "desc": "开奖条件说明（发起抽奖）"},
            {"name": "prizes", "desc": "奖项列表，每行一个奖项（发起抽奖）"},
            {"name": "reason", "desc": "开奖原因 / 错误原因"},
            {"name": "status", "desc": "活动状态（发起抽奖：open / drawn）"},
        ]},
    ]},
    {"type": "action.chat_info", "fields": [
        {"key": "template", "label": "消息模板", "vars": [
            {"name": "chat_id", "desc": "群 / 频道 ID"},
            {"name": "title", "desc": "群 / 频道名称"},
            {"name": "type", "desc": "类型（群组 / 超级群 / 频道）"},
            {"name": "member_count", "desc": "成员数"},
            {"name": "description", "desc": "群 / 频道简介"},
            {"name": "invite_link", "desc": "邀请链接"},
            {"name": "pinned", "desc": "置顶消息"},
            {"name": "permissions", "desc": "权限说明"},
            {"name": "user_id", "desc": "查询的成员 ID（填写查询成员时）"},
            {"name": "user_status", "desc": "该成员身份状态（填写查询成员时）"},
        ]},
    ]},
    {"type": "action.group_settings", "fields": [
        {"key": "admins_template", "label": "管理员列表模板", "vars": [
            {"name": "count", "desc": "管理员人数"},
            {"name": "list", "desc": "管理员列表，每行「• 名称（身份）」"},
            {"name": "names", "desc": "管理员名单，顿号分隔"},
            {"name": "chat_id", "desc": "群 / 频道 ID"},
        ]},
    ]},
    {"type": "action.group_members", "fields": [
        {"key": "template", "label": "消息模板", "vars": [
            {"name": "total", "desc": "总人数"},
            {"name": "roles", "desc": "身份统计"},
            {"name": "list", "desc": "成员名单，每行一条"},
            {"name": "chat_id", "desc": "群 / 频道 ID"},
        ]},
    ]},
    {"type": "action.chat_picker", "fields": [
        {"key": "template", "label": "消息模板", "vars": [
            {"name": "title", "desc": "面板标题"},
            {"name": "total", "desc": "群组 / 频道数"},
            {"name": "list", "desc": "群组 / 频道列表，每行一个"},
            {"name": "tip", "desc": "底部提示"},
        ]},
    ]},
    {"type": "action.query_messages", "fields": [
        {"key": "template", "label": "消息模板", "vars": [
            {"name": "count", "desc": "命中条数"},
            {"name": "list", "desc": "记录列表，每行一条"},
        ]},
    ]},
    {"type": "action.query_logs", "fields": [
        {"key": "template", "label": "消息模板", "vars": [
            {"name": "count", "desc": "命中条数"},
            {"name": "list", "desc": "日志列表，每行一条"},
        ]},
    ]},
    {"type": "action.db_query", "fields": [
        {"key": "template", "label": "消息模板", "vars": [
            {"name": "count", "desc": "返回行数"},
            {"name": "columns", "desc": "列名（| 分隔）"},
            {"name": "header", "desc": "表头行"},
            {"name": "list", "desc": "记录列表，每行一条"},
            {"name": "#rows 块", "desc": "{{#rows}}…{{/rows}} 每行重复渲染；块内 {{i}} 行号、{{row.列名}} 取值（HTML 模式自动转义）"},
        ]},
    ]},
    {"type": "action.stop_poll", "fields": [
        {"key": "template", "label": "消息模板", "vars": [
            {"name": "question", "desc": "投票问题"},
            {"name": "list", "desc": "选项得票，每行一个"},
            {"name": "options", "desc": "同 list"},
            {"name": "count", "desc": "选项数"},
            {"name": "total", "desc": "总投票人数"},
        ]},
    ]},
    {"type": "action.quiz", "fields": [
        {"key": "template", "label": "消息模板", "vars": [
            {"name": "question", "desc": "测验题目"},
            {"name": "list", "desc": "选项列表，每行一个（带序号）"},
            {"name": "options", "desc": "原始选项，每行一个"},
            {"name": "count", "desc": "选项数"},
            {"name": "correct", "desc": "正确答案序号"},
            {"name": "answer", "desc": "正确答案文本"},
            {"name": "explanation", "desc": "答案解析"},
        ]},
    ]},
    {"type": "action.invite_link", "fields": [
        {"key": "template", "label": "消息模板", "vars": [
            {"name": "link", "desc": "邀请链接"},
            {"name": "action", "desc": "操作名称"},
            {"name": "name", "desc": "链接名称"},
            {"name": "chat_id", "desc": "群 / 频道 ID"},
        ]},
    ]},
    {"type": "action.media_stats", "fields": [
        {"key": "template", "label": "消息模板", "vars": [
            {"name": "dir", "desc": "目录"},
            {"name": "total", "desc": "文件总数"},
            {"name": "size", "desc": "总大小（MB）"},
            {"name": "photo", "desc": "图片数量"},
            {"name": "video", "desc": "视频数量"},
            {"name": "audio", "desc": "音频数量"},
            {"name": "other", "desc": "其他类型数量"},
        ]},
    ]},
    {"type": "action.data_stats", "fields": [
        {"key": "template", "label": "消息模板", "vars": [
            {"name": "users", "desc": "用户数"},
            {"name": "messages", "desc": "消息数"},
            {"name": "saved", "desc": "保存记录数"},
            {"name": "logs", "desc": "日志数"},
        ]},
    ]},
]


def _bot_canvas_node_types(bot_id: str = "") -> Optional[set]:
    """取 Bot 当前画布（全部画布）上已存在的节点类型集合；Bot 不存在时返回 None。"""
    if not bot_id:
        return None
    bot = get_bot(bot_id)
    if not bot:
        return None
    types: set = set()
    try:
        for cv in _bot_canvases(bot):
            g = cv.get("graph") or {}
            for n in (g.get("nodes") or []):
                if isinstance(n, dict) and n.get("type"):
                    types.add(str(n["type"]))
    except Exception as e:
        _log.warning("读取画布节点类型失败（bot=%s）：%s", bot_id, e)
    return types


def list_template_vars(bot_id: str = "") -> Dict[str, Any]:
    """卡片模板占位符目录（供变量管理页展示，含卡片名 / 图标 / 模板字段 / 占位符说明）。

    传入 bot_id 时只返回该 Bot 画布上确实存在的卡片；未传或 Bot 不存在时返回完整目录。
    """
    only = _bot_canvas_node_types(bot_id) if bot_id else None
    cards: List[Dict[str, Any]] = []
    for c in TEMPLATE_VAR_CARDS:
        if only is not None and c["type"] not in only:
            continue
        node = NODE_MAP.get(c["type"]) or {}
        cards.append({
            "type": c["type"],
            "name": str(node.get("name") or c["type"]),
            "icon": str(node.get("icon") or "bi-braces"),
            "fields": c.get("fields") or [],
        })
    return {"common": COMMON_TEMPLATE_VARS, "cards": cards,
            "canvas_only": only is not None, "node_types": sorted(only or [])}


def list_vars(bot_id: str = "") -> List[Dict[str, Any]]:
    """列出 Bot 在「变量管理」中维护的全局变量（按名称排序）。"""
    if not bot_id:
        return []
    try:
        _ensure_bot_data(bot_id)
        conn = _bot_conn(bot_id)
        try:
            rows = conn.execute(
                "SELECT name, value, note, updated_at FROM tgbot_vars "
                "WHERE bot_id=? ORDER BY name", (str(bot_id),)).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()
    except Exception as e:
        _log.warning("读取 Bot 变量失败（bot=%s）：%s", bot_id, e)
        return []


def get_bot_vars(bot_id: str = "") -> Dict[str, str]:
    """取 Bot 全局变量字典（注入运行时 {{vars.名称}}）。"""
    return {str(r.get("name") or ""): str(r.get("value") or "")
            for r in list_vars(bot_id) if r.get("name")}


def save_bot_var(bot_id: str, name: str, value: Any = "", note: str = "") -> Dict[str, Any]:
    """新增 / 更新 Bot 全局变量。"""
    if not bot_id:
        return {"ok": False, "error": "缺少 Bot ID"}
    name = str(name or "").strip()
    if not name:
        return {"ok": False, "error": "请填写变量名"}
    if len(name) > 60:
        return {"ok": False, "error": "变量名最长 60 个字符"}
    if not _VAR_NAME_RE.match(name) or ".." in name:
        return {"ok": False, "error": "变量名仅支持字母、数字、下划线和点，且需以字母/数字/下划线开头"}
    val = str(value if value is not None else "")
    if len(val) > 20000:
        return {"ok": False, "error": "变量值最长 20000 个字符"}
    note = str(note or "").strip()[:200]
    try:
        _ensure_bot_data(bot_id)
        with _bot_tx(bot_id) as conn:
            conn.execute(
                """INSERT INTO tgbot_vars (bot_id, name, value, note, updated_at)
                   VALUES (?,?,?,?,?)
                   ON CONFLICT(bot_id, name) DO UPDATE SET
                     value=excluded.value, note=excluded.note, updated_at=excluded.updated_at""",
                (str(bot_id), name, val, note, time.time()))
        return {"ok": True, "name": name}
    except Exception as e:
        _log.warning("保存 Bot 变量失败（bot=%s）：%s", bot_id, e)
        return {"ok": False, "error": "保存变量失败，请稍后重试"}


def delete_bot_var(bot_id: str, name: str) -> bool:
    """删除 Bot 全局变量。"""
    if not bot_id or not name:
        return False
    try:
        _ensure_bot_data(bot_id)
        with _bot_tx(bot_id) as conn:
            conn.execute("DELETE FROM tgbot_vars WHERE bot_id=? AND name=?",
                         (str(bot_id), str(name)))
        return True
    except Exception as e:
        _log.warning("删除 Bot 变量失败（bot=%s）：%s", bot_id, e)
        return False


# ---------------- 变量管理：占位符真实内容预览 ----------------
# 点击变量管理里的 {{占位符}} 时，按当前 Bot 的真实配置 / 本地数据 / 群信息
# 解析该字段此刻的真实内容；拿不到时返回 available=False，前端显示「暂未获取」。
_PV_MARK_OPEN = "@@TGBPV@@"
_PV_MARK_CLOSE = "@@/TGBPV@@"
_PV_CACHE: Dict[str, Any] = {}
_PV_CACHE_LOCK = threading.Lock()
_PV_CACHE_TTL = 20.0


def _pv_cache_get(key: str) -> Optional[Any]:
    with _PV_CACHE_LOCK:
        ent = _PV_CACHE.get(key)
    if not ent or (time.time() - float(ent.get("at") or 0)) > _PV_CACHE_TTL:
        return None
    return ent.get("v")


def _pv_cache_set(key: str, val: Any) -> None:
    with _PV_CACHE_LOCK:
        if len(_PV_CACHE) > 300:
            # 简单清理过期项，避免长时间运行后无限增长
            now = time.time()
            for k in [k for k, e in _PV_CACHE.items()
                      if now - float((e or {}).get("at") or 0) > _PV_CACHE_TTL]:
                _PV_CACHE.pop(k, None)
        _PV_CACHE[key] = {"at": time.time(), "v": val}


def _pv_result(name: str, value: str = "", available: bool = False,
               hint: str = "") -> Dict[str, Any]:
    return {"ok": True, "name": name, "value": str(value or ""),
            "available": bool(available), "hint": str(hint or "")}


def _pv_unavailable(name: str, hint: str) -> Dict[str, Any]:
    return _pv_result(name, "", False, hint or "暂未获取")


def _pv_base_event(bot_id: str) -> Dict[str, str]:
    """取最近一条真实消息，作为预览上下文（没有记录时返回空值）。"""
    ev = {"chat_id": "", "chat_type": "private", "user_id": "", "first_name": "",
          "username": "", "text": "", "message_id": "", "media_type": "",
          "file_id": "", "file_name": "", "caption": "", "command": "", "args": "",
          "_has_msg": ""}
    msgs: List[Dict[str, Any]] = []
    try:
        msgs = list_messages(bot_id, limit=30)
    except Exception:
        msgs = []
    pick = next((m for m in msgs if str(m.get("direction") or "") == "in"), None)
    if pick is None and msgs:
        pick = msgs[0]
    if not pick:
        return ev
    ev["_has_msg"] = "1"
    ev["chat_id"] = str(pick.get("chat_id") or "")
    ev["chat_type"] = str(pick.get("chat_type") or "private")
    ev["user_id"] = str(pick.get("user_id") or "")
    ev["first_name"] = str(pick.get("user_name") or "")
    ev["username"] = str(pick.get("username") or "")
    ev["text"] = str(pick.get("text") or "")
    ev["message_id"] = str(pick.get("message_id") or "")
    ev["media_type"] = str(pick.get("media_type") or "")
    ev["file_id"] = str(pick.get("file_id") or "")
    ev["file_name"] = str(pick.get("file_name") or "")
    if ev["text"].startswith("/"):
        _parts = ev["text"].split(None, 1)
        ev["command"] = _parts[0].split("@")[0]
        ev["args"] = _parts[1] if len(_parts) > 1 else ""
    return ev


def _pv_find_node(bot: Dict[str, Any], card_type: str) -> Optional[Dict[str, Any]]:
    """在 Bot 的各画布里找第一张该类型的卡片（取真实参数用于预览）。"""
    graphs: List[Dict[str, Any]] = []
    for cv in (bot.get("canvases") or []):
        g = cv.get("graph") if isinstance(cv, dict) else None
        if isinstance(g, dict):
            graphs.append(g)
    if isinstance(bot.get("graph"), dict):
        graphs.append(bot.get("graph"))
    for g in graphs:
        for n in (g.get("nodes") or []):
            if isinstance(n, dict) and n.get("type") == card_type:
                return n
    return None


def _pv_common_var(bot: Dict[str, Any], var_name: str,
                   base_ev: Dict[str, str]) -> Dict[str, Any]:
    bid = str(bot.get("id") or "")
    gv = get_bot_vars(bid)
    if var_name in ("vars.名称", "vars.*"):
        if not gv:
            return _pv_unavailable(var_name, "变量管理中尚未添加自定义变量")
        val = "\n".join("%s = %s" % (k, gv[k]) for k in sorted(gv))
        return _pv_result(var_name, val, True,
                          "变量管理中的自定义变量（共 %d 个）" % len(gv))
    if var_name.startswith("vars."):
        k = var_name[5:]
        if k in gv:
            return _pv_result(var_name, gv[k], True, "变量管理中的自定义变量")
        return _pv_unavailable(var_name, "变量管理中未定义该变量")
    if var_name == "bot_name":
        nm = str(bot.get("name") or "")
        return _pv_result(var_name, nm, bool(nm), "当前 Bot 名称") if nm \
            else _pv_unavailable(var_name, "未获取到 Bot 名称")
    hint_map = {
        "text": "最近一条收到的消息内容", "first_name": "最近一条消息的发送者昵称",
        "username": "最近一条消息的发送者用户名", "user_id": "最近一条消息的发送者 ID",
        "chat_id": "最近一条消息所在会话 ID", "message_id": "最近一条消息的 ID",
        "media_type": "最近一条消息的媒体类型", "file_id": "最近一条消息的媒体 file_id",
        "file_name": "最近一条消息的媒体文件名", "caption": "最近一条消息的媒体说明",
        "command": "最近一条命令消息的命令", "args": "最近一条命令消息的参数",
    }
    if var_name in hint_map:
        val = str(base_ev.get(var_name) or "")
        if val and base_ev.get("_has_msg"):
            return _pv_result(var_name, val, True, hint_map[var_name])
        return _pv_unavailable(var_name, "暂无可用消息记录（收到一次消息后即可显示）")
    return _pv_unavailable(var_name, "该变量在消息触发时才产生")


def _pv_marker_text(bot: Dict[str, Any], node: Dict[str, Any], field_key: str,
                    var_name: str, base_ev: Dict[str, str], callback: str = "") -> str:
    """把模板字段替换成标记模板，单卡片 dry_run 一次，用真实引擎计算占位符的值。"""
    p = dict(node.get("params") or {})
    for suf in ("_html", "_md", "_md2"):
        p.pop(field_key + suf, None)
    p[field_key] = _PV_MARK_OPEN + "{{" + var_name + "}}" + _PV_MARK_CLOSE
    if field_key == "admins_template":
        p["action"] = "管理员列表"
    node2 = dict(node)
    node2["params"] = p
    nid = str(node2.get("id") or "pv")
    trig = {"id": "__tgbpv_t", "x": 0, "y": 0, "label": "pv",
            "type": "trigger.callback" if callback else "trigger.command",
            "params": {"callback": ""} if callback else {"command": "/__tgbpv__"}}
    graph = {"nodes": [trig, node2], "edges": [{"from": "__tgbpv_t", "to": nid}]}
    b2 = dict(bot)
    b2["graph"] = graph
    b2["canvases"] = [{"name": "预览", "graph": graph}]
    b2.pop("_canvases", None)
    ev = {"chat_type": base_ev.get("chat_type") or "private",
          "chat_id": base_ev.get("chat_id") or "",
          "user_id": base_ev.get("user_id") or "",
          "first_name": base_ev.get("first_name") or "",
          "username": base_ev.get("username") or "",
          "message_id": base_ev.get("message_id") or "",
          "media_type": base_ev.get("media_type") or "",
          "file_id": base_ev.get("file_id") or "",
          "file_name": base_ev.get("file_name") or "",
          "caption": base_ev.get("caption") or "",
          "source": "sim"}
    if callback:
        ev.update({"type": "callback", "callback": callback, "text": "",
                   "command": "", "args": ""})
    else:
        ev.update({"type": "command", "command": "/__tgbpv__", "text": "/__tgbpv__"})
    try:
        res = _run_single_graph(b2, ev, dry_run=True)
    except Exception as e:
        _log.warning("模板变量预览推演失败（%s/%s）：%s", bot.get("id"), node.get("type"), e)
        return ""
    return "\n".join(str(x) for x in (res.get("replies") or []))


def _pv_extract(raw: str, var_name: str) -> str:
    if not raw:
        return ""
    m = re.search(re.escape(_PV_MARK_OPEN) + r"(.*?)" + re.escape(_PV_MARK_CLOSE), raw, re.S)
    if m:
        val = m.group(1)
    else:
        m2 = re.search(re.escape(_PV_MARK_OPEN) + r"(.*)$", raw, re.S)
        if not m2:
            return ""
        val = m2.group(1)
    val = val.strip("\n")
    if not val.strip() or val.strip() == "{{%s}}" % var_name:
        return ""
    return val


def _pv_chat_info(bot: Dict[str, Any], node: Dict[str, Any], var_name: str,
                  base_ev: Dict[str, str], rctx: Dict[str, Any]) -> Dict[str, Any]:
    bid = str(bot.get("id") or "")
    p = node.get("params") or {}
    chat = render_vars(str(p.get("chat_id") or ""), rctx).strip() or str(base_ev.get("chat_id") or "")
    uid = render_vars(str(p.get("user_id") or ""), rctx).strip()
    if var_name == "chat_id":
        return _pv_result(var_name, chat, bool(chat), "卡片配置 / 最近会话的群 ID") if chat \
            else _pv_unavailable(var_name, "尚未配置群 / 频道 ID，且暂无会话记录")
    if var_name == "user_id":
        return _pv_result(var_name, uid, bool(uid), "卡片「查询成员 ID」字段") if uid \
            else _pv_unavailable(var_name, "卡片未配置「查询成员 ID」")
    if var_name == "user_status":
        if not uid:
            return _pv_unavailable(var_name, "卡片未配置「查询成员 ID」")
        if not chat:
            return _pv_unavailable(var_name, "缺少群 / 频道 ID")
        token = secret.decrypt(str(bot.get("token") or ""))
        if not token:
            return _pv_unavailable(var_name, "尚未配置 Bot Token")
        ck = "ci_member:%s:%s:%s" % (bid, chat, uid)
        cached = _pv_cache_get(ck)
        if cached is None:
            chat_v: Any = int(chat) if chat.lstrip("-").isdigit() else chat
            uid_v: Any = int(uid) if uid.lstrip("-").isdigit() else uid
            try:
                r = call_api(token, "getChatMember",
                             {"chat_id": chat_v, "user_id": uid_v},
                             str(bot.get("api_base") or "https://api.telegram.org"),
                             str(bot.get("proxy") or ""), timeout=6)
            except Exception as e:
                r = {"ok": False, "error": str(e)}
            if r.get("ok"):
                cached = {"status": str((r.get("result") or {}).get("status") or ""),
                          "error": ""}
            else:
                cached = {"status": "", "error": str(r.get("error") or "查询失败")}
            _pv_cache_set(ck, cached)
        st = str((cached or {}).get("status") or "")
        if st:
            return _pv_result(var_name, st, True, "实时读取 Telegram 群成员身份")
        return _pv_unavailable(var_name, "未能获取成员身份：%s" % (
            (cached or {}).get("error") or "未知原因"))
    if var_name not in ("title", "type", "member_count", "description", "invite_link",
                        "pinned", "permissions"):
        return _pv_unavailable(var_name, "未知的占位符")
    if not chat:
        return _pv_unavailable(var_name, "尚未配置群 / 频道 ID，且暂无会话记录")
    ck = "ci:%s:%s" % (bid, chat)
    cached = _pv_cache_get(ck)
    if cached is None:
        token = secret.decrypt(str(bot.get("token") or ""))
        info: Dict[str, Any] = {}
        cnt: Any = None
        err = ""
        if token:
            chat_v = int(chat) if chat.lstrip("-").isdigit() else chat
            api_base = str(bot.get("api_base") or "https://api.telegram.org")
            proxy = str(bot.get("proxy") or "")
            try:
                r = call_api(token, "getChat", {"chat_id": chat_v},
                             api_base, proxy, timeout=6)
                if r.get("ok"):
                    info = r.get("result") if isinstance(r.get("result"), dict) else {}
                else:
                    err = str(r.get("error") or "查询群信息失败")
                r2 = call_api(token, "getChatMemberCount", {"chat_id": chat_v},
                              api_base, proxy, timeout=6)
                if r2.get("ok"):
                    cnt = r2.get("result")
            except Exception as e:
                err = str(e)
        else:
            err = "尚未配置 Bot Token"
        cached = {"info": info, "cnt": cnt, "err": err}
        _pv_cache_set(ck, cached)
    info = (cached or {}).get("info") or {}
    vals: Dict[str, str] = {}
    if info or (cached or {}).get("cnt") is not None:
        vals = _chat_info_vals(chat, info, (cached or {}).get("cnt"))
    else:
        # API 获取失败：回退本地已记录的群标题 / 类型
        try:
            for row in list_bot_chats(bid):
                if str(row.get("chat_id") or "") == str(chat):
                    tmap = {"group": "群组", "supergroup": "超级群", "channel": "频道"}
                    vals = {"title": str(row.get("title") or chat),
                            "type": tmap.get(str(row.get("chat_type") or ""), "会话")}
                    break
        except Exception:
            vals = {}
    val = str(vals.get(var_name) or "")
    if val and vals:
        hint = "实时读取 Telegram 群信息" if (info or (cached or {}).get("cnt") is not None) \
            else "读取本地记录的群信息（实时查询失败：%s）" % ((cached or {}).get("err") or "未知原因")
        return _pv_result(var_name, val, True, hint)
    return _pv_unavailable(var_name, "暂未获取到群信息%s" % (
        ("：" + (cached or {}).get("err")) if (cached or {}).get("err") else "（请确认机器人已加入该群）"))


def _pv_group_members(bot: Dict[str, Any], node: Dict[str, Any], var_name: str,
                      base_ev: Dict[str, str], rctx: Dict[str, Any]) -> Dict[str, Any]:
    bid = str(bot.get("id") or "")
    p = node.get("params") or {}
    chat = render_vars(str(p.get("chat_id") or ""), rctx).strip() or str(base_ev.get("chat_id") or "")
    if not chat:
        return _pv_unavailable(var_name, "尚未配置群 / 频道 ID，且暂无会话记录")
    if var_name == "chat_id":
        return _pv_result(var_name, chat, True, "卡片配置 / 最近会话的群 ID")
    q_mem = render_vars(str(p.get("q") or ""), rctx).strip()
    role_lbl = str(p.get("role") or "全部").strip()
    role_map = {"群主": "owner", "管理员": "admin", "机器人": "bot", "普通用户": "member"}
    role_key = role_map.get(role_lbl, "")
    try:
        lim = max(1, min(int(float(p.get("limit") or 50)), 200))
    except (TypeError, ValueError):
        lim = 50
    try:
        res = group_members_query(bid, chat, q_mem, role_key, lim, 0)
    except Exception as e:
        return _pv_unavailable(var_name, "读取群成员失败：%s" % str(e)[:80])
    rc = res.get("role_counts") or {}
    roles = "群主 %d / 管理员 %d / 机器人 %d / 普通用户 %d" % (
        int(rc.get("owner") or 0), int(rc.get("admin") or 0),
        int(rc.get("bot") or 0), int(rc.get("member") or 0))
    labels = {"owner": "群主", "admin": "管理员", "bot": "机器人", "member": "普通用户"}
    items = res.get("items") or []
    lines: List[str] = []
    for x in items:
        nm = str(x.get("first_name") or "") or (
            ("@" + str(x.get("username") or "")) if x.get("username")
            else ("用户 " + str(x.get("user_id") or "")))
        role_l = labels.get(str(x.get("role") or "member"), "普通用户")
        last_t = float(x.get("last_time") or 0)
        tm_s = time.strftime("%Y-%m-%d %H:%M", time.localtime(last_t)) if last_t > 0 else "暂无发言"
        lines.append("• %s [%s]%s · ID %s · 发言 %d 条 · %s" % (
            nm, role_l,
            ((" @" + str(x.get("username") or "")) if x.get("username") else ""),
            str(x.get("user_id") or ""), int(x.get("messages") or 0), tm_s))
    if not items:
        lines.append("（没有符合条件的已知成员）")
    if res.get("admins_known") is False:
        lines.append("⚠ 暂时无法读取群管理员表，群主与管理员可能显示为普通用户")
    vals = {"total": str(int(res.get("total") or 0)), "roles": roles,
            "list": "\n".join(lines), "chat_id": chat}
    val = str(vals.get(var_name) or "")
    if val:
        return _pv_result(var_name, val, True, "读取本地群成员记录（共 %d 人）" % int(res.get("total") or 0))
    return _pv_unavailable(var_name, "未知的占位符")


def _pv_group_admins(bot: Dict[str, Any], node: Dict[str, Any], var_name: str,
                     base_ev: Dict[str, str], rctx: Dict[str, Any]) -> Dict[str, Any]:
    bid = str(bot.get("id") or "")
    p = node.get("params") or {}
    chat = render_vars(str(p.get("chat_id") or ""), rctx).strip() or str(base_ev.get("chat_id") or "")
    if not chat:
        return _pv_unavailable(var_name, "尚未配置群 / 频道 ID，且暂无会话记录")
    if var_name == "chat_id":
        return _pv_result(var_name, chat, True, "卡片配置 / 最近会话的群 ID")
    if var_name not in ("count", "list", "names"):
        return _pv_unavailable(var_name, "未知的占位符")
    try:
        admins = _group_admins_cached(bid, chat)
    except Exception as e:
        admins = {}
        _log.warning("预览管理员列表失败：%s", e)
    if not admins:
        return _pv_unavailable(var_name, "暂未获取到管理员列表（机器人需在群内且为管理员）")
    lines: List[str] = []
    names: List[str] = []
    for _uid, ad in admins.items():
        nm = str(ad.get("name") or ad.get("username") or _uid or "")
        role = "群主" if ad.get("role") == "owner" else (
            "管理员" + (" · " + str(ad.get("title")) if ad.get("title") else ""))
        lines.append("• %s（%s）" % (nm, role))
        names.append(nm)
    vals = {"count": str(len(admins)), "list": "\n".join(lines),
            "names": "、".join(names)}
    val = str(vals.get(var_name) or "")
    return _pv_result(var_name, val, bool(val), "读取群管理员列表（%d 人）" % len(admins)) \
        if val else _pv_unavailable(var_name, "暂未获取到管理员列表")


def _pv_lottery(bot: Dict[str, Any], node: Dict[str, Any], var_name: str,
                base_ev: Dict[str, str], rctx: Dict[str, Any]) -> Dict[str, Any]:
    bid = str(bot.get("id") or "")
    p = node.get("params") or {}
    flow = str(p.get("flow") or "即时开奖")
    if flow != "发起抽奖":
        try:
            lres = _lottery_run(p, rctx, 0)
        except Exception as e:
            return _pv_unavailable(var_name, "抽奖参数推演失败：%s" % str(e)[:80])
        wins = lres.get("winners") or []
        vals = {
            "title": str(lres.get("title") or ""), "mode": str(lres.get("mode") or ""),
            "total": str(lres.get("total", 0)), "count": str(len(wins)),
            "winners": "、".join(str(w) for w in wins),
            "list": "\n".join("• " + str(w) for w in wins),
            "range": "%s-%s" % (lres.get("lo", ""), lres.get("hi", "")),
            "error": str(lres.get("error") or ""),
            "reason": str(lres.get("error") or ""),
        }
        if var_name in ("desc", "join", "draw", "prizes", "status"):
            return _pv_unavailable(var_name, "仅「发起抽奖」模式可用")
        val = str(vals.get(var_name) or "")
        if val:
            return _pv_result(var_name, val, True, "按当前卡片配置的即时开奖结果（随机抽取每次刷新）")
        why = {"winners": "当前没有中奖名单", "list": "当前没有中奖名单",
               "error": "本次开奖没有错误"}.get(var_name, "暂未获取")
        return _pv_unavailable(var_name, why)
    # 发起抽奖：优先读当前进行中 / 已开奖的活动会话，无会话则按卡片当前配置预览
    try:
        cfg = _lot_campaign_params(p, rctx)
    except Exception as e:
        return _pv_unavailable(var_name, "抽奖参数解析失败：%s" % str(e)[:80])
    state: Dict[str, Any] = {"participants": [], "msg_counts": {}}
    status = "open"
    reason = ""
    nid = str(node.get("id") or "")
    k = _lottery_session_key(nid, str(rctx.get("chat_id") or ""), cfg.get("tag") or "0")
    try:
        row = _lot_session_get(bid, k)
    except Exception:
        row = None
    hint = "按当前卡片配置预览（尚未发起抽奖）"
    if row:
        try:
            stored_state = json.loads(str(row.get("state") or "{}"))
            if isinstance(stored_state, dict):
                state = stored_state
        except Exception:
            pass
        try:
            stored_cfg = json.loads(str(row.get("params") or "{}"))
            if isinstance(stored_cfg, dict) and stored_cfg:
                cfg = dict(cfg, **stored_cfg)
        except Exception:
            pass
        status = str(row.get("status") or "open")
        hint = "读取当前抽奖活动数据（%s）" % ("已开奖" if status == "drawn" else "进行中")
    elif cfg.get("join_mode") == "按名单参与":
        for nm, wt in _lottery_entries(cfg.get("participants") or "",
                                       cfg.get("mode") == "权重抽取"):
            state["participants"].append({"id": "", "name": nm, "w": wt, "n": 1})
    jm = cfg.get("join_mode") or "点击按钮参与"
    if jm == "点击按钮参与":
        join_txt = "点击下方「" + str(cfg.get("join_btn", "🎉 我要参与")) + "」报名"
    elif jm == "发送关键词参与":
        join_txt = "发送「" + str(cfg.get("keyword", "我要抽奖")) + "」报名"
    elif jm == "按钮+关键词":
        join_txt = "点「" + str(cfg.get("join_btn", "🎉 我要参与")) + "」或发送「" + \
                   str(cfg.get("keyword", "我要抽奖")) + "」报名"
    elif jm == "群消息计数参与":
        join_txt = "在本群发言满 " + str(cfg.get("min_messages", 10)) + " 条自动获得参与资格"
    else:
        join_txt = "按预设名单参与"
    dt = cfg.get("draw_trigger") or "满足人数开奖"
    if dt == "指定时间开奖":
        draw_txt = _lottery_fmt_time(cfg.get("draw_at")) or str(cfg.get("draw_time") or "指定时间")
        draw_txt += " 自动开奖"
    elif dt == "满足人数开奖":
        draw_txt = "满 " + str(cfg.get("target_count", 10)) + " 人自动开奖"
    elif dt == "时间或人数先到":
        draw_txt = "满 " + str(cfg.get("target_count", 10)) + " 人或 " + (
            _lottery_fmt_time(cfg.get("draw_at")) or str(cfg.get("draw_time") or "指定时间")) + " 先到即开奖"
    else:
        draw_txt = "由管理员手动开奖（「" + str(cfg.get("draw_btn", "🏁 立即开奖")) + "」）"
    prize_lines: List[str] = []
    for pz in (cfg.get("prizes") or []):
        if not isinstance(pz, dict):
            continue
        try:
            pq = max(1, int(pz.get("qty") or 1))
        except (TypeError, ValueError):
            pq = 1
        pval = str(pz.get("value") or "").strip()
        prize_lines.append("🏅 " + str(pz.get("name") or "奖品") + " ×" + str(pq) +
                           (("（价值 " + pval + "）") if pval else ""))
    winners = (state.get("winners") or []) if status == "drawn" else []
    vals = {
        "title": str(cfg.get("title") or "🎉 抽奖活动"),
        "desc": str(cfg.get("desc") or ""),
        "mode": str(cfg.get("mode") or "随机抽取"),
        "total": str(len(state.get("participants") or [])),
        "count": str(cfg.get("count", 1)),
        "winners": "、".join(str(w) for w in winners),
        "list": "\n".join("• " + str(w) for w in winners),
        "prizes": "\n".join(prize_lines),
        "join": join_txt, "draw": draw_txt, "reason": str(reason or ""),
        "status": status, "range": str(cfg.get("range") or "1-100"),
        "error": "",
    }
    if var_name == "error":
        return _pv_unavailable(var_name, "仅即时开奖失败时才有值")
    val = str(vals.get(var_name) or "")
    if val:
        return _pv_result(var_name, val, True, hint)
    why = {"winners": "尚未开奖（暂无中奖名单）", "list": "尚未开奖（暂无中奖名单）",
           "desc": "卡片未填写活动说明"}.get(var_name, "暂未获取")
    return _pv_unavailable(var_name, why)


def preview_template_var(bot_id: str, card_type: str = "", var_name: str = "",
                         field_key: str = "") -> Dict[str, Any]:
    """变量管理中点击占位符：返回该字段此刻的真实内容；无内容返回 available=False。"""
    bot_id = str(bot_id or "").strip()
    card_type = str(card_type or "").strip()
    var_name = str(var_name or "").strip()
    field_key = str(field_key or "").strip()
    if not bot_id:
        return {"ok": False, "error": "缺少 Bot ID"}
    if not var_name:
        return {"ok": False, "error": "缺少变量名"}
    bot = get_bot(bot_id, include_token=True)
    if not bot:
        return {"ok": False, "error": "Bot 不存在或已删除"}
    base_ev = _pv_base_event(bot_id)
    rctx: Dict[str, Any] = dict(base_ev)
    rctx["vars"] = dict(get_bot_vars(bot_id))
    rctx["bot_id"] = bot_id
    rctx["bot_name"] = str(bot.get("name") or "")
    # 通用变量 / 自定义变量
    if card_type in ("", "__common") or var_name in ("vars.名称", "vars.*") \
            or var_name.startswith("vars."):
        return _pv_common_var(bot, var_name, base_ev)
    card = next((c for c in TEMPLATE_VAR_CARDS if c["type"] == card_type), None)
    if not card:
        return _pv_unavailable(var_name, "未知的卡片类型")
    fdef = None
    for f in card.get("fields") or []:
        if f.get("key") == field_key:
            fdef = f
            break
    if fdef is None:
        for f in card.get("fields") or []:
            if any(v.get("name") == var_name for v in (f.get("vars") or [])):
                fdef = f
                break
    if fdef is None:
        return _pv_unavailable(var_name, "该卡片没有这个占位符")
    node = _pv_find_node(bot, card_type)
    card_name = str((NODE_MAP.get(card_type) or {}).get("name") or card_type)
    if not node:
        return _pv_unavailable(var_name, "当前 Bot 画布中没有「%s」卡片，请先添加并配置" % card_name)
    if card_type == "action.save_db":
        if var_name == "text":
            val = str(base_ev.get("text") or "")
            return _pv_result(var_name, val, bool(val), "最近一条收到的消息内容") if val \
                else _pv_unavailable(var_name, "暂无消息记录（收到一次消息后即可显示）")
        if var_name == "first_name":
            val = str(base_ev.get("first_name") or "")
            return _pv_result(var_name, val, bool(val), "最近一条消息的发送者昵称") if val \
                else _pv_unavailable(var_name, "暂无消息记录（收到一次消息后即可显示）")
        return _pv_unavailable(var_name, "未知的占位符")
    if card_type == "action.chat_info":
        return _pv_chat_info(bot, node, var_name, base_ev, rctx)
    if card_type == "action.group_members":
        return _pv_group_members(bot, node, var_name, base_ev, rctx)
    if card_type == "action.group_settings" and fdef.get("key") == "admins_template":
        return _pv_group_admins(bot, node, var_name, base_ev, rctx)
    if card_type == "action.lottery":
        return _pv_lottery(bot, node, var_name, base_ev, rctx)
    callback = ""
    if card_type == "action.user_manage" and fdef.get("key") == "tpl_list":
        callback = "uman:%s:list:0" % str(node.get("id") or "")
    raw = _pv_marker_text(bot, node, str(fdef.get("key") or "template"),
                          var_name, base_ev, callback=callback)
    val = _pv_extract(raw, var_name)
    if not val:
        return _pv_unavailable(var_name, "暂未获取到该字段内容（可能尚未配置或本次触发生成）")
    if card_type == "action.invite_link" and "+EXAMPLE" in val:
        return _pv_unavailable(var_name, "邀请链接需实际执行卡片创建后才有值")
    hint = "按当前卡片真实配置 / 本地数据计算"
    if card_type == "action.user_manage":
        hint = "读取 Bot 本地用户数据（%s）" % (
            "列表首屏" if fdef.get("key") == "tpl_list" else "统计页")
    return _pv_result(var_name, val, True, hint)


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


def _parse_table_columns_spec(raw: Any) -> List[Dict[str, Any]]:
    """解析「创建数据表」卡片的字段定义：支持 JSON 数组 / 对象，或每行「字段名 类型 [主键] [非空]」。"""
    if isinstance(raw, list):
        return [x for x in raw if isinstance(x, dict)]
    s = str(raw or "").strip()
    if not s:
        return []
    if s[0] in "[{":
        obj = _json_loads(s, None)
        if isinstance(obj, list):
            return [x for x in obj if isinstance(x, dict)]
        if isinstance(obj, dict):
            out_j: List[Dict[str, Any]] = []
            for k, v in obj.items():
                nm = str(k or "").strip()
                if not nm:
                    continue
                if isinstance(v, dict):
                    d = dict(v)
                    d.setdefault("name", nm)
                    out_j.append(d)
                else:
                    out_j.append({"name": nm, "type": str(v or "TEXT")})
            return out_j
        return []
    out: List[Dict[str, Any]] = []
    for line in s.replace("\r", "").split("\n"):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = [x for x in re.split(r"[\s,，:：]+", line) if x]
        if not parts:
            continue
        nm = parts[0]
        tp = "TEXT"
        pk = False
        notnull = False
        for tok in parts[1:]:
            up = tok.upper()
            if up in _BOT_TBL_TYPES:
                tp = up
            elif up in ("PK", "PRIMARY", "PRIMARYKEY", "主键"):
                pk = True
            elif up in ("NOTNULL", "NOT", "NULL", "NN", "非空"):
                notnull = True
            elif re.match(r"^(INT|BIGINT|SMALLINT|TINYINT)", up):
                tp = "INTEGER"
            elif re.match(r"^(FLOAT|DOUBLE|DECIMAL|REAL|NUM)", up):
                tp = "REAL"
            elif re.match(r"^(BOOL|BIT)", up):
                tp = "INTEGER"
            elif re.match(r"^(BLOB|BINARY)", up):
                tp = "BLOB"
            elif re.match(r"^(VARCHAR|CHAR|TEXT|STR|DATE|TIME|JSON)", up):
                tp = "TEXT"
        out.append({"name": nm, "type": tp, "pk": pk, "notnull": notnull})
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


# ---------------------------------------------------------------------------
# Bot 独立库自定义数据表（「创建数据表」卡片 / 保存节点表单创建；保存类节点可选目标表写入）
# ---------------------------------------------------------------------------
_BOT_TBL_NAME_RE = re.compile(r"^[A-Za-z_\u4e00-\u9fff][A-Za-z0-9_\u4e00-\u9fff]{0,47}$")
_BOT_TBL_TYPES = ("TEXT", "INTEGER", "REAL", "BLOB", "NUMERIC")


def _bot_tbl_name_ok(name: str) -> bool:
    return bool(_BOT_TBL_NAME_RE.match(str(name or "").strip()))


def _is_system_bot_table(name: str) -> bool:
    n = str(name or "").strip().lower()
    return n.startswith("tgbot_") or n.startswith("sqlite_")


def _q_ident(name: str) -> str:
    return '"' + str(name or "").replace('"', '""') + '"'


def _bot_table_columns(bot_id: str, table: str) -> List[Dict[str, Any]]:
    """读取 Bot 独立库某张表的列结构（PRAGMA table_info）；表不存在返回空列表。"""
    tbl = str(table or "").strip()
    if not bot_id or not tbl or not _bot_tbl_name_ok(tbl):
        return []
    _ensure_bot_data(bot_id)
    conn = _bot_conn(bot_id)
    try:
        rows = conn.execute("PRAGMA table_info(%s)" % _q_ident(tbl)).fetchall()
        return [{
            "name": str(r["name"] or ""),
            "type": str(r["type"] or ""),
            "notnull": bool(r["notnull"]),
            "default": "" if r["dflt_value"] is None else str(r["dflt_value"]),
            "pk": bool(r["pk"]),
            "extra": "",
        } for r in rows]
    except Exception as e:
        _log.warning("读取 Bot 数据表结构失败：%s", e)
        return []
    finally:
        conn.close()


def _bot_table_exists(bot_id: str, table: str) -> bool:
    tbl = str(table or "").strip()
    if not bot_id or not tbl:
        return False
    _ensure_bot_data(bot_id)
    conn = _bot_conn(bot_id)
    try:
        r = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                         (tbl,)).fetchone()
        return bool(r)
    finally:
        conn.close()


def bot_tables(bot_id: str) -> List[Dict[str, Any]]:
    """列出 Bot 独立库全部表（含行数、列结构与是否系统表），供保存节点选表与数据库管理使用。"""
    if not bot_id:
        return []
    _ensure_bot_data(bot_id)
    conn = _bot_conn(bot_id)
    try:
        names = [str(r[0]) for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' "
            "ORDER BY name").fetchall()]
    finally:
        conn.close()
    out: List[Dict[str, Any]] = []
    for nm in names:
        try:
            c2 = _bot_conn(bot_id)
            try:
                cnt = int(c2.execute("SELECT COUNT(*) FROM %s" % _q_ident(nm)).fetchone()[0])
            finally:
                c2.close()
        except Exception:
            cnt = None
        out.append({"name": nm, "rows": cnt, "system": _is_system_bot_table(nm),
                    "columns": _bot_table_columns(bot_id, nm)})
    return out


def create_bot_table(bot_id: str, table: str, columns: Any, auto_id: bool = True) -> Dict[str, Any]:
    """在 Bot 独立库中创建自定义固定字段表；字段名/表名严格白名单校验。"""
    if not bot_id:
        return {"ok": False, "error": "缺少 Bot 标识"}
    tbl = str(table or "").strip()
    if not _bot_tbl_name_ok(tbl):
        return {"ok": False,
                "error": "表名不合法：仅支持字母、数字、下划线、中文，且不能以数字开头（最多 48 字符）"}
    if _is_system_bot_table(tbl):
        return {"ok": False, "error": "tgbot_ 开头为内置系统表前缀，请换一个表名"}
    _ensure_bot_data(bot_id)
    if _bot_table_exists(bot_id, tbl):
        return {"ok": False, "error": "数据表已存在：" + tbl}
    cols: List[Dict[str, Any]] = []
    seen = set()
    for raw in (columns if isinstance(columns, list) else []):
        if not isinstance(raw, dict):
            continue
        nm = str(raw.get("name") or "").strip()
        if not nm:
            continue
        tp = str(raw.get("type") or "TEXT").strip().upper()
        if not _bot_tbl_name_ok(nm):
            return {"ok": False, "error": "字段名不合法：%s（仅支持字母、数字、下划线、中文）" % nm[:40]}
        if nm.lower() in ("rowid", "oid", "_rowid_"):
            return {"ok": False, "error": "字段名不可使用 SQLite 保留名：%s" % nm}
        if nm.lower() in seen:
            return {"ok": False, "error": "字段名重复：%s" % nm}
        seen.add(nm.lower())
        cols.append({
            "name": nm,
            "type": tp if tp in _BOT_TBL_TYPES else "TEXT",
            "pk": bool(raw.get("pk")),
            "notnull": bool(raw.get("notnull") or raw.get("not_null")),
            "default": str(raw.get("default") or "").strip(),
        })
    if not cols:
        return {"ok": False, "error": "请至少添加一个字段"}
    has_pk = any(c["pk"] for c in cols)
    defs: List[str] = []
    if auto_id and not has_pk:
        defs.append('"id" INTEGER PRIMARY KEY AUTOINCREMENT')
    for c in cols:
        part = "%s %s" % (_q_ident(c["name"]), c["type"])
        if c["pk"]:
            part += " PRIMARY KEY"
        if c["notnull"]:
            part += " NOT NULL"
        df = c["default"]
        if df:
            up = df.upper()
            if re.match(r"^-?\d+(\.\d+)?$", df):
                part += " DEFAULT " + df
            elif up in ("NULL", "CURRENT_TIMESTAMP", "CURRENT_DATE", "CURRENT_TIME"):
                part += " DEFAULT " + up
            else:
                part += " DEFAULT '" + df.replace("'", "''") + "'"
        defs.append(part)
    sql = "CREATE TABLE %s (%s)" % (_q_ident(tbl), ", ".join(defs))
    try:
        with _bot_tx(bot_id) as conn:
            conn.execute(sql)
        return {"ok": True, "table": tbl, "columns": _bot_table_columns(bot_id, tbl)}
    except Exception as e:
        _log.warning("创建 Bot 数据表失败：%s", e)
        return {"ok": False, "error": "创建数据表失败：" + _zh_err(e, "请检查表名与字段定义")}


def drop_bot_table(bot_id: str, table: str) -> Dict[str, Any]:
    """删除 Bot 独立库的自定义数据表（tgbot_ 开头的内置系统表禁止删除）。"""
    tbl = str(table or "").strip()
    if not tbl or not _bot_tbl_name_ok(tbl):
        return {"ok": False, "error": "表名不合法"}
    if _is_system_bot_table(tbl):
        return {"ok": False, "error": "内置系统表禁止删除：" + tbl}
    if not bot_id or not _bot_table_exists(bot_id, tbl):
        return {"ok": False, "error": "数据表不存在：" + tbl}
    try:
        with _bot_tx(bot_id) as conn:
            conn.execute("DROP TABLE %s" % _q_ident(tbl))
        return {"ok": True, "table": tbl}
    except Exception as e:
        _log.warning("删除 Bot 数据表失败：%s", e)
        return {"ok": False, "error": "删除数据表失败：" + _zh_err(e, "请稍后重试")}


def _insert_bot_table(bot_id: str, table: str, columns: Dict[str, str]) -> str:
    """向 Bot 独立库的自定义表参数化 INSERT；返回空串表示成功，否则返回中文错误。"""
    tbl = str(table or "").strip()
    if not _bot_tbl_name_ok(tbl):
        return "目标表名不合法：" + tbl[:40]
    pairs = [(str(k).strip(), "" if v is None else str(v)) for k, v in (columns or {}).items()
             if str(k).strip()]
    if not pairs:
        return "目标表没有可写入的字段"
    sql = "INSERT INTO %s (%s) VALUES (%s)" % (
        _q_ident(tbl), ", ".join(_q_ident(k) for k, _ in pairs),
        ", ".join("?" for _ in pairs))
    try:
        with _bot_tx(bot_id) as conn:
            conn.execute(sql, [v[:MAX_TEXT] for _, v in pairs])
        return ""
    except Exception as e:
        _log.warning("写入 Bot 自定义数据表失败：%s", e)
        return "写入数据表失败：" + _zh_err(e, "请检查表结构与字段类型")


def _bot_table_write_cols(bot: Dict[str, Any], table: str, map_ctx: Dict[str, Any], tag: str,
                          overrides: Optional[Dict[str, str]] = None,
                          extra_col_val: str = "") -> Tuple[Dict[str, str], str]:
    """按列名自动匹配出写入自定义表的列值；返回 (columns, 中文错误)。"""
    cols = _bot_table_columns(str(bot.get("id") or ""), table)
    if not cols:
        return {}, "数据表不存在：%s（请先添加「创建数据表」卡片或在保存节点表单中新建该表）" % table
    ov = overrides or {}
    out: Dict[str, str] = {}
    for c in cols:
        nm = str(c.get("name") or "")
        v, _src = _auto_field_value(c, bot, map_ctx, tag)
        if nm == "extra" and extra_col_val:
            v = extra_col_val
        if nm in ov:
            v = ov[nm]
        if v is not None:
            out[nm] = str(v)
    return out, ""


def _run_save_to_bot_table(bot: Dict[str, Any], ctx: Dict[str, Any], table: str, tag: str,
                           content: str, kind: str, extra_kv: Optional[Dict[str, Any]],
                           dry_run: bool, step: Dict[str, Any],
                           overrides: Optional[Dict[str, str]] = None) -> str:
    """保存类节点写入 Bot 独立库自定义表：按列名自动匹配 + 留痕；返回错误信息（空串成功）。"""
    extra_kv = extra_kv or {}
    map_ctx = dict(ctx)
    for k, v in extra_kv.items():
        if str(k).strip():
            map_ctx[str(k).strip()] = "" if v is None else str(v)
    map_ctx["text"] = (content or "")[:MAX_TEXT]
    map_ctx["content"] = (content or "")[:MAX_TEXT]
    map_ctx["tag"] = tag
    map_ctx["kind"] = kind
    extra_json = json.dumps(extra_kv, ensure_ascii=False) if extra_kv else ""
    cols, werr = _bot_table_write_cols(bot, table, map_ctx, tag,
                                       overrides=overrides, extra_col_val=extra_json)
    if werr:
        step["status"] = "err"
        step["detail"] = werr
        return werr
    if not cols:
        step["status"] = "err"
        step["detail"] = ("数据表 %s 没有可自动匹配的字段：请让字段名与消息变量同名"
                          "（content / chat_id / first_name / username / tag / created_at 等），"
                          "或在「附加字段」里用同名字段补充") % table
        return step["detail"]
    trace_extra = {"table": table, "fields": list(cols.keys()), "auto": True}
    trace_content = cols.get("content") or cols.get("text") or \
        json.dumps(cols, ensure_ascii=False)[:MAX_TEXT]
    chat_v = cols.get("chat_id", ctx.get("chat_id", ""))
    first_v = cols.get("first_name", ctx.get("first_name", ""))
    user_v = cols.get("username", ctx.get("username", ""))
    if dry_run:
        add_saved(bot.get("id", ""), kind, tag, trace_content, chat_v, first_v, user_v,
                  trace_extra, "builtin/" + table, bot_name=ctx.get("bot_name", ""),
                  dry_run=True)
        step["detail"] = "推演写入数据表 %s（%d 个字段，已记入保存记录，未实际写入）" % (
            table, len(cols))
        return ""
    werr2 = _insert_bot_table(str(bot.get("id") or ""), table, cols)
    if werr2:
        step["status"] = "err"
        step["detail"] = werr2
        return werr2
    add_saved(bot.get("id", ""), kind, tag, trace_content, chat_v, first_v, user_v,
              trace_extra, "builtin/" + table, bot_name=ctx.get("bot_name", ""))
    step["detail"] = "已写入数据表 %s（%d 个字段：%s）" % (
        table, len(cols), ", ".join(list(cols)[:6]))
    return ""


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


def preview_db_columns(conn_id: str, table: str, overrides: Optional[Dict[str, str]] = None,
                       bot_id: str = "") -> Dict[str, Any]:
    """预览「按字段名自动存」的匹配结果（使用示例值，不写库），供前端属性面板展示。
    conn_id 为空表示本 Bot 独立库：tgbot_saved 走固定字段，其余表按自定义表的真实列结构匹配。"""
    tag = "数据库写入"
    sample = {"text": "示例消息内容", "chat_id": "123456789", "first_name": "示例用户",
              "username": "demo_user", "command": "/start", "args": "", "callback": "",
              "media_type": "", "file_id": "", "file_name": "", "caption": "",
              "member_names": "", "message_id": "1001", "bot_name": "示例 Bot",
              "http_response": "", "vars": {}}
    overrides = overrides or {}
    if not conn_id:
        tbl = str(table or "").strip() or "tgbot_saved"
        if tbl == "tgbot_saved":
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
        cols = _bot_table_columns(str(bot_id or ""), tbl)
        if not cols:
            return {"ok": False,
                    "error": "内置数据表中不存在表「%s」，请先添加「创建数据表」卡片或在保存节点表单中新建该表" % tbl}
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
        return {"ok": True, "table": tbl, "columns": rows, "skipped": skipped, "sample": True}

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


_MEMBER_CHANGE_LABELS = {
    "join": "加入群组", "leave": "退出群组", "kicked": "被移出群组",
    "promote": "设为管理员", "demote": "取消管理员",
    "restrict": "被禁言", "unrestrict": "解除禁言", "other": "状态变更",
}
_CHANGE_ALIASES = {
    "trigger.chat_member": {
        "join": "join", "加入群组": "join", "入群": "join",
        "leave": "leave", "退出群组": "leave", "退群": "leave",
        "kicked": "kicked", "被移出群组": "kicked", "被移出群聊": "kicked", "被踢": "kicked",
        "promote": "promote", "设为管理员": "promote",
        "demote": "demote", "取消管理员": "demote",
        "restrict": "restrict", "被禁言": "restrict", "禁言": "restrict",
        "unrestrict": "unrestrict", "解除禁言": "unrestrict",
        "other": "other", "其他变动": "other",
    },
    "trigger.my_chat_member": {
        "join": "join", "机器人被加入": "join", "被加入": "join",
        "leave": "leave", "机器人退出群组": "leave",
        "kicked": "kicked", "机器人被移出": "kicked",
        "promote": "promote", "机器人被设为管理员": "promote",
        "demote": "demote", "机器人被取消管理员": "demote",
        "restrict": "restrict", "机器人被禁言": "restrict",
        "unrestrict": "unrestrict", "机器人被解除禁言": "unrestrict",
        "other": "other", "其他变动": "other",
    },
    "trigger.chat_change": {
        "title": "title", "群名称变更": "title",
        "photo": "photo", "群头像变更": "photo",
        "photo_delete": "photo_delete", "群头像删除": "photo_delete",
    },
    "trigger.video_chat": {
        "started": "started", "聊天开始": "started",
        "ended": "ended", "聊天结束": "ended",
        "scheduled": "scheduled", "聊天预约": "scheduled",
        "invited": "invited", "邀请成员": "invited",
    },
    "trigger.forum_topic": {
        "created": "created", "话题创建": "created",
        "edited": "edited", "话题编辑": "edited",
        "closed": "closed", "话题关闭": "closed",
        "reopened": "reopened", "话题重开": "reopened",
        "hidden": "hidden", "话题隐藏": "hidden",
        "unhidden": "unhidden", "话题显示": "unhidden",
    },
    "trigger.message_reaction": {
        "added": "added", "添加表情": "added",
        "removed": "removed", "移除表情": "removed",
        "changed": "changed", "表情变更": "changed",
        "other": "other", "其他变动": "other",
    },
    "trigger.business_connection": {
        "enabled": "enabled", "已连接": "enabled",
        "disabled": "disabled", "已断开": "disabled",
        "other": "other", "其他变动": "other",
    },
}
_ANY_CHANGE_VALUES = ("", "any", "all", "任意变动", "任意变更", "任意事件", "全部", "不限")


def _chat_filter_match(raw: Any, event: Dict[str, Any]) -> bool:
    """按 Chat ID 过滤：留空匹配全部；支持逗号 / 空格分隔多个 ID。"""
    s = str(raw or "").strip()
    if not s:
        return True
    cid = str(event.get("chat_id") or "").strip()
    if not cid:
        return False
    for part in re.split(r"[\s,，;；]+", s):
        if part and part == cid:
            return True
    return False


def _change_filter_match(node_type: str, raw: Any, event: Dict[str, Any]) -> bool:
    """按变动类型过滤：参数支持中文标签或英文编码，事件 change 为编码。"""
    want = str(raw or "").strip()
    if want in _ANY_CHANGE_VALUES or not want:
        return True
    aliases = _CHANGE_ALIASES.get(node_type) or {}
    w = aliases.get(want, want.lower())
    got = str(event.get("change") or "").strip()
    g = aliases.get(got, got.lower())
    return bool(g) and w == g


def _member_change_code(old: Dict[str, Any], new: Dict[str, Any]) -> str:
    """比较 ChatMember 新旧状态，归一化为成员变动类型编码。"""
    old = old if isinstance(old, dict) else {}
    new = new if isinstance(new, dict) else {}
    ost = str(old.get("status") or "left")
    nst = str(new.get("status") or "left")
    if ost in ("left", "kicked") and nst in ("member", "restricted", "administrator", "creator"):
        return "join"
    if nst == "kicked":
        return "kicked"
    if nst == "left":
        return "leave"
    if nst in ("administrator", "creator") and ost not in ("administrator", "creator"):
        return "promote"
    if nst == "restricted":
        if ost == "restricted":
            old_ok = bool(old.get("can_send_messages", True))
            new_ok = bool(new.get("can_send_messages", False))
            if new_ok and not old_ok:
                return "unrestrict"
        return "restrict"
    if ost == "restricted":
        return "unrestrict"
    if ost in ("administrator", "creator") and nst not in ("administrator", "creator"):
        return "demote"
    return "other"


def _member_change_event(upd: Dict[str, Any], key: str, ev_type: str) -> Dict[str, Any]:
    """把 chat_member / my_chat_member 更新归一化为触发器事件。"""
    cm = upd.get(key) or {}
    old = cm.get("old_chat_member") or {}
    new = cm.get("new_chat_member") or {}
    chat = cm.get("chat") or {}
    member = new.get("user") or old.get("user") or (upd.get("from") or {})
    actor = cm.get("from") or upd.get("from") or {}
    change = _member_change_code(old, new)
    label = _MEMBER_CHANGE_LABELS.get(change, "状态变更")
    nm = str(member.get("first_name") or member.get("last_name") or member.get("username") or "").strip()
    if ev_type == "my_chat_member":
        text = "机器人状态：" + label
        nm = nm or str(chat.get("title") or "机器人")
    else:
        text = "成员变动：" + (nm + " " if nm else "") + label
    return {
        "type": ev_type, "source": "telegram",
        "chat_id": str(chat.get("id") or ""),
        "chat_type": str(chat.get("type") or ""),
        "message_id": "", "user_id": str(member.get("id") or ""),
        "first_name": nm, "username": str(member.get("username") or ""),
        "command": "", "args": "", "text": text,
        "media_type": "", "file_id": "", "file_name": "", "caption": "",
        "member_names": nm, "change": change, "change_label": label,
        "old_status": str(old.get("status") or ""), "new_status": str(new.get("status") or ""),
        "operator_id": str(actor.get("id") or ""),
        "operator_name": str(actor.get("first_name") or actor.get("username") or ""),
        "old_chat_id": "", "new_chat_id": "", "new_title": "",
        "pinned_text": "", "pinned_message_id": "", "topic_name": "",
        "update": upd,
    }


def _keyword_filter_match(p: Dict[str, Any], text: str) -> bool:
    """按「匹配方式 + 关键字 / 正则」过滤文本（模式 all 时忽略关键字）。"""
    mode = str(p.get("mode") or "all")
    kw = str(p.get("keyword") or "").strip()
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
        return event.get("type") == "newmember" and _chat_filter_match(p.get("chat_filter"), event)
    if t == "trigger.join_request":
        if event.get("type") != "join_request":
            return False
        return _chat_filter_match(p.get("chat_filter"), event)
    if t == "trigger.left_member":
        return event.get("type") == "left_member" and _chat_filter_match(p.get("chat_filter"), event)
    if t in ("trigger.chat_member", "trigger.my_chat_member", "trigger.chat_change",
             "trigger.video_chat", "trigger.forum_topic"):
        if event.get("type") != t[len("trigger."):]:
            return False
        if not _chat_filter_match(p.get("chat_filter"), event):
            return False
        return _change_filter_match(t, p.get("change"), event)
    if t == "trigger.pinned_message":
        return event.get("type") == "pinned_message" and _chat_filter_match(p.get("chat_filter"), event)
    if t == "trigger.group_migrate":
        return event.get("type") == "group_migrate"
    if t == "trigger.inline_query":
        if event.get("type") != "inline_query":
            return False
        mode = str(p.get("mode") or "all")
        kw = str(p.get("keyword") or "").strip()
        text = str(event.get("query") or event.get("text") or "")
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
    if t == "trigger.chosen_inline_result":
        if event.get("type") != "chosen_inline_result":
            return False
        rid = str(p.get("result_id") or "").strip()
        return (not rid) or rid == str(event.get("result_id") or "")
    if t == "trigger.poll_answer":
        if event.get("type") != "poll_answer":
            return False
        raw = str(p.get("poll_id") or "").strip()
        if not raw:
            return True
        pid = str(event.get("poll_id") or "")
        for part in re.split(r"[\s,，;；]+", raw):
            if part and part == pid:
                return True
        return False
    if t == "trigger.message_reaction":
        if event.get("type") != "message_reaction":
            return False
        if not _chat_filter_match(p.get("chat_filter"), event):
            return False
        if not _change_filter_match(t, p.get("change"), event):
            return False
        emoji = str(p.get("emoji") or "").strip()
        return (not emoji) or emoji in str(event.get("emojis") or "")
    if t == "trigger.web_app_data":
        if event.get("type") != "web_app_data":
            return False
        kw = str(p.get("keyword") or "").strip().lower()
        return (not kw) or kw in str(event.get("web_app_data") or "").lower()
    if t in ("trigger.users_shared", "trigger.chat_shared",
             "trigger.pre_checkout_query", "trigger.shipping_query",
             "trigger.purchased_paid_media", "trigger.chat_boost",
             "trigger.removed_chat_boost", "trigger.deleted_business_messages"):
        return event.get("type") == t[len("trigger."):]
    if t in ("trigger.business_message", "trigger.edited_business_message"):
        if event.get("type") != t[len("trigger."):]:
            return False
        return _keyword_filter_match(p, str(event.get("text") or ""))
    if t == "trigger.business_connection":
        if event.get("type") != "business_connection":
            return False
        return _change_filter_match(t, p.get("change"), event)
    if t == "trigger.message_reaction_count":
        if event.get("type") != "message_reaction_count":
            return False
        if not _chat_filter_match(p.get("chat_filter"), event):
            return False
        emoji = str(p.get("emoji") or "").strip()
        return (not emoji) or emoji in str(event.get("emojis") or "")
    if t == "trigger.poll":
        if event.get("type") != "poll":
            return False
        raw = str(p.get("poll_id") or "").strip()
        if not raw:
            return True
        pid = str(event.get("poll_id") or "")
        return any(part and part == pid for part in re.split(r"[\s,，;；]+", raw))
    if t in ("trigger.channel_post", "trigger.edited_message", "trigger.edited_channel_post"):
        want_type = {"trigger.channel_post": "channel_post",
                     "trigger.edited_message": "edited_message",
                     "trigger.edited_channel_post": "edited_channel_post"}[t]
        if event.get("type") != want_type:
            return False
        return _keyword_filter_match(p, str(event.get("text") or ""))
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


def _to_float(v: Any) -> Optional[float]:
    try:
        s = str(v).strip()
        if not s:
            return None
        return float(s)
    except (ValueError, TypeError):
        return None


_COND_OP_ALIASES = {
    "包含": "contains", "不包含": "not_contains",
    "等于": "equals", "不等于": "not_equals",
    "开头": "starts", "结尾": "ends", "正则": "regex",
    "非空": "nonempty", "为空": "empty",
    "大于": "gt", "大于等于": "gte", ">=": "gte",
    "小于": "lt", "小于等于": "lte", "<=": "lte",
}


def _cond_eval(val: Any, op: str, target: Any) -> bool:
    v = str(val if val is not None else "")
    t = str(target if target is not None else "")
    op = _COND_OP_ALIASES.get(str(op or "").strip(), str(op or "").strip() or "contains")
    if op == "nonempty":
        return bool(v.strip())
    if op == "empty":
        return not v.strip()
    if op == "equals":
        return v.strip().lower() == t.strip().lower()
    if op == "not_equals":
        return v.strip().lower() != t.strip().lower()
    if op == "starts":
        return v.lower().startswith(t.lower())
    if op == "ends":
        return v.lower().endswith(t.lower())
    if op == "regex":
        try:
            return bool(re.search(t, v, re.I))
        except re.error:
            return False
    if op in ("gt", "gte", "lt", "lte"):
        a, b = _to_float(v), _to_float(t)
        if a is None or b is None:
            return False
        if op == "gt":
            return a > b
        if op == "gte":
            return a >= b
        if op == "lt":
            return a < b
        return a <= b
    if op == "not_contains":
        return t.lower() not in v.lower()
    return t.lower() in v.lower()


def _field_value(field: str, ctx: Dict[str, Any]) -> str:
    f = str(field or "").strip()
    if f.startswith("vars.") or f.startswith("vars:"):
        v = (ctx.get("vars") or {}).get(f[5:], "")
    elif f == "vars":
        v = ""
    else:
        v = ctx.get(f, "")
    if v is None:
        return ""
    return v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)


def _cond_true(node: Dict[str, Any], ctx: Dict[str, Any]) -> bool:
    p = node.get("params") or {}
    field = p.get("field") or "text"
    if field == "vars":
        val = str((ctx.get("vars") or {}).get(p.get("var_name") or "", ""))
    else:
        val = _field_value(field, ctx)
    op = p.get("op") or "contains"
    target = render_vars(p.get("value", ""), ctx)
    return _cond_eval(val, op, target)


def _combo_true(node: Dict[str, Any], ctx: Dict[str, Any]) -> bool:
    """组合条件：每行「字段|运算符|值」，支持 且 / 或 / 非 三种组合方式。"""
    p = node.get("params") or {}
    mode = str(p.get("logic") or "全部满足（且）")
    results: List[bool] = []
    for raw in str(p.get("conditions") or "").replace("\r\n", "\n").split("\n"):
        line = raw.strip()
        if not line or line.startswith("#") or line.startswith("//"):
            continue
        parts = [x.strip() for x in re.split(r"[|｜]", line)]
        fld = parts[0] if parts else ""
        if not fld:
            continue
        op = parts[1] if len(parts) > 1 and parts[1] else "nonempty"
        target = render_vars(parts[2] if len(parts) > 2 else "", ctx)
        results.append(_cond_eval(_field_value(fld, ctx), op, target))
    if not results:
        return False
    if mode.startswith("任一") or mode in ("or", "any"):
        return any(results)
    if mode.startswith("全部不") or mode in ("not", "none"):
        return not any(results)
    return all(results)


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
    nodes: List[Dict[str, Any]] = []
    for _cv in _bot_canvases(bot):
        nodes.extend((_cv.get("graph") or {}).get("nodes") or [])
    for n in nodes:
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
    tpl_nv, pm_nv = _tpl_by_mode(p, "template")
    use_tpl_nv = bool(tpl_nv.strip())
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

    def nav_vals(items: List[Tuple[str, str, int]], page: int, cname: str, view: str) -> Dict[str, str]:
        total_pages = _tg_pages(len(items), per_page)
        chunk = items[page * per_page:(page + 1) * per_page]
        item_lines = ["• %s（%s）" % (nm2, _fmt_size(sz2)) for nm2, _fp2, sz2 in chunk]
        return {"title": title, "mode": mode, "view": view, "category": cname or "",
                "total": str(len(items)), "count": str(len(chunk)),
                "page": str(page + 1), "pages": str(total_pages),
                "list": "\n".join(item_lines),
                "names": "、".join(nm2 for nm2, _fp2, _sz2 in chunk)}

    if rest == "" or rest == "root":
        # 入口：显示分类（无分类 / 单分类时直接进列表）
        if len(cats) <= 1:
            cname, items = cats[0] if cats else ("", [])
            text = title + "\n共 %d 个文件" % len(items)
            if use_tpl_nv:
                text = render_vars(_chat_info_apply_tpl(tpl_nv, nav_vals(items, 0, cname, "文件列表")), ctx)
            step["detail"] = "媒体导航（%s）：%d 个文件" % (mode, len(items))
            add_reply(text, markup=items_kb(cname, items, 0), send=True,
                      parse_mode=pm_nv if use_tpl_nv else "")
            return
        text = title + "\n选择分类浏览（共 %d 个分类）" % len(cats)
        if use_tpl_nv:
            text = render_vars(_chat_info_apply_tpl(tpl_nv, {
                "title": title, "mode": mode, "view": "分类总览", "category": "",
                "total": str(len(cats)), "count": str(len(cats)), "page": "1", "pages": "1",
                "list": "\n".join("• %s（%d）" % (c2, len(it2)) for c2, it2 in cats),
                "names": "、".join(c2 for c2, _it2 in cats),
            }), ctx)
        step["detail"] = "媒体导航：%d 个分类" % len(cats)
        add_reply(text, markup=cats_kb(), send=True,
                  parse_mode=pm_nv if use_tpl_nv else "")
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
        if use_tpl_nv:
            text = render_vars(_chat_info_apply_tpl(tpl_nv, nav_vals(items, page, cname or "全部", "文件列表")), ctx)
        step["detail"] = "媒体导航「%s」第 %d/%d 页" % (cname or "全部", page + 1, total_pages)
        add_reply(text, markup=items_kb(cname, items, page), send=True,
                  parse_mode=pm_nv if use_tpl_nv else "")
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
        chunk = files[page * per_page:(page + 1) * per_page]
        rows = []
        for name, fp, size in chunk:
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
        admin_note = ("管理员：" + user_id) if admins and is_admin else ""
        text = "%s\n共 %d 个视频 · 第 %d/%d 页%s" % (
            title, len(files), page + 1, total_pages,
            ("\n" + admin_note) if admin_note else "")
        tpl_vm, pm_vm = _tpl_by_mode(p, "template")
        if tpl_vm.strip():
            text = render_vars(_chat_info_apply_tpl(tpl_vm, {
                "title": title, "total": str(len(files)), "count": str(len(chunk)),
                "page": str(page + 1), "pages": str(total_pages), "admin": admin_note,
                "list": "\n".join("• %s（%s）" % (nm2, _fmt_size(sz2)) for nm2, _f2, sz2 in chunk),
                "names": "、".join(nm2 for nm2, _f2, _s2 in chunk),
            }), ctx)
        step["detail"] = "视频列表第 %d/%d 页（共 %d 个）" % (page + 1, total_pages, len(files))
        add_reply(text, markup={"inline_keyboard": rows}, send=True,
                  parse_mode=pm_vm if tpl_vm.strip() else "")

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
    ch_lines = []
    if chat_filter and not dry:
        for c in chat_filter[:5]:
            r = call_api(token, "getChatMemberCount", {"chat_id": c}, api_base, proxy)
            if r.get("ok"):
                ch_lines.append("频道 " + c + " 成员数：" + str(r.get("result")))
    channels_txt = "\n".join(ch_lines)
    if channels_txt:
        text += "\n" + channels_txt
    pend_names = []
    pend_lines = []
    for key, info in pend.items():
        nm = info.get("first_name") or info.get("username") or info.get("user_id") or "?"
        pend_names.append(str(nm))
        pend_lines.append("• %s（%s · %s）" % (nm, info.get("user_id") or "-", info.get("chat_id") or "-"))
    tpl_ch, pm_ch = _tpl_by_mode(p, "template")
    if tpl_ch.strip():
        text = render_vars(_chat_info_apply_tpl(tpl_ch, {
            "mode": mode, "total": str(len(pend)), "count": str(len(pend)),
            "list": "\n".join(pend_lines) if pend_lines else "（暂无待审批申请）",
            "names": "、".join(pend_names), "channels": channels_txt,
        }), ctx)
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
    add_reply(text, markup={"inline_keyboard": rows}, send=True,
              parse_mode=pm_ch if tpl_ch.strip() else "")


def _user_manage_run(node: Dict[str, Any], bot: Dict[str, Any], event: Dict[str, Any],
                     ctx: Dict[str, Any], dry: bool, token: str, api_base: str, proxy: str,
                     add_reply, step: Dict[str, Any]) -> None:
    """用户管理卡片：用户统计/列表分页、自定义管理员、拉黑/解封、群发通知（回调自动接管）。"""
    p = node.get("params") or {}
    nid = node["id"]
    prefix = "uman:" + nid + ":"
    pm_um = _norm_parse_mode(p.get("parse_mode"))
    # 附加按钮：追加在四个视图自动生成的功能按钮下方（不影响面板自身回调逻辑）
    kb_um = (_parse_keyboard(render_vars(str(p.get("keyboard") or ""), ctx)
                             ).get("inline_keyboard") or [])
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
        tpl_home, _pm_h = _tpl_by_mode(p, "tpl_home")
        if tpl_home.strip():
            txt = render_vars(_chat_info_apply_tpl(tpl_home, {
                "title": title, "total": str(total), "msgs": str(msgs),
                "admins": str(len(admins)), "blocks": str(len(blocks)),
                "notice": notice}), ctx)
        else:
            txt = ("📊 " + title + " · 统计\n用户总数：%d　累计消息：%d\n管理员：%d　黑名单：%d" %
                   (total, msgs, len(admins), len(blocks)))
        if notice and not tpl_home.strip():
            txt += "\n" + notice
        rows = [_tabs("stats", total, len(admins), len(blocks))]
        foot = [_tg_btn("🔄 刷新", prefix + "home")]
        if allow_broadcast:
            foot.append(_tg_btn("📢 群发通知", prefix + "bcast"))
        rows.append(foot)
        step["detail"] = "用户管理首页：%d 用户 / %d 管理员 / %d 黑名单" % (total, len(admins), len(blocks))
        rows.extend(kb_um)
        add_reply(txt, markup={"inline_keyboard": rows}, send=True,
                  parse_mode=pm_um if tpl_home.strip() else "")

    def _list(page: int) -> None:
        info = list_bot_users(bot_id, limit=1000)
        users = info.get("users", [])
        total = len(users)
        pages = _tg_pages(total, per_page)
        page = max(0, min(page, pages - 1))
        chunk = users[page * per_page:(page + 1) * per_page]
        admins = set(x["user_id"] for x in list_bot_admins(bot_id))
        blocks = set(x["user_id"] for x in list_bot_blocks(bot_id))
        tpl_list, _pm_l = _tpl_by_mode(p, "tpl_list")
        if tpl_list.strip():
            ul_names = [_uname(str(u.get("user_id") or ""), u.get("first_name"), u.get("username"))
                        for u in chunk]
            ul_lines = []
            for u in chunk:
                uu2 = str(u.get("user_id") or "")
                fl2 = ("🛡" if uu2 in admins else "") + ("⛔" if uu2 in blocks else "")
                ul_lines.append("• %s %s（ID %s）" % (_uname(uu2, u.get("first_name"), u.get("username")),
                                                      fl2, uu2))
            txt = render_vars(_chat_info_apply_tpl(tpl_list, {
                "title": title, "view": "用户列表", "count": str(total),
                "page": str(page + 1), "pages": str(pages),
                "list": "\n".join(ul_lines), "names": "、".join(ul_names)}), ctx)
        else:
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
        rows.extend(kb_um)
        add_reply(txt, markup={"inline_keyboard": rows}, send=True,
                  parse_mode=pm_um if tpl_list.strip() else "")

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
        tpl_list, _pm_a = _tpl_by_mode(p, "tpl_list")
        ad_lines = ["• %s（ID %s）" % (_uname(str(a["user_id"]), a.get("first_name"), a.get("username")),
                                     a["user_id"]) for a in admins[:20]]
        txt = (render_vars(_chat_info_apply_tpl(tpl_list, {
            "title": title, "view": "管理员", "count": str(len(admins)),
            "page": "1", "pages": "1", "list": "\n".join(ad_lines),
            "names": "、".join(_uname(str(a["user_id"]), a.get("first_name"), a.get("username"))
                              for a in admins[:20])}), ctx) if tpl_list.strip()
            else title + " · 管理员（%d 人）" % len(admins))
        rows.extend(kb_um)
        add_reply(txt, markup={"inline_keyboard": rows}, send=True,
                  parse_mode=pm_um if tpl_list.strip() else "")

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
        tpl_list, _pm_b = _tpl_by_mode(p, "tpl_list")
        bl_lines = ["• %s（ID %s）" % (_uname(str(b["user_id"]), b.get("first_name"), b.get("username")),
                                     b["user_id"]) for b in blocks[:20]]
        txt = (render_vars(_chat_info_apply_tpl(tpl_list, {
            "title": title, "view": "黑名单", "count": str(len(blocks)),
            "page": "1", "pages": "1", "list": "\n".join(bl_lines),
            "names": "、".join(_uname(str(b["user_id"]), b.get("first_name"), b.get("username"))
                              for b in blocks[:20])}), ctx) if tpl_list.strip()
            else title + " · 黑名单（%d 人）" % len(blocks))
        rows.extend(kb_um)
        add_reply(txt, markup={"inline_keyboard": rows}, send=True,
                  parse_mode=pm_um if tpl_list.strip() else "")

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
        rows.extend(kb_um)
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


_PURE_VAR_RE = re.compile(r"^\s*\{\{\s*([A-Za-z0-9_.]+)\s*\}\}\s*$")


def _src_items(raw: Any, ctx: Dict[str, Any], cap: int = 100) -> List[Any]:
    """解析数组 / 循环数据源：支持变量数组（list 或 JSON 数组）、JSON 数组文本、每行一项文本。"""
    s = str(raw if raw is not None else "")
    m = _PURE_VAR_RE.match(s)
    val: Any = None
    if m:
        key = m.group(1)
        if key.startswith("vars."):
            val = (ctx.get("vars") or {}).get(key[5:])
        else:
            val = ctx.get(key)
        if isinstance(val, (list, tuple)):
            return list(val)[:cap]
        if isinstance(val, str):
            s = val
        elif val is None:
            return []
        else:
            s = json.dumps(val, ensure_ascii=False)
    else:
        s = render_vars(s, ctx)
    t = s.strip()
    if t.startswith("[") and t.endswith("]"):
        parsed = None
        try:
            parsed = json.loads(t)
        except (ValueError, TypeError):
            pass
        if not isinstance(parsed, list):
            # 兼容 Python 字面量写法（单引号 / True / None），如 ['CC','MM']
            try:
                parsed = ast.literal_eval(t)
            except (ValueError, SyntaxError, TypeError, MemoryError):
                parsed = None
        if isinstance(parsed, list):
            return list(parsed)[:cap]
    return [x.strip() for x in s.replace("\r", "").split("\n") if x.strip() != ""][:cap]


def _loop_bind_item(vars_map: Dict[str, Any], var_item: str, item: Any) -> None:
    """把当前循环项写入变量；元素是对象 / 数组时同时展开 item.字段 / item.序号 供模板引用。"""
    vn = str(var_item or "item").strip() or "item"
    vars_map[vn] = item if isinstance(item, (dict, list)) else ("" if item is None else str(item))
    if isinstance(item, dict):
        for k, v in item.items():
            kk = re.sub(r"[^A-Za-z0-9_\u4e00-\u9fff.]", "_", str(k))[:40]
            if kk:
                vars_map[vn + "." + kk] = v if isinstance(v, (dict, list, int, float, bool)) else ("" if v is None else str(v))
    elif isinstance(item, list):
        for j, v in enumerate(item[:20]):
            vars_map[vn + "." + str(j)] = v if isinstance(v, (dict, list, int, float, bool)) else ("" if v is None else str(v))


def _array_field_val(item: Any, field: str) -> Any:
    """取数组元素字段值（支持点号路径）；field 为空时返回元素本身。"""
    f = str(field or "").strip()
    if not f:
        return item
    cur: Any = item
    for seg in [x for x in f.split(".") if x != ""]:
        if isinstance(cur, dict) and seg in cur:
            cur = cur[seg]
        elif isinstance(cur, list):
            try:
                cur = cur[int(seg)]
            except (ValueError, IndexError):
                return ""
        else:
            return ""
    return cur


def _arr_num(v: Any) -> Optional[float]:
    """数组统计用数值解析（布尔值、空串视为非数字）。"""
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    return _to_float(v)


def _fmt_num(n: float) -> str:
    """数字文本输出：整数不带 .0，小数最多 6 位并去尾零。"""
    if abs(n - round(n)) < 1e-9:
        return str(int(round(n)))
    return ("%.6f" % n).rstrip("0").rstrip(".")


def _loop_epoch(ctx: Dict[str, Any]) -> tuple:
    """循环上下文指纹：把各循环卡片当前迭代序号纳入已访问键，使循环体能按轮次重复执行。"""
    lp = ctx.get("_loops") if isinstance(ctx, dict) else None
    if not isinstance(lp, dict) or not lp:
        return ()
    out = []
    for k, v in lp.items():
        if isinstance(v, dict):
            try:
                out.append((str(k), int(v.get("i") or 0)))
            except (ValueError, TypeError):
                out.append((str(k), 0))
    return tuple(sorted(out))


def _run_single_graph(bot: Dict[str, Any], event: Dict[str, Any], dry_run: bool = False) -> Dict[str, Any]:
    """执行单个节点图；dry_run=True 时只推演流程，不实际调用 Telegram 发送接口。"""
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
    # 注入「变量管理」维护的 Bot 全局变量（事件 / 节点内同名变量优先覆盖）
    try:
        if ctx["bot_id"]:
            ctx["vars"] = dict(get_bot_vars(ctx["bot_id"]))
    except Exception:
        ctx["vars"] = {}
    if isinstance(event.get("vars"), dict):
        ctx["vars"].update(dict(event.get("vars") or {}))
    if event.get("_input_var"):
        ctx.setdefault("vars", {})[str(event.get("_input_var"))] = str(event.get("text") or "")
    # 注入当前机器人全局管理员账号（Bot 连接设置中配置，与「用户列表」管理员同一份数据）
    try:
        _bid = str(bot.get("id") or "")
        ctx["_global_admins"] = [str(x["user_id"]) for x in list_bot_admins(_bid)] if _bid else []
    except Exception:
        ctx["_global_admins"] = []
    # 菜单设置卡片的命令权限规则（作用范围 / 是否管理员）；多画布时汇总整份 Bot
    _menu_cv = bot.get("_canvases") or bot.get("canvases") or [{"graph": graph}]
    _menu_rules = _menu_command_rules(_menu_cv)

    # bot 来自 get_bot(include_token=True) 时 token 为密文；decrypt 对明文原样返回
    token = secret.decrypt(bot.get("token", ""))
    api_base = bot.get("api_base") or "https://api.telegram.org"
    proxy = bot.get("proxy") or ""

    steps: List[Dict[str, Any]] = []
    replies: List[str] = []
    cards: List[Dict[str, Any]] = []
    menus: List[Dict[str, Any]] = []
    error = ""

    # 推演期间记录当前执行节点：模拟窗口的回复气泡可据此在画布上定位编辑卡片
    _cur_nid = {"id": ""}

    def add_reply(text: str, kind: str = "text", media: Any = None,
                  markup: Optional[Dict[str, Any]] = None, send: bool = False,
                  poll: Optional[Dict[str, Any]] = None,
                  lottery: Optional[Dict[str, Any]] = None,
                  parse_mode: str = "") -> None:
        """同步记录纯文本 replies（兼容旧调用）与结构化 cards（供模拟聊天窗口渲染）。
        send=True 用于自接管节点的用户可见提示 / 菜单（节点内没有自行调 API 发送），
        真实模式下补发 sendMessage；模拟推演只记录不发送。
        parse_mode 为 HTML / Markdown / MarkdownV2 时真实发送与模拟卡片都按该格式解析。
        poll=结构化投票数据，lottery=结构化抽奖数据，供模拟窗口渲染可交互卡片。"""
        replies.append(text)
        card: Dict[str, Any] = {"text": text, "kind": kind, "media": media or "",
                                "markup": markup or {}}
        if parse_mode:
            card["parse_mode"] = parse_mode
        if _cur_nid["id"]:
            card["node_id"] = _cur_nid["id"]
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
            if parse_mode:
                payload["parse_mode"] = parse_mode
            if markup:
                payload["reply_markup"] = markup
            res = call_api(token, "sendMessage", payload, api_base, proxy)
            if not res.get("ok"):
                _log.warning("TG Bot 自接管节点消息发送失败：%s", res.get("error"))

    # 「等待用户输入」续接：上一条流程停在 action.input 时，本条文本消息写入变量并继续执行后续节点
    try:
        _in_bid = str(bot.get("id") or "")
        _in_pend = _input_get(_in_bid, ctx.get("chat_id") or "",
                              ctx.get("user_id") or "", dry_run)
    except Exception:
        _in_pend = None
    if _in_pend:
        _in_txt = str(ctx.get("text") or "").strip()
        _in_cb = str(ctx.get("callback") or "")
        _in_type = str(event.get("type") or "")
        _in_cancel = (_in_type == "callback" and _in_cb == "/cancel") or \
            (_in_type == "message" and _in_txt.lower() in ("/cancel", "取消"))
        if _in_cancel:
            _input_del(_in_bid, ctx.get("chat_id") or "", ctx.get("user_id") or "", dry_run)
            add_reply("✖ 已取消输入。", send=True)
            return {"ok": True, "matched": True, "steps": [
                {"node": "等待用户输入", "type": "action.input",
                 "id": _in_pend.get("node_id") or "", "status": "ok",
                 "detail": "用户取消输入"}],
                "replies": replies, "cards": cards, "menus": []}
        _in_cmd = _in_txt.startswith("/")
        if _in_type == "callback" or _in_cmd:
            # 点了其它按钮 / 发了其它命令：放弃本次等待，继续按正常触发器处理
            _input_del(_in_bid, ctx.get("chat_id") or "", ctx.get("user_id") or "", dry_run)
        else:
            _input_del(_in_bid, ctx.get("chat_id") or "", ctx.get("user_id") or "", dry_run)
            _saved = _in_pend.get("ctx") or {}
            _synth: Dict[str, Any] = {}
            for _k, _v in _saved.items():
                if _k in ("vars", "update", "text", "_start", "_input_var", "_input_node", "type"):
                    continue
                if isinstance(_v, (str, int, float, bool)) or _v is None:
                    _synth[_k] = _v
            _synth["type"] = "message"
            _synth["text"] = _in_txt
            _synth["vars"] = dict(_in_pend.get("vars") or {})
            _synth["_start"] = str(_in_pend.get("next_node") or "")
            _synth["_input_var"] = str(_in_pend.get("var_name") or "input")
            _synth["_input_node"] = str(_in_pend.get("node_id") or "")
            _synth["source"] = str(event.get("source") or _saved.get("source") or "")
            # 使用当前消息的发送者 / 会话信息，确保多人场景只续接回复者本人
            for _k in ("chat_id", "user_id", "first_name", "username", "chat_type", "message_id"):
                _val = ctx.get(_k)
                if _val not in (None, ""):
                    _synth[_k] = _val
            _res_in = run_graph(bot, _synth, dry_run=dry_run)
            _head = {"node": "用户输入", "type": "action.input",
                     "id": str(_in_pend.get("node_id") or ""), "status": "ok",
                     "detail": "获取输入并写入 vars.%s：%s" % (
                         _synth["_input_var"], _in_txt[:80])}
            _res_in["steps"] = [_head] + list(_res_in.get("steps") or [])
            return _res_in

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
                      send=_n.get("send"), lottery=_n.get("lottery"),
                      parse_mode=_n.get("parse_mode") or "")
        return _lot_res
    steps.extend(_lot_steps)
    for _n in _lot_notices:
        add_reply(_n["text"], kind=_n["kind"], markup=_n.get("markup"),
                  send=_n.get("send"), lottery=_n.get("lottery"),
                  parse_mode=_n.get("parse_mode") or "")

    # 抽奖设置向导拦截：向导按钮与文本输入自接管，不经过常规节点流
    try:
        _lset_res = _lottery_setup_handle_event(bot, event, dry_run, ctx)
    except Exception as _e:
        _log.warning("抽奖设置事件拦截异常：%s", _e)
        _lset_res = None
    if _lset_res:
        for _c in _lset_res.get("cards") or []:
            add_reply(_c.get("text", ""), kind=_c.get("kind", "text"),
                      markup=_c.get("markup"), send=True, lottery=_c.get("lottery"),
                      parse_mode=_c.get("parse_mode") or "")
        return _lset_res

    _start_id = str(event.get("_start") or "").strip()
    if _start_id and _start_id in nodes:
        # 从「等待用户输入」续接：跳过触发器匹配，直接从后续节点继续执行
        matched = [nodes[_start_id]]
        denied_steps = []
    else:
        triggers = [n for n in nodes.values() if n["type"].startswith("trigger.")]
        matched = [n for n in triggers if _match_trigger(n, event)]
        # 权限拦截：命中触发器但被「使用权限 / 聊天类型」设置拒绝
        denied_steps = []
        _kept = []
        for _n in matched:
            _why = _trigger_denied(_n, event, ctx)
            if not _why and _n["type"] == "trigger.command":
                # 菜单命令行的「作用范围 / 是否管理员」同样实际生效（真实 Telegram 消息）
                _why = _menu_rule_denied(_menu_rules, event, ctx, event.get("command"))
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
        key = (nid, via_branch, _loop_epoch(parent_ctx))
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
        _cur_nid["id"] = nid
        step = {"node": node["label"], "type": ntype, "id": nid, "status": "ok"}
        branch = ""
        try:
            if ntype == "logic.loop":
                loops = ctx.get("_loops")
                if not isinstance(loops, dict):
                    loops = {}
                    ctx["_loops"] = loops
                st = loops.get(nid)
                if not isinstance(st, dict):
                    # 首次进入：解析循环源（列表 / 次数），并限制上限防止死循环
                    mode = str(p.get("mode") or "遍历列表").strip()
                    v_item = str(p.get("var_item") or "item").strip() or "item"
                    v_idx = str(p.get("var_index") or "index").strip() or "index"
                    try:
                        cap = int(float(render_vars(str(p.get("max_loop") or "20"), ctx) or 20))
                    except (ValueError, TypeError):
                        cap = 20
                    cap = max(1, min(cap, 100))
                    if mode == "按次数":
                        try:
                            total = int(float(render_vars(str(p.get("count") or "0"), ctx) or 0))
                        except (ValueError, TypeError):
                            total = 0
                        total = max(0, min(total, cap))
                        items = [str(i + 1) for i in range(total)]
                    else:
                        items = _src_items(p.get("items", ""), ctx, cap)
                    st = {"items": items, "i": 0, "ran": 0, "var_item": v_item,
                          "var_index": v_idx, "mode": mode}
                    loops[nid] = st
                items = st.get("items") if isinstance(st.get("items"), list) else []
                idx = int(st.get("i") or 0)
                _stk = list(ctx.get("_loop_stack") or [])
                if idx < len(items):
                    st["i"] = idx + 1
                    st["ran"] = int(st.get("ran") or 0) + 1
                    _cur = items[idx]
                    _loop_bind_item(ctx.setdefault("vars", {}), st.get("var_item") or "item", _cur)
                    ctx["vars"][st.get("var_index") or "index"] = str(idx + 1)
                    if nid not in _stk:
                        _stk.append(nid)
                    ctx["_loop_stack"] = _stk
                    branch = "yes"
                    _cur_txt = _cur if isinstance(_cur, str) else json.dumps(_cur, ensure_ascii=False)
                    step["detail"] = "循环 %d/%d：%s=%s" % (
                        idx + 1, len(items), st.get("var_item") or "item",
                        _cur_txt[:80] or "（空）")
                else:
                    branch = "no"
                    # 本轮循环结束：清掉状态，嵌套在外层循环里时下一轮可重新开始
                    loops.pop(nid, None)
                    ctx["_loop_stack"] = [x for x in _stk if x != nid]
                    _ran = int(st.get("ran") or 0)
                    if _ran < len(items):
                        step["detail"] = "循环结束（共 %d 次，中途退出）" % _ran
                    else:
                        step["detail"] = "循环结束（共 %d 次）" % len(items)
            elif ntype == "logic.break":
                _stk = list(ctx.get("_loop_stack") or [])
                _loop_id = str(_stk[-1]) if _stk else ""
                _when = str(p.get("when") or "").strip()
                _hit = True
                if _when:
                    _parts = [x.strip() for x in re.split(r"[|｜]", _when)]
                    _fld = _parts[0] if _parts else ""
                    if _fld:
                        _op = _parts[1] if len(_parts) > 1 and _parts[1] else "nonempty"
                        _tgt = render_vars(_parts[2] if len(_parts) > 2 else "", ctx)
                        _hit = _cond_eval(_field_value(_fld, ctx), _op, _tgt)
                    else:
                        _hit = False
                if not _loop_id:
                    step["status"] = "err"
                    step["detail"] = "退出循环不在循环体内：请放到循环卡片「循环体」之后的流程里"
                    error = step["detail"]
                elif _hit:
                    _loops_b = ctx.get("_loops")
                    _st_b = _loops_b.get(_loop_id) if isinstance(_loops_b, dict) else None
                    if isinstance(_st_b, dict):
                        _items_b = _st_b.get("items") or []
                        _st_b["i"] = len(_items_b)
                        _st_b["broke"] = True
                    ctx["_break_loop"] = _loop_id
                    branch = "__break__"
                    step["detail"] = "中途退出循环" + (("（满足条件 " + _when[:60] + "）") if _when else "")
                else:
                    step["detail"] = "未满足退出条件，继续循环"
            elif ntype == "logic.array":
                _op = str(p.get("op") or "排序（升序）").strip()
                _name = str(p.get("name") or "result").strip() or "result"
                _field = str(p.get("field") or "").strip()
                _param = render_vars(str(p.get("param") or ""), ctx).strip()
                _vmap = ctx.setdefault("vars", {})
                _res_list: Optional[List[Any]] = None
                _res_txt: Optional[str] = None
                if _op == "追加元素":
                    _cur_arr = _vmap.get(_name)
                    if isinstance(_cur_arr, list):
                        _arr = list(_cur_arr)
                    elif _cur_arr is None or _cur_arr == "":
                        _arr = []
                    else:
                        _arr = _src_items("{{vars.%s}}" % _name, ctx, 500)
                    _arr.append(_param)
                    _res_list = _arr[:500]
                else:
                    _arr = _src_items(p.get("source", ""), ctx, 500)
                    if _op in ("排序（升序）", "排序（降序）"):
                        def _arr_skey(_it):
                            _v = _array_field_val(_it, _field)
                            _n = _arr_num(_v)
                            if _n is not None:
                                return (0, _n, "")
                            return (1, 0.0, str(_v))
                        _res_list = sorted(_arr, key=_arr_skey, reverse=("降序" in _op))
                    elif _op == "去重":
                        _seen_k = set()
                        _out_u: List[Any] = []
                        for _it in _arr:
                            _k = json.dumps(_it, ensure_ascii=False, sort_keys=True) if isinstance(_it, (dict, list)) else str(_it)
                            if _k not in _seen_k:
                                _seen_k.add(_k)
                                _out_u.append(_it)
                        _res_list = _out_u
                    elif _op == "反转":
                        _res_list = list(reversed(_arr))
                    elif _op == "随机打乱":
                        _res_list = list(_arr)
                        random.shuffle(_res_list)
                    elif _op in ("筛选包含", "筛选不包含"):
                        _kws = [x.strip() for x in re.split(r"[|｜,，]", _param) if x.strip()]
                        _out_f: List[Any] = []
                        for _it in _arr:
                            _v = _array_field_val(_it, _field) if _field else _it
                            _vs = _v if isinstance(_v, str) else json.dumps(_v, ensure_ascii=False)
                            _hit_f = any(_kw.lower() in _vs.lower() for _kw in _kws) if _kws else bool(_vs.strip())
                            if (_op == "筛选包含") == _hit_f:
                                _out_f.append(_it)
                        _res_list = _out_f
                    elif _op in ("取前 N 项", "取后 N 项"):
                        try:
                            _n = max(0, int(float(_param or "5")))
                        except (ValueError, TypeError):
                            _n = 5
                        _res_list = _arr[:_n] if _op == "取前 N 项" else (_arr[-_n:] if _n > 0 else [])
                    elif _op == "计数":
                        _res_txt = str(len(_arr))
                    elif _op in ("求和", "平均值", "最大值", "最小值"):
                        _nums: List[float] = []
                        for _it in _arr:
                            _v = _array_field_val(_it, _field) if _field else _it
                            _nv = _arr_num(_v)
                            if _nv is not None:
                                _nums.append(_nv)
                        if not _nums:
                            _res_txt = "0"
                        elif _op == "求和":
                            _res_txt = _fmt_num(sum(_nums))
                        elif _op == "平均值":
                            _res_txt = _fmt_num(sum(_nums) / len(_nums))
                        elif _op == "最大值":
                            _res_txt = _fmt_num(max(_nums))
                        else:
                            _res_txt = _fmt_num(min(_nums))
                    elif _op == "拼接文本":
                        _sep = _param.replace("\\n", "\n") if _param != "" else ", "
                        _parts: List[str] = []
                        for _it in _arr:
                            _v = _array_field_val(_it, _field) if _field else _it
                            _parts.append(_v if isinstance(_v, str) else json.dumps(_v, ensure_ascii=False))
                        _res_txt = _sep.join(_parts)
                    else:
                        _res_list = _arr
                if _res_list is not None:
                    _vmap[_name] = _res_list
                    _dump = json.dumps(_res_list, ensure_ascii=False)
                    step["detail"] = "vars.%s = %d 项：%s" % (_name, len(_res_list), _dump[:120])
                else:
                    _res_txt = "" if _res_txt is None else _res_txt
                    _vmap[_name] = _res_txt
                    step["detail"] = "vars.%s = %s" % (_name, _res_txt[:120] or "（空）")
            elif ntype == "logic.condition":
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
            elif ntype == "logic.combo":
                branch = "yes" if _combo_true(node, ctx) else "no"
                step["detail"] = "组合条件 → " + ("是" if branch == "yes" else "否")
            elif ntype == "logic.math":
                a_raw = render_vars(p.get("a", ""), ctx).strip()
                b_raw = render_vars(p.get("b", ""), ctx).strip()
                a = _to_float(a_raw)
                op = str(p.get("op") or "加").strip()
                name = str(p.get("name") or "result").strip() or "result"
                res: Any = None
                need_b = op in ("加", "减", "乘", "除", "取余", "+", "-", "*", "/", "%")
                b = _to_float(b_raw) if b_raw else None
                if a is None:
                    step["status"] = "err"
                    step["detail"] = "数值 A 不是有效数字：" + a_raw[:60]
                    error = step["detail"]
                elif need_b and b is None:
                    step["status"] = "err"
                    step["detail"] = "数值 B 不是有效数字：" + b_raw[:60]
                    error = step["detail"]
                elif op in ("除", "/") and b == 0:
                    step["status"] = "err"
                    step["detail"] = "除数不能为 0"
                    error = step["detail"]
                elif op in ("取余", "%") and b == 0:
                    step["status"] = "err"
                    step["detail"] = "取余的除数不能为 0"
                    error = step["detail"]
                else:
                    if op in ("加", "+"):
                        res = a + b
                    elif op in ("减", "-"):
                        res = a - b
                    elif op in ("乘", "*"):
                        res = a * b
                    elif op in ("除", "/"):
                        res = a / b
                    elif op in ("取余", "%"):
                        res = a % b
                    elif op == "取绝对值":
                        res = abs(a)
                    elif op == "四舍五入":
                        res = math.floor(a + 0.5) if a >= 0 else math.ceil(a - 0.5)
                    elif op == "向下取整":
                        res = math.floor(a)
                    elif op == "向上取整":
                        res = math.ceil(a)
                    else:
                        res = a
                    if isinstance(res, float):
                        if abs(res - round(res)) < 1e-9:
                            out = str(int(round(res)))
                        else:
                            out = ("%.10g" % res)
                    else:
                        out = str(res)
                    ctx.setdefault("vars", {})[name] = out
                    step["detail"] = "vars." + name + " = " + out[:120]
            elif ntype == "logic.randomin":
                kind = str(p.get("kind") or "随机整数").strip()
                name = str(p.get("name") or "random").strip() or "random"
                val = ""
                if kind == "随机小数":
                    try:
                        lo = float(render_vars(p.get("min", "0"), ctx) or 0)
                        hi = float(render_vars(p.get("max", "1"), ctx) or 1)
                        if hi < lo:
                            lo, hi = hi, lo
                        dec = max(0, min(int(float(p.get("decimals") or 2)), 10))
                        val = ("%." + str(dec) + "f") % random.uniform(lo, hi)
                    except (ValueError, TypeError):
                        step["status"] = "err"
                        step["detail"] = "随机小数的最小值 / 最大值无效"
                        error = step["detail"]
                elif kind == "随机列表项":
                    raw = render_vars(str(p.get("items") or ""), ctx)
                    items = [x.strip() for x in re.split(r"[\r\n,，]+", raw) if x.strip()]
                    if items:
                        val = random.choice(items)
                    else:
                        step["status"] = "err"
                        step["detail"] = "候选列表为空，请填写可选项"
                        error = step["detail"]
                else:
                    try:
                        lo = int(float(render_vars(p.get("min", "0"), ctx) or 0))
                        hi = int(float(render_vars(p.get("max", "100"), ctx) or 0))
                        if hi < lo:
                            lo, hi = hi, lo
                        val = str(random.randint(lo, hi))
                    except (ValueError, TypeError):
                        step["status"] = "err"
                        step["detail"] = "随机整数的最大值 / 最小值无效"
                        error = step["detail"]
                if step.get("status") != "err":
                    ctx.setdefault("vars", {})[name] = val
                    step["detail"] = "vars." + name + " = " + val[:120]
            elif ntype == "logic.textop":
                src = render_vars(p.get("source", ""), ctx)
                mode = str(p.get("mode") or "截取").strip()
                a1 = render_vars(p.get("param1", ""), ctx)
                a2 = render_vars(p.get("param2", ""), ctx)
                name = str(p.get("name") or "result").strip() or "result"
                out = ""
                if mode == "取第 N 段":
                    sep = a1 if a1 else ","
                    parts = src.split(sep)
                    try:
                        idx = int(float(a2 or "1"))
                    except (ValueError, TypeError):
                        idx = 1
                    if 1 <= idx <= len(parts):
                        out = parts[idx - 1]
                    elif -len(parts) <= idx < 0:
                        out = parts[idx]
                elif mode == "正则替换":
                    try:
                        out = re.sub(a1, a2, src)
                    except re.error:
                        step["status"] = "err"
                        step["detail"] = "正则表达式无效"
                        error = step["detail"]
                elif mode == "普通替换":
                    out = src.replace(a1, a2) if a1 else src
                elif mode == "转大写":
                    out = src.upper()
                elif mode == "转小写":
                    out = src.lower()
                elif mode == "去首尾空格":
                    out = src.strip()
                elif mode == "取长度":
                    out = str(len(src))
                elif mode == "URL 编码":
                    out = urllib.parse.quote(src, safe="")
                elif mode == "URL 解码":
                    out = urllib.parse.unquote(src)
                else:  # 截取
                    try:
                        st = int(float(a1)) if a1.strip() else 0
                    except (ValueError, TypeError):
                        st = 0
                    try:
                        en = int(float(a2)) if a2.strip() else None
                    except (ValueError, TypeError):
                        en = None
                    out = src[st:en]
                if step.get("status") != "err":
                    ctx.setdefault("vars", {})[name] = out
                    step["detail"] = "vars." + name + " = " + (out[:120] or "（空）")
            elif ntype == "logic.timecalc":
                name = str(p.get("name") or "time").strip() or "time"
                fmt = render_vars(p.get("format", ""), ctx) or "%Y-%m-%d %H:%M:%S"
                src_raw = render_vars(p.get("source", ""), ctx).strip()
                base: Optional[datetime.datetime] = None
                if not src_raw:
                    base = datetime.datetime.now()
                else:
                    num = _to_float(src_raw)
                    if num is not None:
                        try:
                            base = datetime.datetime.fromtimestamp(num)
                        except (ValueError, OSError, OverflowError):
                            base = None
                    else:
                        for f in (fmt, "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
                            try:
                                base = datetime.datetime.strptime(src_raw, f)
                                break
                            except ValueError:
                                continue
                    if base is None:
                        step["status"] = "err"
                        step["detail"] = "无法解析基准时间：" + src_raw[:60]
                        error = step["detail"]
                if base is not None:
                    try:
                        off = float(render_vars(p.get("offset", "0"), ctx) or 0)
                    except (ValueError, TypeError):
                        step["status"] = "err"
                        step["detail"] = "偏移量不是有效数字"
                        error = step["detail"]
                    else:
                        unit = str(p.get("unit") or "天")
                        secs = off * {"秒": 1, "分钟": 60, "小时": 3600, "天": 86400}.get(unit, 86400)
                        try:
                            base = base + datetime.timedelta(seconds=secs)
                        except (OverflowError, ValueError):
                            step["status"] = "err"
                            step["detail"] = "时间偏移超出范围"
                            error = step["detail"]
                        else:
                            if str(p.get("output") or "") == "Unix 时间戳":
                                out = str(int(base.timestamp()))
                            else:
                                try:
                                    out = base.strftime(fmt)
                                except ValueError:
                                    step["status"] = "err"
                                    step["detail"] = "时间格式无效：" + fmt[:60]
                                    error = step["detail"]
                                    out = ""
                            if step.get("status") != "err":
                                ctx.setdefault("vars", {})[name] = out
                                step["detail"] = "vars." + name + " = " + out[:120]
            elif ntype == "logic.jget":
                src = render_vars(p.get("source", ""), ctx).strip()
                path = render_vars(p.get("path", ""), ctx).strip()
                name = str(p.get("name") or "json_value").strip() or "json_value"
                if not src:
                    step["status"] = "err"
                    step["detail"] = "JSON 来源为空"
                    error = step["detail"]
                else:
                    try:
                        data = json.loads(src)
                    except (ValueError, TypeError):
                        step["status"] = "err"
                        step["detail"] = "JSON 解析失败，请检查来源内容"
                        error = step["detail"]
                    else:
                        cur: Any = data
                        ok = True
                        if path:
                            for seg in [x for x in re.split(r"[.\[\]]+", path) if x != ""]:
                                if isinstance(cur, dict) and seg in cur:
                                    cur = cur[seg]
                                elif isinstance(cur, list):
                                    try:
                                        cur = cur[int(seg)]
                                    except (ValueError, IndexError):
                                        ok = False
                                        break
                                else:
                                    ok = False
                                    break
                        if not ok or cur is None:
                            out = render_vars(str(p.get("default") or ""), ctx)
                        elif isinstance(cur, (list, dict)):
                            out = cur
                        elif isinstance(cur, str):
                            out = cur
                        else:
                            out = json.dumps(cur, ensure_ascii=False)
                        ctx.setdefault("vars", {})[name] = out
                        _out_s = out if isinstance(out, str) else json.dumps(out, ensure_ascii=False)
                        step["detail"] = "vars." + name + " = " + (_out_s[:120] or "（空）")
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
            elif ntype == "action.input":
                prompt = render_vars(p.get("prompt", ""), ctx).strip() or "请输入内容："
                var_name = str(p.get("save_as") or "user_input").strip() or "user_input"
                cancel_tip = render_vars(p.get("cancel_text", ""), ctx).strip()
                if cancel_tip:
                    prompt = prompt + "\n\n" + cancel_tip
                cancel_kb = {"inline_keyboard": [[{"text": "✖ 取消输入", "callback_data": "/cancel"}]]}
                _outs = outgoing.get(nid) or []
                _next = str((_outs[0].get("to") if _outs else "") or "")
                _snap: Dict[str, Any] = {}
                for _k, _v in ctx.items():
                    if _k in ("vars", "update", "edge_data") or str(_k).startswith("_"):
                        continue
                    if isinstance(_v, (str, int, float, bool)) or _v is None:
                        _snap[str(_k)] = _v
                _ok_in = _input_save(str(bot.get("id") or ""), ctx.get("chat_id") or "",
                                     ctx.get("user_id") or "", nid, _next, var_name,
                                     _snap, dict(ctx.get("vars") or {}), dry_run)
                if not _ok_in:
                    step["status"] = "err"; step["detail"] = "保存等待输入会话失败"
                    error = step["detail"]
                    branch = "__stop__"
                else:
                    add_reply(prompt, markup=cancel_kb, send=True)
                    if dry_run:
                        step["detail"] = "推演等待用户输入 → vars." + var_name
                    else:
                        step["detail"] = ("等待用户输入 → vars." + var_name +
                                          ("（下一条消息续接后续节点）" if _next else "（未连接后续节点）"))
                    branch = "__stop__"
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
                    step["detail"] = "菜单命令列表为空，请按「/命令,说明,作用范围,是否管理员」格式填写，每行一条"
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
                if caption.strip() == "-":
                    caption = ""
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
                table = render_vars(str(p.get("table") or ""), ctx).strip() or "tgbot_saved"
                content = render_vars(p.get("content", ""), ctx) or ctx["text"]
                tag = render_vars(p.get("tag", ""), ctx) or "用户消息"
                extra = {}
                if str(p.get("include_meta", "1")) != "0":
                    extra = {k: ctx.get(k, "") for k in
                             ("command", "args", "callback", "media_type", "file_id",
                              "file_name", "caption", "member_names") if ctx.get(k)}
                if table != "tgbot_saved":
                    err2 = _run_save_to_bot_table(bot, ctx, table, tag, content, "user_message",
                                                  extra, dry_run, step)
                    if err2:
                        error = err2
                else:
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
                table = render_vars(str(p.get("table") or ""), ctx).strip() or "tgbot_saved"
                content = render_vars(p.get("content", ""), ctx)
                tag = render_vars(p.get("tag", ""), ctx) or "自定义信息"
                extra = _parse_kv(render_vars(p.get("extra", ""), ctx)) or None
                if table != "tgbot_saved":
                    err2 = _run_save_to_bot_table(bot, ctx, table, tag, content, "custom",
                                                  extra or {}, dry_run, step)
                    if err2:
                        error = err2
                else:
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
                tpl_db, pm_db = _tpl_by_mode(p, "template")
                tpl_db_text = render_vars(tpl_db, ctx) if tpl_db.strip() else ""
                # 模板渲染结果覆盖「内容 / 正文」类字段的自动匹配值（也能被 override 再覆盖）
                map_ctx = ctx
                if tpl_db_text.strip():
                    map_ctx = dict(ctx)
                    map_ctx["text"] = tpl_db_text[:MAX_TEXT]
                    map_ctx["content"] = tpl_db_text[:MAX_TEXT]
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
                            v, _ = _auto_field_value(c, bot, map_ctx, tag)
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
                elif table != "tgbot_saved":
                    # 内置库自定义数据表：按目标表列名自动匹配（与外部库同一套规则）+ override
                    cdb_text = tpl_db_text if tpl_db_text.strip() else (ctx["text"] or ctx.get("caption", ""))
                    err2 = _run_save_to_bot_table(bot, ctx, table, tag, cdb_text, "database",
                                                  {}, dry_run, step, overrides=overrides)
                    if err2:
                        error = err2
                else:
                    # 内置 tgbot_saved 表：按列名自动映射消息上下文
                    columns = {"chat_id": ctx["chat_id"], "first_name": ctx["first_name"],
                               "username": ctx["username"],
                               "content": (tpl_db_text if tpl_db_text.strip()
                                           else (ctx["text"] or ctx.get("caption", "")))[:MAX_TEXT],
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
            elif ntype == "action.create_table":
                bid_ct = str(bot.get("id") or "")
                tbl_ct = render_vars(str(p.get("table") or ""), ctx).strip()
                cols_ct = _parse_table_columns_spec(render_vars(str(p.get("columns") or ""), ctx))
                auto_id_ct = str(p.get("auto_id") if p.get("auto_id") is not None else "是").strip() != "否"
                if_exists_ct = str(p.get("if_exists") or "跳过并继续").strip()
                if not tbl_ct:
                    step["status"] = "err"; step["detail"] = "请填写要创建的数据表名"
                    error = step["detail"]
                elif not cols_ct:
                    step["status"] = "err"; step["detail"] = "请填写至少一个字段定义（每行：字段名 类型）"
                    error = step["detail"]
                else:
                    try:
                        if _bot_table_exists(bid_ct, tbl_ct):
                            if if_exists_ct == "报错中止":
                                step["status"] = "err"
                                step["detail"] = "数据表已存在：" + tbl_ct
                                error = step["detail"]
                            else:
                                step["detail"] = "数据表已存在，跳过创建：" + tbl_ct
                        else:
                            res_ct = create_bot_table(bid_ct, tbl_ct, cols_ct, auto_id_ct)
                            if not res_ct.get("ok"):
                                step["status"] = "err"
                                step["detail"] = res_ct.get("error") or "创建数据表失败"
                                error = step["detail"]
                            else:
                                step["detail"] = "已创建数据表 %s（%d 个字段）" % (
                                    tbl_ct, len(res_ct.get("columns") or cols_ct))
                    except Exception as ex_ct:
                        step["status"] = "err"
                        step["detail"] = "创建数据表失败：" + _zh_err(ex_ct, "请检查表名与字段定义")
                        error = step["detail"]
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
                    numbered_pl = "\n".join("%d. %s" % (i + 1, o) for i, o in enumerate(opts))
                    text = "📊 投票：" + question + "\n" + numbered_pl
                    tpl_pl, pm_pl = _tpl_by_mode(p, "template")
                    if tpl_pl.strip():
                        text = render_vars(_chat_info_apply_tpl(tpl_pl, {
                            "question": question, "list": numbered_pl,
                            "options": "\n".join(opts), "count": str(len(opts)),
                            "anonymous": "匿名" if anon else "实名",
                            "multiple": "多选" if multi else "单选",
                        }), ctx)
                    add_reply(text, kind="poll", poll={
                        "question": question, "options": opts,
                        "anonymous": anon, "multiple": multi,
                    }, parse_mode=pm_pl if tpl_pl.strip() else "")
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
                    _camp_pm = cfg.get("parse_mode") if str(cfg.get("template") or "").strip() else ""
                    add_reply(txt, kind="lottery", markup=kb, lottery=card, send=True,
                              parse_mode=_camp_pm)
                    # 仅管理员可点开奖时：群公告不显示开奖/进度按钮，另给管理员私聊发管理卡
                    _admin_note = ""
                    if cfg.get("admin_only_draw") and not dry_run and token:
                        _admin_kb = _lottery_markup(cfg, nid, admin=True,
                                                    origin_chat=str(ctx.get("chat_id") or ""))
                        _admin_txt = "🔧 抽奖管理卡（仅管理员可见）\n" + txt
                        _admin_ids = ctx_admins(bot)
                        for _aid in _admin_ids:
                            try:
                                _adm_payload = {"chat_id": _aid, "text": _admin_txt,
                                                "reply_markup": _admin_kb}
                                if _camp_pm:
                                    _adm_payload["parse_mode"] = _camp_pm
                                _adm_res = call_api(
                                    token, "sendMessage", _adm_payload, api_base, proxy)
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
                    tpl_lr, pm_lr = _tpl_by_mode(p, "template")
                    if tpl_lr.strip():
                        _wins_lr = lres.get("winners") or []
                        ltxt = render_vars(_chat_info_apply_tpl(tpl_lr, {
                            "title": str(lres.get("title") or ""),
                            "mode": str(lres.get("mode") or ""),
                            "total": str(lres.get("total", 0)),
                            "count": str(len(_wins_lr)),
                            "winners": "、".join(_wins_lr),
                            "list": "\n".join("• " + str(w) for w in _wins_lr),
                            "range": "%s-%s" % (lres.get("lo", ""), lres.get("hi", "")),
                            "error": str(lres.get("error") or ""),
                            "desc": "", "join": "", "draw": "", "prizes": "",
                            "reason": str(lres.get("error") or ""),
                        }), ctx)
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
                    add_reply(ltxt, kind="lottery", lottery=lres, send=lres["ok"],
                              parse_mode=pm_lr if tpl_lr.strip() else "")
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
                uid_param = str(p.get("user_id") or "").strip()
                uid = render_vars(uid_param, ctx).strip()
                if not uid and not uid_param:
                    uid = str(ctx.get("user_id") or "") or ("测试用户" if dry_run else "")
                elif not uid and dry_run:
                    uid = "测试用户"
                admins = _group_effective_admins(bot, chat, p, ctx)
                ok_chat, why_chat = _group_target_ok(bot, chat, event, dry_run)
                if admins and event.get("source") not in ("test", "sim") and \
                        str(ctx.get("user_id") or "") not in admins:
                    step["status"] = "blocked"; step["detail"] = "权限拦截：仅管理员可操作群成员"
                    add_reply("⛔ 仅管理员可执行该操作", send=True)
                elif not ok_chat:
                    step["status"] = "blocked"; step["detail"] = "目标群拦截：" + why_chat
                    add_reply("⛔ " + why_chat, send=True)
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
                            add_reply("🛡 " + step["detail"], send=True)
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
                        else:
                            add_reply("🛡 " + step["detail"], send=True)
            elif ntype == "action.pin_message":
                act = str(p.get("action") or "置顶").strip()
                chat = render_vars(p.get("chat_id", ""), ctx).strip() or str(ctx.get("chat_id") or "") or ("测试群" if dry_run else "")
                mid = render_vars(str(p.get("message_id") or ""), ctx).strip() or str(ctx.get("message_id") or "") or ("测试消息" if dry_run else "")
                ok_chat, why_chat = _group_target_ok(bot, chat, event, dry_run)
                if not ok_chat:
                    step["status"] = "blocked"; step["detail"] = "目标群拦截：" + why_chat
                    add_reply("⛔ " + why_chat, send=True)
                elif not chat or not mid:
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
                        else:
                            add_reply("📌 " + step["detail"], send=True)
            elif ntype == "action.chat_info":
                chat = render_vars(p.get("chat_id", ""), ctx).strip() or str(ctx.get("chat_id") or "") or ("测试群" if dry_run else "")
                uid = render_vars(p.get("user_id", ""), ctx).strip()
                save_as = str(p.get("save_as") or "chat_info").strip() or "chat_info"
                tpl, pm = _tpl_by_mode(p, "template")
                kb_ci = _parse_keyboard(render_vars(p.get("keyboard", ""), ctx))
                ok_chat, why_chat = _group_target_ok(bot, chat, event, dry_run)
                if not ok_chat:
                    step["status"] = "blocked"; step["detail"] = "目标群拦截：" + why_chat
                    add_reply("⛔ " + why_chat, send=True)
                elif not chat:
                    step["status"] = "err"; step["detail"] = "缺少群 / 频道 ID"
                    error = step["detail"]
                else:
                    chat_v = int(chat) if chat.lstrip("-").isdigit() else chat
                    if dry_run:
                        _mock = {
                            "title": "（模拟）", "type": "supergroup",
                            "description": "（模拟群简介）", "invite_link": "https://t.me/+EXAMPLE",
                            "pinned_message": {"message_id": 1, "text": "（模拟置顶）"},
                            "permissions": {"can_send_messages": True,
                                            "can_send_photos": True, "can_send_videos": True,
                                            "can_add_web_page_previews": True},
                        }
                        info = ("群 %s 成员 %s 身份：member（模拟）" % (chat, uid)) if uid else \
                            _chat_info_text(chat, _mock, 0)
                        if tpl.strip():
                            info = _chat_info_apply_tpl(tpl, {"chat_id": chat, "user_id": uid,
                                                              "user_status": "member（模拟）"} if uid else
                                                         _chat_info_vals(chat, _mock, 0))
                    elif uid:
                        uid_v = int(uid) if uid.lstrip("-").isdigit() else uid
                        r = call_api(token, "getChatMember",
                                     {"chat_id": chat_v, "user_id": uid_v}, api_base, proxy)
                        if not r.get("ok"):
                            step["status"] = "err"; step["detail"] = r.get("error", "查询成员身份失败")
                            error = step["detail"]; info = ""
                        else:
                            _status = str((r.get("result") or {}).get("status") or "unknown")
                            info = "群 %s 成员 %s 身份：%s" % (chat, uid, _status)
                            if tpl.strip():
                                info = _chat_info_apply_tpl(tpl, {"chat_id": chat, "user_id": uid,
                                                                  "user_status": _status})
                    else:
                        r = call_api(token, "getChat", {"chat_id": chat_v}, api_base, proxy)
                        r2 = call_api(token, "getChatMemberCount", {"chat_id": chat_v}, api_base, proxy)
                        cnt = r2.get("result") if r2.get("ok") else "未知"
                        info = _chat_info_text(chat, (r.get("result") if r.get("ok") else {}), cnt)
                        if tpl.strip():
                            info = _chat_info_apply_tpl(tpl, _chat_info_vals(
                                chat, (r.get("result") if r.get("ok") else {}), cnt))
                    if not step.get("status") == "err" and info:
                        # 自定义模板时不再强加 ℹ️ 前缀，版式完全由模板决定；
                        # 模板里可再引用 {{vars.xxx}}，先渲染完再存入变量，保证下游引用一致
                        if tpl.strip():
                            info = render_vars(info, ctx)
                        ctx.setdefault("vars", {})[save_as] = info
                        add_reply(info if tpl.strip() else "ℹ️ " + info, send=True,
                                  markup=kb_ci,
                                  parse_mode=pm if tpl.strip() else "")
                        step["detail"] = "信息写入 vars." + save_as + "：" + info[:120]
            elif ntype == "action.group_settings":
                act = str(p.get("action") or "修改群名称").strip()
                chat = render_vars(p.get("chat_id", ""), ctx).strip() or str(ctx.get("chat_id") or "") or ("测试群" if dry_run else "")
                admins = _group_effective_admins(bot, chat, p, ctx)
                save_as = str(p.get("save_as") or "group_settings").strip() or "group_settings"
                ok_chat, why_chat = _group_target_ok(bot, chat, event, dry_run)
                if admins and event.get("source") not in ("test", "sim") and \
                        str(ctx.get("user_id") or "") not in admins:
                    step["status"] = "blocked"; step["detail"] = "权限拦截：仅管理员可修改群设置"
                    add_reply("⛔ 仅管理员可执行该操作", send=True)
                elif not ok_chat:
                    step["status"] = "blocked"; step["detail"] = "目标群拦截：" + why_chat
                    add_reply("⛔ " + why_chat, send=True)
                elif not chat:
                    step["status"] = "err"; step["detail"] = "缺少群 ID"
                    error = step["detail"]
                else:
                    val = render_vars(p.get("value", ""), ctx).strip()
                    uid = render_vars(p.get("user_id", ""), ctx).strip()
                    tpl_ls, pm_ls = _tpl_by_mode(p, "admins_template")
                    kb_ls = _parse_keyboard(render_vars(p.get("keyboard", ""), ctx))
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
                        payload["permissions"] = dict(_GRAPH_FULL_SEND_PERMS)
                        result_txt = "🔊 已解除全员禁言"
                    elif act == "允许正常发言":
                        method = "setChatPermissions"
                        payload["permissions"] = dict(_GRAPH_FULL_SEND_PERMS)
                        result_txt = "🔊 已允许全体成员正常发言"
                    elif act == "仅允许文字":
                        method = "setChatPermissions"
                        payload["permissions"] = {
                            k: (k == "can_send_messages") for k in _GRAPH_FULL_SEND_PERMS}
                        result_txt = "✏️ 已设为仅允许文字消息（禁止媒体 / 链接 / 投票）"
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
                    elif act == "查看当前权限":
                        method = "getChat"
                    elif act == "同步群设置":
                        method = "sync"
                    else:
                        step["status"] = "err"; step["detail"] = "未知的群设置操作：" + act
                        error = step["detail"]
                    if not step.get("status") == "err":
                        if dry_run:
                            if act == "生成邀请链接":
                                result_txt = "🔗 邀请链接（模拟）：https://t.me/+EXAMPLE_" + str(chat)
                            elif act == "管理员列表":
                                result_txt = "👑 管理员列表（模拟）：群主、管理员（当前为推演模式）"
                                if tpl_ls.strip():
                                    # 模板模式：版式完全由模板决定，不再强加 ⚙ 前缀
                                    result_txt = render_vars(_chat_info_apply_tpl(tpl_ls, {
                                        "chat_id": chat, "count": "2",
                                        "list": "• 测试群主（群主）\n• 测试管理员（管理员）",
                                        "names": "测试群主、测试管理员"}), ctx)
                            elif act == "查看当前权限":
                                result_txt = "🔐 当前默认发言权限：未开启全员禁言（允许正常发言）（模拟）"
                            elif act == "同步群设置":
                                result_txt = "🔄 群设置已同步（模拟）：群 " + str(chat)
                            add_reply(result_txt if (tpl_ls.strip() and act == "管理员列表")
                                      else ("⚙ " + (result_txt or ("群设置：" + act))), send=True,
                                      markup=kb_ls,
                                      parse_mode=pm_ls if (tpl_ls.strip() and act == "管理员列表") else "")
                            step["detail"] = "群设置：" + act + ((" · " + val[:40]) if val else "")
                        elif act == "同步群设置":
                            try:
                                from . import tgbot_admin as _tba
                                bid_s = str(bot.get("id") or "")
                                me_r = call_api(token, "getMe", {}, api_base, proxy)
                                me_id_s = 0
                                if me_r.get("ok"):
                                    try:
                                        me_id_s = int(((me_r.get("result") or {}).get("id")) or 0)
                                    except (TypeError, ValueError):
                                        me_id_s = 0
                                cid_s = _tba._chat_cache_resolve(bid_s, chat) or chat
                                info_s = _tba._fetch_chat_live(token, api_base, proxy, me_id_s, cid_s)
                                if info_s.get("bot_status") in ("error", "left") and info_s.get("error"):
                                    step["status"] = "err"
                                    step["detail"] = "同步群设置失败：" + str(info_s.get("error") or "")
                                    error = step["detail"]
                                else:
                                    if bid_s:
                                        _tba._chat_cache_write(bid_s, cid_s, info_s, time.time())
                                    result_txt = _chat_sync_text(cid_s, info_s)
                                    add_reply(result_txt, send=True, markup=kb_ls)
                                    step["detail"] = "群设置：同步群设置"
                            except Exception as e:
                                step["status"] = "err"
                                step["detail"] = "同步群设置失败：" + str(e)
                                error = step["detail"]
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
                                    names = []
                                    for ad in arr:
                                        au = ad.get("user") or {}
                                        anm = str(au.get("first_name") or au.get("username") or au.get("id") or "")
                                        role = "群主" if ad.get("status") == "creator" else \
                                            ("管理员" + (" · " + str(ad.get("custom_title")) if ad.get("custom_title") else ""))
                                        lines.append("• " + anm + "（" + role + "）")
                                        names.append(anm)
                                    result_txt = "👑 管理员列表（%d 人）：\n" % len(arr) + ("\n".join(lines) if lines else "暂无")
                                    if tpl_ls.strip():
                                        result_txt = _chat_info_apply_tpl(tpl_ls, {
                                            "chat_id": chat, "count": str(len(arr)),
                                            "list": "\n".join(lines) if lines else "暂无",
                                            "names": "、".join(names) if names else "暂无"})
                                elif act == "查看当前权限":
                                    cdata = data if isinstance(data, dict) else {}
                                    result_txt = "🔐 当前默认发言权限：" + _chat_perm_state(cdata.get("permissions"))
                                    if cdata.get("title"):
                                        result_txt += "\n群名称：" + str(cdata.get("title") or "")
                                if tpl_ls.strip() and act == "管理员列表":
                                    # 模板模式：先渲染 {{vars.xxx}} 再回复 / 存变量，保证下游引用一致
                                    result_txt = render_vars(result_txt, ctx)
                                add_reply(result_txt or ("⚙ " + act + "已完成"), send=True,
                                          markup=kb_ls,
                                          parse_mode=pm_ls if (tpl_ls.strip() and act == "管理员列表") else "")
                                step["detail"] = "群设置：" + act
                        if not step.get("status") == "err" and result_txt:
                            ctx.setdefault("vars", {})[save_as] = result_txt
            elif ntype == "action.group_members":
                q_mem = render_vars(p.get("q", ""), ctx).strip()
                role_lbl = str(p.get("role") or "全部").strip()
                chat = render_vars(p.get("chat_id", ""), ctx).strip() or str(ctx.get("chat_id") or "") or ("测试群" if dry_run else "")
                admins = _group_effective_admins(bot, chat, p, ctx)
                save_as = str(p.get("save_as") or "group_members").strip() or "group_members"
                do_reply = str(p.get("reply") or "是").strip() != "否"
                ok_chat, why_chat = _group_target_ok(bot, chat, event, dry_run)
                if admins and event.get("source") not in ("test", "sim") and \
                        str(ctx.get("user_id") or "") not in admins:
                    step["status"] = "blocked"; step["detail"] = "权限拦截：仅管理员可查看群成员列表"
                    add_reply("⛔ 仅管理员可执行该操作", send=True)
                elif not ok_chat:
                    step["status"] = "blocked"; step["detail"] = "目标群拦截：" + why_chat
                    add_reply("⛔ " + why_chat, send=True)
                elif not chat:
                    step["status"] = "err"; step["detail"] = "缺少群 ID"
                    error = step["detail"]
                else:
                    try:
                        lim_mem = max(1, min(int(float(p.get("limit") or 50)), 200))
                    except (TypeError, ValueError):
                        lim_mem = 50
                    tpl_gm, pm_gm = _tpl_by_mode(p, "template")
                    kb_gm = _parse_keyboard(render_vars(p.get("keyboard", ""), ctx))
                    role_map = {"群主": "owner", "管理员": "admin", "机器人": "bot", "普通用户": "member"}
                    role_key = role_map.get(role_lbl, "")
                    labels = {"owner": "群主", "admin": "管理员", "bot": "机器人", "member": "普通用户"}
                    if dry_run:
                        items_mem = [
                            {"user_id": "1", "first_name": "群主", "role": "owner", "messages": 1, "last_time": 0},
                            {"user_id": "2", "first_name": "管理员", "role": "admin", "messages": 2, "last_time": 0},
                            {"user_id": "3", "first_name": "普通用户", "role": "member", "messages": 1, "last_time": 0},
                        ]
                        summary = ("👥 群成员列表（模拟）：共 3 位（群主 1 / 管理员 1 / 机器人 0 / 普通用户 1）\n"
                                   "• 群主 [群主] · ID 1 · 发言 1 条\n"
                                   "• 管理员 [管理员] · ID 2 · 发言 2 条\n"
                                   "• 普通用户 [普通用户] · ID 3 · 发言 1 条")
                        if tpl_gm.strip():
                            summary = render_vars(_chat_info_apply_tpl(tpl_gm, {
                                "chat_id": chat, "total": "3",
                                "roles": "群主 1 / 管理员 1 / 机器人 0 / 普通用户 1",
                                "list": "• 群主 [群主] · ID 1 · 发言 1 条\n"
                                        "• 管理员 [管理员] · ID 2 · 发言 2 条\n"
                                        "• 普通用户 [普通用户] · ID 3 · 发言 1 条"}), ctx)
                        step["detail"] = "群成员列表（模拟）：" + (role_lbl or "全部")
                    else:
                        bid = str(bot.get("id") or "")
                        res_mem = group_members_query(bid, chat, q_mem, role_key, lim_mem, 0)
                        rc = res_mem.get("role_counts") or {}
                        roles_mem = "群主 %d / 管理员 %d / 机器人 %d / 普通用户 %d" % (
                            int(rc.get("owner") or 0), int(rc.get("admin") or 0),
                            int(rc.get("bot") or 0), int(rc.get("member") or 0))
                        items_mem = res_mem.get("items") or []
                        lines = []
                        for x in items_mem:
                            nm = str(x.get("first_name") or "") or (
                                ("@" + str(x.get("username") or "")) if x.get("username")
                                else ("用户 " + str(x.get("user_id") or "")))
                            role_l = labels.get(str(x.get("role") or "member"), "普通用户")
                            last_t = float(x.get("last_time") or 0)
                            tm_s = time.strftime("%Y-%m-%d %H:%M", time.localtime(last_t)) if last_t > 0 else "暂无发言"
                            lines.append("• %s [%s]%s · ID %s · 发言 %d 条 · %s" % (
                                nm, role_l,
                                ((" @" + str(x.get("username") or "")) if x.get("username") else ""),
                                str(x.get("user_id") or ""), int(x.get("messages") or 0), tm_s))
                        if not items_mem:
                            lines.append("（没有符合条件的已知成员）")
                        if res_mem.get("admins_known") is False:
                            lines.append("⚠ 暂时无法读取群管理员表，群主与管理员可能显示为普通用户")
                        summary = ("👥 群成员列表：共 %d 位（%s）\n" % (
                            int(res_mem.get("total") or 0), roles_mem)) + "\n".join(lines)
                        if tpl_gm.strip():
                            summary = render_vars(_chat_info_apply_tpl(tpl_gm, {
                                "chat_id": chat, "total": str(int(res_mem.get("total") or 0)),
                                "roles": roles_mem, "list": "\n".join(lines)}), ctx)
                        summary = summary[:3600]
                        step["detail"] = "群成员列表：共 %d 位" % int(res_mem.get("total") or 0)
                    if save_as:
                        ctx.setdefault("vars", {})[save_as] = summary
                        ctx["vars"][save_as + "_list"] = list(items_mem or [])
                    if do_reply:
                        add_reply(summary, send=True,
                                  markup=kb_gm,
                                  parse_mode=pm_gm if tpl_gm.strip() else "")
            elif ntype == "action.query_messages":
                bid = str(bot.get("id") or "")
                kw = render_vars(p.get("keyword", ""), ctx).strip()
                tpl_qm, pm_qm = _tpl_by_mode(p, "template")
                kb_qm = _parse_keyboard(render_vars(p.get("keyboard", ""), ctx))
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
                if tpl_qm.strip():
                    summary = render_vars(_chat_info_apply_tpl(tpl_qm, {
                        "count": str(len(rows)),
                        "list": "\n".join(lines) if lines else "（没有匹配的消息记录）"}), ctx)
                save_as = str(p.get("save_as") or "").strip()
                if save_as:
                    ctx.setdefault("vars", {})[save_as] = summary
                    ctx["vars"][save_as + "_list"] = [dict(r) for r in rows]
                # 模板模式无前缀；无论模板与否均需发送（send=True），否则真实模式用户收不到结果
                add_reply((summary if tpl_qm.strip() else "🔎 " + summary)[:3600], send=True,
                          markup=kb_qm,
                          parse_mode=pm_qm if tpl_qm.strip() else "")
                step["detail"] = "消息查询：命中 %d 条" % len(rows)
            elif ntype == "action.query_logs":
                bid = str(bot.get("id") or "")
                kw = render_vars(p.get("keyword", ""), ctx).strip().lower()
                tpl_ql, pm_ql = _tpl_by_mode(p, "template")
                kb_ql = _parse_keyboard(render_vars(p.get("keyboard", ""), ctx))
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
                if tpl_ql.strip():
                    summary = render_vars(_chat_info_apply_tpl(tpl_ql, {
                        "count": str(len(logs)),
                        "list": "\n".join(lines) if lines else "（没有匹配的运行日志）"}), ctx)
                save_as = str(p.get("save_as") or "").strip()
                if save_as:
                    ctx.setdefault("vars", {})[save_as] = summary
                    ctx["vars"][save_as + "_list"] = [dict(l) for l in logs]
                # 模板模式无前缀；无论模板与否均需发送（send=True），否则真实模式用户收不到结果
                add_reply((summary if tpl_ql.strip() else "📋 " + summary)[:3600], send=True,
                          markup=kb_ql,
                          parse_mode=pm_ql if tpl_ql.strip() else "")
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
                        header_line = " | ".join(str(c) for c in cols) if cols else ""
                        row_lines = [" | ".join(str(x) for x in tuple(r))[:300] for r in rows]
                        summary = ("查询返回 %d 行\n" % len(rows) + "\n".join(
                            ([header_line] if header_line else []) + row_lines)) if rows else "查询没有返回数据"
                        tpl_dq, pm_dq = _tpl_by_mode(p, "template")
                        if tpl_dq.strip():
                            summary = render_vars(expand_db_rows_tpl(
                                _chat_info_apply_tpl(tpl_dq, {
                                    "count": str(len(rows)), "columns": header_line,
                                    "header": header_line,
                                    "list": "\n".join(row_lines),
                                }), cols, rows, pm_dq), ctx)
                        save_as = str(p.get("save_as") or "").strip()
                        if save_as:
                            ctx.setdefault("vars", {})[save_as] = summary
                            _cols_dq = [str(c) for c in cols]
                            _rows_dict: List[Dict[str, Any]] = []
                            for _r in rows:
                                _vals = [x for x in tuple(_r)]
                                _rows_dict.append({
                                    (_cols_dq[i] if i < len(_cols_dq) else str(i)): _vals[i]
                                    for i in range(min(len(_cols_dq), len(_vals)))
                                } if _cols_dq else list(_vals))
                            ctx["vars"][save_as + "_list"] = _rows_dict
                        add_reply((summary if tpl_dq.strip() else "🗄 " + summary)[:3600],
                                  parse_mode=pm_dq if tpl_dq.strip() else "")
                        step["detail"] = "数据库查询：返回 %d 行" % len(rows)
                    except Exception as ex:
                        step["status"] = "err"; step["detail"] = "SQL 执行失败：" + str(ex)[:120]
                        error = step["detail"]
            elif ntype == "action.copy_message":
                targets = [x.strip() for x in render_vars(p.get("chat_id", ""), ctx).replace("，", ",").split(",") if x.strip()]
                if not targets:
                    targets = [str(ctx.get("chat_id") or "")]
                frm = render_vars(p.get("from_chat_id", ""), ctx).strip() or str(ctx.get("chat_id") or "")
                mid = render_vars(str(p.get("message_id") or ""), ctx).strip() or str(ctx.get("message_id") or "")
                if not frm or not mid:
                    if dry_run:
                        frm = frm or "测试来源"
                        mid = mid or "测试消息"
                if not frm or not mid:
                    step["status"] = "err"; step["detail"] = "缺少来源聊天或消息 ID"
                    error = step["detail"]
                else:
                    ok_targets = []
                    for cid in targets:
                        if dry_run:
                            ok_targets.append(cid)
                            continue
                        res = call_api(token, "copyMessage", {
                            "chat_id": int(cid) if cid.lstrip("-").isdigit() else cid,
                            "from_chat_id": int(frm) if frm.lstrip("-").isdigit() else frm,
                            "message_id": int(mid) if mid.isdigit() else mid}, api_base, proxy)
                        if not res.get("ok"):
                            step["status"] = "err"; step["detail"] = res.get("error", "复制消息失败")
                            error = step["detail"]; break
                        ok_targets.append(cid)
                    if step.get("status") != "err":
                        step["detail"] = "复制消息 #%s → %s" % (mid, ", ".join(ok_targets)[:120])
                        if dry_run:
                            add_reply("📋 " + step["detail"])
            elif ntype == "action.edit_caption":
                mid = render_vars(str(p.get("message_id") or ""), ctx).strip() or str(ctx.get("message_id") or "")
                if not mid and dry_run:
                    mid = "测试消息"
                cap = render_vars(p.get("caption", ""), ctx)
                kb_raw = render_vars(p.get("keyboard", ""), ctx)
                markup = _parse_keyboard(kb_raw, inline=True) if kb_raw.strip() else {}
                if not mid:
                    step["status"] = "err"; step["detail"] = "缺少消息 ID，请先触发一条媒体消息或在节点中填写消息 ID"
                    error = step["detail"]
                elif not cap.strip() and not markup:
                    step["status"] = "err"; step["detail"] = "请填写新的说明文字或新内联按钮"
                    error = step["detail"]
                else:
                    payload = {"chat_id": ctx["chat_id"] or "", "message_id": int(mid) if mid.isdigit() else mid}
                    if cap.strip():
                        payload["caption"] = cap
                    if markup:
                        payload["reply_markup"] = markup
                    step["detail"] = "编辑媒体说明 #" + mid + ("：" + cap[:100] if cap.strip() else "（更新按钮）")
                    if dry_run:
                        add_reply("✏️ " + step["detail"])
                    else:
                        res = call_api(token, "editMessageCaption", payload, api_base, proxy)
                        if not res.get("ok"):
                            step["status"] = "err"; step["detail"] = res.get("error", "编辑媒体说明失败")
                            error = step["detail"]
            elif ntype == "action.voice":
                items = _split_media(p.get("voice", ""), ctx)
                caption = render_vars(p.get("caption", ""), ctx)
                if not items:
                    step["detail"] = "发送语音：未填语音地址或 file_id"
                else:
                    step["detail"] = "发送语音：" + ", ".join(items[:3])[:90]
                    for idx, url in enumerate(items):
                        payload = {"chat_id": ctx["chat_id"] or "", "voice": url}
                        if idx == 0 and caption:
                            payload["caption"] = caption
                        add_reply(caption if idx == 0 and caption else "[语音] " + url[:80], "audio", url)
                        if not dry_run:
                            res = call_api(token, "sendVoice", payload, api_base, proxy)
                            if not res.get("ok"):
                                step["status"] = "err"; step["detail"] = res.get("error", "语音发送失败")
                                error = step["detail"]; break
            elif ntype == "action.sticker":
                items = _split_media(p.get("sticker", ""), ctx)
                if not items:
                    step["detail"] = "发送贴纸：未填贴纸 file_id 或地址"
                else:
                    step["detail"] = "发送贴纸：" + ", ".join(items[:3])[:90]
                    for url in items:
                        add_reply("[贴纸] " + url[:80], "photo", url)
                        if not dry_run:
                            res = call_api(token, "sendSticker",
                                           {"chat_id": ctx["chat_id"] or "", "sticker": url},
                                           api_base, proxy)
                            if not res.get("ok"):
                                step["status"] = "err"; step["detail"] = res.get("error", "贴纸发送失败")
                                error = step["detail"]; break
            elif ntype == "action.venue":
                try:
                    lat = float(render_vars(p.get("latitude") or "0", ctx) or 0)
                    lng = float(render_vars(p.get("longitude") or "0", ctx) or 0)
                    bad_geo = not (-90 <= lat <= 90 and -180 <= lng <= 180)
                except (ValueError, TypeError):
                    lat, lng, bad_geo = 0.0, 0.0, True
                title = render_vars(p.get("title", ""), ctx).strip()
                address = render_vars(p.get("address", ""), ctx).strip()
                if bad_geo:
                    step["status"] = "err"; step["detail"] = "经纬度格式不正确（纬度 -90~90，经度 -180~180）"
                    error = step["detail"]
                elif not title or not address:
                    step["status"] = "err"; step["detail"] = "请填写地点名称与详细地址"
                    error = step["detail"]
                else:
                    add_reply("📍 地点：%s\n%s\n纬度 %.6f · 经度 %.6f" % (title, address, lat, lng))
                    step["detail"] = "发送地点：" + title
                    if not dry_run:
                        res = call_api(token, "sendVenue",
                                       {"chat_id": ctx["chat_id"] or "", "latitude": lat, "longitude": lng,
                                        "title": title[:128], "address": address[:128]}, api_base, proxy)
                        if not res.get("ok"):
                            step["status"] = "err"; step["detail"] = res.get("error", "地点发送失败")
                            error = step["detail"]
            elif ntype == "action.answer_inline":
                qid = str(ctx.get("inline_query_id") or "").strip()
                if not qid:
                    try:
                        upd = event.get("update") if isinstance(event.get("update"), dict) else {}
                        qid = str((upd.get("inline_query") or {}).get("id") or "")
                    except Exception:
                        qid = ""
                if not qid and dry_run:
                    qid = "测试内联查询"
                raw = render_vars(p.get("results", ""), ctx)
                results = []
                for i, line in enumerate([x.strip() for x in raw.replace("\r\n", "\n").split("\n") if x.strip()][:50]):
                    parts = [x.strip() for x in re.split(r"[|｜]", line)]
                    title = parts[0] if parts and parts[0] else ("结果 %d" % (i + 1))
                    content = parts[1] if len(parts) > 1 and parts[1] else title
                    desc = parts[2] if len(parts) > 2 else ""
                    item = {"type": "article", "id": str(i), "title": title[:64],
                            "input_message_content": {"message_content": {"type": "text", "text": content[:4000]}}}
                    if desc:
                        item["description"] = desc[:64]
                    results.append(item)
                if not qid:
                    step["status"] = "err"; step["detail"] = "缺少内联查询 ID（请接在内联查询触发器后）"
                    error = step["detail"]
                elif not results:
                    step["status"] = "err"; step["detail"] = "请填写至少一条内联结果"
                    error = step["detail"]
                else:
                    try:
                        cache_time = max(0, min(int(float(p.get("cache_time") or 0)), 86400))
                    except (ValueError, TypeError):
                        cache_time = 300
                    step["detail"] = "内联应答：返回 %d 条结果" % len(results)
                    if dry_run:
                        add_reply("⚡ " + step["detail"] + "：" + results[0]["title"])
                    else:
                        res = call_api(token, "answerInlineQuery",
                                       {"inline_query_id": qid, "results": results,
                                        "cache_time": cache_time}, api_base, proxy)
                        if not res.get("ok"):
                            step["status"] = "err"; step["detail"] = res.get("error", "内联查询应答失败")
                            error = step["detail"]
            elif ntype == "action.react":
                chat = render_vars(p.get("chat_id", ""), ctx).strip() or str(ctx.get("chat_id") or "")
                mid = render_vars(str(p.get("message_id") or ""), ctx).strip() or str(ctx.get("message_id") or "")
                if not chat and dry_run:
                    chat = "测试群"
                if not mid and dry_run:
                    mid = "测试消息"
                if not chat or not mid:
                    step["status"] = "err"; step["detail"] = "缺少聊天 ID 或消息 ID"
                    error = step["detail"]
                else:
                    emoji = render_vars(p.get("emoji", ""), ctx).strip()
                    chat_v = int(chat) if chat.lstrip("-").isdigit() else chat
                    mid_v = int(mid) if mid.isdigit() else mid
                    reaction = [{"type": "emoji", "emoji": emoji}] if emoji else []
                    step["detail"] = ("添加表情回应：" + emoji) if emoji else "清除消息回应"
                    if dry_run:
                        add_reply("🙂 " + step["detail"] + " #" + str(mid))
                    else:
                        res = call_api(token, "setMessageReaction",
                                       {"chat_id": chat_v, "message_id": mid_v, "reaction": reaction},
                                       api_base, proxy)
                        if not res.get("ok"):
                            step["status"] = "err"; step["detail"] = res.get("error", "消息回应失败")
                            error = step["detail"]
            elif ntype == "action.stop_poll":
                mid = render_vars(str(p.get("message_id") or ""), ctx).strip() or str(ctx.get("message_id") or "")
                if not mid and dry_run:
                    mid = "测试消息"
                name = str(p.get("save_as") or "poll_result").strip() or "poll_result"
                tpl_sp, pm_sp = _tpl_by_mode(p, "template")
                if not mid:
                    step["status"] = "err"; step["detail"] = "缺少投票消息 ID"
                    error = step["detail"]
                elif dry_run:
                    summary_sp = "（模拟）投票已结束"
                    if tpl_sp.strip():
                        summary_sp = render_vars(_chat_info_apply_tpl(tpl_sp, {
                            "question": "", "list": "", "options": "", "count": "0",
                            "total": "0"}), ctx)
                    ctx.setdefault("vars", {})[name] = summary_sp
                    step["detail"] = "结束投票 #" + mid + "（模拟）"
                    add_reply(summary_sp if tpl_sp.strip() else "📊 " + summary_sp,
                              parse_mode=pm_sp if tpl_sp.strip() else "")
                else:
                    mid_v = int(mid) if mid.isdigit() else mid
                    res = call_api(token, "stopPoll",
                                   {"chat_id": ctx["chat_id"] or "", "message_id": mid_v}, api_base, proxy)
                    if not res.get("ok"):
                        step["status"] = "err"; step["detail"] = res.get("error", "结束投票失败")
                        error = step["detail"]
                    else:
                        data = res.get("result") or {}
                        lines = []
                        for opt in (data.get("options") or []):
                            if isinstance(opt, dict):
                                lines.append("%s：%s 票" % (opt.get("text") or "", opt.get("voter_count") or 0))
                        summary = "投票已结束：" + str(data.get("question") or "") + \
                                  ("\n" + "\n".join(lines) if lines else "") + \
                                  "\n总投票人数：%s" % data.get("total_voter_count", 0)
                        if tpl_sp.strip():
                            summary = render_vars(_chat_info_apply_tpl(tpl_sp, {
                                "question": str(data.get("question") or ""),
                                "list": "\n".join(lines),
                                "options": "\n".join(lines),
                                "count": str(len(lines)),
                                "total": str(data.get("total_voter_count", 0)),
                            }), ctx)
                        ctx.setdefault("vars", {})[name] = summary
                        add_reply(summary if tpl_sp.strip() else "📊 " + summary,
                                  parse_mode=pm_sp if tpl_sp.strip() else "")
                        step["detail"] = "结束投票 #" + mid + "，结果写入 vars." + name
            elif ntype == "action.quiz":
                question = render_vars(p.get("question", ""), ctx).strip()
                opts = [x.strip() for x in render_vars(p.get("options", ""), ctx).splitlines() if x.strip()]
                try:
                    correct = int(float(p.get("correct") or 1)) - 1
                except (ValueError, TypeError):
                    correct = -1
                if not question or len(opts) < 2 or len(opts) > 10:
                    step["status"] = "err"; step["detail"] = "测验需要填写题目和 2-10 个选项（每行一个）"
                    error = step["detail"]
                elif not (0 <= correct < len(opts)):
                    step["status"] = "err"; step["detail"] = "正确答案序号需在 1-%d 之间" % len(opts)
                    error = step["detail"]
                else:
                    expl = render_vars(p.get("explanation", ""), ctx).strip()
                    numbered_qz = "\n".join("%d. %s" % (i + 1, o) for i, o in enumerate(opts))
                    text = "❓ 测验：" + question + "\n" + numbered_qz
                    tpl_qz, pm_qz = _tpl_by_mode(p, "template")
                    if tpl_qz.strip():
                        text = render_vars(_chat_info_apply_tpl(tpl_qz, {
                            "question": question, "list": numbered_qz,
                            "options": "\n".join(opts), "count": str(len(opts)),
                            "correct": str(correct + 1), "answer": opts[correct],
                            "explanation": expl,
                        }), ctx)
                    add_reply(text, kind="poll", poll={
                        "question": question, "options": opts, "anonymous": True, "multiple": False},
                        parse_mode=pm_qz if tpl_qz.strip() else "")
                    step["detail"] = "发送测验：" + question[:80] + "（答案 %d）" % (correct + 1)
                    if not dry_run:
                        payload = {"chat_id": ctx["chat_id"] or "", "question": question, "options": opts,
                                   "type": "quiz", "correct_option_id": correct, "is_anonymous": True}
                        if expl:
                            payload["explanation"] = expl[:200]
                        res = call_api(token, "sendPoll", payload, api_base, proxy)
                        if not res.get("ok"):
                            step["status"] = "err"; step["detail"] = res.get("error", "测验发送失败")
                            error = step["detail"]
            elif ntype == "action.dice":
                emoji = render_vars(p.get("emoji", "🎲"), ctx).strip() or "🎲"
                name = str(p.get("save_as") or "dice").strip() or "dice"
                add_reply("🎲 发送骰子：" + emoji + ("（模拟）" if dry_run else ""))
                if dry_run:
                    ctx.setdefault("vars", {})[name] = "4"
                    step["detail"] = "发送骰子：%s → vars.%s = 4（模拟）" % (emoji, name)
                else:
                    res = call_api(token, "sendDice", {"chat_id": ctx["chat_id"] or "", "emoji": emoji},
                                   api_base, proxy)
                    if not res.get("ok"):
                        step["status"] = "err"; step["detail"] = res.get("error", "骰子发送失败")
                        error = step["detail"]
                    else:
                        val = str((((res.get("result") or {}).get("dice") or {}).get("value")) or "")
                        ctx.setdefault("vars", {})[name] = val
                        step["detail"] = "发送骰子：%s → 点数 %s" % (emoji, val or "?")
            elif ntype == "action.pre_checkout":
                qid = str(ctx.get("pre_checkout_query_id") or "").strip()
                if not qid:
                    try:
                        upd = event.get("update") if isinstance(event.get("update"), dict) else {}
                        qid = str((upd.get("pre_checkout_query") or {}).get("id") or "")
                    except Exception:
                        qid = ""
                ok = str(p.get("ok") or "通过") != "拒绝"
                msg = render_vars(p.get("error_message", ""), ctx).strip()
                if not qid and dry_run:
                    qid = "测试预结算查询"
                if not qid:
                    step["status"] = "err"; step["detail"] = "缺少预结算查询 ID（请接在预结算查询触发器后）"
                    error = step["detail"]
                else:
                    if not ok and not msg:
                        msg = "订单校验未通过，请稍后重试"
                    payload = {"pre_checkout_query_id": qid, "ok": ok}
                    if not ok:
                        payload["error_message"] = msg[:200]
                    step["detail"] = ("通过支付预结算" if ok else "拒绝支付预结算：" + msg[:80])
                    if dry_run:
                        add_reply("💳 " + step["detail"])
                    else:
                        res = call_api(token, "answerPreCheckoutQuery", payload, api_base, proxy)
                        if not res.get("ok"):
                            step["status"] = "err"; step["detail"] = res.get("error", "支付预结算应答失败")
                            error = step["detail"]
            elif ntype == "action.chat_picker":
                bid = str(bot.get("id") or "")
                prefix = str(p.get("prefix") or "gm_sel").strip() or "gm_sel"
                title = render_vars(p.get("title", ""), ctx).strip() or "🤖 机器人已加入的群组 / 频道"
                mode = str(p.get("mode") or "我拉入的").strip()
                save_as = str(p.get("save_as") or "bot_chats").strip() or "bot_chats"
                tpl_cp, pm_cp = _tpl_by_mode(p, "template")
                uid = str(ctx.get("user_id") or "")
                g_admins = set(str(x) for x in (ctx.get("_global_admins") or ()))
                rows_all = list_bot_chats(bid, only_member=True, limit=50)
                if mode != "全部已加入" and uid not in g_admins:
                    rows = [r for r in rows_all
                            if not str(r.get("added_by") or "").strip()
                            or str(r.get("added_by") or "") == uid]
                else:
                    rows = rows_all
                item_lines = []
                for r in rows:
                    nm = str(r.get("title") or r.get("username") or r.get("chat_id") or "")
                    kind = {"channel": "📢 频道", "supergroup": "👥 超级群",
                            "group": "👥 群组"}.get(str(r.get("chat_type") or ""), "👥 群组")
                    item_lines.append("• %s（%s · %s）" % (nm, kind, r.get("chat_id")))
                tip_cp = ("请点击下方按钮选择要管理的群组 / 频道：" if rows
                          else "请先把机器人拉进群聊或频道（并设为管理员），再回来查看。")
                list_cp = "\n".join(item_lines) if item_lines else "还没有可管理的群组 / 频道。"
                lines = [title, ""]
                if rows:
                    lines.extend(item_lines)
                    lines.append("")
                    lines.append(tip_cp)
                else:
                    lines.append(list_cp)
                    lines.append(tip_cp)
                summary = "\n".join(lines)
                if tpl_cp.strip():
                    summary = render_vars(_chat_info_apply_tpl(tpl_cp, {
                        "title": title, "total": str(len(rows)),
                        "list": list_cp, "tip": tip_cp,
                    }), ctx)
                ctx.setdefault("vars", {})[save_as] = summary
                ctx["vars"][save_as + "_list"] = [
                    {"chat_id": str(r.get("chat_id") or ""),
                     "title": str(r.get("title") or r.get("username") or r.get("chat_id") or ""),
                     "username": str(r.get("username") or ""),
                     "chat_type": str(r.get("chat_type") or "")}
                    for r in rows
                ]
                kb = None
                if rows:
                    btns = []
                    for r in rows:
                        nm = str(r.get("title") or r.get("username") or r.get("chat_id") or "")
                        data = (prefix + ":" + str(r.get("chat_id") or ""))[:64]
                        btns.append({"text": (nm[:28] or str(r.get("chat_id"))), "callback_data": data})
                    kb = {"inline_keyboard": [[b] for b in btns]}
                step["detail"] = "已加入群组列表：%d 个" % len(rows)
                add_reply(summary[:3600], markup=kb or {}, send=True,
                          parse_mode=pm_cp if tpl_cp.strip() else "")
            elif ntype == "action.forum_topic":
                act = str(p.get("action") or "创建话题").strip()
                chat = render_vars(p.get("chat_id", ""), ctx).strip() or str(ctx.get("chat_id") or "") or ("测试群" if dry_run else "")
                admins = _group_effective_admins(bot, chat, p, ctx)
                save_as = str(p.get("save_as") or "topic").strip() or "topic"
                name = render_vars(p.get("name", ""), ctx).strip()
                if name in ("-", "无", "不命名"):
                    name = ""
                tid_raw = render_vars(str(p.get("topic_id") or ""), ctx).strip()
                ok_chat, why_chat = _group_target_ok(bot, chat, event, dry_run)
                if admins and event.get("source") not in ("test", "sim") and \
                        str(ctx.get("user_id") or "") not in admins:
                    step["status"] = "blocked"; step["detail"] = "权限拦截：仅管理员可管理话题"
                    add_reply("⛔ 仅管理员可执行该操作", send=True)
                elif not ok_chat:
                    step["status"] = "blocked"; step["detail"] = "目标群拦截：" + why_chat
                    add_reply("⛔ " + why_chat, send=True)
                elif not chat:
                    step["status"] = "err"; step["detail"] = "缺少群 ID"
                    error = step["detail"]
                elif act in ("创建话题", "编辑话题") and not name:
                    step["status"] = "err"; step["detail"] = "请填写话题名称"
                    error = step["detail"]
                elif act != "创建话题" and not tid_raw:
                    step["status"] = "err"; step["detail"] = "请填写话题 ID（message_thread_id）"
                    error = step["detail"]
                else:
                    chat_v = int(chat) if chat.lstrip("-").isdigit() else chat
                    tid_v = int(tid_raw) if tid_raw.isdigit() else tid_raw
                    method = {"创建话题": "createForumTopic", "编辑话题": "editForumTopic",
                              "关闭话题": "closeForumTopic", "重开话题": "reopenForumTopic",
                              "删除话题": "deleteForumTopic"}.get(act, "")
                    payload = {"chat_id": chat_v}
                    if act == "创建话题":
                        payload["name"] = name[:128]
                    else:
                        payload["message_thread_id"] = tid_v
                        if act == "编辑话题":
                            payload["name"] = name[:128]
                    if dry_run:
                        if act == "创建话题":
                            ctx.setdefault("vars", {})[save_as] = "1"
                            add_reply("💬 创建话题：%s（模拟 ID 1）" % name[:60], send=True)
                            step["detail"] = "创建话题：" + name[:80]
                        else:
                            add_reply("💬 话题操作：" + act + " #" + str(tid_raw), send=True)
                            step["detail"] = act + " #" + str(tid_raw)
                    else:
                        res = call_api(token, method, payload, api_base, proxy)
                        if not res.get("ok"):
                            _err = str(res.get("error") or (act + "失败"))
                            step["status"] = "err"; step["detail"] = _err
                            error = _err
                            if act == "创建话题":
                                add_reply("❌ 创建话题失败：" + _err +
                                          "\n提示：创建话题需要群已开启「话题」功能，并把机器人设为管理员且授予「管理话题」权限。",
                                          send=True)
                            else:
                                add_reply("❌ " + act + "失败：" + _err, send=True)
                        else:
                            data = res.get("result") or {}
                            if act == "创建话题":
                                tid_new = data.get("message_thread_id") if isinstance(data, dict) else ""
                                ctx.setdefault("vars", {})[save_as] = str(tid_new or "")
                                step["detail"] = "创建话题：%s（ID %s）" % (name[:60], tid_new)
                            else:
                                step["detail"] = act + " #" + str(tid_raw)
                            add_reply("💬 " + step["detail"], send=True)
            elif ntype == "action.purge_messages":
                chat = render_vars(p.get("chat_id", ""), ctx).strip() or str(ctx.get("chat_id") or "") or ("测试群" if dry_run else "")
                admins = _group_effective_admins(bot, chat, p, ctx)
                raw = render_vars(p.get("message_ids", ""), ctx)
                ids = []
                for seg in re.split(r"[\s,，;；]+", raw):
                    s = seg.strip()
                    if s and s.lstrip("-").isdigit():
                        v = int(s)
                        if v not in ids:
                            ids.append(v)
                ok_chat, why_chat = _group_target_ok(bot, chat, event, dry_run)
                if admins and event.get("source") not in ("test", "sim") and \
                        str(ctx.get("user_id") or "") not in admins:
                    step["status"] = "blocked"; step["detail"] = "权限拦截：仅管理员可批量删除消息"
                    add_reply("⛔ 仅管理员可执行该操作", send=True)
                elif not ok_chat:
                    step["status"] = "blocked"; step["detail"] = "目标群拦截：" + why_chat
                    add_reply("⛔ " + why_chat, send=True)
                elif not chat:
                    step["status"] = "err"; step["detail"] = "缺少群 / 频道 ID"
                    error = step["detail"]
                elif not ids:
                    step["status"] = "err"; step["detail"] = "请填写要删除的消息 ID（数字，多个用逗号 / 空格 / 换行分隔）"
                    error = step["detail"]
                else:
                    ids = ids[:100]
                    chat_v = int(chat) if chat.lstrip("-").isdigit() else chat
                    step["detail"] = "批量删除 %d 条消息：%s" % (len(ids), ", ".join(str(x) for x in ids[:10]))
                    if dry_run:
                        add_reply("🗑 " + step["detail"], send=True)
                    else:
                        res = call_api(token, "deleteMessages",
                                       {"chat_id": chat_v, "message_ids": ids}, api_base, proxy)
                        if not res.get("ok"):
                            step["status"] = "err"; step["detail"] = res.get("error", "批量删除失败")
                            error = step["detail"]
                        else:
                            add_reply("🗑 " + step["detail"], send=True)
            elif ntype == "action.invite_link":
                act = str(p.get("action") or "创建邀请链接").strip()
                chat = render_vars(p.get("chat_id", ""), ctx).strip() or str(ctx.get("chat_id") or "") or ("测试群" if dry_run else "")
                admins = _group_effective_admins(bot, chat, p, ctx)
                save_as = str(p.get("save_as") or "invite_link").strip() or "invite_link"
                tpl_iv, pm_iv = _tpl_by_mode(p, "template")
                kb_iv = _parse_keyboard(render_vars(p.get("keyboard", ""), ctx))
                link = render_vars(p.get("link", ""), ctx).strip()
                name = render_vars(p.get("name", ""), ctx).strip()
                if name in ("-", "无", "不命名"):
                    name = ""
                try:
                    expire_secs = max(0, int(float(p.get("expire_seconds") or 0)))
                except (ValueError, TypeError):
                    expire_secs = 0
                try:
                    member_limit = max(0, int(float(p.get("member_limit") or 0)))
                except (ValueError, TypeError):
                    member_limit = 0
                need_approve = str(p.get("creates_join_request") or "否") == "是"
                ok_chat, why_chat = _group_target_ok(bot, chat, event, dry_run)
                if admins and event.get("source") not in ("test", "sim") and \
                        str(ctx.get("user_id") or "") not in admins:
                    step["status"] = "blocked"; step["detail"] = "权限拦截：仅管理员可管理邀请链接"
                    add_reply("⛔ 仅管理员可执行该操作", send=True)
                elif not ok_chat:
                    step["status"] = "blocked"; step["detail"] = "目标群拦截：" + why_chat
                    add_reply("⛔ " + why_chat, send=True)
                elif not chat:
                    step["status"] = "err"; step["detail"] = "缺少群 / 频道 ID"
                    error = step["detail"]
                elif act != "创建邀请链接" and not link:
                    step["status"] = "err"; step["detail"] = "请填写要编辑 / 撤销的邀请链接"
                    error = step["detail"]
                else:
                    chat_v = int(chat) if chat.lstrip("-").isdigit() else chat
                    payload = {"chat_id": chat_v}
                    if act == "创建邀请链接":
                        method = "createChatInviteLink"
                        if name:
                            payload["name"] = name[:32]
                        if expire_secs > 0:
                            payload["expire_date"] = int(time.time()) + expire_secs
                        if member_limit > 0:
                            payload["member_limit"] = member_limit
                        if need_approve:
                            payload["creates_join_request"] = True
                    elif act == "编辑邀请链接":
                        method = "editChatInviteLink"
                        payload["invite_link"] = link
                        if name:
                            payload["name"] = name[:32]
                        if expire_secs > 0:
                            payload["expire_date"] = int(time.time()) + expire_secs
                        if member_limit > 0:
                            payload["member_limit"] = member_limit
                        payload["creates_join_request"] = need_approve
                    else:
                        method = "revokeChatInviteLink"
                        payload["invite_link"] = link
                    if dry_run:
                        if act == "创建邀请链接":
                            out = "https://t.me/+EXAMPLE_" + str(chat)
                            ctx.setdefault("vars", {})[save_as] = out
                            step["detail"] = "创建邀请链接（模拟）：" + out
                        elif act == "编辑邀请链接":
                            ctx.setdefault("vars", {})[save_as] = link
                            step["detail"] = "编辑邀请链接（模拟）：" + link
                        else:
                            ctx.setdefault("vars", {})[save_as] = ""
                            step["detail"] = "撤销邀请链接（模拟）：" + link
                        if tpl_iv.strip():
                            # 模板模式：版式完全由模板决定，不再强加 🔗 前缀
                            add_reply(render_vars(_chat_info_apply_tpl(tpl_iv, {
                                "action": act, "chat_id": chat, "name": name,
                                "link": str((ctx.get("vars") or {}).get(save_as) or link)}), ctx), send=True,
                                markup=kb_iv, parse_mode=pm_iv)
                        else:
                            add_reply("🔗 " + step["detail"], send=True, markup=kb_iv)
                    else:
                        res = call_api(token, method, payload, api_base, proxy)
                        if not res.get("ok"):
                            step["status"] = "err"; step["detail"] = res.get("error", act + "失败")
                            error = step["detail"]
                        else:
                            data = res.get("result") or {}
                            if act == "撤销邀请链接":
                                ctx.setdefault("vars", {})[save_as] = ""
                                step["detail"] = "撤销邀请链接：" + link[:80]
                            else:
                                out = str(data.get("invite_link") or "") if isinstance(data, dict) else str(data or "")
                                ctx.setdefault("vars", {})[save_as] = out
                                step["detail"] = act + "：" + out[:120]
                            if tpl_iv.strip():
                                # 模板模式：版式完全由模板决定，不再强加 🔗 前缀
                                add_reply(render_vars(_chat_info_apply_tpl(tpl_iv, {
                                    "action": act, "chat_id": chat, "name": name,
                                    "link": str((ctx.get("vars") or {}).get(save_as) or link)}), ctx), send=True,
                                    markup=kb_iv, parse_mode=pm_iv)
                            else:
                                add_reply("🔗 " + step["detail"], send=True, markup=kb_iv)
            elif ntype == "action.leave_chat":
                chat = render_vars(p.get("chat_id", ""), ctx).strip() or str(ctx.get("chat_id") or "") or ("测试群" if dry_run else "")
                admins = _group_effective_admins(bot, chat, p, ctx)
                ok_chat, why_chat = _group_target_ok(bot, chat, event, dry_run)
                if admins and event.get("source") not in ("test", "sim") and \
                        str(ctx.get("user_id") or "") not in admins:
                    step["status"] = "blocked"; step["detail"] = "权限拦截：仅管理员可执行退出操作"
                    add_reply("⛔ 仅管理员可执行该操作", send=True)
                elif not ok_chat:
                    step["status"] = "blocked"; step["detail"] = "目标群拦截：" + why_chat
                    add_reply("⛔ " + why_chat, send=True)
                elif not chat:
                    step["status"] = "err"; step["detail"] = "缺少群 / 频道 ID"
                    error = step["detail"]
                else:
                    chat_v = int(chat) if chat.lstrip("-").isdigit() else chat
                    step["detail"] = "退出群组 / 频道：" + str(chat)
                    if dry_run:
                        add_reply("🚪 " + step["detail"])
                    else:
                        res = call_api(token, "leaveChat", {"chat_id": chat_v}, api_base, proxy)
                        if not res.get("ok"):
                            step["status"] = "err"; step["detail"] = res.get("error", "退出失败")
                            error = step["detail"]
                        else:
                            mark_bot_chat_left(str(bot.get("id") or ""), chat, "left")
            elif ntype == "action.announce":
                targets = [x.strip() for x in render_vars(p.get("chat_id", ""), ctx).replace("，", ",").split(",") if x.strip()]
                if not targets:
                    targets = [str(ctx.get("chat_id") or "")]
                text = render_vars(p.get("text", ""), ctx)
                pm = (p.get("parse_mode") or "").strip()
                kb = _parse_keyboard(render_vars(p.get("keyboard", ""), ctx), layout=p.get("layout", "auto"))
                silent = str(p.get("silent") or "否") == "是"
                pin = str(p.get("pin") or "置顶") == "置顶"
                name = str(p.get("save_as") or "announce_msg_id").strip() or "announce_msg_id"
                bid_a = str(bot.get("id") or "")
                admins_a = set(_effective_admins(p, ctx))
                for cid in targets:
                    _rec_a = bot_chat_allowed(bid_a, cid)
                    if _rec_a and _rec_a.get("added_by"):
                        admins_a.add(str(_rec_a["added_by"]))
                ok_tg = True
                bad_tg = ""
                if not dry_run and event.get("source") not in ("test", "sim"):
                    for cid in targets:
                        if cid and not bot_chat_allowed(bid_a, cid):
                            ok_tg, bad_tg = False, cid
                            break
                if admins_a and event.get("source") not in ("test", "sim") and \
                        str(ctx.get("user_id") or "") not in admins_a:
                    step["status"] = "blocked"; step["detail"] = "权限拦截：仅管理员可发布公告"
                    add_reply("⛔ 仅管理员可执行该操作", send=True)
                elif not ok_tg:
                    step["status"] = "blocked"
                    step["detail"] = "目标群拦截：仅可向已将机器人拉入的群组 / 频道发布公告（%s 不在列表中）" % bad_tg
                    add_reply("⛔ 仅可向已将机器人拉入的群组 / 频道发布公告（%s 不在列表中）" % bad_tg, send=True)
                elif not text.strip():
                    step["status"] = "err"; step["detail"] = "公告内容不能为空"
                    error = step["detail"]
                elif not any(x.strip() for x in targets):
                    step["status"] = "err"; step["detail"] = "缺少目标群 / 频道 ID"
                    error = step["detail"]
                else:
                    ids = []
                    for cid in targets:
                        cid = cid.strip()
                        if not cid:
                            continue
                        chat_v = int(cid) if cid.lstrip("-").isdigit() else cid
                        payload = {"chat_id": chat_v, "text": text or " "}
                        if pm:
                            payload["parse_mode"] = pm
                        if kb:
                            payload["reply_markup"] = kb
                        if silent:
                            payload["disable_notification"] = True
                        add_reply(text, markup=kb)
                        if dry_run:
                            ids.append("测试消息")
                            continue
                        res = call_api(token, "sendMessage", payload, api_base, proxy)
                        if not res.get("ok"):
                            step["status"] = "err"; step["detail"] = res.get("error", "公告发送失败")
                            error = step["detail"]; break
                        mid = (res.get("result") or {}).get("message_id") if isinstance(res.get("result"), dict) else ""
                        if pin and mid:
                            r2 = call_api(token, "pinChatMessage",
                                          {"chat_id": chat_v, "message_id": mid,
                                           "disable_notification": silent}, api_base, proxy)
                            if not r2.get("ok"):
                                step["status"] = "err"; step["detail"] = r2.get("error", "公告置顶失败")
                                error = step["detail"]; break
                        ids.append(str(mid or ""))
                    if step.get("status") != "err":
                        if ids:
                            ctx.setdefault("vars", {})[name] = ",".join(ids)
                        step["detail"] = "发布公告 → %s%s%s" % (
                            ", ".join(x for x in targets if x)[:80],
                            "（已置顶）" if pin else "",
                            "（模拟）" if dry_run else "")
            elif ntype == "action.announce_media":
                targets = [x.strip() for x in render_vars(p.get("chat_id", ""), ctx).replace("，", ",").split(",") if x.strip()]
                if not targets:
                    targets = [str(ctx.get("chat_id") or "")]
                mt = str(p.get("media_type") or "图片").strip() or "图片"
                media = render_vars(p.get("media", ""), ctx).strip()
                caption = render_vars(p.get("caption", ""), ctx)
                if caption.strip() == "-":
                    caption = ""
                pm = (p.get("parse_mode") or "").strip()
                kb = _parse_keyboard(render_vars(p.get("keyboard", ""), ctx), layout=p.get("layout", "auto"))
                silent = str(p.get("silent") or "否") == "是"
                pin = str(p.get("pin") or "置顶") == "置顶"
                name = str(p.get("save_as") or "announce_msg_id").strip() or "announce_msg_id"
                bid_m = str(bot.get("id") or "")
                admins_m = set(_effective_admins(p, ctx))
                for cid in targets:
                    _rec_m = bot_chat_allowed(bid_m, cid)
                    if _rec_m and _rec_m.get("added_by"):
                        admins_m.add(str(_rec_m["added_by"]))
                ok_tgm = True
                bad_tgm = ""
                if not dry_run and event.get("source") not in ("test", "sim"):
                    for cid in targets:
                        if cid and not bot_chat_allowed(bid_m, cid):
                            ok_tgm, bad_tgm = False, cid
                            break
                if admins_m and event.get("source") not in ("test", "sim") and \
                        str(ctx.get("user_id") or "") not in admins_m:
                    step["status"] = "blocked"; step["detail"] = "权限拦截：仅管理员可发布图文公告"
                    add_reply("⛔ 仅管理员可执行该操作", send=True)
                elif not ok_tgm:
                    step["status"] = "blocked"
                    step["detail"] = "目标群拦截：仅可向已将机器人拉入的群组 / 频道发布公告（%s 不在列表中）" % bad_tgm
                    add_reply("⛔ 仅可向已将机器人拉入的群组 / 频道发布公告（%s 不在列表中）" % bad_tgm, send=True)
                elif not media:
                    step["status"] = "err"; step["detail"] = "请填写图片 / 视频 / 文件的地址或 file_id"
                    error = step["detail"]
                elif not any(x.strip() for x in targets):
                    step["status"] = "err"; step["detail"] = "缺少目标群 / 频道 ID"
                    error = step["detail"]
                else:
                    method, field, kind = {"图片": ("sendPhoto", "photo", "photo"),
                                           "视频": ("sendVideo", "video", "video"),
                                           "文件": ("sendDocument", "document", "document")}.get(
                        mt, ("sendPhoto", "photo", "photo"))
                    ids = []
                    for cid in targets:
                        cid = cid.strip()
                        if not cid:
                            continue
                        chat_v = int(cid) if cid.lstrip("-").isdigit() else cid
                        payload = {"chat_id": chat_v, field: media}
                        if caption:
                            payload["caption"] = caption
                        if pm:
                            payload["parse_mode"] = pm
                        if kb:
                            payload["reply_markup"] = kb
                        if silent:
                            payload["disable_notification"] = True
                        add_reply(caption or ("[公告%s] " % mt) + media[:80], kind, media)
                        if dry_run:
                            ids.append("测试消息")
                            continue
                        res = call_api(token, method, payload, api_base, proxy)
                        if not res.get("ok"):
                            step["status"] = "err"; step["detail"] = res.get("error", mt + "公告发送失败")
                            error = step["detail"]; break
                        mid = (res.get("result") or {}).get("message_id") if isinstance(res.get("result"), dict) else ""
                        if pin and mid:
                            r2 = call_api(token, "pinChatMessage",
                                          {"chat_id": chat_v, "message_id": mid,
                                           "disable_notification": silent}, api_base, proxy)
                            if not r2.get("ok"):
                                step["status"] = "err"; step["detail"] = r2.get("error", "公告置顶失败")
                                error = step["detail"]; break
                        ids.append(str(mid or ""))
                    if step.get("status") != "err":
                        if ids:
                            ctx.setdefault("vars", {})[name] = ",".join(ids)
                        step["detail"] = "发布图文公告（%s）→ %s%s%s" % (
                            mt, ", ".join(x for x in targets if x)[:80],
                            "（已置顶）" if pin else "",
                            "（模拟）" if dry_run else "")
            elif ntype == "action.media_stats":
                dp = render_vars(p.get("dir_path", ""), ctx).strip()
                name = str(p.get("save_as") or "media_stats").strip() or "media_stats"
                recursive = str(p.get("recursive") or "是") != "否"
                if not dp:
                    step["status"] = "err"; step["detail"] = "未填写媒体目录"
                    error = step["detail"]
                elif not os.path.isdir(dp):
                    step["status"] = "err"; step["detail"] = "目录不存在或不可读：" + dp
                    error = step["detail"]
                else:
                    photo_ext = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"}
                    video_ext = {".mp4", ".mkv", ".avi", ".mov", ".webm", ".ts", ".flv",
                                 ".wmv", ".m4v", ".mpg", ".mpeg", ".3gp"}
                    audio_ext = {".mp3", ".wav", ".flac", ".aac", ".ogg", ".m4a", ".opus", ".wma"}
                    counts = {"photo": 0, "video": 0, "audio": 0, "other": 0}
                    total = 0
                    total_size = 0
                    try:
                        walker = os.walk(dp) if recursive else [(dp, [], os.listdir(dp))]
                        for root, _dirs, files in walker:
                            for fn in files:
                                fp = os.path.join(root, fn)
                                if not os.path.isfile(fp):
                                    continue
                                try:
                                    total_size += os.path.getsize(fp)
                                except OSError:
                                    pass
                                total += 1
                                ext = os.path.splitext(fn)[1].lower()
                                if ext in photo_ext:
                                    counts["photo"] += 1
                                elif ext in video_ext:
                                    counts["video"] += 1
                                elif ext in audio_ext:
                                    counts["audio"] += 1
                                else:
                                    counts["other"] += 1
                    except OSError as ex:
                        step["status"] = "err"; step["detail"] = "读取目录失败：" + str(ex)[:100]
                        error = step["detail"]
                    if step.get("status") != "err":
                        tpl_ms, pm_ms = _tpl_by_mode(p, "template")
                        kb_ms = _parse_keyboard(render_vars(p.get("keyboard", ""), ctx))
                        summary = ("📁 媒体目录统计：%s\n文件总数：%d · 总大小：%.1fMB\n"
                                   "图片 %d · 视频 %d · 音频 %d · 其他 %d" % (
                                       dp, total, total_size / 1048576.0, counts["photo"],
                                       counts["video"], counts["audio"], counts["other"]))
                        if tpl_ms.strip():
                            summary = render_vars(_chat_info_apply_tpl(tpl_ms, {
                                "dir": dp, "total": str(total),
                                "size": "%.1f" % (total_size / 1048576.0),
                                "photo": str(counts["photo"]), "video": str(counts["video"]),
                                "audio": str(counts["audio"]), "other": str(counts["other"])}), ctx)
                        ctx.setdefault("vars", {})[name] = summary
                        add_reply(summary, send=True,
                                  markup=kb_ms,
                                  parse_mode=pm_ms if tpl_ms.strip() else "")
                        step["detail"] = "统计写入 vars.%s：%d 个文件" % (name, total)
            elif ntype == "action.data_stats":
                bid = str(bot.get("id") or "")
                name = str(p.get("save_as") or "data_stats").strip() or "data_stats"
                counts = {"saved": 0, "users": 0, "messages": 0, "logs": 0}
                try:
                    _ensure_bot_data(bid)
                    conn = _bot_conn(bid)
                    try:
                        for key, sql in (
                                ("saved", "SELECT COUNT(*) FROM tgbot_saved WHERE bot_id=?"),
                                ("users", "SELECT COUNT(*) FROM tgbot_users WHERE bot_id=?"),
                                ("messages", "SELECT COUNT(*) FROM tgbot_logs WHERE bot_id=? AND direction IN ('in','out')"),
                                ("logs", "SELECT COUNT(*) FROM tgbot_logs WHERE bot_id=?")):
                            try:
                                row = conn.execute(sql, (bid,)).fetchone()
                                counts[key] = int(row[0] if row else 0)
                            except Exception:
                                counts[key] = 0
                    finally:
                        conn.close()
                except Exception as ex:
                    step["status"] = "err"; step["detail"] = "统计失败：" + str(ex)[:100]
                    error = step["detail"]
                if step.get("status") != "err":
                    tpl_ds, pm_ds = _tpl_by_mode(p, "template")
                    kb_ds = _parse_keyboard(render_vars(p.get("keyboard", ""), ctx))
                    summary = "📊 数据统计\n用户：%d · 消息：%d · 保存记录：%d · 日志：%d" % (
                        counts["users"], counts["messages"], counts["saved"], counts["logs"])
                    if tpl_ds.strip():
                        summary = render_vars(_chat_info_apply_tpl(tpl_ds, {
                            "users": str(counts["users"]), "messages": str(counts["messages"]),
                            "saved": str(counts["saved"]), "logs": str(counts["logs"])}), ctx)
                    ctx.setdefault("vars", {})[name] = summary
                    add_reply(summary, send=True,
                              markup=kb_ds,
                              parse_mode=pm_ds if tpl_ds.strip() else "")
                    step["detail"] = "统计写入 vars." + name
            elif ntype == "action.translate":
                src = render_vars(p.get("text", ""), ctx)
                lang = str(p.get("target_lang") or "英文").strip()
                name = str(p.get("save_as") or "translate").strip() or "translate"
                if not src.strip():
                    step["status"] = "err"; step["detail"] = "待翻译文本为空"
                    error = step["detail"]
                else:
                    result = _ai_reply({
                        "prompt": "你是专业翻译，请把用户文本翻译成%s，只输出译文，不要解释。" % lang,
                        "api_base": p.get("api_base", ""), "api_key": p.get("api_key", ""),
                        "model": p.get("model", "")}, {"text": src})
                    ctx.setdefault("vars", {})[name] = result
                    step["detail"] = "翻译写入 vars." + name + "：" + result[:100]
                    if str(p.get("send") or "否") == "是":
                        add_reply(result)
                        if not dry_run:
                            res = call_api(token, "sendMessage",
                                           {"chat_id": ctx["chat_id"] or "", "text": result or " "},
                                           api_base, proxy)
                            if not res.get("ok"):
                                step["status"] = "err"; step["detail"] = res.get("error", "翻译结果发送失败")
                                error = step["detail"]
            elif ntype == "action.code":
                code = str(p.get("code") or "")
                if not code.strip():
                    step["status"] = "err"; step["detail"] = "请填写 Python 代码"
                    error = step["detail"]
                else:
                    pm_code = _norm_parse_mode(p.get("parse_mode"))
                    kb_code = _parse_keyboard(render_vars(str(p.get("keyboard") or ""), ctx))
                    _logs: List[str] = []
                    _pending: List[Dict[str, Any]] = []

                    def _code_log(*args: Any) -> None:
                        _logs.append(" ".join(str(a) for a in args))

                    def _code_print(*args: Any, **kw: Any) -> None:
                        _logs.append(kw.get("sep", " ").join(str(a) for a in args))

                    def _code_reply(text: Any, parse_mode: str = "", markup: Any = None) -> None:
                        _pending.append({"text": str(text or ""), "parse_mode": str(parse_mode or ""),
                                         "markup": markup})

                    def _code_tg(method: str, payload: Any = None) -> Dict[str, Any]:
                        return call_api(token, str(method or ""),
                                        payload if isinstance(payload, dict) else {}, api_base, proxy)

                    _bid_code = str(bot.get("id") or "")
                    _env: Dict[str, Any] = {
                        "__name__": "__tgbot_code__",
                        "vars": ctx.setdefault("vars", {}), "ctx": ctx, "event": event, "bot": bot,
                        "result": None, "output": None,
                        "log": _code_log, "print": _code_print, "reply": _code_reply, "tg": _code_tg,
                        "_logs": _logs,
                        "json": json, "re": re, "math": math, "time": time,
                        "datetime": datetime, "random": random, "hashlib": hashlib,
                        "urllib": urllib, "os": os, "collections": collections,
                        "itertools": itertools, "statistics": statistics,
                        "decimal": decimal, "html": html, "base64": base64,
                        "bot_chats": lambda: list_bot_chats(_bid_code),
                        "bot_users": lambda: list_bot_users(_bid_code, 500),
                        "add_log": lambda text: add_log(_bid_code, "log", str(text)[:500], "", "万能代码卡片"),
                    }
                    try:
                        try:
                            import requests as _requests
                            _env["requests"] = _requests
                        except ImportError:
                            pass
                        _run_custom_code(code, _env, p.get("timeout") or 5)
                        val = _env.get("result")
                        if val is None:
                            val = _env.get("output")
                        out_text = "" if val is None else (
                            val if isinstance(val, str) else json.dumps(val, ensure_ascii=False))
                        if not out_text:
                            out_text = "\n".join(_env.get("_logs") or [])
                        save_as = str(p.get("save_as") or "code_result").strip()
                        if save_as:
                            ctx.setdefault("vars", {})[save_as] = out_text[:MAX_TEXT]
                        for _msg in _pending:
                            _mk = _msg["markup"]
                            add_reply(_msg["text"][:MAX_TEXT], send=True,
                                      markup=_parse_keyboard(_mk) if isinstance(_mk, str) else (_mk or {}),
                                      parse_mode=_norm_parse_mode(_msg["parse_mode"]))
                        if str(p.get("send") or "否") == "是" and out_text:
                            add_reply(out_text[:MAX_TEXT], send=True,
                                      markup=kb_code, parse_mode=pm_code)
                        step["detail"] = "万能代码执行完成" + (("：" + out_text[:120]) if out_text else "")
                        if _logs:
                            add_log(_bid_code, "log", "代码日志：" + " | ".join(_logs)[:500], "", "万能代码卡片")
                    except Exception as e:
                        step["status"] = "err"
                        step["detail"] = "代码执行失败：" + _zh_err(e, "请检查代码语法与运行时错误")
                        error = step["detail"]
            if edge_vars:
                _ed = "，".join(str(k) + "=" + str(v)[:40] for k, v in edge_vars.items())
                step["detail"] = (str(step.get("detail") or "") + " · 连线数据 {" + _ed[:200] + "}").lstrip(" ·")
            steps.append(step)
            # 中途退出循环：把控制权交回所属循环卡片，由它走「结束」分支继续后续流程
            if branch == "__break__":
                _bl = str(ctx.get("_break_loop") or "")
                if _bl:
                    _snap_b = dict(ctx)
                    _snap_b["vars"] = dict(ctx.get("vars") or {})
                    q.append((_bl, "__break__", _snap_b, {}))
                continue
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
    # 真实消息触发的动作失败时补发明确提示，避免用户只看到「没反应」
    # （按钮回调的失败信息由 answerCallbackQuery 弹窗提示，这里不重复发送）
    if error and not dry_run and str(event.get("type") or "") != "callback" and \
            not any(str(x).startswith("❌") for x in replies):
        add_reply("❌ 操作失败：" + str(error), send=True)
    return {"ok": not error, "matched": True, "steps": steps, "replies": replies,
            "cards": cards, "menus": menus, "error": error, "truncated": len(steps) >= MAX_STEPS}


def run_graph(bot: Dict[str, Any], event: Dict[str, Any], dry_run: bool = False) -> Dict[str, Any]:
    """执行 Bot 的可视化节点图。多画布时按画布顺序依次匹配，首个命中的画布执行。"""
    canvases = _bot_canvases(bot)
    if len(canvases) <= 1:
        sub = dict(bot) if isinstance(bot, dict) else {}
        sub.pop("canvases", None)
        sub["graph"] = canvases[0]["graph"]
        sub["_canvases"] = canvases
        return _run_single_graph(sub, event, dry_run=dry_run)
    order = list(canvases)
    # 显式起点（等待输入续接 / 测试入口）与挂起输入的节点所在画布优先执行，避免其它画布误抢匹配
    probe: List[str] = []
    ev = event if isinstance(event, dict) else {}
    _start = str(ev.get("_start") or "").strip()
    if _start:
        probe.append(_start)
    _bid = str(bot.get("id") or "")
    if _bid:
        try:
            _pend = _input_get(_bid, str(ev.get("chat_id") or ""), str(ev.get("user_id") or ""), dry_run)
        except Exception:
            _pend = None
        if _pend:
            probe.append(str(_pend.get("next_node") or ""))
            probe.append(str(_pend.get("node_id") or ""))
    probe = [x for x in probe if x]
    if probe:
        hit = None
        for c in canvases:
            nids = {str(n.get("id") or "") for n in (c["graph"].get("nodes") or []) if isinstance(n, dict)}
            if any(x in nids for x in probe):
                hit = c
                break
        if hit is not None:
            order = [hit] + [c for c in canvases if c is not hit]
    first_unmatched = None
    for c in order:
        sub = dict(bot)
        sub.pop("canvases", None)
        sub["graph"] = c["graph"]
        sub["_canvases"] = canvases
        res = _run_single_graph(sub, event, dry_run=dry_run)
        if res.get("matched"):
            res["canvas_id"] = c["id"]
            res["canvas_name"] = c["name"]
            return res
        if first_unmatched is None:
            first_unmatched = res
    if first_unmatched is None:
        return {"ok": True, "matched": False, "steps": [], "replies": [], "cards": [],
                "menus": [], "message": "没有匹配的触发节点"}
    return first_unmatched


# ---------------------------------------------------------------------------
# 入站解析（getUpdates / Webhook）
# ---------------------------------------------------------------------------

def _base_event(ev_type: str, **extra: Any) -> Dict[str, Any]:
    """构造非消息类更新（内联查询 / 投票 / 支付等）的统一事件结构。"""
    ev: Dict[str, Any] = {
        "type": ev_type, "source": "telegram",
        "chat_id": "", "chat_type": "", "message_id": "", "user_id": "",
        "first_name": "", "username": "", "command": "", "args": "",
        "text": "", "callback": "", "media_type": "", "file_id": "",
        "file_name": "", "caption": "", "member_names": "",
        "change": "", "change_label": "", "new_title": "", "chat_title": "",
        "old_chat_id": "", "new_chat_id": "",
        "pinned_text": "", "pinned_message_id": "", "topic_name": "",
        "old_status": "", "new_status": "",
        "operator_id": "", "operator_name": "",
        "query": "", "inline_query_id": "", "result_id": "",
        "poll_id": "", "option_ids": "", "emojis": "", "old_emojis": "",
        "web_app_data": "", "button_text": "",
        "request_id": "", "user_ids": "", "shared_chat_id": "",
        "invoice_payload": "", "currency": "", "total_amount": "",
        "pre_checkout_query_id": "", "shipping_query_id": "",
        "shipping_country": "", "update": {},
        "business_connection_id": "", "is_enabled": "", "can_reply": "",
        "message_ids": "", "poll_question": "", "paid_media_payload": "",
        "boost_id": "",
    }
    ev.update(extra)
    return ev


def _forward_origin_label(msg: Dict[str, Any]) -> str:
    """提取转发来源显示名（优先 Bot API 7.0+ forward_origin，兼容旧 forward_* 字段）。"""
    if not isinstance(msg, dict):
        return ""

    def _who_label(obj: Any) -> str:
        if not isinstance(obj, dict):
            return ""
        first = str(obj.get("first_name") or "").strip()
        last = str(obj.get("last_name") or "").strip()
        full = (first + (" " + last if last and first else last or "")).strip()
        if not full:
            full = str(obj.get("title") or "").strip()
        un = str(obj.get("username") or "").strip()
        if un:
            un = "@" + un
        return (full + (" " + un if un and full else un)).strip()

    fo = msg.get("forward_origin")
    if isinstance(fo, dict):
        t = str(fo.get("type") or "")
        sig = str(fo.get("author_signature") or "").strip()
        lbl = ""
        if t == "user":
            lbl = _who_label(fo.get("sender_user"))
        elif t == "hidden_user":
            lbl = str(fo.get("sender_user_name") or "").strip()
        elif t in ("chat", "channel"):
            lbl = _who_label(fo.get("sender_chat") or fo.get("chat"))
        if lbl:
            if sig:
                lbl = lbl + "（" + sig + "）"
            return lbl[:120]
    ch = msg.get("forward_from_chat")
    if isinstance(ch, dict):
        lbl = _who_label(ch)
        sig = str(msg.get("forward_signature") or "").strip()
        if lbl:
            if sig:
                lbl = lbl + "（" + sig + "）"
            return lbl[:120]
    fu = msg.get("forward_from")
    if isinstance(fu, dict):
        lbl = _who_label(fu)
        if lbl:
            return lbl[:120]
    fsn = str(msg.get("forward_sender_name") or "").strip()
    if fsn:
        return fsn[:120]
    return ""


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
                "chat_title": str(chat.get("title") or ""),
                "user_id": str(frm.get("id") or ""),
                "first_name": str(frm.get("first_name") or ""),
                "username": str(frm.get("username") or ""),
                "command": cmd, "args": args, "update": upd}
    # 内联查询（inline_query）：用户输入 @机器人 查询
    if "inline_query" in upd:
        iq = upd.get("inline_query") or {}
        frm = iq.get("from") or {}
        q = str(iq.get("query") or "")
        return _base_event("inline_query", user_id=str(frm.get("id") or ""),
                           first_name=str(frm.get("first_name") or frm.get("username") or ""),
                           username=str(frm.get("username") or ""),
                           chat_type=str(iq.get("chat_type") or ""),
                           query=q, inline_query_id=str(iq.get("id") or ""),
                           text=q, update=upd)
    # 内联结果选择（chosen_inline_result）
    if "chosen_inline_result" in upd:
        cr = upd.get("chosen_inline_result") or {}
        frm = cr.get("from") or {}
        q = str(cr.get("query") or "")
        rid = str(cr.get("result_id") or "")
        return _base_event("chosen_inline_result", user_id=str(frm.get("id") or ""),
                           first_name=str(frm.get("first_name") or frm.get("username") or ""),
                           username=str(frm.get("username") or ""),
                           chat_type=str(cr.get("chat_type") or ""),
                           query=q, result_id=rid,
                           inline_query_id=str(cr.get("inline_message_id") or ""),
                           text="内联结果：" + (q or rid), update=upd)
    # 投票回答（poll_answer）
    if "poll_answer" in upd:
        pa = upd.get("poll_answer") or {}
        user = pa.get("user") or pa.get("voter_chat") or {}
        opts = pa.get("option_ids") or []
        opt_s = ",".join(str(x) for x in opts if x is not None)
        nm = str(user.get("first_name") or user.get("title") or user.get("username") or "")
        return _base_event("poll_answer", user_id=str(user.get("id") or ""),
                           first_name=nm, username=str(user.get("username") or ""),
                           poll_id=str(pa.get("poll_id") or ""), option_ids=opt_s,
                           text="投票回答：" + (nm + " " if nm else "") +
                                ("选项 " + opt_s if opt_s else "取消投票"),
                           update=upd)
    # 表情回应（message_reaction）
    if "message_reaction" in upd:
        mr = upd.get("message_reaction") or {}
        chat = mr.get("chat") or {}
        user = mr.get("user") or mr.get("actor_chat") or {}

        def _rx_emojis(arr: Any) -> List[str]:
            out: List[str] = []
            for r in (arr if isinstance(arr, list) else []):
                if not isinstance(r, dict):
                    continue
                e = str(r.get("emoji") or "").strip()
                if not e and r.get("custom_emoji_id"):
                    e = "自定义表情"
                if e and e not in out:
                    out.append(e)
            return out

        old_e = _rx_emojis(mr.get("old_reaction"))
        new_e = _rx_emojis(mr.get("new_reaction"))
        added = [x for x in new_e if x not in old_e]
        removed = [x for x in old_e if x not in new_e]
        if added and not removed:
            ch, label = "added", "添加表情"
        elif removed and not added:
            ch, label = "removed", "移除表情"
        else:
            ch, label = "changed", "表情变更"
        shown = new_e or removed
        nm = str(user.get("first_name") or user.get("title") or user.get("username") or "")
        text = "表情回应：" + (nm + " " if nm else "") + (" ".join(shown) or label)
        return _base_event("message_reaction", chat_id=str(chat.get("id") or ""),
                           chat_type=str(chat.get("type") or ""),
                           message_id=str(mr.get("message_id") or ""),
                           user_id=str(user.get("id") or ""), first_name=nm,
                           username=str(user.get("username") or ""),
                           text=text, change=ch, change_label=label,
                           emojis=", ".join(shown), old_emojis=", ".join(old_e),
                           update=upd)
    # 支付预结算（pre_checkout_query）
    if "pre_checkout_query" in upd:
        pq = upd.get("pre_checkout_query") or {}
        frm = pq.get("from") or {}
        total = pq.get("total_amount")
        cur = str(pq.get("currency") or "")
        payload = str(pq.get("invoice_payload") or "")
        return _base_event("pre_checkout_query", user_id=str(frm.get("id") or ""),
                           first_name=str(frm.get("first_name") or frm.get("username") or ""),
                           username=str(frm.get("username") or ""),
                           invoice_payload=payload, currency=cur,
                           total_amount=str(total if total is not None else ""),
                           pre_checkout_query_id=str(pq.get("id") or ""),
                           text="支付预结算：" + ((str(total) + " ") if total is not None else "") + cur,
                           update=upd)
    # 配送查询（shipping_query）
    if "shipping_query" in upd:
        sq = upd.get("shipping_query") or {}
        frm = sq.get("from") or {}
        addr = sq.get("shipping_address") or {}
        payload = str(sq.get("invoice_payload") or "")
        country = str(addr.get("country_code") or "")
        return _base_event("shipping_query", user_id=str(frm.get("id") or ""),
                           first_name=str(frm.get("first_name") or frm.get("username") or ""),
                           username=str(frm.get("username") or ""),
                           invoice_payload=payload,
                           shipping_query_id=str(sq.get("id") or ""),
                           shipping_country=country,
                           text="配送查询：" + (payload or country), update=upd)
    # 商业连接 / 商业消息删除等更新
    if "business_connection" in upd:
        bc = upd.get("business_connection") or {}
        user = bc.get("user") or {}
        is_en = bool(bc.get("is_enabled"))
        return _base_event("business_connection",
                           business_connection_id=str(bc.get("id") or ""),
                           user_id=str(user.get("id") or ""),
                           first_name=str(user.get("first_name") or user.get("username") or ""),
                           username=str(user.get("username") or ""),
                           is_enabled="1" if is_en else "",
                           can_reply="1" if bc.get("can_reply") else "",
                           change="enabled" if is_en else "disabled",
                           change_label="已连接" if is_en else "已断开",
                           text="商业连接：" + ("已连接" if is_en else "已断开"),
                           update=upd)
    if "deleted_business_messages" in upd:
        dbm = upd.get("deleted_business_messages") or {}
        chat = dbm.get("chat") or {}
        ids = [str(x) for x in (dbm.get("message_ids") or []) if x is not None]
        ids_s = ",".join(ids)
        return _base_event("deleted_business_messages",
                           business_connection_id=str(dbm.get("business_connection_id") or ""),
                           chat_id=str(chat.get("id") or ""),
                           chat_type=str(chat.get("type") or ""),
                           message_ids=ids_s,
                           text="删除消息：" + (ids_s or "（无 ID）"), update=upd)
    if "message_reaction_count" in upd:
        mrc = upd.get("message_reaction_count") or {}
        chat = mrc.get("chat") or {}
        parts = []
        for r in (mrc.get("reactions") or []):
            if not isinstance(r, dict):
                continue
            e = str(r.get("emoji") or "").strip()
            if not e and r.get("custom_emoji_id"):
                e = "自定义表情"
            if not e:
                continue
            cnt = r.get("total_count")
            parts.append(e + ("×" + str(cnt) if cnt is not None else ""))
        emojis = ", ".join(parts)
        return _base_event("message_reaction_count", chat_id=str(chat.get("id") or ""),
                           chat_type=str(chat.get("type") or ""),
                           message_id=str(mrc.get("message_id") or ""),
                           emojis=emojis, change="counted", change_label="计数变化",
                           text="表情计数：" + (emojis or "0"), update=upd)
    if "poll" in upd:
        pl = upd.get("poll") or {}
        q = str(pl.get("question") or "")
        closed = bool(pl.get("is_closed"))
        return _base_event("poll", poll_id=str(pl.get("id") or ""),
                           poll_question=q,
                           text="投票状态：" + q + ("（已结束）" if closed else ""),
                           update=upd)
    if "purchased_paid_media" in upd:
        ppm = upd.get("purchased_paid_media") or {}
        frm = ppm.get("from") or {}
        payload = str(ppm.get("paid_media_payload") or "")
        return _base_event("purchased_paid_media", user_id=str(frm.get("id") or ""),
                           first_name=str(frm.get("first_name") or frm.get("username") or ""),
                           username=str(frm.get("username") or ""),
                           paid_media_payload=payload,
                           text="购买付费媒体：" + (payload or "已完成"), update=upd)
    if "chat_boost" in upd:
        cb = upd.get("chat_boost") or {}
        chat = cb.get("chat") or {}
        boost = cb.get("boost") or {}
        return _base_event("chat_boost", chat_id=str(chat.get("id") or ""),
                           chat_type=str(chat.get("type") or ""),
                           boost_id=str(boost.get("boost_id") or ""),
                           text="群组助力：收到新助力", update=upd)
    if "removed_chat_boost" in upd:
        rb = upd.get("removed_chat_boost") or {}
        chat = rb.get("chat") or {}
        return _base_event("removed_chat_boost", chat_id=str(chat.get("id") or ""),
                           chat_type=str(chat.get("type") or ""),
                           boost_id=str(rb.get("boost_id") or ""),
                           text="群组助力：助力已移除", update=upd)
    # 群成员 / 机器人成员状态变动（需在 allowed_updates 中订阅 chat_member / my_chat_member）
    if isinstance(upd.get("chat_member"), dict):
        return _member_change_event(upd, "chat_member", "chat_member")
    if isinstance(upd.get("my_chat_member"), dict):
        return _member_change_event(upd, "my_chat_member", "my_chat_member")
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
    elif isinstance(upd.get("edited_channel_post"), dict):
        msg, upd_type = upd["edited_channel_post"], "edited_channel_post"
    elif isinstance(upd.get("business_message"), dict):
        msg, upd_type = upd["business_message"], "business_message"
    elif isinstance(upd.get("edited_business_message"), dict):
        msg, upd_type = upd["edited_business_message"], "edited_business_message"
    else:
        msg, upd_type = {}, "message"
    frm = msg.get("from") or msg.get("sender_chat") or {}
    chat = msg.get("chat") or {}
    base = {"source": "telegram",
            "chat_id": str(chat.get("id") or ""),
            "chat_type": str(chat.get("type") or ""),
            "chat_title": str(chat.get("title") or ""),
            "business_connection_id": str(upd.get("business_connection_id")
                                          or msg.get("business_connection_id") or ""),
            "message_id": str(msg.get("message_id") or ""),
            "user_id": str(frm.get("id") or ""),
            "first_name": str(frm.get("first_name") or frm.get("title") or ""),
            "username": str(frm.get("username") or ""),
            "command": "", "args": "", "media_type": "", "file_id": "",
            "thumb_file_id": "", "file_name": "", "caption": "", "member_names": "",
            "change": "", "change_label": "", "new_title": "",
            "old_chat_id": "", "new_chat_id": "",
            "pinned_text": "", "pinned_message_id": "", "topic_name": "",
            "old_status": "", "new_status": "",
            "operator_id": "", "operator_name": "", "is_bot": "", "update": upd}
    fwd_label = _forward_origin_label(msg)
    if fwd_label:
        base["forward_from"] = fwd_label
    if frm.get("is_bot"):
        base["is_bot"] = "1"
    mg_id = str(msg.get("media_group_id") or "").strip()
    if mg_id:
        base["media_group_id"] = mg_id[:80]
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
    # WebApp 数据（web_app_data）
    wad = msg.get("web_app_data")
    if isinstance(wad, dict):
        data = str(wad.get("data") or "")
        btn = str(wad.get("button_text") or "")
        base.update({"type": "web_app_data", "web_app_data": data, "button_text": btn,
                     "text": "WebApp 数据：" + data})
        return base
    # 用户共享（users_shared / 旧版 user_shared）
    us = msg.get("users_shared")
    if isinstance(us, dict):
        ids: List[str] = []
        for u in (us.get("users") or []):
            if isinstance(u, dict) and u.get("user_id") is not None:
                ids.append(str(u.get("user_id")))
        if not ids and us.get("user_id") is not None:
            ids.append(str(us.get("user_id")))
        ids_s = ",".join(ids)
        base.update({"type": "users_shared", "request_id": str(us.get("request_id") or ""),
                     "user_ids": ids_s,
                     "text": "用户共享：" + (ids_s or str(us.get("request_id") or ""))})
        return base
    legacy_us = msg.get("user_shared")
    if isinstance(legacy_us, dict):
        uid_s = str(legacy_us.get("user_id") or "")
        base.update({"type": "users_shared", "request_id": str(legacy_us.get("request_id") or ""),
                     "user_ids": uid_s, "text": "用户共享：" + uid_s})
        return base
    # 群组共享（chat_shared）
    cs = msg.get("chat_shared")
    if isinstance(cs, dict):
        sid = str(cs.get("chat_id") or "")
        title = str(cs.get("title") or cs.get("username") or "")
        base.update({"type": "chat_shared", "request_id": str(cs.get("request_id") or ""),
                     "shared_chat_id": sid,
                     "text": "群组共享：" + (title or sid)})
        return base
    # 群资料变更：群名称 / 群头像
    if msg.get("new_chat_title") or msg.get("new_chat_photo") or msg.get("delete_chat_photo"):
        if msg.get("new_chat_title"):
            nt = str(msg.get("new_chat_title") or "")
            base.update({"type": "chat_change", "change": "title",
                         "change_label": "群名称变更", "new_title": nt,
                         "text": "群名称变更为：" + nt})
        elif msg.get("new_chat_photo"):
            base.update({"type": "chat_change", "change": "photo",
                         "change_label": "群头像变更", "text": "群头像已更新"})
        else:
            base.update({"type": "chat_change", "change": "photo_delete",
                         "change_label": "群头像删除", "text": "群头像已删除"})
        return base
    # 置顶消息
    pinned = msg.get("pinned_message")
    if isinstance(pinned, dict):
        ptext = str(pinned.get("text") or pinned.get("caption") or "").strip()
        if not ptext:
            for mk, mlbl in (("photo", "图片"), ("video", "视频"), ("document", "文件"),
                             ("audio", "音频"), ("voice", "语音"), ("sticker", "表情")):
                if pinned.get(mk):
                    ptext = "[" + mlbl + "]"
                    break
        ptext = (ptext or "[消息]")[:200]
        base.update({"type": "pinned_message", "pinned_text": ptext,
                     "pinned_message_id": str(pinned.get("message_id") or ""),
                     "text": "置顶消息：" + ptext})
        return base
    # 群组升级为超级群
    if msg.get("migrate_to_chat_id") or msg.get("migrate_from_chat_id"):
        if msg.get("migrate_to_chat_id"):
            old_id = str(chat.get("id") or "")
            new_id = str(msg.get("migrate_to_chat_id") or "")
        else:
            new_id = str(chat.get("id") or "")
            old_id = str(msg.get("migrate_from_chat_id") or "")
        base.update({"type": "group_migrate", "old_chat_id": old_id, "new_chat_id": new_id,
                     "chat_id": new_id or base.get("chat_id") or "",
                     "text": "群组已升级为超级群，新 Chat ID：" + (new_id or "")})
        return base
    # 视频聊天事件
    for vk, vch, vlabel in (("video_chat_started", "started", "视频聊天已开始"),
                            ("video_chat_ended", "ended", "视频聊天已结束"),
                            ("video_chat_scheduled", "scheduled", "视频聊天已预约"),
                            ("video_chat_participants_invited", "invited", "成员被邀请加入视频聊天")):
        if msg.get(vk) is not None:
            base.update({"type": "video_chat", "change": vch, "change_label": vlabel,
                         "text": vlabel})
            return base
    # 论坛群组话题事件
    for fk, fch, flabel in (("forum_topic_created", "created", "话题已创建"),
                            ("forum_topic_edited", "edited", "话题已编辑"),
                            ("forum_topic_closed", "closed", "话题已关闭"),
                            ("forum_topic_reopened", "reopened", "话题已重新打开"),
                            ("general_forum_topic_hidden", "hidden", "General 话题被隐藏"),
                            ("general_forum_topic_unhidden", "unhidden", "General 话题已显示")):
        if msg.get(fk) is not None:
            obj = msg.get(fk)
            tname = str(obj.get("name") or "").strip() if isinstance(obj, dict) else ""
            base.update({"type": "forum_topic", "change": fch, "change_label": flabel,
                         "topic_name": tname,
                         "text": flabel + (("：" + tname) if tname else "")})
            return base
    # 媒体 / 文件
    media_type, media_obj = "", None
    photo_thumb_fid = ""
    for key in ("photo", "document", "video", "audio", "voice", "sticker"):
        val = msg.get(key)
        if val:
            media_type = key
            media_obj = val[-1] if (key == "photo" and isinstance(val, list) and val) else val
            if key == "photo" and isinstance(val, list) and val and isinstance(val[0], dict):
                photo_thumb_fid = str(val[0].get("file_id") or "")
            break
    caption = str(msg.get("caption") or "")
    text = str(msg.get("text") or caption or "")
    if text.startswith("/"):
        parts = text.split(None, 1)
        base["command"] = parts[0].split("@")[0].lower()
        base["args"] = parts[1] if len(parts) > 1 else ""
    if isinstance(media_obj, dict):
        thumb = media_obj.get("thumbnail") if isinstance(media_obj.get("thumbnail"), dict) else (
            media_obj.get("thumb") if isinstance(media_obj.get("thumb"), dict) else None)
        thumb_fid = str(thumb.get("file_id") or "") if thumb else ""
        if media_type == "photo":
            thumb_fid = photo_thumb_fid or str(media_obj.get("file_id") or "")
        elif media_type == "sticker":
            thumb_fid = str(media_obj.get("file_id") or "")
        base.update({"media_type": media_type,
                     "file_id": str(media_obj.get("file_id") or ""),
                     "thumb_file_id": thumb_fid,
                     "file_name": str(media_obj.get("file_name") or media_obj.get("file_unique_id") or "")})
    base.update({"type": upd_type, "text": text, "caption": caption})
    return base


_OUT_MEDIA_KINDS = ("photo", "video", "document", "audio", "voice", "sticker")


def _card_log_media(card: Any) -> Dict[str, str]:
    """从节点流回复卡片里提取可回显的发出媒体（http(s) 直链或本地受控 media 接口 URL）。"""
    if not isinstance(card, dict):
        return {}
    kind = str(card.get("kind") or "")
    if kind not in _OUT_MEDIA_KINDS:
        return {}
    urls: List[str] = []
    for it in (card.get("media_items") or []):
        if isinstance(it, dict):
            u = str(it.get("url") or "").strip()
            if u and u not in urls:
                urls.append(u)
    if not urls:
        return {}
    return {"media_type": kind, "media_url": "\n".join(urls[:10])}


def _reply_log_media(cards: Any, idx: int, reply: Any) -> Dict[str, str]:
    """按回复序号找到对应卡片并提取媒体信息（卡片与 replies 一一对应）。"""
    if not isinstance(cards, list) or idx < 0 or idx >= len(cards):
        return {}
    card = cards[idx]
    if isinstance(card, dict) and str(card.get("text") or "") == str(reply or ""):
        return _card_log_media(card)
    return {}


def _card_log_buttons(card: Any) -> str:
    """从节点流回复卡片里提取键盘按钮（inline_keyboard / keyboard）JSON，供后台聊天窗还原真实按钮。"""
    if not isinstance(card, dict):
        return ""
    mk = card.get("markup")
    if not isinstance(mk, dict) or not mk:
        return ""
    rows = mk.get("inline_keyboard")
    kind = "inline_keyboard"
    if not isinstance(rows, list):
        rows = mk.get("keyboard")
        kind = "keyboard"
    if not isinstance(rows, list):
        return ""
    clean = []
    for row in rows:
        if not isinstance(row, list):
            continue
        crow = []
        for b in row:
            if not isinstance(b, dict):
                continue
            item: Dict[str, Any] = {}
            for k in ("text", "callback_data", "url", "web_app", "switch_inline_query",
                      "switch_inline_query_current_chat", "login_url", "pay"):
                if k in b and b[k] not in (None, ""):
                    item[k] = b[k]
            if item:
                crow.append(item)
        if crow:
            clean.append(crow)
    if not clean:
        return ""
    try:
        return json.dumps({kind: clean}, ensure_ascii=False, separators=(",", ":"))
    except Exception:
        return ""


def _reply_log_fields(cards: Any, idx: int, reply: Any) -> Dict[str, str]:
    """按回复序号返回日志需要的附加字段：媒体预览 + 键盘按钮 JSON。"""
    out = _reply_log_media(cards, idx, reply)
    if isinstance(cards, list) and 0 <= idx < len(cards):
        card = cards[idx]
        if isinstance(card, dict) and str(card.get("text") or "") == str(reply or ""):
            btns = _card_log_buttons(card)
            if btns:
                out["buttons"] = btns
    return out


def _callback_button_text(upd: Dict[str, Any], cb_data: str) -> str:
    """从 Telegram callback_query 原消息里找出被点击按钮的显示文字（找不到返回空串）。"""
    try:
        cq = upd.get("callback_query") or {}
        msg = cq.get("message") or cq.get("message_reply") or {}
        rm = msg.get("reply_markup") or {}
        rows = rm.get("inline_keyboard") or []
        target = str(cb_data or "")
        for row in rows:
            for b in (row or []):
                if isinstance(b, dict) and str(b.get("callback_data") or "") == target:
                    t = str(b.get("text") or "").strip()
                    if t:
                        return t
    except Exception:
        pass
    return ""


def handle_update(bot: Dict[str, Any], upd: Dict[str, Any]) -> Dict[str, Any]:
    ev = event_from_update(upd)
    if not ev:
        return {"ok": False, "error": "无效 Update"}
    # 维护机器人所在群组 / 频道白名单（被拉入 / 移出 / 群消息自动登记）
    try:
        sync_bot_chat_from_event(str(bot.get("id") or ""), ev)
    except Exception as _e:
        _log.warning("同步机器人群组失败：%s", _e)
    # 记录机器人加入群组 / 频道后收到的用户消息，供后台「批量删除消息」分页查看
    try:
        record_group_message(str(bot.get("id") or ""), ev)
    except Exception as _e:
        _log.warning("记录群消息失败：%s", _e)
    # 顺带检查到期的定时抽奖（低开销索引查询），避免空闲时开奖延迟
    try:
        check_lottery_timers(bot)
    except Exception:
        pass
    _mt = str(ev.get("media_type") or "")
    _is_cb = str(ev.get("type") or "") == "callback"
    _cb_data = str(ev.get("callback") or "") if _is_cb else ""
    if _is_cb:
        # 按钮点击：优先记录被点击按钮的文字，便于后台聊天窗按回调数据高亮对应按钮
        label = "[按钮] " + (_callback_button_text(upd, _cb_data) or _cb_data)
    elif ev.get("text"):
        label = ev["text"]
    elif _mt:
        label = "[" + _GROUP_MEDIA_LABELS.get(_mt, _mt) + "]"
    else:
        label = "[按钮] " + str(ev.get("callback") or "")
    add_log(bot["id"], "in", label, ev["chat_id"], "来自 Telegram getUpdates",
            media_type=_mt, file_id=str(ev.get("file_id") or ""),
            thumb_file_id=str(ev.get("thumb_file_id") or ""),
            file_name=str(ev.get("file_name") or ""),
            media_group_id=str(ev.get("media_group_id") or ""),
            message_id=str(ev.get("message_id") or ""),
            chat_type=str(ev.get("chat_type") or ""),
            chat_title=str(ev.get("chat_title") or ""),
            user_id=str(ev.get("user_id") or ""),
            user_name=str(ev.get("first_name") or ""),
            username=str(ev.get("username") or ""),
            forward_from=str(ev.get("forward_from") or ""),
            callback_data=_cb_data)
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
    elif ev.get("type") == "left_member":
        _act = "退出群聊"
    elif ev.get("type") == "chat_member":
        _act = "成员变动"
    elif ev.get("type") == "my_chat_member":
        _act = "机器人状态"
    elif ev.get("type") == "chat_change":
        _act = "群资料变更"
    elif ev.get("type") == "pinned_message":
        _act = "置顶消息"
    elif ev.get("type") == "group_migrate":
        _act = "群组升级"
    elif ev.get("type") == "video_chat":
        _act = "视频聊天"
    elif ev.get("type") == "forum_topic":
        _act = "话题变动"
    elif ev.get("type") == "inline_query":
        _act = "内联查询"
    elif ev.get("type") == "chosen_inline_result":
        _act = "选择内联结果"
    elif ev.get("type") == "poll_answer":
        _act = "投票回答"
    elif ev.get("type") == "message_reaction":
        _act = "表情回应"
    elif ev.get("type") == "web_app_data":
        _act = "WebApp 数据"
    elif ev.get("type") == "users_shared":
        _act = "共享用户"
    elif ev.get("type") == "chat_shared":
        _act = "共享群组"
    elif ev.get("type") == "pre_checkout_query":
        _act = "支付预结算"
    elif ev.get("type") == "shipping_query":
        _act = "配送查询"
    elif ev.get("type") == "edited_channel_post":
        _act = "编辑频道帖子"
    elif ev.get("type") == "business_connection":
        _act = "商业连接"
    elif ev.get("type") == "business_message":
        _act = "商业消息"
    elif ev.get("type") == "edited_business_message":
        _act = "编辑商业消息"
    elif ev.get("type") == "deleted_business_messages":
        _act = "删除商业消息"
    elif ev.get("type") == "message_reaction_count":
        _act = "表情计数"
    elif ev.get("type") == "poll":
        _act = "投票状态"
    elif ev.get("type") == "purchased_paid_media":
        _act = "购买付费媒体"
    elif ev.get("type") == "chat_boost":
        _act = "群组助力"
    elif ev.get("type") == "removed_chat_boost":
        _act = "助力移除"
    elif ev.get("command"):
        _act = "命令 " + str(ev["command"])
    elif ev.get("media_type"):
        _act = {"photo": "发送图片", "video": "发送视频", "document": "发送文件",
                "audio": "发送音频", "voice": "发送语音", "sticker": "发送表情"}.get(
            str(ev["media_type"]), "发送媒体")
    else:
        _act = "发送消息"
    record_bot_user(bot["id"], ev, _act, (ev.get("text") or ev.get("callback") or "")[:200])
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
    _out_cards = res.get("cards") or []
    _out_chat_type = str(ev.get("chat_type") or "")
    _out_chat_title = str(ev.get("chat_title") or "")
    for _ri, reply in enumerate(res.get("replies") or []):
        add_log(bot["id"], "out", reply, ev["chat_id"], "节点流输出",
                chat_type=_out_chat_type, chat_title=_out_chat_title,
                **_reply_log_fields(_out_cards, _ri, reply))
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
    if "update_id" in body and any(k in body for k in (
            "message", "edited_message", "channel_post", "edited_channel_post",
            "callback_query", "chat_join_request", "chat_member", "my_chat_member",
            "inline_query", "chosen_inline_result", "poll_answer", "poll",
            "message_reaction", "message_reaction_count", "pre_checkout_query",
            "shipping_query", "purchased_paid_media",
            "business_connection", "business_message", "edited_business_message",
            "deleted_business_messages", "chat_boost", "removed_chat_boost")):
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
    add_log(bot_id, "in", ev["text"], ev["chat_id"], "来自 Webhook",
            media_type=ev.get("media_type") or "", file_id=ev.get("file_id") or "",
            file_name=ev.get("file_name") or "", message_id=ev.get("message_id") or "",
            chat_type=str(body.get("chat_type") or ""),
            chat_title=str(body.get("chat_title") or body.get("title") or ""),
            user_id=str(body.get("user_id") or ""),
            user_name=str(body.get("first_name") or ""),
            username=str(body.get("username") or ""),
            forward_from=str(body.get("forward_from") or ""))
    res = run_graph(bot, ev)
    _out_cards = res.get("cards") or []
    for _ri, reply in enumerate(res.get("replies") or []):
        add_log(bot_id, "out", reply, ev["chat_id"], "Webhook 输出",
                chat_type=str(body.get("chat_type") or ""),
                chat_title=str(body.get("chat_title") or body.get("title") or ""),
                **_reply_log_fields(_out_cards, _ri, reply))
    if res.get("error"):
        add_log(bot_id, "err", res["error"], ev["chat_id"])
    return res


# ---------------------------------------------------------------------------
# 后台 getUpdates 轮询管理
# ---------------------------------------------------------------------------

_WORKERS: Dict[str, Dict[str, Any]] = {}
_WLOCK = threading.RLock()
# 每个 Bot 的 getUpdates 调用互斥锁：避免重启轮询线程时新旧线程同时长轮询同一 Token，
# 导致 Telegram 返回 HTTP 409「请求发生冲突」。
_POLL_LOCKS: Dict[str, threading.Lock] = {}
_POLL_LOCKS_GUARD = threading.Lock()


def _poll_lock(bot_id: str) -> threading.Lock:
    with _POLL_LOCKS_GUARD:
        lk = _POLL_LOCKS.get(bot_id)
        if lk is None:
            lk = _POLL_LOCKS[bot_id] = threading.Lock()
        return lk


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
            # 同一 Bot 的 getUpdates 互斥：重启线程时旧请求未返回也不与新请求并发，避免 409 冲突
            with _poll_lock(bot_id):
                # 注意必须 include_token=True：sync_workers 的指纹是用密文 Token 算的，
                # 默认的掩码 Token 会让这里永远不相等，导致轮询线程一启动就退出（假「已启用」）
                if stop_evt.is_set() or _fingerprint(get_bot(bot_id, include_token=True) or {}) != fp:
                    return
                res = call_api(secret.decrypt(bot["token"]), "getUpdates",
                               {"offset": int(bot.get("update_offset") or 0), "timeout": 10,
                                "allowed_updates": ["message", "edited_message", "channel_post",
                                                    "edited_channel_post", "callback_query",
                                                    "chat_join_request", "chat_member",
                                                    "my_chat_member", "inline_query",
                                                    "chosen_inline_result", "poll_answer", "poll",
                                                    "message_reaction", "message_reaction_count",
                                                    "pre_checkout_query", "shipping_query",
                                                    "purchased_paid_media", "business_connection",
                                                    "business_message", "edited_business_message",
                                                    "deleted_business_messages", "chat_boost",
                                                    "removed_chat_boost"]},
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


def restart_worker(bot_id: str) -> Dict[str, Any]:
    """强制重启指定 Bot 的轮询线程（清掉旧线程并重新同步），用于保存代理后手动重连。"""
    with _WLOCK:
        w = _WORKERS.pop(bot_id, None)
        if w:
            w["stop"].set()
    with store_db.store_tx() as conn:
        conn.execute("UPDATE tgbot_bots SET last_error='', fail_count=0 WHERE id=?", (bot_id,))
    set_enabled(bot_id, True)
    return worker_status()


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
