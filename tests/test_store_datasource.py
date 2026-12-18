"""数据源切换模块测试：状态脱敏、.env 持久化、参数校验、运行期切换与可选迁移。

MySQL 运行期切换用例在无法连接 MySQL 时自动 skip；连上时只使用独立测试库
`file_flask_pytest_switch`，用例结束自动删除，不触碰配置的业务库。
"""
import json
import os
import uuid

import pytest

from app import config
from app.services.adm import store_datasource
from app.services.common import store_db


@pytest.fixture(autouse=True)
def _restore_backend_after_test():
    """保存 / 恢复运行期数据源配置与临时 .env，避免切换类用例影响其它测试。"""
    old_backend = store_db.STORE_BACKEND
    old_cfg = store_datasource._capture_config()
    env_path = store_datasource._env_path()
    old_env = None
    if os.path.isfile(env_path):
        with open(env_path, "rb") as f:
            old_env = f.read()
    yield
    settings = {k: v for k, v in old_cfg.items() if k in store_db._MYSQL_CONFIG_ATTRS}
    try:
        store_db.activate_backend(old_backend, settings=settings)
    except Exception:
        pass
    try:
        if old_env is None:
            if os.path.isfile(env_path):
                os.remove(env_path)
        else:
            with open(env_path, "wb") as f:
                f.write(old_env)
    except OSError:
        pass
    with store_datasource._progress_lock:
        store_datasource._progress_state.clear()


def test_state_and_password_masked(monkeypatch):
    monkeypatch.setattr(config, "STORE_MYSQL_PASSWORD", "ut-super-secret-pw")
    st = store_datasource.get_state()
    assert st["ok"] is True
    assert st["backend"] == store_db.STORE_BACKEND
    assert st["available"] == ["sqlite", "mysql"]
    assert st["runtime_switch"] is True
    assert st["mysql"]["password_set"] is True
    assert "ut-super-secret-pw" not in json.dumps(st, ensure_ascii=False)


def test_write_env_preserves_other_lines_and_quotes(tmp_path):
    path = tmp_path / ".env"
    path.write_text(
        "# 注释保留\nFOO=bar\nSTORE_BACKEND=sqlite\nSTORE_BACKEND=old-duplicate\n# tail\n",
        encoding="utf-8")
    store_datasource._write_env_file(
        str(path), {"STORE_BACKEND": "mysql", "STORE_MYSQL_PASSWORD": "p@ss #word"})
    text = path.read_text(encoding="utf-8")
    assert "# 注释保留" in text and "FOO=bar" in text and "# tail" in text
    assert text.count("STORE_BACKEND=") == 1
    assert "STORE_BACKEND=mysql" in text
    assert 'STORE_MYSQL_PASSWORD="p@ss #word"' in text


def test_write_env_preserves_export_prefix(tmp_path):
    path = tmp_path / ".env"
    path.write_text("export STORE_BACKEND=sqlite\n", encoding="utf-8")
    store_datasource._write_env_file(str(path), {"STORE_BACKEND": "mysql"})
    assert path.read_text(encoding="utf-8").strip() == "export STORE_BACKEND=mysql"


class TestValidation:
    def test_invalid_backend(self):
        with pytest.raises(store_datasource.DatasourceError):
            store_datasource.switch_backend("postgres", persist=False)

    def test_invalid_port(self):
        with pytest.raises(store_datasource.DatasourceError):
            store_datasource.test_mysql({"port": 0})

    def test_bad_host_newline(self):
        with pytest.raises(store_datasource.DatasourceError):
            store_datasource.test_mysql({"host": "127.0.0.1\nSTORE_BACKEND=mysql"})

    def test_unknown_mysql_field(self):
        with pytest.raises(store_datasource.DatasourceError):
            store_datasource.test_mysql({"nosuch": 1})

    def test_password_kept_when_omitted(self, monkeypatch):
        monkeypatch.setattr(config, "STORE_MYSQL_PASSWORD", "keep-me")
        merged = store_datasource._merge_mysql({"host": "db.example"})
        assert merged["password"] == "keep-me"
        assert merged["host"] == "db.example"
        merged2 = store_datasource._merge_mysql({"password": ""})
        assert merged2["password"] == ""


def test_sqlite_probe_and_switch_noop():
    probe = store_datasource.test_sqlite()
    assert probe["ok"] and probe["reachable"] and probe["backend"] == "sqlite"
    res = store_datasource.switch_backend("sqlite", persist=True)
    assert res["backend"] == "sqlite" and res["to"] == "sqlite"
    assert res["persisted"] is True and res["switched"] is True
    env_path = store_datasource._env_path()
    assert os.path.isfile(env_path)
    assert "STORE_BACKEND=sqlite" in open(env_path, encoding="utf-8").read()


def test_rollback_when_persist_fails(monkeypatch):
    old_backend = store_db.STORE_BACKEND

    def boom(path, updates):
        raise store_datasource.DatasourceError("模拟写入失败")

    monkeypatch.setattr(store_datasource, "_write_env_file", boom)
    with pytest.raises(store_datasource.DatasourceError):
        store_datasource.switch_backend("sqlite", persist=True)
    assert store_db.STORE_BACKEND == old_backend


def test_route_state_and_validation():
    from flask import Flask
    from app.routes.adm.datasource import bp

    app = Flask(__name__)
    app.register_blueprint(bp)
    client = app.test_client()
    r = client.get("/api/adm/datasource")
    assert r.status_code == 200
    assert r.get_json()["ok"] is True
    r = client.post("/api/adm/datasource/switch", json={"backend": "invalid"})
    assert r.status_code == 400
    assert "error" in r.get_json()
    r = client.post("/api/adm/datasource/test", json={"backend": "sqlite"})
    assert r.status_code == 200 and r.get_json()["reachable"] is True
    r = client.post("/api/adm/datasource/switch/start", json={"backend": "invalid"})
    assert r.status_code == 400 and "error" in r.get_json()


def test_progress_callback_updates_fields():
    store_datasource._progress_begin(
        "ut-progress", "mysql", "sqlite", True, "merge", False)
    cb = store_datasource._migration_progress_cb("ut-progress")
    cb({"kind": "table_start", "table": "users", "table_index": 1,
        "tables_total": 2, "tables_done": 0, "table_rows": 0,
        "table_rows_total": 1000, "rows": 0, "rows_changed": 0})
    p = store_datasource.get_progress("ut-progress")
    assert p["status"] == "running" and p["phase"] == "migrate"
    assert p["table"] == "users" and p["tables_total"] == 2 and p["percent"] == 35
    cb({"kind": "table_progress", "table": "users", "table_index": 1,
        "tables_total": 2, "tables_done": 0, "table_rows": 500,
        "table_rows_total": 1000, "rows": 500, "rows_changed": 400})
    p = store_datasource.get_progress("ut-progress")
    assert p["rows"] == 500 and p["rows_changed"] == 400
    assert p["table_rows"] == 500 and 35 < p["percent"] < 95
    cb({"kind": "table_done", "table": "users", "table_index": 1,
        "tables_total": 2, "tables_done": 1, "table_rows": 1000,
        "table_rows_total": 1000, "rows": 1000, "rows_changed": 800,
        "table_changed": 800})
    p = store_datasource.get_progress("ut-progress")
    assert p["tables_done"] == 1 and p["rows_changed"] == 800
    assert any("users" in e["text"] for e in p["events"])
    assert store_datasource.get_progress("other-run") is None
    store_datasource._progress_update(
        "ut-progress", status="done", phase="done", percent=100)


def test_sqlite_tables_stats_readonly(tmp_path, monkeypatch):
    import sqlite3
    db = tmp_path / "store.db"
    conn = sqlite3.connect(str(db))
    conn.execute("CREATE TABLE alpha (id INTEGER PRIMARY KEY, v TEXT)")
    conn.executemany("INSERT INTO alpha (v) VALUES (?)", [("a",), ("b",)])
    conn.execute("CREATE TABLE beta (k TEXT PRIMARY KEY)")
    conn.execute("INSERT INTO beta (k) VALUES ('x')")
    conn.commit()
    conn.close()
    monkeypatch.setattr(store_datasource, "_sqlite_file_info", lambda: {
        "path": str(db), "exists": True, "size": db.stat().st_size})
    res = store_datasource._sqlite_tables_stats()
    assert res["ok"] is True and res["table_count"] == 2 and res["row_count"] == 3
    rows = {t["name"]: t["rows"] for t in res["tables"]}
    assert rows == {"alpha": 2, "beta": 1}


def test_tables_stats_compare_and_route(monkeypatch):
    from flask import Flask
    from app.routes.adm.datasource import bp

    fake_sqlite = {
        "backend": "sqlite", "label": "SQLite", "ok": True, "exists": True,
        "path": "/tmp/store.db", "size": 123, "error": "",
        "tables": [{"name": "posts", "rows": 2}, {"name": "users", "rows": 4},
                   {"name": "notes", "rows": 1}],
        "table_count": 3, "row_count": 7,
    }
    fake_mysql = {
        "backend": "mysql", "label": "MySQL", "ok": True, "exists": True,
        "database_exists": True, "host": "127.0.0.1", "port": 3306,
        "database": "file_flask", "error": "",
        "tables": [{"name": "posts", "rows": 2}, {"name": "users", "rows": 3},
                   {"name": "comments", "rows": 5}],
        "table_count": 3, "row_count": 10,
    }
    monkeypatch.setattr(store_datasource, "_sqlite_tables_stats", lambda: fake_sqlite)
    monkeypatch.setattr(store_datasource, "_mysql_tables_stats", lambda: fake_mysql)

    res = store_datasource.get_tables_stats()
    assert res["ok"] is True
    assert res["summary"] == {
        "common": 2, "same": 1, "diff": 1, "sqlite_only": 1, "mysql_only": 1}
    by_name = {t["name"]: t for t in res["tables"]}
    assert by_name["users"]["status"] == "diff" and by_name["users"]["diff"] == 1
    assert by_name["posts"]["status"] == "same"
    assert by_name["notes"]["status"] == "sqlite_only"
    assert by_name["comments"]["status"] == "mysql_only"
    assert by_name["comments"]["sqlite_rows"] is None

    app = Flask(__name__)
    app.register_blueprint(bp)
    client = app.test_client()
    r = client.get("/api/adm/datasource/tables")
    assert r.status_code == 200
    data = r.get_json()
    assert data["ok"] is True and len(data["tables"]) == 4
    assert r.headers.get("Cache-Control") == "no-store"


def test_route_start_switch_progress_done():
    import time
    from flask import Flask
    from app.routes.adm.datasource import bp

    app = Flask(__name__)
    app.register_blueprint(bp)
    client = app.test_client()
    r = client.post("/api/adm/datasource/switch/start",
                    json={"backend": "sqlite", "persist": False})
    assert r.status_code == 200
    job = r.get_json()
    assert job["ok"] is True and job["run_id"]
    run_id = job["run_id"]
    p = None
    deadline = time.time() + 5
    while time.time() < deadline:
        pr = client.get("/api/adm/datasource/switch/progress?run_id=" + run_id)
        assert pr.status_code == 200
        p = pr.get_json()["progress"]
        assert p is not None
        if p["status"] in ("done", "error"):
            break
        time.sleep(0.02)
    assert p and p["status"] == "done" and p["percent"] == 100
    assert p["result"]["backend"] == "sqlite"
    assert p["events"]
    pr = client.get("/api/adm/datasource/switch/progress?run_id=not-exists")
    assert pr.status_code == 200
    assert pr.get_json()["progress"] is None and pr.get_json()["missing"] is True


def _mysql_connect_no_db():
    import pymysql
    kw = {
        "user": config.STORE_MYSQL_USER,
        "password": config.STORE_MYSQL_PASSWORD,
        "charset": "utf8mb4",
        "connect_timeout": 2,
        "autocommit": True,
    }
    if getattr(config, "STORE_MYSQL_UNIX_SOCKET", ""):
        kw["unix_socket"] = config.STORE_MYSQL_UNIX_SOCKET
    else:
        kw["host"] = config.STORE_MYSQL_HOST
        kw["port"] = int(config.STORE_MYSQL_PORT)
    return pymysql.connect(**kw)


def _drop_mysql_db(name):
    try:
        c = _mysql_connect_no_db()
    except Exception:
        return
    try:
        with c.cursor() as cur:
            cur.execute("DROP DATABASE IF EXISTS `%s`" % name.replace("`", "``"))
    finally:
        c.close()


@pytest.mark.skipif(store_db.IS_MYSQL, reason="动态切换往返用例从 SQLite 后端开始")
def test_mysql_switch_with_migration_and_back(monkeypatch):
    pytest.importorskip("pymysql")
    try:
        c = _mysql_connect_no_db()
        c.close()
    except Exception as e:
        pytest.skip("MySQL 不可用，跳过运行期切换测试：%s" % e)

    test_db = "file_flask_pytest_switch"
    _drop_mysql_db(test_db)
    monkeypatch.setattr(config, "STORE_MYSQL_DB", test_db)
    old_backend = store_db.STORE_BACKEND
    old_attrs = store_datasource._capture_config()
    key = "ut_ds_" + uuid.uuid4().hex[:8]
    try:
        store_db.set_meta(key, "from-sqlite")

        probe = store_datasource.test_mysql()
        assert probe["ok"] and probe["reachable"] and probe["will_create"] is True

        res = store_datasource.switch_backend(
            "mysql", migrate=True, skip_cache=False, persist=True)
        assert res["backend"] == "mysql" and res["from"] == "sqlite"
        assert res["migration"] and res["migration"]["tables"] > 0
        prog = store_datasource.get_progress(res.get("run_id"))
        assert prog and prog["status"] == "done" and prog["percent"] == 100
        assert prog["tables_total"] > 0 and prog["rows"] > 0
        assert prog["result"] and prog["result"]["backend"] == "mysql"
        assert store_db.IS_MYSQL is True and store_db.STORE_BACKEND == "mysql"
        assert store_db.get_meta(key) == "from-sqlite"

        conn = store_db.store_conn()
        try:
            assert store_db.table_exists(conn, "users")
            assert store_db.table_exists(conn, "vault_items")
        finally:
            conn.close()

        from app.services.common import users
        assert users.user_exists(config.AUTH_USERNAME)
        assert users.verify_user(config.AUTH_USERNAME, config.AUTH_PASSWORD) is not None

        st = store_datasource.get_state()
        assert st["mysql"]["active"] is True and st["sqlite"]["active"] is False
        assert config.STORE_MYSQL_PASSWORD == old_attrs["STORE_MYSQL_PASSWORD"]
        env_text = open(config.ENV_FILE, encoding="utf-8").read()
        assert "STORE_BACKEND=mysql" in env_text
        assert ("STORE_MYSQL_DB=%s" % test_db) in env_text

        store_db.set_meta(key, "from-mysql")
        res2 = store_datasource.switch_backend("sqlite", persist=True)
        assert res2["backend"] == "sqlite" and store_db.IS_MYSQL is False
        assert store_db.get_meta(key) == "from-sqlite"
        env_text = open(config.ENV_FILE, encoding="utf-8").read()
        assert "STORE_BACKEND=sqlite" in env_text
        assert ("STORE_MYSQL_DB=%s" % test_db) in env_text
    finally:
        for attr, val in old_attrs.items():
            if attr == "STORE_BACKEND":
                continue
            setattr(config, attr, val)
        if store_db.STORE_BACKEND != old_backend:
            try:
                store_db.activate_backend(old_backend)
            except Exception:
                pass
        _drop_mysql_db(test_db)
        try:
            with store_db.store_tx() as conn:
                conn.execute("DELETE FROM store_meta WHERE key=?", (key,))
        except Exception:
            pass
