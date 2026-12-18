"""数据源切换（后台管理模块 / 接口，仅管理员）。

页面 / 接口
-----------
GET  /api/adm/datasource          当前数据源状态 + MySQL / SQLite 配置（密码只返回是否已设置）
GET  /api/adm/datasource/tables   同时统计 SQLite / MySQL 的表清单与行数（只读对比）
POST /api/adm/datasource/test     测试目标数据源连通性
                                  {backend: "sqlite"|"mysql", mysql: {...}}（mysql 缺省沿用当前配置）
POST /api/adm/datasource/switch   切换当前数据源并持久化到 .env（同步等待完成）
                                  {backend: "sqlite"|"mysql",
                                   mysql: {host, port, user, password, database, charset,
                                           unix_socket, auto_create_db}?,
                                   migrate: bool?（默认 false）,
                                   mode: "merge"|"replace"|"overwrite"?（默认 merge）,
                                   skip_cache: bool?（默认 false）,
                                   persist: bool?（默认 true）}
POST /api/adm/datasource/switch/start    后台启动切换任务，立即返回 run_id（参数同上）
GET  /api/adm/datasource/switch/progress 查询切换进度 ?run_id=...
                                  （阶段 / 百分比 / 当前表 / 已处理行数 / 事件日志 / 完成结果）

切换由 services/adm/store_datasource.py 执行：先探测目标，运行期原子切换 + 建表，
可选迁移旧数据，最后写回项目根 .env；失败自动回滚到原数据源。新接口默认属 admin 级别，
由 routes/common/auth.py 的全局鉴权统一拦截非管理员。
"""
from flask import Blueprint, jsonify, request

from ...log import get_logger
from ...services.adm import store_datasource

_log = get_logger()
bp = Blueprint("datasource", __name__)


def _fail(msg, code=400):
    return jsonify({"error": msg}), code


@bp.route("/api/adm/datasource")
def api_state():
    try:
        return jsonify(store_datasource.get_state())
    except Exception as e:                              # noqa: BLE001
        _log.error("读取数据源状态失败：%s", e)
        return _fail("读取数据源状态失败：%s" % e, 500)


@bp.route("/api/adm/datasource/tables")
def api_tables():
    """同时统计 SQLite / MySQL 的表清单及行数（只读）。"""
    try:
        res = store_datasource.get_tables_stats()
    except store_datasource.DatasourceError as e:
        return _fail(str(e))
    except Exception as e:                              # noqa: BLE001
        _log.error("读取数据源表统计失败：%s", e)
        return _fail("读取数据源表统计失败：%s" % e, 500)
    resp = jsonify(res)
    resp.headers["Cache-Control"] = "no-store"
    return resp


@bp.route("/api/adm/datasource/test", methods=["POST"])
def api_test():
    data = request.get_json(silent=True) or {}
    backend = str(data.get("backend") or "mysql").strip().lower()
    try:
        if backend == "sqlite":
            return jsonify(store_datasource.test_sqlite())
        if backend == "mysql":
            overrides = data.get("mysql")
            if overrides is None:
                overrides = {k: data[k] for k in data
                             if k in store_datasource.MYSQL_INPUT_FIELDS} or None
            return jsonify(store_datasource.test_mysql(overrides))
        return _fail("不支持的数据源：%s（可选 sqlite / mysql）" % backend)
    except store_datasource.DatasourceError as e:
        return _fail(str(e))
    except Exception as e:                              # noqa: BLE001
        _log.error("测试数据源连接失败：%s", e)
        return _fail("测试数据源连接失败：%s" % e, 500)


def _switch_kwargs(data):
    return {
        "backend": data.get("backend") or data.get("datasource") or "",
        "mysql": data.get("mysql"),
        "migrate": data.get("migrate", False),
        "mode": data.get("mode") or "merge",
        "skip_cache": data.get("skip_cache", False),
        "persist": data.get("persist", True),
    }


@bp.route("/api/adm/datasource/switch", methods=["POST"])
def api_switch():
    data = request.get_json(silent=True) or {}
    try:
        res = store_datasource.switch_backend(**_switch_kwargs(data))
    except store_datasource.DatasourceError as e:
        _log.warning("数据源切换失败：%s", e)
        return _fail(str(e))
    except Exception as e:                              # noqa: BLE001
        _log.exception("数据源切换异常")
        return _fail("数据源切换失败：%s" % e, 500)
    _log.info("POST /api/adm/datasource/switch %s → %s（migrate=%s）",
              res.get("from"), res.get("to"), bool(res.get("migration")))
    return jsonify(res)


@bp.route("/api/adm/datasource/switch/start", methods=["POST"])
def api_switch_start():
    """后台启动切换任务，立即返回 run_id；前端再轮询 switch/progress。"""
    data = request.get_json(silent=True) or {}
    try:
        job = store_datasource.start_switch(**_switch_kwargs(data))
    except store_datasource.DatasourceError as e:
        _log.warning("提交数据源切换任务失败：%s", e)
        return _fail(str(e))
    except Exception as e:                              # noqa: BLE001
        _log.exception("提交数据源切换任务异常")
        return _fail("提交数据源切换任务失败：%s" % e, 500)
    _log.info("POST /api/adm/datasource/switch/start %s → %s（run_id=%s）",
              job.get("from"), job.get("to"), job.get("run_id"))
    return jsonify(job)


@bp.route("/api/adm/datasource/switch/progress")
def api_switch_progress():
    run_id = str(request.args.get("run_id") or "").strip()
    try:
        p = store_datasource.get_progress(run_id or None)
    except Exception as e:                              # noqa: BLE001
        _log.error("读取数据源切换进度失败：%s", e)
        return _fail("读取切换进度失败：%s" % e, 500)
    resp = jsonify({
        "ok": True,
        "progress": p,
        "missing": p is None,
    })
    resp.headers["Cache-Control"] = "no-store"
    return resp
