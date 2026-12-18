"""pytest 全局夹具：把所有运行时数据重定向到临时目录，测试绝不污染真实 data/。

原理：app/services 下多个模块在 import 时以「按值」方式捕获 config 里的路径常量
（如 store_db 的 _STORE_DB_FILE、trash 的 _TRASH_DIR）。因此必须在导入任何
app.services 模块之前，先导入 app.config 并把路径改写到临时目录，
后续模块 import 时自然捕获的就是测试路径。

覆盖的路径：
  - data/storage/store.db（统一存储库：users / delete_history / 设置 / AI 历史…）
  - data/storage/*.json 旧缓存、回收站目录、索引库 index.db
  - 缩略图 / 封面 / 播放缓存目录
"""
import os
import sys
import tempfile
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

# 第一步：导入 config（会建项目根 data/ 下若干目录，均为 gitignore 的运行时目录）
import app.config as config  # noqa: E402

# 第二步：把运行时数据整体重定向到临时目录
_TMP = Path(tempfile.mkdtemp(prefix="file_flask_test_"))
(_TMP / "storage").mkdir(parents=True, exist_ok=True)
(_TMP / "trash").mkdir(parents=True, exist_ok=True)
(_TMP / "thumbs").mkdir(parents=True, exist_ok=True)
(_TMP / "covers").mkdir(parents=True, exist_ok=True)
(_TMP / "playback").mkdir(parents=True, exist_ok=True)

config.DATA_ROOT = str(_TMP)
config._DATA_ROOT = str(_TMP)
config._STORAGE_DIR = str(_TMP / "storage")
config._TRASH_DIR = str(_TMP / "trash")
config._STORE_DB_FILE = str(_TMP / "storage" / "store.db")
config._DELETE_HISTORY_FILE = str(_TMP / "storage" / "delete_history.json")
config._DIR_SIZE_CACHE_FILE = str(_TMP / "storage" / "dir_size.json")
config._LIST_CACHE_FILE = str(_TMP / "storage" / "list_cache.json")
config._SHARE_DB_FILE = str(_TMP / "storage" / "shares.db")
config._INDEX_DB_DIR = str(_TMP)
config._INDEX_DB_FILE = str(_TMP / "index.db")
config._INDEX_DB_NEW = str(_TMP / "index.db.new")
config._THUMB_CACHE_DIR = str(_TMP / "thumbs")
config._COVER_DIR = str(_TMP / "covers")
config._PLAYBACK_CACHE_DIR = str(_TMP / "playback")
config.AI_CHAT_LEGACY_DB = str(_TMP / "ai_chat_legacy.db")
config.AI_UNDO_LEGACY_DB = str(_TMP / "ai_undo_legacy.db")
# 数据源切换模块写回的 .env 也重定向到临时文件，测试绝不改动项目根 .env
config.ENV_FILE = str(_TMP / ".env")

# 测试需要确定性的开关：命令安全强制开启、注册开放
config.EXEC_ENFORCE_SAFETY = True
config.ALLOW_REGISTER = True

# 若显式以 MySQL 后端跑测试（STORE_BACKEND=mysql），强制切到独立测试库并每次重建，
# 绝不连接 .env 里配置的业务库；可用 STORE_TEST_MYSQL_DB 指定测试库名。
if str(getattr(config, "STORE_BACKEND", "sqlite")).strip().lower() == "mysql":
    _test_db = os.environ.get("STORE_TEST_MYSQL_DB") or "file_flask_pytest"
    config.STORE_MYSQL_DB = _test_db
    config.STORE_MYSQL_AUTO_CREATE_DB = True
    try:
        import pymysql
        _kw = {
            "user": config.STORE_MYSQL_USER,
            "password": config.STORE_MYSQL_PASSWORD,
            "charset": "utf8mb4",
            "connect_timeout": 5,
            "autocommit": True,
        }
        if getattr(config, "STORE_MYSQL_UNIX_SOCKET", ""):
            _kw["unix_socket"] = config.STORE_MYSQL_UNIX_SOCKET
        else:
            _kw["host"] = config.STORE_MYSQL_HOST
            _kw["port"] = int(config.STORE_MYSQL_PORT)
        _c = pymysql.connect(**_kw)
        try:
            with _c.cursor() as _cur:
                _cur.execute("DROP DATABASE IF EXISTS `%s`" % _test_db.replace("`", "``"))
        finally:
            _c.close()
    except Exception:
        pass                # 连接失败时交给后续导入报明确错误（或 skip）

# 第三步：此后再导入业务模块，按值捕获的就是上面的临时路径
