"""统一日志模块：控制台 + 每日轮转 JSON 文件日志（app.log）+ 错误日志（error.log）。

所有业务模块通过 get_logger() 获取同一个名为 "fm" 的记录器，
HTTP 请求/响应的 JSON 结构化日志由 app/__init__.py 的请求中间件写入。
app.log 记录全部 INFO 及以上日志；error.log 只记录 ERROR / CRITICAL（含异常堆栈），
便于快速定位报错，两者均按天轮转、保留 15 天。
"""
import json
import logging
import os
import sys
import time
from datetime import datetime
from logging.handlers import TimedRotatingFileHandler

# 日志目录：源码运行时放项目根目录/logs；打包后放可执行文件旁/logs（避免写入临时目录）
if bool(getattr(sys, "frozen", False)):
    _LOG_DIR = os.path.join(os.path.dirname(os.path.abspath(sys.executable)), "logs")
else:
    _LOG_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "logs")
try:
    os.makedirs(_LOG_DIR, exist_ok=True)
except OSError:
    # 挂载盘断开时连建目录都会失败：仅用控制台日志，不让应用启动崩溃
    _LOG_DIR = None


class JsonFormatter(logging.Formatter):
    """将日志记录格式化为 JSON 行，便于 ELK / Logstash 等采集。"""

    def format(self, record):
        try:
            payload = {
                "ts": datetime.fromtimestamp(record.created).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3],
                "level": record.levelname,
                "logger": record.name,
                "msg": record.getMessage(),
            }
            if record.exc_info:
                payload["exc"] = self.formatException(record.exc_info)
            # 附带请求上下文（由中间件注入的 extra）
            for key in ("method", "path", "status", "latency_ms"):
                val = getattr(record, key, None)
                if val is not None:
                    payload[key] = val
            return json.dumps(payload, ensure_ascii=False)
        except Exception:
            return super().format(record)


class _SafeTimedRotatingFileHandler(TimedRotatingFileHandler):
    """挂载盘断开等导致文件日志写失败时，不再打印 "--- Logging error ---" 刷屏。"""

    _last_err = 0

    def handleError(self, record):
        now = time.monotonic()
        if now - self._last_err > 60:
            self._last_err = now
            try:
                sys.stderr.write("[logging] 文件日志不可写（存储挂载可能断开），已忽略该条日志\n")
            except Exception:
                pass


def _open_file_handler(path):
    """创建轮转文件句柄；无法写入时返回 None（而不是让整个进程启动失败）。"""
    try:
        handler = _SafeTimedRotatingFileHandler(
            path, when="midnight", backupCount=15, encoding="utf-8",
        )
    except OSError as e:
        return None, e
    handler.suffix = "%Y%m%d"
    handler.setFormatter(JsonFormatter())
    return handler, None


def _build_logger(name: str = "fm") -> logging.Logger:
    logger = logging.getLogger(name)
    if logger.handlers:                     # 幂等：避免重复挂载句柄
        return logger
    logger.setLevel(logging.INFO)
    logger.propagate = False

    console = logging.StreamHandler()
    console.setFormatter(logging.Formatter("[%(asctime)s] %(levelname)s %(message)s"))
    logger.addHandler(console)

    # app.log 可能被别的用户（例如曾经用 sudo 启动过）创建成 root 所有，
    # 此时普通用户无法追加。降级到带用户后缀的文件，仍失败则只写控制台，
    # 绝不让「日志写不进去」把整个服务启动搞崩。
    candidates = []
    if _LOG_DIR:
        candidates = [
            os.path.join(_LOG_DIR, "app.log"),
            os.path.join(_LOG_DIR, "app_%s.log" % (os.environ.get("USER") or os.getuid())),
        ]
    first_err = None
    for path in candidates:
        handler, err = _open_file_handler(path)
        if first_err is None:
            first_err = err
        if handler is not None:
            logger.addHandler(handler)
            if path != candidates[0]:
                logger.warning("日志文件 %s 不可写（%s），已改写到 %s", candidates[0], first_err, path)
            break
    else:
        logger.warning("日志文件不可写，仅输出到控制台：%s", first_err)

    # error.log：只记录 ERROR / CRITICAL（含异常堆栈），沿用与 app.log 相同的目录与轮转策略
    if _LOG_DIR:
        err_candidates = [
            os.path.join(_LOG_DIR, "error.log"),
            os.path.join(_LOG_DIR, "error_%s.log" % (os.environ.get("USER") or os.getuid())),
        ]
        for path in err_candidates:
            handler, err = _open_file_handler(path)
            if handler is not None:
                handler.setLevel(logging.ERROR)
                logger.addHandler(handler)
                break
        else:
            logger.warning("错误日志文件不可写，错误仅写入 app.log 与控制台：%s", err)
    return logger


# 应用默认记录器（供服务/路由直接使用）
_log = _build_logger()


def get_logger(name: str = "fm") -> logging.Logger:
    if name == "fm":
        return _log
    return _build_logger(name)