"""统一存储层（默认 SQLite，data/storage/store.db；可切换 MySQL 版本）。

通过环境变量 STORE_BACKEND 选择后端（两套实现共存，一次只用其一）：
  STORE_BACKEND=sqlite（默认）  使用 data/storage/store.db（SQLite，WAL）
  STORE_BACKEND=mysql           使用 STORE_MYSQL_* 配置的 MySQL / MariaDB
业务模块只依赖本文件暴露的 store_conn() / store_tx() 等接口，无需感知底层实现；
MySQL 方言转换与连接包装见 services/common/store_db_mysql.py。

把原先散落在 data/storage/*.json 的「高频增删改查」数据集中到一个库、按业务分表：

    video_covers     视频封面持久化索引（键 = sha1(视频名|大小)）
    dir_size         目录大小缓存
    dir_list         目录列表缓存（按 path + show_hidden 组合键）
    delete_history   删除（回收站）历史
    archive_history  压缩 / 解压历史
    plugin_registry  插件登记簿：插件状态
    plugin_history   插件登记簿：安装 / 卸载历史
    notify_history   通知历史（最新一条与游标放 store_meta）
    shares           分享记录（原独立库 data/storage/shares.db）
    ai_conversations / ai_messages / ai_prefs    AI 对话历史（原独立库 .file_manager_ai_chat.db）
    ai_undo_snapshots                           AI 文件改动快照（原独立库 .file_manager_ai_undo.db）
    ai_usage / ai_calls                        系统 AI 调用计数与明细
    term_ai_history                            终端 AI 助手历史（需求 / 命令 / 执行结果）
    cron_tasks / cron_runs / cron_cfg           定时任务（任务 / 执行历史 / 模块设置）
    store_meta       通用键值（含「旧 JSON / 旧库是否已导入」标记）

设计约定与 share_store.py 一致：
  - WAL + synchronous=NORMAL；每次操作独立连接，用完即关；
  - 写操作用 store_tx() 统一加锁 + 事务，避免「读-改-写」丢更新；
  - 建表用 CREATE TABLE IF NOT EXISTS 幂等完成，无独立迁移框架；
  - 旧 JSON 由各业务模块在导入时调用 migrate_json_once() 一次性导入，
    导入标记写进 store_meta，不会重复执行。
"""
import contextlib
import importlib
import json
import os
import sqlite3
import sys
import threading
import urllib.parse

from ... import config
from ...config import _STORE_DB_FILE, AI_CHAT_LEGACY_DB, AI_UNDO_LEGACY_DB
from ...log import get_logger

_log = get_logger()

# 存储后端：sqlite（默认，data/storage/store.db）/ mysql（STORE_MYSQL_*）。
# 两个实现共用本模块对外接口，业务代码无需区分；不清楚的取值回退 sqlite。
STORE_BACKEND = str(getattr(config, "STORE_BACKEND", "sqlite") or "sqlite").strip().lower()
if STORE_BACKEND not in ("sqlite", "mysql"):
    _log.warning("未知 STORE_BACKEND=%r，已回退 sqlite", STORE_BACKEND)
    STORE_BACKEND = "sqlite"
IS_MYSQL = STORE_BACKEND == "mysql"

try:
    from .store_db_mysql import StoreError
except Exception:                                       # noqa: BLE001
    class StoreError(Exception):
        pass

# 统一捕获的数据库异常（SQLite 的 sqlite3.Error + MySQL 包装错误）
STORE_ERRORS = (sqlite3.Error, StoreError)

# 全局写锁：sqlite 自身能串行化单条语句，但「读-改-写」组合逻辑需要互斥
_lock = threading.RLock()

# 运行期切换后端：每次切换递增，供 reuse_conn() 判断共享连接是否已过期
_backend_generation = 0

# 后端切换后需要重新建表 / 重置缓存状态的业务模块钩子（在模块导入时注册）
_switch_hooks = []

# 允许后台切换时同步写入的配置项（与 app.config 的 MySQL 配置对应）
_MYSQL_CONFIG_ATTRS = (
    "STORE_MYSQL_HOST", "STORE_MYSQL_PORT", "STORE_MYSQL_USER", "STORE_MYSQL_PASSWORD",
    "STORE_MYSQL_DB", "STORE_MYSQL_CHARSET", "STORE_MYSQL_UNIX_SOCKET",
    "STORE_MYSQL_AUTO_CREATE_DB",
)


_SCHEMA_MODULES = (
    "app.services.common.users",
    "app.services.ide.envhist",
    "app.services.ide.collab",
    "app.services.ide.v2raydb",
    "app.routes.common.vault",
    "app.routes.ide.sshconn",
)


def ensure_schema_modules_loaded():
    """加载带私有表建表钩子的业务模块（未加载时先导入，钩子随模块注册）。"""
    for mod in _SCHEMA_MODULES:
        try:
            if mod not in sys.modules:
                importlib.import_module(mod)
        except Exception as e:                         # noqa: BLE001
            _log.warning("加载业务表模块 %s 失败：%s", mod, e)


def register_backend_switch_hook(fn):
    """注册运行期切换数据源后的幂等建表 / 状态重置钩子（模块导入时调用）。"""
    if callable(fn) and fn not in _switch_hooks:
        _switch_hooks.append(fn)


def _run_backend_switch_hooks():
    for fn in list(_switch_hooks):
        try:
            fn()
        except Exception as e:                         # noqa: BLE001
            _log.warning("数据源切换后初始化业务表失败（%s）：%s",
                         getattr(fn, "__name__", fn), e)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS store_meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);
-- 视频封面持久化索引
CREATE TABLE IF NOT EXISTS video_covers (
    key  TEXT PRIMARY KEY,
    name TEXT DEFAULT '',
    size INTEGER DEFAULT 0,
    file TEXT DEFAULT '',
    type TEXT DEFAULT ''
);
-- 目录大小缓存（size 允许为 NULL，表示「计算过但拿不到结果」）
CREATE TABLE IF NOT EXISTS dir_size (
    path      TEXT PRIMARY KEY,
    size      INTEGER,
    dir_mtime REAL DEFAULT 0,
    ts        REAL DEFAULT 0
);
-- 目录列表缓存
CREATE TABLE IF NOT EXISTS dir_list (
    path        TEXT NOT NULL,
    show_hidden INTEGER NOT NULL DEFAULT 0,
    mtime       REAL DEFAULT 0,
    partial     INTEGER DEFAULT 0,
    items       TEXT DEFAULT '[]',
    PRIMARY KEY (path, show_hidden)
);
-- 删除（回收站）历史
CREATE TABLE IF NOT EXISTS delete_history (
    seq           INTEGER PRIMARY KEY AUTOINCREMENT,
    id            TEXT UNIQUE,
    original_path TEXT DEFAULT '',
    trash_path    TEXT DEFAULT '',
    name          TEXT DEFAULT '',
    is_dir        INTEGER DEFAULT 0,
    size          INTEGER DEFAULT 0,
    deleted_at    INTEGER DEFAULT 0
);
-- 压缩 / 解压历史
CREATE TABLE IF NOT EXISTS archive_history (
    seq    INTEGER PRIMARY KEY AUTOINCREMENT,
    id     TEXT UNIQUE,
    kind   TEXT DEFAULT '',
    name   TEXT DEFAULT '',
    path   TEXT DEFAULT '',
    detail TEXT DEFAULT '',
    time   REAL DEFAULT 0
);
-- 插件登记簿：插件状态
CREATE TABLE IF NOT EXISTS plugin_registry (
    id             TEXT PRIMARY KEY,
    name           TEXT DEFAULT '',
    version        TEXT DEFAULT '0.0.0',
    status         TEXT DEFAULT '',
    installed_at   TEXT,
    uninstalled_at TEXT,
    updated_at     TEXT
);
-- 插件登记簿：安装 / 卸载历史
CREATE TABLE IF NOT EXISTS plugin_history (
    seq     INTEGER PRIMARY KEY AUTOINCREMENT,
    action  TEXT DEFAULT '',
    id      TEXT DEFAULT '',
    name    TEXT DEFAULT '',
    version TEXT DEFAULT '0.0.0',
    at      TEXT DEFAULT ''
);
-- 收藏夹（一行一个收藏；seq 决定展示顺序，越小越靠前）
CREATE TABLE IF NOT EXISTS favorites (
    seq        INTEGER PRIMARY KEY,
    path       TEXT NOT NULL,
    name       TEXT DEFAULT '',
    added      INTEGER DEFAULT 0,
    group_name TEXT DEFAULT ''
);
-- 收藏分组顺序（一行一个分组）
CREATE TABLE IF NOT EXISTS fav_groups (
    seq  INTEGER PRIMARY KEY,
    name TEXT NOT NULL
);
-- 最近打开的目录（一行一个目录；seq 越小越新）
CREATE TABLE IF NOT EXISTS recent_folders (
    seq       INTEGER PRIMARY KEY,
    path       TEXT NOT NULL,
    opened_at REAL DEFAULT 0
);
-- 运行任务注册表（一行一个任务）
CREATE TABLE IF NOT EXISTS runner_tasks (
    seq    INTEGER PRIMARY KEY,
    id     TEXT NOT NULL,
    record TEXT DEFAULT '{}'
);
-- 通知历史
CREATE TABLE IF NOT EXISTS notify_history (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    id  TEXT,
    ts  INTEGER DEFAULT 0,
    rec TEXT DEFAULT '{}'
);
-- 操作审计日志（后台「操作历史 → 操作日志」）：所有写操作一行
CREATE TABLE IF NOT EXISTS op_log (
    id     INTEGER PRIMARY KEY AUTOINCREMENT,
    ts     TEXT NOT NULL DEFAULT '',
    user   TEXT DEFAULT '',
    module TEXT DEFAULT '',
    action TEXT DEFAULT '',
    target TEXT DEFAULT '',
    detail TEXT DEFAULT '',
    ip     TEXT DEFAULT '',
    result TEXT DEFAULT '',
    rule   TEXT DEFAULT '',      -- 接口路径（如 /api/adm/users/delete）
    method TEXT DEFAULT '',      -- 请求方法 POST / DELETE …
    op     TEXT DEFAULT '',      -- 动作归类：新增 / 修改 / 删除 / 清空 …
    resp   TEXT DEFAULT ''       -- 接口返回内容摘要（JSON 压缩后，便于对照请求参数）
);
CREATE INDEX IF NOT EXISTS idx_op_log_ts ON op_log(ts DESC);
-- 运行环境自定义配置（一行一项：kind=overrides 解释器路径 / kind=env 环境变量）
CREATE TABLE IF NOT EXISTS env_cfg (
    kind  TEXT NOT NULL,
    name  TEXT NOT NULL,
    value TEXT DEFAULT '',
    PRIMARY KEY (kind, name)
);
-- 运行环境安装记录（一次一键安装一行；开始写 running，结束补结果与日志）
-- source：ai = 运行管理里的「AI 安装」，panel = 侧栏的运行环境面板
CREATE TABLE IF NOT EXISTS env_install_history (
    seq         INTEGER PRIMARY KEY AUTOINCREMENT,
    tid         TEXT DEFAULT '',
    rid         TEXT DEFAULT '',
    label       TEXT DEFAULT '',
    version     TEXT DEFAULT '',
    plan_key    TEXT DEFAULT '',
    mode        TEXT DEFAULT 'user',
    source      TEXT DEFAULT 'panel',
    ok          INTEGER NOT NULL DEFAULT 0,
    cancelled   INTEGER NOT NULL DEFAULT 0,
    error       TEXT DEFAULT '',
    installed   TEXT DEFAULT '',
    elapsed     REAL NOT NULL DEFAULT 0,
    started_at  REAL NOT NULL DEFAULT 0,
    finished_at REAL NOT NULL DEFAULT 0,
    log         TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_env_hist_started ON env_install_history(started_at DESC);
-- Git 认证信息（一行一个字段：type / token）
CREATE TABLE IF NOT EXISTS git_creds (
    name  TEXT PRIMARY KEY,
    value TEXT DEFAULT ''
);
-- AI 接口（一行一个接口）
CREATE TABLE IF NOT EXISTS ai_providers (
    seq      INTEGER PRIMARY KEY,
    id       TEXT NOT NULL,
    name     TEXT DEFAULT '',
    base_url TEXT DEFAULT '',
    api_key  TEXT DEFAULT ''
);
-- AI 接口的模型列表（一行一个模型）
CREATE TABLE IF NOT EXISTS ai_models (
    seq         INTEGER PRIMARY KEY,
    provider_id TEXT NOT NULL,
    name        TEXT NOT NULL
);
-- AI 当前激活的接口 / 模型（单行）
CREATE TABLE IF NOT EXISTS ai_active (
    id       INTEGER PRIMARY KEY CHECK (id = 1),
    provider TEXT DEFAULT '',
    model    TEXT DEFAULT ''
);
-- 通知配置（一行一个配置项；key 为点号路径，如 smtp.host、channels.desktop）
CREATE TABLE IF NOT EXISTS notify_cfg (
    key   TEXT PRIMARY KEY,
    value TEXT DEFAULT ''
);
-- 通知渠道账号（设置 → 通知渠道）：一个渠道可配置多个账号，通知 / 定时任务通知按 id 勾选
CREATE TABLE IF NOT EXISTS notify_accounts (
    id         TEXT PRIMARY KEY,
    channel    TEXT NOT NULL,
    name       TEXT DEFAULT '',
    cfg        TEXT DEFAULT '{}',
    sort       INTEGER NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_notify_accounts_ch ON notify_accounts(channel, sort);
-- 命令安全设置（设置 → 命令安全）：单行 JSON，存总开关 / 分组开关 / 自定义正则
CREATE TABLE IF NOT EXISTS cmd_guard (
    key   TEXT PRIMARY KEY,
    value TEXT DEFAULT ''
);
-- 分享记录（原独立库 data/storage/shares.db）
CREATE TABLE IF NOT EXISTS shares (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    token         TEXT UNIQUE NOT NULL,
    abs_path      TEXT NOT NULL,
    name          TEXT NOT NULL,
    size          INTEGER DEFAULT 0,
    is_dir        INTEGER DEFAULT 0,
    password_hash TEXT DEFAULT '',
    expires_at    INTEGER DEFAULT 0,
    max_views     INTEGER DEFAULT 0,
    views         INTEGER DEFAULT 0,
    created_at    INTEGER DEFAULT 0,
    last_view_at  INTEGER DEFAULT 0,
    revoked       INTEGER DEFAULT 0,
    note          TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_shares_path ON shares(abs_path);
CREATE INDEX IF NOT EXISTS idx_shares_token ON shares(token);

-- 系统 AI 调用统计（设置 → 系统 AI 的模块清单显示次数）：按模块累计，一行一个模块
CREATE TABLE IF NOT EXISTS ai_usage (
    module     TEXT PRIMARY KEY,
    ok         INTEGER NOT NULL DEFAULT 0,
    fail       INTEGER NOT NULL DEFAULT 0,
    last_at    TEXT DEFAULT '',
    last_ms    INTEGER DEFAULT 0,
    last_error TEXT DEFAULT '',
    tokens_in  INTEGER NOT NULL DEFAULT 0,
    tokens_out INTEGER NOT NULL DEFAULT 0
);

-- 系统 AI 调用明细（最近的每一次调用一行，用于「按天」维度与调用记录查看）
-- model / tokens_* 记录本次实际使用的模型与用量（上游没返回 usage 时为 0）
CREATE TABLE IF NOT EXISTS ai_calls (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    module     TEXT NOT NULL,
    ok         INTEGER NOT NULL DEFAULT 1,
    ms         INTEGER DEFAULT 0,
    ts         TEXT NOT NULL DEFAULT '',
    day        TEXT NOT NULL DEFAULT '',
    error      TEXT DEFAULT '',
    model      TEXT DEFAULT '',
    tokens_in  INTEGER DEFAULT 0,
    tokens_out INTEGER DEFAULT 0,
    est        INTEGER DEFAULT 0,      -- 1 = 上游没返回 usage，用量是按字数估算的
    req        TEXT DEFAULT '',        -- 本次请求摘要（提问 / 参数，截断存）
    resp       TEXT DEFAULT ''         -- 本次响应摘要（回复 / 结果，截断存）
);
CREATE INDEX IF NOT EXISTS idx_ai_calls_mod ON ai_calls(module, id);
CREATE INDEX IF NOT EXISTS idx_ai_calls_day ON ai_calls(module, day);

-- 终端 AI 助手历史：每条 = 一次「自然语言需求 → 推荐命令（→ 执行结果）」
-- host 为空串表示本机内置终端；远程终端存 user@host（如 ubuntu@124.221.62.101）
CREATE TABLE IF NOT EXISTS term_ai_history (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    ts        TEXT NOT NULL DEFAULT '',   -- 时间（YYYY-MM-DD HH:MM:SS）
    host      TEXT DEFAULT '',
    title     TEXT DEFAULT '',            -- AI 生成的意图标题（如「在远程服务器上安装 nvm」）
    question  TEXT DEFAULT '',            -- 用户的原始输入
    command   TEXT DEFAULT '',
    risk      TEXT DEFAULT '',
    ok        INTEGER DEFAULT 0,          -- 1 = 执行成功
    exit_code INTEGER
);
CREATE INDEX IF NOT EXISTS idx_term_ai_hist ON term_ai_history(id DESC);
CREATE INDEX IF NOT EXISTS idx_term_ai_hist_host ON term_ai_history(host, id DESC);

-- Git 发布（push）记录：源代码管理面板「更多 → 发布推送记录」查看
CREATE TABLE IF NOT EXISTS git_push_history (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    ts       TEXT NOT NULL DEFAULT '',   -- 时间（YYYY-MM-DD HH:MM:SS）
    repo     TEXT DEFAULT '',            -- 仓库绝对路径
    branch   TEXT DEFAULT '',            -- 推送的分支
    ok       INTEGER DEFAULT 0,          -- 1 = 推送成功
    status   TEXT DEFAULT '',            -- running = 推送中；ok / fail = 已结束
    commits  TEXT DEFAULT '',            -- 本次推送的提交明细（JSON 数组）
    detail   TEXT DEFAULT ''             -- git 输出 / 错误摘要
);
CREATE INDEX IF NOT EXISTS idx_git_push_hist ON git_push_history(id DESC);

-- 上传记录（每次分片上传合并完成后一行，文件管理顶栏「上传记录」抽屉查看）
-- rel：保留目录结构时的相对路径；name：落地文件名（同名冲突时可能是 xxx-1.txt）
CREATE TABLE IF NOT EXISTS upload_history (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    ts      TEXT NOT NULL DEFAULT '',   -- 时间（YYYY-MM-DD HH:MM:SS）
    name    TEXT DEFAULT '',            -- 落地文件名
    rel     TEXT DEFAULT '',            -- 相对路径
    dir     TEXT DEFAULT '',            -- 目标目录
    path    TEXT DEFAULT '',            -- 完整落地路径
    size    INTEGER DEFAULT 0,          -- 字节数
    cost_ms INTEGER DEFAULT 0,          -- 上传耗时（毫秒）
    ok      INTEGER DEFAULT 1,          -- 1 = 成功
    error   TEXT DEFAULT '',            -- 失败原因
    user    TEXT DEFAULT '',            -- 上传者
    ip      TEXT DEFAULT '',            -- 来源 IP
    missing INTEGER DEFAULT 0           -- 1 = 文件已不在原位置（点记录跳转时校验出来）
);
CREATE INDEX IF NOT EXISTS idx_upload_hist ON upload_history(id DESC);
CREATE INDEX IF NOT EXISTS idx_upload_hist_ts ON upload_history(ts);

-- 下载中心：一行一个下载任务（同时兼作「下载记录」）
-- kind：file（单个文件直传）/ zip（多文件或文件夹打包）/ text（文本另存）
-- status：pending 排队 / building 打包中 / ready 就绪待下 / downloading 下载中
--         paused 已暂停 / done 已完成 / failed 失败 / canceled 已取消
-- done：断点续传的进度游标（已传输字节）；size：产物总字节
-- artifact：真正下发的文件（zip 产物，或单文件的源路径）
CREATE TABLE IF NOT EXISTS dl_tasks (
    id        TEXT PRIMARY KEY,
    ts        TEXT NOT NULL DEFAULT '',   -- 创建时间（YYYY-MM-DD HH:MM:SS）
    updated   REAL NOT NULL DEFAULT 0,    -- 最后更新时间（epoch 秒）
    kind      TEXT DEFAULT 'file',
    name      TEXT DEFAULT '',            -- 下载时的文件名
    src       TEXT DEFAULT '[]',          -- 来源路径（JSON 数组）
    src_dir   TEXT DEFAULT '',            -- 来源目录（可视化选择的位置）
    save_dir  TEXT DEFAULT '',            -- 打包产物落地目录
    artifact  TEXT DEFAULT '',            -- 产物绝对路径
    size      INTEGER DEFAULT 0,
    done      INTEGER DEFAULT 0,
    status    TEXT DEFAULT 'pending',
    phase     TEXT DEFAULT '',            -- 阶段说明（统计中 / 压缩中 …）
    error     TEXT DEFAULT '',
    user      TEXT DEFAULT '',
    ip        TEXT DEFAULT '',
    hits      INTEGER DEFAULT 0,          -- 成功下载次数
    note      TEXT DEFAULT '',            -- 备注（打包选项摘要等）
    opts      TEXT DEFAULT '{}',          -- 打包选项 JSON
    url       TEXT DEFAULT '',            -- 网络下载的来源链接（http/https/ftp/magnet）
    threads   INTEGER DEFAULT 0,          -- 服务端多线程连接数
    segs      TEXT DEFAULT '[]',          -- 分段状态 JSON（断点续传用）
    meta      TEXT DEFAULT '{}',          -- 链接探测信息（大小 / 是否支持 Range / 类型 …）
    srv_done  INTEGER DEFAULT 0,          -- 服务端已下载字节
    srv_size  INTEGER DEFAULT 0,          -- 服务端总字节（0 = 未知）
    speed     INTEGER DEFAULT 0           -- 服务端最近速度（字节/秒，节流落库）
);
CREATE INDEX IF NOT EXISTS idx_dl_tasks_ts ON dl_tasks(updated DESC);
CREATE INDEX IF NOT EXISTS idx_dl_tasks_status ON dl_tasks(status);

-- 下载中心模块设置（一行一个键，JSON 标量文本；见 services/common/downloads.py 的 _DEFAULTS）
CREATE TABLE IF NOT EXISTS dl_cfg (
    key   TEXT PRIMARY KEY,
    value TEXT DEFAULT ''
);

-- 数据采集（可视化采集任意网站数据）：一行一个采集方案
-- cfg：选择器 / 字段 / 翻页 / 请求头等全部配置（JSON）；rows：上次采集到的行数
CREATE TABLE IF NOT EXISTS scraper_tasks (
    id      TEXT PRIMARY KEY,
    name    TEXT DEFAULT '',
    url     TEXT DEFAULT '',
    cfg     TEXT DEFAULT '{}',
    rows    INTEGER DEFAULT 0,
    ts      TEXT DEFAULT '',
    updated REAL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_scraper_tasks_up ON scraper_tasks(updated DESC);

-- AI 对话历史（原独立库 data/.file_manager_ai_chat.db，表结构保持一致以便直接搬运）
-- root：对话所属的项目根目录（IDE 的 ROOT）。空串 = 还没绑定项目（旧数据），
-- 首次进入某个项目时由 chatdb.adopt_unassigned() 一次性划归该项目，
-- 这样「打开另一个项目」看到的是各自独立的对话列表。
-- app：对话来自哪个界面（ide = IDE 的 AI 助手 / files = 文件管理的 AI 面板），
-- 两边的会话列表互相隔离，不会串台。
CREATE TABLE IF NOT EXISTS ai_conversations (
    id         TEXT PRIMARY KEY,
    user_id    TEXT NOT NULL,
    title      TEXT DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    extra      TEXT DEFAULT '',
    root       TEXT DEFAULT '',
    app        TEXT DEFAULT 'ide'
);
CREATE TABLE IF NOT EXISTS ai_messages (
    conv_id   TEXT NOT NULL,
    mid       TEXT NOT NULL,
    user_id   TEXT NOT NULL,
    role      TEXT NOT NULL,
    text      TEXT DEFAULT '',
    images    TEXT DEFAULT '',
    reasoning TEXT DEFAULT '',
    meta      TEXT DEFAULT '',
    seq       INTEGER NOT NULL,
    created_at REAL NOT NULL,
    PRIMARY KEY (conv_id, mid)
);
CREATE INDEX IF NOT EXISTS idx_ai_conv_user ON ai_conversations(user_id, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_ai_msg_user ON ai_messages(user_id, conv_id, seq);
-- cur_conv：旧版单值（兼容未绑定项目的场景）；cur_roots：{项目根目录: 当前会话 id}
CREATE TABLE IF NOT EXISTS ai_prefs (
    user_id   TEXT PRIMARY KEY,
    cur_conv  TEXT DEFAULT '',
    cur_roots TEXT DEFAULT '{}'
);

-- AI 文件改动快照（原独立库 data/.file_manager_ai_undo.db）
CREATE TABLE IF NOT EXISTS ai_undo_snapshots (
    cid        TEXT PRIMARY KEY,
    path       TEXT NOT NULL,
    kind       TEXT NOT NULL,
    before     BLOB,
    after      BLOB,
    action     TEXT DEFAULT '',
    diff       TEXT DEFAULT '',
    truncated  INTEGER DEFAULT 0,
    rel        TEXT DEFAULT '',
    data_len   INTEGER DEFAULT 0,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_undo_created ON ai_undo_snapshots(created_at);

-- 数据库连接工具：连接配置（密码用 services/common/secret.py 加密后落库）
CREATE TABLE IF NOT EXISTS db_conns (
    id         TEXT PRIMARY KEY,
    name       TEXT NOT NULL DEFAULT '',
    kind       TEXT NOT NULL DEFAULT 'sqlite',   -- sqlite / mysql / postgres
    host       TEXT DEFAULT '',
    port       INTEGER DEFAULT 0,
    username   TEXT DEFAULT '',
    password   TEXT DEFAULT '',                  -- enc:v1: 密文
    dbname     TEXT DEFAULT '',                  -- 库名；sqlite 时是数据库文件路径
    params     TEXT DEFAULT '',                  -- 额外连接参数
    created_at REAL NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL DEFAULT 0
);

-- 数据库连接工具：写操作日志（新增 / 修改 / 删除 / 清空，前三种可回撤）
-- before_json：回撤要用的旧数据（修改=旧值、删除=整行）；after_json：新增时记下新行主键（回撤=删掉它）
CREATE TABLE IF NOT EXISTS db_write_log (
    id          TEXT PRIMARY KEY,
    conn_id     TEXT NOT NULL,
    kind        TEXT NOT NULL DEFAULT '',
    dbname      TEXT DEFAULT '',
    tbl_schema  TEXT DEFAULT '',
    tbl         TEXT DEFAULT '',
    op          TEXT NOT NULL,                   -- insert / update / delete / truncate
    summary     TEXT DEFAULT '',
    before_json TEXT DEFAULT '',
    after_json  TEXT DEFAULT '',
    undoable    INTEGER NOT NULL DEFAULT 1,
    undone      INTEGER NOT NULL DEFAULT 0,
    created_at  REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_dbwrite_created ON db_write_log(created_at);

-- 定时任务（参考青龙面板）：一行一个任务
CREATE TABLE IF NOT EXISTS cron_tasks (
    id          TEXT PRIMARY KEY,
    name        TEXT DEFAULT '',
    cron        TEXT DEFAULT '',                 -- 5 段（分 时 日 月 周）或 6 段（秒 分 时 日 月 周）
    command     TEXT DEFAULT '',
    kind        TEXT DEFAULT 'command',          -- 执行方式：command（命令）/ code（代码片段）/ ai（AI 提示词）
    lang        TEXT DEFAULT 'python',           -- 代码语言：python / node / bash（仅 kind=code）
    content     TEXT DEFAULT '',                 -- 代码片段 或 AI 提示词正文（仅 kind=code / ai）
    ai_sys      TEXT DEFAULT '',                 -- AI 任务的系统提示（可选，留空用内置）
    cwd         TEXT DEFAULT '',
    enabled     INTEGER NOT NULL DEFAULT 1,
    remark      TEXT DEFAULT '',
    timeout     INTEGER NOT NULL DEFAULT 0,      -- 0 = 不限时
    max_retries INTEGER NOT NULL DEFAULT 0,      -- 失败 / 超时后重试次数（0 = 不重试）
    retry_interval INTEGER NOT NULL DEFAULT 60,  -- 重试间隔（秒）
    depends_on  TEXT DEFAULT '',                 -- 依赖任务 id（逗号分隔）：全部「最近一次成功」才触发
    pre_hook    TEXT DEFAULT '',                 -- 前置钩子（主命令前执行，失败则跳过主命令）
    post_hook   TEXT DEFAULT '',                 -- 后置钩子（主命令后执行，不影响退出码判定）
    notify      INTEGER NOT NULL DEFAULT 1,      -- 失败 / 超时时是否推送通知
    notify_content TEXT DEFAULT 'status',        -- 通知内容：status（仅结果）/ output（结果+输出）/ output_only（仅输出）/ custom（自定义模板）
    notify_lines   INTEGER NOT NULL DEFAULT 20,  -- 附带脚本输出时取日志末尾多少行（0 = 不限，仍受字符上限约束）
    notify_title   TEXT DEFAULT '',              -- 任务级通知标题模板（留空 = 用全局模板）
    notify_body    TEXT DEFAULT '',              -- 任务级通知正文模板（留空 = 用全局模板；可用 {output}）
    notify_channels TEXT DEFAULT '',             -- 任务级通知渠道（逗号分隔：desktop,email,dingtalk,telegram,pushplus；空 = 通知设置里已启用的全部）
    created_at  REAL NOT NULL DEFAULT 0,
    updated_at  REAL NOT NULL DEFAULT 0,
    last_at     REAL NOT NULL DEFAULT 0,
    last_status TEXT DEFAULT '',
    last_ms     INTEGER DEFAULT 0,
    last_exit   INTEGER,
    run_count   INTEGER NOT NULL DEFAULT 0,
    ok_count    INTEGER NOT NULL DEFAULT 0,
    fail_count  INTEGER NOT NULL DEFAULT 0
);
-- 定时任务的执行历史（每个任务保留最近若干条，历史日志文件随之清理）
CREATE TABLE IF NOT EXISTS cron_runs (
    id         TEXT PRIMARY KEY,
    task_id    TEXT NOT NULL,
    task_name  TEXT DEFAULT '',
    trigger    TEXT DEFAULT 'cron',              -- cron / manual / retry
    attempt    INTEGER NOT NULL DEFAULT 0,       -- 第几次重试（0 = 首次执行）
    status     TEXT DEFAULT 'running',           -- running / success / fail / killed / timeout
    exit_code  INTEGER,
    started_at REAL NOT NULL DEFAULT 0,
    ended_at   REAL NOT NULL DEFAULT 0,
    duration   INTEGER DEFAULT 0,
    log_path   TEXT DEFAULT '',
    log_size   INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_cron_runs_task ON cron_runs(task_id, started_at DESC);
-- 定时任务模块设置（日志清理天数 / 每任务保留条数 / 通知渠道配置等，一行一个键）
CREATE TABLE IF NOT EXISTS cron_cfg (
    key   TEXT PRIMARY KEY,
    value TEXT DEFAULT ''
);
-- 网页版通知：一行一条通知（Markdown 正文），地址里的 token 按任务唯一。
-- 过期后只把 deleted 置 1（假删除），不物理删，便于排查「为什么看不到了」。
CREATE TABLE IF NOT EXISTS cron_web_notes (
    id         TEXT PRIMARY KEY,
    token      TEXT DEFAULT '',                  -- 地址里的访问令牌（每任务一个，测试通知为 test）
    task_id    TEXT DEFAULT '',
    task_name  TEXT DEFAULT '',
    run_id     TEXT DEFAULT '',
    title      TEXT DEFAULT '',
    body       TEXT DEFAULT '',                  -- Markdown / 纯文本正文
    status     TEXT DEFAULT '',                  -- success / fail / timeout / killed / test
    created_at REAL NOT NULL DEFAULT 0,
    expires_at REAL NOT NULL DEFAULT 0,          -- 到期时间（默认 7 天后）
    deleted    INTEGER NOT NULL DEFAULT 0        -- 1 = 已过期（假删除，页面不再展示）
);
CREATE INDEX IF NOT EXISTS idx_cron_web_notes_token ON cron_web_notes(token, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_cron_web_notes_exp ON cron_web_notes(deleted, expires_at);
-- 文件说明（用户自定义）：键 = 文件名 / 文件夹名（与 special_hints.json 的键一致）。
-- special_hints.json 提供内置「基础说明」（只读、随代码维护）；本表存界面上补充或覆盖的说明，
-- 前端合并时自定义优先；hint 清空 = 删除该条自定义记录、回落到内置基础说明。
CREATE TABLE IF NOT EXISTS file_hints (
    name       TEXT PRIMARY KEY,
    hint       TEXT NOT NULL DEFAULT '',
    updated_at REAL NOT NULL DEFAULT 0
);
-- 接口登记表（后台「接口模块」）：一行一个「路径规则 + 方法」。
-- 随代码路由变化自动同步：新增路由自动登记，已移除的路由标记 orphan=1（不删除，保留人工配置）。
-- access 为空表示跟随代码默认级别 access_default；desc / access / disabled 可由后台编辑。
-- 由 services/adm/api_registry.py 读写，auth._require_login 每次请求实时读取。
CREATE TABLE IF NOT EXISTS api_interface (
    rule           TEXT NOT NULL,
    method         TEXT NOT NULL,
    endpoint       TEXT DEFAULT '',
    module         TEXT DEFAULT '',
    module_name    TEXT DEFAULT '',
    kind           TEXT DEFAULT '',
    params         TEXT DEFAULT '',
    desc           TEXT DEFAULT '',
    access         TEXT DEFAULT '',
    access_default TEXT DEFAULT '',
    disabled       INTEGER NOT NULL DEFAULT 0,
    orphan         INTEGER NOT NULL DEFAULT 0,
    created_at     REAL NOT NULL DEFAULT 0,
    updated_at     REAL NOT NULL DEFAULT 0,
    PRIMARY KEY (rule, method)
);
-- 权限表（后台「权限模块」）：一行一个「角色 + 接口」的允许与否。
-- source='manual'  后台手动设置的权限：权威，鉴权以它为准；
-- source='default' 默认快照（「生成默认快照」按访问级别一次性物化）：仅供查库查看 / 导出，
--                  不参与鉴权（改接口级别后会随同步自动重建），因此不会因快照过期造成越权。
CREATE TABLE IF NOT EXISTS api_permission (
    role       TEXT NOT NULL,
    rule       TEXT NOT NULL,
    method     TEXT NOT NULL,
    allowed    INTEGER NOT NULL DEFAULT 0,
    source     TEXT NOT NULL DEFAULT 'manual',
    updated_at REAL NOT NULL DEFAULT 0,
    PRIMARY KEY (role, rule, method)
);
-- 接口请求统计（后台「接口模块」）：一行一个「路径规则 + 方法」的累计请求次数（含成功 / 失败）。
-- 由 services/adm/api_registry.record_request() 在内存累加、后台每隔数秒批量落库。
CREATE TABLE IF NOT EXISTS api_stats (
    rule        TEXT NOT NULL,
    method      TEXT NOT NULL,
    total       INTEGER NOT NULL DEFAULT 0,
    ok          INTEGER NOT NULL DEFAULT 0,
    fail        INTEGER NOT NULL DEFAULT 0,
    last_at     REAL NOT NULL DEFAULT 0,
    last_status INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (rule, method)
);

-- SSH 终端连接（密码 / 私钥经 secret.encrypt 加密后存 data 列；与 db_conns 同为连接类配置，统一进库）
CREATE TABLE IF NOT EXISTS ssh_conns (
    id   TEXT PRIMARY KEY,
    data TEXT NOT NULL
);

-- 实时协作房间（整条房间快照存 data 列：text / baseline / 归属序列等；超大文件按 _MAX_PERSIST_TEXT 跳过）
CREATE TABLE IF NOT EXISTS collab_rooms (
    token TEXT PRIMARY KEY,
    data  TEXT NOT NULL
);

-- 协作「共享前版本」快照（按文件绝对路径；保存协作文件时据此在文件旁留备份）
CREATE TABLE IF NOT EXISTS collab_preshare (
    path TEXT PRIMARY KEY,
    data TEXT NOT NULL
);

-- WorkBuddy 多账号：凭据（token / refreshToken 经 secret.encrypt 加密）与展示信息
CREATE TABLE IF NOT EXISTS workbuddy_accounts (
    uid           TEXT PRIMARY KEY,
    nickname      TEXT DEFAULT '',
    realm         TEXT DEFAULT 'cn',     -- cn 国内版 / global 国际版（workbuddy.ai）
    source        TEXT DEFAULT '',       -- oauth / file / manual
    auth_file     TEXT DEFAULT '',
    token         TEXT DEFAULT '',
    refresh_token TEXT DEFAULT '',
    domain        TEXT DEFAULT '',
    oauth_domain  TEXT DEFAULT '',
    enterprise_id TEXT DEFAULT '',
    login_method  TEXT DEFAULT '',
    expires_at    REAL DEFAULT 0,
    enabled       INTEGER DEFAULT 1,
    is_default    INTEGER DEFAULT 0,
    remark        TEXT DEFAULT '',
    last_balance  REAL,
    last_check_at REAL DEFAULT 0,
    created_at    REAL DEFAULT 0,
    updated_at    REAL DEFAULT 0
);

-- WorkBuddy 积分包（账号积分构成 / 到期明细；每次刷新按账号全量替换）
CREATE TABLE IF NOT EXISTS workbuddy_packages (
    uid          TEXT NOT NULL,
    pid          TEXT NOT NULL,
    name         TEXT DEFAULT '',
    package_code TEXT DEFAULT '',
    sub_product  TEXT DEFAULT '',
    remain       REAL DEFAULT 0,
    used         REAL DEFAULT 0,
    size         REAL DEFAULT 0,
    end_at       REAL DEFAULT 0,
    created_at   REAL DEFAULT 0,
    updated_at   REAL DEFAULT 0,
    PRIMARY KEY (uid, pid)
);

-- WorkBuddy 积分 / 每日签到记录（按 日期 + 账号唯一，重复点击只覆盖同一行）
CREATE TABLE IF NOT EXISTS workbuddy_checkin (
    day         TEXT NOT NULL,
    uid         TEXT NOT NULL DEFAULT '',
    status      TEXT DEFAULT '',
    credit      REAL DEFAULT 0,
    streak_days INTEGER DEFAULT 0,
    message     TEXT DEFAULT '',
    source      TEXT DEFAULT '',
    at          REAL DEFAULT 0,
    PRIMARY KEY (day, uid)
);

-- Trae CN 多账号：凭据（Cloud-IDE-Token JWT 经 secret.encrypt 加密）与展示信息
CREATE TABLE IF NOT EXISTS traecn_accounts (
    uid           TEXT PRIMARY KEY,    -- 账号标识（优先取 JWT payload 里的 user_id）
    nickname      TEXT DEFAULT '',
    token         TEXT DEFAULT '',     -- Cloud-IDE-Token（JWT，加密落库）
    device_id     TEXT DEFAULT '',     -- 客户端 aha.device.device_id（claim 接口必需）
    user_region   TEXT DEFAULT 'cn',
    source        TEXT DEFAULT 'manual',
    expires_at    REAL DEFAULT 0,      -- JWT exp（Unix 秒，签发约 14 天）
    enabled       INTEGER DEFAULT 1,
    is_default    INTEGER DEFAULT 0,
    remark        TEXT DEFAULT '',
    last_balance  REAL,
    last_check_at REAL DEFAULT 0,
    created_at    REAL DEFAULT 0,
    updated_at    REAL DEFAULT 0
);

-- Trae CN 每日签到记录（按 日期 + 账号唯一，重复点击只覆盖同一行）
CREATE TABLE IF NOT EXISTS traecn_checkin (
    day      TEXT NOT NULL,
    uid      TEXT NOT NULL DEFAULT '',
    status   TEXT DEFAULT '',       -- success / already
    credit   REAL DEFAULT 0,        -- 本次签到入账积分（status 接口的 credits + extra_credits）
    message  TEXT DEFAULT '',
    source   TEXT DEFAULT '',
    at       REAL DEFAULT 0,
    PRIMARY KEY (day, uid)
);

-- Trae CN 积分包缓存（usage 接口的 user_entitlement_pack_list，供「积分构成 / 到期提醒」本地展示）
CREATE TABLE IF NOT EXISTS traecn_entitlements (
    uid        TEXT PRIMARY KEY,
    packs      TEXT DEFAULT '[]',   -- JSON 数组：来源 / 面额 / 到期时间
    updated_at REAL DEFAULT 0
);

-- CodeArts（华为云）多账号：STS 临时凭据整体打包加密落库。
-- credential 是 JSON（access_key_id / secret_access_key / security_token /
-- expires_at / refresh_token / code_verifier / dpop_private_key_jwk / 身份字段），
-- 华为 STS 每签发一次旧 refresh_token 立即作废，续期时整体替换该 JSON。
CREATE TABLE IF NOT EXISTS codearts_accounts (
    uid           TEXT PRIMARY KEY,  -- 账号标识：优先华为 user_id / domain_id，缺省用 AK 指纹
    nickname      TEXT DEFAULT '',
    source        TEXT DEFAULT 'oauth',   -- oauth = 浏览器授权链接登录
    login_method  TEXT DEFAULT 'oauth',
    credential    TEXT DEFAULT '',   -- 加密后的凭据 JSON（secret.encrypt）
    expires_at    REAL DEFAULT 0,    -- security_token 到期时间（Unix 秒，约 2 小时一轮）
    enabled       INTEGER DEFAULT 1,
    is_default    INTEGER DEFAULT 0,
    remark        TEXT DEFAULT '',
    last_balance  REAL,
    last_check_at REAL DEFAULT 0,
    created_at    REAL DEFAULT 0,
    updated_at    REAL DEFAULT 0
);

-- CodeArts 每日签到记录（按 日期 + 账号唯一，重复点击只覆盖同一行）
CREATE TABLE IF NOT EXISTS codearts_checkin (
    day      TEXT NOT NULL,
    uid      TEXT NOT NULL DEFAULT '',
    status   TEXT DEFAULT '',       -- success / already / inactive / failed
    credit   REAL DEFAULT 0,        -- 本次领取积分（benefitAmount）
    message  TEXT DEFAULT '',
    source   TEXT DEFAULT '',       -- manual / auto
    at       REAL DEFAULT 0,
    PRIMARY KEY (day, uid)
);

-- CodeArts 积分构成快照（snap statistics/plugin 的四类积分包指标，无到期时间）
CREATE TABLE IF NOT EXISTS codearts_packages (
    uid        TEXT NOT NULL,
    pid        TEXT NOT NULL,       -- 指标名（usageTotalPackageCredit 等）
    name       TEXT DEFAULT '',     -- 展示名（总积分包 / 基础积分包…）
    remain     REAL DEFAULT 0,
    used       REAL DEFAULT 0,
    size       REAL DEFAULT 0,
    updated_at REAL DEFAULT 0,
    PRIMARY KEY (uid, pid)
);

-- API 访问令牌（开放接口用 Bearer Token 调用，无需浏览器 Cookie 会话）
-- 只存 token 的 SHA-256 摘要，明文仅在创建时返回一次；prefix 用于列表脱敏展示。
-- role：继承创建者的最高权限上限，取值 admin / member（与登录角色同一套口径）；
--       实际可访问哪些接口仍由 api_registry 的「角色 + 接口」权限表决定。
CREATE TABLE IF NOT EXISTS api_token (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL DEFAULT '',       -- 令牌备注名（便于识别用途）
    prefix      TEXT NOT NULL DEFAULT '',       -- 明文前 12 位，展示用（如 fm_live_1a2b）
    token_hash  TEXT NOT NULL UNIQUE,           -- sha256(token 明文)
    role        TEXT NOT NULL DEFAULT 'admin',  -- admin / member：令牌的角色权限上限
    owner       TEXT NOT NULL DEFAULT '',       -- 创建者用户名
    created_at  REAL NOT NULL DEFAULT 0,
    expires_at  REAL NOT NULL DEFAULT 0,        -- 0 = 永不过期
    last_used_at REAL NOT NULL DEFAULT 0,
    last_used_ip TEXT NOT NULL DEFAULT '',
    use_count   INTEGER NOT NULL DEFAULT 0,
    revoked     INTEGER NOT NULL DEFAULT 0,     -- 1 = 已撤销
    scopes      TEXT NOT NULL DEFAULT ''        -- 允许访问的模块 id JSON 数组；空 = 不限模块
);
CREATE INDEX IF NOT EXISTS idx_api_token_hash ON api_token(token_hash);

-- 文件去重：内容 hash 缓存（分块 SHA-256）
-- 缓存键是路径，size/mtime 一致时直接复用；
-- mtime 变了但 size 一致时，用 quick_hash（首尾各 2MB 抽样）再校验一次，
-- 抽样一致就复用完整 hash，避免复制/同步过的文件每次全盘重算。
-- 只有「同 size 的候选文件」才会被计算 hash，结果落库避免下次重复读盘。
CREATE TABLE IF NOT EXISTS file_hash (
    abs_path    TEXT PRIMARY KEY,
    size        INTEGER NOT NULL DEFAULT 0,
    mtime       REAL NOT NULL DEFAULT 0,
    hash        TEXT NOT NULL DEFAULT '',
    quick_hash  TEXT NOT NULL DEFAULT '',
    computed_at REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_file_hash_hash ON file_hash(hash);
CREATE INDEX IF NOT EXISTS idx_file_hash_size ON file_hash(size);

-- 通用版本历史：一行一个文件快照（不依赖 git，任何可编辑文件都能留版本）
-- ver：同一 abs_path 内自增的版本号；blob：内容寻址的快照文件（data/versions/<前2>/<sha>.bin），
-- 相同内容只存一份、多行可共享，删版本时按引用计数决定是否删 blob。
-- source：auto（保存前自动留的旧内容）/ manual（用户手动打点）/ restore（恢复前留的当前内容）
CREATE TABLE IF NOT EXISTS file_versions (
    id          TEXT PRIMARY KEY,
    abs_path    TEXT NOT NULL,
    ver         INTEGER NOT NULL DEFAULT 0,
    size        INTEGER NOT NULL DEFAULT 0,
    hash        TEXT NOT NULL DEFAULT '',
    blob        TEXT NOT NULL DEFAULT '',
    note        TEXT DEFAULT '',
    source      TEXT DEFAULT 'auto',
    user        TEXT DEFAULT '',
    created_at  REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_file_versions_path ON file_versions(abs_path, ver DESC);
CREATE INDEX IF NOT EXISTS idx_file_versions_hash ON file_versions(hash);
CREATE INDEX IF NOT EXISTS idx_file_versions_time ON file_versions(created_at);

-- 入站 WebHook：一行一个 hook（对外地址 /hook/<token>，token 只存 sha256 摘要）
-- action：cron（触发指定定时任务）/ notify（发一条通知）/ reindex（刷新文件索引）
-- secret：HMAC-SHA256 签名密钥（secret.encrypt 加密存；空 = 不校验签名）
-- allow_ips：逗号分隔的来源 IP / CIDR 白名单，空 = 不限制
CREATE TABLE IF NOT EXISTS webhooks (
    id          TEXT PRIMARY KEY,
    name        TEXT NOT NULL DEFAULT '',
    token_hash  TEXT NOT NULL,
    token_prefix TEXT NOT NULL DEFAULT '',
    action      TEXT NOT NULL DEFAULT 'cron',
    enabled     INTEGER NOT NULL DEFAULT 1,
    secret      TEXT DEFAULT '',            -- enc:v1: 密文 或 空
    task_id     TEXT DEFAULT '',            -- action=cron 时的任务 id
    notify_cfg  TEXT DEFAULT '{}',          -- action=notify：{channel, title, body}
    allow_ips   TEXT DEFAULT '',
    remark      TEXT DEFAULT '',
    created_at  REAL NOT NULL DEFAULT 0,
    updated_at  REAL NOT NULL DEFAULT 0,
    last_at     REAL NOT NULL DEFAULT 0,
    last_status TEXT DEFAULT '',
    hits        INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_webhooks_hash ON webhooks(token_hash);

-- WebHook 调用日志（保留最近 N 条，由服务层清理）
CREATE TABLE IF NOT EXISTS webhook_logs (
    id          TEXT PRIMARY KEY,
    hook_id     TEXT NOT NULL,
    status      TEXT DEFAULT 'ok',          -- ok / denied / fail / unknown
    reason      TEXT DEFAULT '',
    ip          TEXT DEFAULT '',
    payload     TEXT DEFAULT '',            -- 截断的 body（最多 2000 字符）
    action      TEXT DEFAULT '',
    result      TEXT DEFAULT '',
    created_at  REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_webhook_logs_hook ON webhook_logs(hook_id, created_at DESC);

-- 视频播放时长统计（服务端）：一行一个视频，path 用 sha1 做主键 id，兼容 MySQL 的 VARCHAR 主键
-- seconds 为累计真实播放秒数；plays 为起播次数；first_at / last_at / updated_at 为 Unix 秒
CREATE TABLE IF NOT EXISTS video_play_stats (
    id         TEXT PRIMARY KEY,
    path       TEXT NOT NULL,
    name       TEXT DEFAULT '',
    seconds    REAL NOT NULL DEFAULT 0,
    plays      INTEGER NOT NULL DEFAULT 0,
    first_at   REAL NOT NULL DEFAULT 0,
    last_at    REAL NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_video_play_stats_last ON video_play_stats(last_at DESC);
-- 前端上报的幂等流水：同一 id 只入账一次，网络重试不会把播放时长重复加上去
CREATE TABLE IF NOT EXISTS video_play_reports (
    id         TEXT PRIMARY KEY,
    path       TEXT NOT NULL,
    seconds    REAL NOT NULL DEFAULT 0,
    plays      INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_video_play_reports_created ON video_play_reports(created_at);
-- 播放器流量统计（服务端）：按文件累计去重后的播放字节数，含今日分桶
-- coverage 为本次播放已覆盖字节区间的位图（十六进制，每 bit 256KB），避免浏览器重复 Range 请求虚增流量
CREATE TABLE IF NOT EXISTS video_traffic_stats (
    id          TEXT PRIMARY KEY,
    path        TEXT NOT NULL,
    name        TEXT DEFAULT '',
    bytes       INTEGER NOT NULL DEFAULT 0,
    today_bytes INTEGER NOT NULL DEFAULT 0,
    today       TEXT DEFAULT '',
    coverage    TEXT DEFAULT '',
    first_at    REAL NOT NULL DEFAULT 0,
    last_at     REAL NOT NULL DEFAULT 0,
    updated_at  REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_video_traffic_last ON video_traffic_stats(last_at DESC);
-- TG Bot 模块：一个 bot 一条记录，token 落库前用 secret.encrypt 加密，graph 存可视化节点/连线 JSON。
-- bot_type: command / keyboard / echo / ai / notify / flow；update_offset 用于 getUpdates 断点续拉。
CREATE TABLE IF NOT EXISTS tgbot_bots (
    id            TEXT PRIMARY KEY,
    name          TEXT NOT NULL DEFAULT '',
    bot_type      TEXT NOT NULL DEFAULT 'flow',
    token         TEXT NOT NULL DEFAULT '',
    api_base      TEXT NOT NULL DEFAULT 'https://api.telegram.org',
    proxy         TEXT NOT NULL DEFAULT '',
    description   TEXT NOT NULL DEFAULT '',
    enabled       INTEGER NOT NULL DEFAULT 0,
    graph         TEXT NOT NULL DEFAULT '{"nodes":[],"edges":[]}',
    canvases      TEXT NOT NULL DEFAULT '[]',
    update_offset INTEGER NOT NULL DEFAULT 0,
    status        TEXT NOT NULL DEFAULT '',
    last_error    TEXT NOT NULL DEFAULT '',
    msg_count     INTEGER NOT NULL DEFAULT 0,
    enabled_at    REAL NOT NULL DEFAULT 0,
    fail_count    INTEGER NOT NULL DEFAULT 0,
    avatar        TEXT NOT NULL DEFAULT '',
    created_at    REAL NOT NULL DEFAULT 0,
    updated_at    REAL NOT NULL DEFAULT 0,
    last_run_at   REAL NOT NULL DEFAULT 0
);
-- TG Bot 运行日志： inbound / outbound / error / webhook 等，保留每 bot 最近若干条。
CREATE TABLE IF NOT EXISTS tgbot_logs (
    id         TEXT PRIMARY KEY,
    bot_id     TEXT NOT NULL,
    bot_name   TEXT NOT NULL DEFAULT '',
    direction  TEXT NOT NULL DEFAULT 'info',
    chat_id    TEXT NOT NULL DEFAULT '',
    text       TEXT NOT NULL DEFAULT '',
    detail     TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_tgbot_logs_bot_time ON tgbot_logs(bot_id, created_at DESC);

-- TG Bot 用户列表：真实使用过机器人的 Telegram 用户（轮询 / webhook 收到的消息自动登记）。
-- 每个 bot + user_id 一行，upsert 累计操作次数；模拟区测试不登记。
CREATE TABLE IF NOT EXISTS tgbot_users (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    bot_id      TEXT NOT NULL,
    user_id     TEXT NOT NULL,
    first_name  TEXT NOT NULL DEFAULT '',
    username    TEXT NOT NULL DEFAULT '',
    chat_id     TEXT NOT NULL DEFAULT '',
    chat_type   TEXT NOT NULL DEFAULT '',
    msg_count   INTEGER NOT NULL DEFAULT 0,
    last_action TEXT NOT NULL DEFAULT '',
    last_text   TEXT NOT NULL DEFAULT '',
    first_seen  REAL NOT NULL DEFAULT 0,
    last_seen   REAL NOT NULL DEFAULT 0,
    UNIQUE(bot_id, user_id)
);
CREATE INDEX IF NOT EXISTS idx_tgbot_users_bot ON tgbot_users(bot_id, last_seen DESC);
-- TG Bot 节点「保存」类卡片落库记录：保存用户消息 / 自定义信息 / 写入数据库的结果留痕。
-- kind: user_message / custom / database；extra 存媒体、命令、字段映射等 JSON 元数据。
CREATE TABLE IF NOT EXISTS tgbot_saved (
    id         TEXT PRIMARY KEY,
    bot_id     TEXT NOT NULL DEFAULT '',
    bot_name   TEXT NOT NULL DEFAULT '',
    kind       TEXT NOT NULL DEFAULT 'custom',
    tag        TEXT NOT NULL DEFAULT '',
    chat_id    TEXT NOT NULL DEFAULT '',
    first_name TEXT NOT NULL DEFAULT '',
    username   TEXT NOT NULL DEFAULT '',
    content    TEXT NOT NULL DEFAULT '',
    extra      TEXT NOT NULL DEFAULT '',
    target     TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_tgbot_saved_bot_time ON tgbot_saved(bot_id, created_at DESC);
"""


def _store_db_error(err):
    """把 sqlite 的 "unable to open database file" 翻译成能直接照着排查的提示。

    这个报错本身不含任何细节，常见成因只有三类：目录不存在 / 没写权限 /
    残留的 -wal、-shm 目录项损坏（多见于 NTFS 挂载盘未正常卸载、被 Windows 占用）。
    """
    path = _STORE_DB_FILE
    hints = ["store.db 打开失败：%s" % err, "  数据库路径：%s" % path]

    parent = os.path.dirname(path)
    if not os.path.isdir(parent):
        hints.append("  目录不存在：%s（检查 data/storage 是否被删除或未挂载）" % parent)
    elif not os.access(parent, os.W_OK):
        hints.append("  目录不可写：%s（检查属主/权限，必要时 chown 给当前用户）" % parent)
    else:
        try:
            probe = os.path.join(parent, ".write_probe")
            with open(probe, "w"):
                pass
            os.remove(probe)
        except OSError as e:
            hints.append("  目录无法创建文件：%s" % e)

    for suffix in ("-wal", "-shm", "-journal"):
        p = path + suffix
        try:
            os.stat(p)
        except FileNotFoundError:
            continue
        except OSError as e:
            hints.append(
                "  残留文件损坏：%s（%s）—— 多半是 NTFS 分区未正常卸载/被 Windows 占用，"
                "需在 Windows 下运行 chkdsk 或卸载后执行 ntfsfix 修复" % (p, e)
            )
            continue
        if not os.access(p, os.W_OK):
            hints.append("  残留文件不可写：%s（检查属主，可能被 root 进程创建过）" % p)

    return RuntimeError("\n".join(hints))


# 日志模式只需在进程内确认一次：每次连接都执行 `PRAGMA journal_mode=WAL` 会去读 / 改
# 数据库头部并申请文件锁，在 NTFS/FUSE 挂载盘上实测单次连接要多花 25~30ms。
# 进程内缓存结果后，后续连接只设置连接级的 synchronous（几乎无开销）。
_JOURNAL = {"mode": None}          # None = 未探测；"wal" / "delete"

# 请求级连接复用：一次请求里的多次读共用一个连接。FUSE / NTFS 挂载盘上每次
# sqlite3.connect + close 都要走一层 FUSE 转换，开销被放大；overview 这类接口
# 一次要开 20+ 次连接，实测在慢盘上能堆到秒级。reuse_conn() 上下文里所有
# store_conn() 共用同一条连接（代理的 close() 为空操作），退出时才真正关闭。
# 写事务 store_tx() 始终走独立连接，保证 commit/rollback 语义不变。
_req_local = threading.local()


def _store_conn_raw():
    """真正打开一条新连接（调用方负责关闭）。"""
    if IS_MYSQL:
        from . import store_db_mysql
        return store_db_mysql.connect()
    conn = sqlite3.connect(_STORE_DB_FILE, timeout=30)
    conn.row_factory = sqlite3.Row
    if _JOURNAL["mode"] in ("delete", "wal"):
        try:
            conn.execute("PRAGMA synchronous=%s" % ("FULL" if _JOURNAL["mode"] == "delete" else "NORMAL"))
        except sqlite3.Error:
            conn.close()
            raise
        return conn
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        _JOURNAL["mode"] = "wal"
    except sqlite3.OperationalError as e:
        conn.close()
        try:
            conn = sqlite3.connect(_STORE_DB_FILE, timeout=30)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=DELETE")
            conn.execute("PRAGMA synchronous=FULL")
            _JOURNAL["mode"] = "delete"
        except sqlite3.Error as e2:
            try:
                conn.close()
            except Exception:
                pass
            raise _store_db_error(e2) from e2
        _log.warning("store.db 无法启用 WAL（%s），已回退到 DELETE 日志模式", e)
    return conn


class _ScopedConn:
    """复用连接的轻量代理：close() 空操作，真正关闭交给 reuse_conn 上下文。

    其余属性（execute / executemany / iterdump / …）全部透传给真实连接。
    """
    def __init__(self, real):
        object.__setattr__(self, "_real", real)

    def close(self):
        pass

    def __getattr__(self, name):
        return getattr(object.__getattribute__(self, "_real"), name)


@contextlib.contextmanager
def reuse_conn():
    """在一个请求 / 一批读操作内复用同一个 store.db 连接。

    作用域内 store_conn() 返回代理对象，调用方的 conn.close() 是空操作；
    真正的连接在上下文退出时关闭。嵌套调用只会复用最外层连接。
    写事务 store_tx() 始终使用独立连接，事务语义不受影响。
    """
    if getattr(_req_local, "conn", None) is not None:
        yield                      # 已在外层作用域：直接复用，不重复开关
        return
    real = _store_conn_raw()
    _req_local.conn = real
    _req_local.gen = _backend_generation
    try:
        yield
    finally:
        _req_local.conn = None
        _req_local.gen = None
        try:
            real.close()
        except Exception:
            pass


def store_conn():
    """打开 store.db 连接（调用方负责关闭）。WAL 下读不阻塞写。

    在 reuse_conn() 作用域内会返回共享连接代理（close 空操作）；作用域外
    每次都是独立连接。写事务请走 store_tx()。

    部分文件系统（NTFS / FAT 挂载盘、网络共享）不支持 WAL：此时 SQLite 会报
    "unable to open database file"。这里先试 WAL，失败后回退到传统回滚日志模式，
    宁可并发差一点，也不让整个服务起不来。
    """
    shared = getattr(_req_local, "conn", None)
    if shared is not None and getattr(_req_local, "gen", None) == _backend_generation:
        return _ScopedConn(shared)
    return _store_conn_raw()


@contextlib.contextmanager
def store_tx():
    """写事务：加锁 + 独立连接 + 自动 commit/rollback + 关闭。

    始终用新连接（而非 reuse_conn 的共享读连接），避免事务与批量读互相干扰。
    """
    with _lock:
        conn = _store_conn_raw()
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()


def _migrate_oplog_columns(conn):
    """老库补上 op_log 后加的 rule / method / op / resp 列（新库建表时已包含）。"""
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(op_log)")}
    except Exception:
        return
    for name in ("rule", "method", "op", "resp"):
        if name not in cols:
            try:
                conn.execute("ALTER TABLE op_log ADD COLUMN %s TEXT DEFAULT ''" % name)
            except Exception as e:
                _log.warning("补充 op_log.%s 失败：%s", name, e)


def init_store_db():
    """幂等建表（模块导入时执行一次）。"""
    with _lock:
        conn = store_conn()
        try:
            conn.executescript(_SCHEMA)
            _migrate_ai_columns(conn)          # 老库补上后加的 tokens / model 列
            _migrate_oplog_columns(conn)       # 老库补上 op_log 的 rule / method / op 列
            conn.commit()
        finally:
            conn.close()


def _migrate_ai_columns(conn):
    """老库补列：ai_calls.model / tokens_in / tokens_out、ai_usage.tokens_in / tokens_out，
    以及「对话按项目隔离」用的 ai_conversations.root / ai_prefs.cur_roots、
    定时任务扩展列（重试 / 依赖 / 钩子 / 通知 / 重试次序）。

    CREATE TABLE IF NOT EXISTS 对已存在的表不会补列，所以这里手工加；
    SQLite 的 ADD COLUMN 没有 IF NOT EXISTS，先查 PRAGMA，缺了才加（故可反复执行）。
    """
    for table, col, decl in (
        ("ai_calls", "model", "TEXT DEFAULT ''"),
        ("ai_calls", "tokens_in", "INTEGER DEFAULT 0"),
        ("ai_calls", "tokens_out", "INTEGER DEFAULT 0"),
        ("ai_calls", "est", "INTEGER DEFAULT 0"),
        ("ai_calls", "req", "TEXT DEFAULT ''"),
        ("ai_calls", "resp", "TEXT DEFAULT ''"),
        ("ai_usage", "tokens_in", "INTEGER DEFAULT 0"),
        ("ai_usage", "tokens_out", "INTEGER DEFAULT 0"),
        ("ai_conversations", "root", "TEXT DEFAULT ''"),
        ("ai_conversations", "app", "TEXT DEFAULT 'ide'"),
        ("ai_prefs", "cur_roots", "TEXT DEFAULT '{}'"),
        # 定时任务扩展：失败重试 / 任务依赖 / 前后置钩子 / 失败通知 / 重试次序
        ("cron_tasks", "max_retries", "INTEGER NOT NULL DEFAULT 0"),
        ("cron_tasks", "retry_interval", "INTEGER NOT NULL DEFAULT 60"),
        ("cron_tasks", "depends_on", "TEXT DEFAULT ''"),
        ("cron_tasks", "pre_hook", "TEXT DEFAULT ''"),
        ("cron_tasks", "post_hook", "TEXT DEFAULT ''"),
        ("cron_tasks", "notify", "INTEGER NOT NULL DEFAULT 1"),
        # 任务级通知内容：附带脚本输出 / 自定义模板
        ("cron_tasks", "notify_content", "TEXT DEFAULT 'status'"),
        ("cron_tasks", "notify_lines", "INTEGER NOT NULL DEFAULT 20"),
        ("cron_tasks", "notify_title", "TEXT DEFAULT ''"),
        ("cron_tasks", "notify_body", "TEXT DEFAULT ''"),
        # 任务级通知渠道（空 = 跟随「通知设置」里已启用的渠道）
        ("cron_tasks", "notify_channels", "TEXT DEFAULT ''"),
        # 任务执行方式：命令 / 代码片段 / AI 提示词（老库补列）
        ("cron_tasks", "kind", "TEXT DEFAULT 'command'"),
        ("cron_tasks", "lang", "TEXT DEFAULT 'python'"),
        ("cron_tasks", "content", "TEXT DEFAULT ''"),
        ("cron_tasks", "ai_sys", "TEXT DEFAULT ''"),
        # 网页版通知的访问令牌（每个任务一个，随机不可猜）
        ("cron_tasks", "web_token", "TEXT DEFAULT ''"),
        ("cron_runs", "attempt", "INTEGER NOT NULL DEFAULT 0"),
        # 终端 AI 历史：AI 标题列（老库补列）
        ("term_ai_history", "title", "TEXT DEFAULT ''"),
        # Git 推送记录：状态列（表建了还没重启过的库补列）
        ("git_push_history", "status", "TEXT DEFAULT ''"),
        ("git_push_history", "commits", "TEXT DEFAULT ''"),
        # 上传记录：文件已不在原位置的标记（老库补列）
        ("upload_history", "missing", "INTEGER DEFAULT 0"),
        # 下载中心：网络下载（多线程 / 磁力）扩展列（老库补列）
        ("dl_tasks", "url", "TEXT DEFAULT ''"),
        ("dl_tasks", "threads", "INTEGER DEFAULT 0"),
        ("dl_tasks", "segs", "TEXT DEFAULT '[]'"),
        ("dl_tasks", "meta", "TEXT DEFAULT '{}'"),
        ("dl_tasks", "srv_done", "INTEGER DEFAULT 0"),
        ("dl_tasks", "srv_size", "INTEGER DEFAULT 0"),
        ("dl_tasks", "speed", "INTEGER DEFAULT 0"),
        # 文件去重：首尾抽样 hash，mtime 变化时用来复用已算过的完整指纹
        ("file_hash", "quick_hash", "TEXT NOT NULL DEFAULT ''"),
        # API 令牌：功能模块白名单（JSON 数组，空 = 全部模块）
        ("api_token", "scopes", "TEXT NOT NULL DEFAULT ''"),
        # 播放器流量：本次播放已覆盖字节区间位图（老库补列）
        ("video_traffic_stats", "coverage", "TEXT DEFAULT ''"),
        # TG Bot：本次启用时刻与累计失败次数（日志区展示启用时长 / 失败次数）
        ("tgbot_bots", "enabled_at", "REAL NOT NULL DEFAULT 0"),
        ("tgbot_bots", "fail_count", "INTEGER NOT NULL DEFAULT 0"),
        ("tgbot_bots", "avatar", "TEXT NOT NULL DEFAULT ''"),
        # 同一 Bot 的多个画布（JSON 数组 [{id,name,graph}]），graph 列保留为主画布兼容旧逻辑
        ("tgbot_bots", "canvases", "TEXT NOT NULL DEFAULT '[]'"),
    ):
        try:
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(%s)" % table)}
            if cols and col not in cols:
                conn.execute("ALTER TABLE %s ADD COLUMN %s %s" % (table, col, decl))
        except Exception as e:
            _log.warning("给 %s 补列 %s 失败：%s", table, col, e)

    # 按项目查会话用的索引：必须等上面的 root 列补完才能建
    # （老库先跑 _SCHEMA 时还没有 root 列，索引写在 _SCHEMA 里会直接报错）
    try:
        conn.execute("CREATE INDEX IF NOT EXISTS idx_ai_conv_root "
                     "ON ai_conversations(user_id, root, updated_at DESC)")
    except Exception as e:
        _log.warning("创建会话按项目索引失败：%s", e)


# 常驻连接：进程内一直持有（不做实际读写，只在建表后打开一次）。
# 目的：让 SQLite 的 -wal / -shm 这两个内部文件【稳定存在】。
# 否则每次开关连接都会让它们出现 / 消失（WAL 模式下最后一个连接关闭时会
# 自动 checkpoint 并删掉它们），被前端「文件树自动刷新」当成目录内容变化，
# 于是每隔几秒整树重建一次 —— 表现为资源管理器列表不断抖动。
_keepalive_conn = None


def hold_wal_files():
    """建立常驻连接以稳定 -wal / -shm（重复调用无副作用）。MySQL 后端无 WAL 文件，不常驻连接。"""
    global _keepalive_conn
    if IS_MYSQL:
        return
    if _keepalive_conn is not None:
        return
    try:
        conn = store_conn()
        conn.execute("SELECT 1").fetchone()
        _keepalive_conn = conn
    except Exception:
        _keepalive_conn = None


def normalize_backend(value) -> str:
    """规范化存储后端口径：仅 sqlite / mysql，其余回退 sqlite（与模块启动判定一致）。"""
    b = str(value or "sqlite").strip().lower()
    if b not in ("sqlite", "mysql"):
        _log.warning("未知 STORE_BACKEND=%r，已回退 sqlite", value)
        return "sqlite"
    return b


def ensure_all_schemas():
    """建好统一存储库表结构，并调用各业务模块的建表 / 补列钩子（SQLite / MySQL 通用）。"""
    ensure_schema_modules_loaded()
    init_store_db()
    _run_backend_switch_hooks()


def activate_backend(backend, settings=None):
    """运行期切换存储后端（原子切换配置、全局标识并初始化目标库表结构）。

    settings: 可选 dict，仅允许 STORE_MYSQL_* 配置项，和目标后端一并生效；
    初始化失败时自动回滚到原后端 / 原配置。
    """
    global STORE_BACKEND, IS_MYSQL, _backend_generation, _keepalive_conn
    ensure_schema_modules_loaded()
    target = normalize_backend(backend)
    if settings:
        bad = [k for k in settings if k not in _MYSQL_CONFIG_ATTRS]
        if bad:
            raise ValueError("不允许切换的配置项：%s" % "、".join(bad))

    old_backend = STORE_BACKEND
    old_cfg = {name: getattr(config, name, None) for name in _MYSQL_CONFIG_ATTRS}

    def _reset_mysql_state():
        try:
            from . import store_db_mysql
            store_db_mysql.reset_state()
        except Exception:                              # noqa: BLE001
            pass

    with _lock:
        try:
            for name, value in (settings or {}).items():
                setattr(config, name, value)
            config.STORE_BACKEND = target
            if _keepalive_conn is not None:
                try:
                    _keepalive_conn.close()
                except Exception:                      # noqa: BLE001
                    pass
                _keepalive_conn = None
            STORE_BACKEND = target
            IS_MYSQL = target == "mysql"
            _backend_generation += 1
            _JOURNAL["mode"] = None
            _reset_mysql_state()
            init_store_db()
            if not IS_MYSQL:
                hold_wal_files()
        except Exception:
            # 回滚到切换前的后端与配置
            for name, value in old_cfg.items():
                setattr(config, name, value)
            config.STORE_BACKEND = old_backend
            if _keepalive_conn is not None:
                try:
                    _keepalive_conn.close()
                except Exception:                      # noqa: BLE001
                    pass
                _keepalive_conn = None
            STORE_BACKEND = old_backend
            IS_MYSQL = old_backend == "mysql"
            _backend_generation += 1
            _JOURNAL["mode"] = None
            _reset_mysql_state()
            if old_backend == "sqlite":
                try:
                    hold_wal_files()
                except Exception:                      # noqa: BLE001
                    pass
            raise

    # 业务模块自带表在锁外初始化，避免与模块内部锁交叉造成死锁
    _run_backend_switch_hooks()
    return {"backend": target, "from": old_backend, "changed": old_backend != target}



def get_meta(key, default=None):
    with _lock:
        conn = store_conn()
        try:
            row = conn.execute("SELECT value FROM store_meta WHERE key=?", (key,)).fetchone()
            return row["value"] if row else default
        finally:
            conn.close()


def set_meta(key, value):
    with store_tx() as conn:
        conn.execute("INSERT OR REPLACE INTO store_meta (key, value) VALUES (?, ?)",
                     (key, str(value)))


def kv_get(key, default=None):
    """读取旧 kv_store 中的某个键（仅供一次性迁移用；表已删除时返回 default）。"""
    try:
        with _lock:
            conn = store_conn()
            try:
                row = conn.execute("SELECT value FROM kv_store WHERE key=?", (key,)).fetchone()
            finally:
                conn.close()
    except STORE_ERRORS:
        return default
    if row is None:
        return default
    try:
        return json.loads(row["value"])
    except (TypeError, ValueError):
        return default


def kv_delete(key):
    """删除旧 kv_store 中的某个键（表已删除时静默忽略）。"""
    try:
        with store_tx() as conn:
            conn.execute("DELETE FROM kv_store WHERE key=?", (key,))
    except STORE_ERRORS:
        pass


def flatten_cfg(obj, prefix="", out=None):
    """把嵌套配置展平成 {点号路径: JSON 标量文本}，供「一行一条」存表。"""
    if out is None:
        out = {}
    if isinstance(obj, dict):
        for k, v in obj.items():
            flatten_cfg(v, (prefix + "." + str(k)) if prefix else str(k), out)
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            flatten_cfg(v, (prefix + "." + str(i)) if prefix else str(i), out)
    else:
        out[prefix] = json.dumps(obj, ensure_ascii=False)
    return out


def unflatten_cfg(rows):
    """把 {点号路径: 文本} 还原成嵌套结构（纯数字 key 的层级还原为数组）。"""
    root = {}
    for path, raw in (rows or {}).items():
        try:
            val = json.loads(raw)
        except (TypeError, ValueError):
            val = raw
        segs = str(path).split(".")
        cur = root
        for s in segs[:-1]:
            nxt = cur.get(s)
            if not isinstance(nxt, dict):
                nxt = {}
                cur[s] = nxt
            cur = nxt
        cur[segs[-1]] = val
    return _dict_to_lists(root)


def _dict_to_lists(node):
    if isinstance(node, dict):
        conv = {k: _dict_to_lists(v) for k, v in node.items()}
        if conv and all(str(k).isdigit() for k in conv):
            return [conv[k] for k in sorted(conv, key=lambda x: int(x))]
        return conv
    return node


def finalize_kv_migration():
    """迁移收尾：kv_store 已无数据时删掉这张表（重复调用 / 表不存在都安全）。"""
    try:
        with store_tx() as conn:
            n = conn.execute("SELECT COUNT(*) FROM kv_store").fetchone()[0]
            if n == 0:
                conn.execute("DROP TABLE kv_store")
    except STORE_ERRORS:
        pass


def migrate_legacy_list(marker, kv_key, json_path, saver):
    """把「列表型」旧存储一次性导入对应的新表（导入后删掉 kv 里的旧键）。

    迁移源优先取旧 JSON 文件，其次取上一版曾写进 kv_store 的旧键；
    标记写进 store_meta，只执行一次；导入异常则不标记，下次启动重试。
    """
    if get_meta(marker):
        return
    data = read_json(json_path)
    if not isinstance(data, list):
        data = kv_get(kv_key, None)
    if isinstance(data, list) and data:
        try:
            saver(data)
        except Exception as e:
            _log.warning("迁移 %s 失败：%s", marker, e)
            return
    kv_delete(kv_key)
    set_meta(marker, "1")
    finalize_kv_migration()


def migrate_legacy_dict(marker, kv_key, json_path, saver):
    """同 migrate_legacy_list，但迁移源是「对象型」配置。"""
    if get_meta(marker):
        return
    data = read_json(json_path)
    if not isinstance(data, dict):
        data = kv_get(kv_key, None)
    if isinstance(data, dict) and data:
        try:
            saver(data)
        except Exception as e:
            _log.warning("迁移 %s 失败：%s", marker, e)
            return
    kv_delete(kv_key)
    set_meta(marker, "1")
    finalize_kv_migration()


def read_json(path):
    """读取旧 JSON（不存在 / 解析失败返回 None）。"""
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def migrate_json_once(marker, json_path, handler):
    """把旧 JSON 一次性导入对应表。

    marker 未标记且 json_path 存在时，调用 handler(conn, data) 落库，
    成功后写标记；导入异常不写标记，下次启动重试。
    """
    if get_meta(marker):
        return
    data = read_json(json_path)
    if data is None:
        return                       # 文件不存在 / 解析失败：不标记，下次再看
    try:
        with store_tx() as conn:
            handler(conn, data)
            conn.execute("INSERT OR REPLACE INTO store_meta (key, value) VALUES (?, '1')",
                         (marker,))
        _log.info("已迁移旧 JSON 到 store.db：%s", marker)
    except Exception as e:            # 迁移失败不能影响启动
        _log.warning("迁移 %s 失败：%s", marker, e)


def _dq(name):
    return '"' + str(name).replace('"', '""') + '"'


def table_columns(conn, table):
    """取表列名（SQLite 走 PRAGMA，MySQL 包装器会把 PRAGMA 转成 information_schema 查询）。"""
    try:
        return [str(r[1]) for r in conn.execute("PRAGMA table_info(%s)" % _dq(table)).fetchall()]
    except Exception:                                  # noqa: BLE001
        return []


def table_exists(conn, table):
    return bool(table_columns(conn, table))


def backend_info():
    """当前存储后端信息（后台状态 / 文档展示用，不含密码）。"""
    if IS_MYSQL:
        from . import store_db_mysql
        try:
            info = store_db_mysql.server_info()
        except Exception as e:                         # noqa: BLE001
            info = {"error": str(e)}
        info.update({"backend": "mysql", "label": "MySQL"})
        return info
    return {"backend": "sqlite", "label": "SQLite", "path": _STORE_DB_FILE}


def source_label():
    """当前数据源的展示文案，供后台各模块标注「数据来源」。

    MySQL 带库名（如「MySQL · file_flask」），SQLite 带文件名（「SQLite · store.db」），
    这样切换数据源后台各页面标注会随之更新，不再写死 store.db。
    """
    info = backend_info()
    if info.get("backend") == "mysql":
        db = str(info.get("database") or "").strip()
        return "MySQL · " + db if db else "MySQL"
    return "SQLite · store.db"


def migrate_sqlite_once(marker, db_path, tables, delete_after=True):
    """把旧的独立 SQLite 库里的表一次性并入当前 store 后端（SQLite / MySQL 均可用）。

    用独立 sqlite3 只读打开旧库（不再依赖 SQLite ATTACH），按「两边共有的列」逐表
    INSERT OR IGNORE 搬运；成功后写标记，delete_after=True 时连同 -wal/-shm 删掉旧文件。
    """
    if get_meta(marker):
        return
    if not db_path or not os.path.isfile(db_path):
        return
    legacy = None
    try:
        legacy = sqlite3.connect("file:%s?mode=ro" % urllib.parse.quote(db_path),
                                 uri=True, timeout=15)
        ltables = {str(r[0]) for r in legacy.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()}
        with _lock:
            with store_tx() as conn:
                for t in tables:
                    if t not in ltables:
                        continue                       # 旧库里没有这张表：跳过
                    main_cols = table_columns(conn, t)
                    if not main_cols:
                        continue                       # 新库没有这张表：跳过
                    old_cols = [str(r[1]) for r in legacy.execute(
                        "PRAGMA table_info(%s)" % _dq(t)).fetchall()]
                    use = [c for c in old_cols if c in main_cols]     # 只搬两边都有的列
                    if not use:
                        continue
                    cols = ", ".join(_dq(c) for c in use)
                    rows = legacy.execute(
                        "SELECT %s FROM %s" % (cols, _dq(t))).fetchall()
                    if rows:
                        ph = ",".join(["?"] * len(use))
                        conn.executemany(
                            "INSERT OR IGNORE INTO %s (%s) VALUES (%s)" % (_dq(t), cols, ph),
                            rows)
                conn.execute("INSERT OR REPLACE INTO store_meta (key, value) VALUES (?, '1')",
                             (marker,))
        _log.info("已迁移旧数据库到 %s：%s（%s）",
                  "MySQL" if IS_MYSQL else "store.db", marker, "、".join(tables))
        if delete_after:
            for p in (db_path, db_path + "-wal", db_path + "-shm"):
                try:
                    if os.path.isfile(p):
                        os.remove(p)
                except OSError as e:
                    _log.warning("删除旧库文件失败 %s：%s", p, e)
    except Exception as e:            # 迁移失败不能影响启动
        _log.warning("迁移 %s 失败：%s", marker, e)
    finally:
        if legacy is not None:
            try:
                legacy.close()
            except Exception:                          # noqa: BLE001
                pass


init_store_db()
hold_wal_files()
# 旧独立库一次性并入（表结构与本库一致，ATTACH + INSERT OR IGNORE 搬运，成功后删掉旧文件）
migrate_sqlite_once("table_migrated:ai_chat", AI_CHAT_LEGACY_DB,
                    ["ai_conversations", "ai_messages", "ai_prefs"])
migrate_sqlite_once("table_migrated:ai_undo", AI_UNDO_LEGACY_DB, ["ai_undo_snapshots"])
