"""store.db 存储层测试：SQLite / MySQL 共用的方言转换与 MySQL 后端落地行为。

纯函数转换测试在两种模式下都会运行；集成测试仅在 STORE_BACKEND=mysql 时运行
（测试夹具 conftest 会把库切到独立测试库并重建）。
"""
import os
import sqlite3
import uuid

import pytest

from app.services.common import store_db, store_db_mysql


requires_mysql = pytest.mark.skipif(
    not store_db.IS_MYSQL,
    reason="需要 STORE_BACKEND=mysql 且 MySQL 实例可用",
)


class TestTranslateSql:
    def test_insert_or_replace_and_key_quoting(self):
        q, p = store_db_mysql._translate_sql(
            "INSERT OR REPLACE INTO store_meta (key, value) VALUES (?, ?)",
            ("a", "1"))
        assert q == "REPLACE INTO store_meta (`key`, value) VALUES (%s, %s)"
        assert p == ("a", "1")

    def test_insert_or_ignore(self):
        q, p = store_db_mysql._translate_sql(
            "INSERT OR IGNORE INTO t (a, b) VALUES (?, ?)", (1, 2))
        assert q.startswith("INSERT IGNORE INTO t")
        assert q.endswith("VALUES (%s, %s)")
        assert p == (1, 2)

    def test_on_conflict_to_duplicate_key(self):
        q, p = store_db_mysql._translate_sql(
            "INSERT INTO t (a, b) VALUES (?, ?) "
            "ON CONFLICT(a) DO UPDATE SET b=excluded.b", (1, 2))
        assert "ON DUPLICATE KEY UPDATE b=VALUES(b)" in q
        assert "ON CONFLICT" not in q
        assert p == (1, 2)

    def test_literal_percent_escaped_when_params(self):
        q, _ = store_db_mysql._translate_sql(
            "SELECT * FROM t WHERE name LIKE '%x%' AND id=?", (1,))
        assert "LIKE '%%x%%'" in q
        assert "id=%s" in q

    def test_string_question_mark_not_replaced(self):
        q, _ = store_db_mysql._translate_sql(
            "SELECT * FROM t WHERE name='what?' AND id=?", (1,))
        assert "name='what?'" in q
        assert "id=%s" in q


class TestTranslateDdl:
    def test_create_table_conversion(self):
        sql, ignore_dup = store_db_mysql.translate_ddl(
            "CREATE TABLE IF NOT EXISTS t_demo ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "name TEXT DEFAULT '', note TEXT, score REAL DEFAULT 0, data BLOB)")
        assert ignore_dup is False
        assert "CREATE TABLE IF NOT EXISTS `t_demo`" in sql
        assert "`id` BIGINT PRIMARY KEY AUTO_INCREMENT" in sql
        assert "`name` LONGTEXT" in sql
        assert "`score` DOUBLE DEFAULT 0" in sql
        assert "`data` LONGBLOB" in sql
        assert "ENGINE=InnoDB" in sql and "utf8mb4_bin" in sql

    def test_text_primary_or_index_col_becomes_varchar(self):
        sql, _ = store_db_mysql.translate_ddl(
            "CREATE TABLE t_demo (key TEXT PRIMARY KEY, name TEXT)")
        assert "`key` VARCHAR(255) PRIMARY KEY" in sql
        assert "`name` LONGTEXT" in sql

    def test_create_index_if_not_exists(self):
        sql, ignore_dup = store_db_mysql.translate_ddl(
            "CREATE INDEX IF NOT EXISTS idx_demo ON t_demo(name)")
        assert sql == "CREATE INDEX `idx_demo` ON `t_demo` (`name`)"
        assert ignore_dup is True

    def test_alter_add_column(self):
        sql, _ = store_db_mysql.translate_ddl(
            "ALTER TABLE t_demo ADD COLUMN extra TEXT DEFAULT ''")
        assert sql.startswith("ALTER TABLE `t_demo` ADD COLUMN `extra`")

    def test_text_default_clause_by_flavor(self, monkeypatch):
        monkeypatch.setitem(store_db_mysql._STATE, "flavor", "mysql")
        monkeypatch.setitem(store_db_mysql._STATE, "version", (8, 0, 36))
        assert store_db_mysql._text_default_clause("''") == "DEFAULT ('')"
        monkeypatch.setitem(store_db_mysql._STATE, "version", (5, 7, 0))
        assert store_db_mysql._text_default_clause("''") == ""
        monkeypatch.setitem(store_db_mysql._STATE, "flavor", "mariadb")
        assert store_db_mysql._text_default_clause("''") == "DEFAULT ''"


@requires_mysql
class TestMysqlBackend:
    def test_meta_upsert_and_pragma_columns(self):
        key = "ut_meta_" + uuid.uuid4().hex[:8]
        try:
            store_db.set_meta(key, "v1")
            assert store_db.get_meta(key) == "v1"
            store_db.set_meta(key, "v2")
            assert store_db.get_meta(key) == "v2"

            conn = store_db.store_conn()
            try:
                cols = store_db.table_columns(conn, "store_meta")
                assert cols == ["key", "value"]
                assert store_db.table_exists(conn, "store_meta")
                row = conn.execute(
                    "SELECT value FROM store_meta WHERE key=?", (key,)).fetchone()
                assert row["value"] == "v2"
            finally:
                conn.close()
        finally:
            with store_db.store_tx() as c:
                c.execute("DELETE FROM store_meta WHERE key=?", (key,))

    def test_transaction_rollback_and_rowcount(self):
        key = "ut_tx_" + uuid.uuid4().hex[:8]
        with pytest.raises(RuntimeError):
            with store_db.store_tx() as c:
                c.execute("INSERT OR REPLACE INTO store_meta (key, value) VALUES (?, ?)",
                          (key, "x"))
                raise RuntimeError("rollback")
        assert store_db.get_meta(key) is None

        store_db.set_meta(key, "1")
        try:
            with store_db.store_tx() as c:
                cur = c.execute("UPDATE store_meta SET value=? WHERE key=?", ("2", key))
                assert cur.rowcount == 1
                row = c.execute("SELECT value FROM store_meta WHERE key=?", (key,)).fetchone()
                assert row["value"] == "2"
        finally:
            with store_db.store_tx() as c:
                c.execute("DELETE FROM store_meta WHERE key=?", (key,))

    def test_reserved_desc_column_upsert(self):
        rule = "/api/__ut_mysql_" + uuid.uuid4().hex[:8]
        try:
            with store_db.store_tx() as c:
                c.execute(
                    'INSERT OR REPLACE INTO api_interface (rule, method, "desc") '
                    "VALUES (?, ?, ?)", (rule, "GET", "first"))
                c.execute(
                    'INSERT OR REPLACE INTO api_interface (rule, method, "desc") '
                    "VALUES (?, ?, ?)", (rule, "GET", "second"))
            conn = store_db.store_conn()
            try:
                row = conn.execute(
                    'SELECT "desc" FROM api_interface WHERE rule=? AND method=?',
                    (rule, "GET")).fetchone()
                assert row["desc"] == "second"
            finally:
                conn.close()
        finally:
            with store_db.store_tx() as c:
                c.execute("DELETE FROM api_interface WHERE rule=?", (rule,))

    def test_backend_info_and_sync_status(self):
        from app import config
        from app.services.adm import store_sync
        info = store_db.backend_info()
        assert info["backend"] == "mysql"
        assert info["database"] == config.STORE_MYSQL_DB
        st = store_sync.status()
        assert st["ok"] is True and st["backend"] == "mysql"
        assert st["path"].startswith("mysql://")
        assert st["table_count"] > 0 and st["wal_size"] == 0

    def test_snapshot_inspect_merge_roundtrip(self, tmp_path):
        from app.services.adm import store_sync

        snap = str(tmp_path / "snap.db")
        store_sync.snapshot(snap)
        assert os.path.isfile(snap)

        seq = 987654321
        path = "/ut/mysql/sync/" + uuid.uuid4().hex[:8]
        with store_db.store_tx() as c:
            c.execute(
                "INSERT OR REPLACE INTO favorites (seq, path, name) VALUES (?, ?, ?)",
                (seq, path, "ut"))

        store_sync.snapshot(snap)

        src = sqlite3.connect(snap)
        try:
            row = src.execute(
                "SELECT path FROM favorites WHERE seq=?", (seq,)).fetchone()
            assert row and row[0] == path
        finally:
            src.close()

        try:
            with store_db.store_tx() as c:
                c.execute("DELETE FROM favorites WHERE seq=?", (seq,))

            params = {"mode": "merge", "skip_cache": True, "tables": ["favorites"]}
            report = store_sync.inspect(snap, params)
            fav = [t for t in report["tables"] if t["name"] == "favorites"][0]
            assert fav["status"] == "diff" and fav["src_diff"] >= 1

            task = {"events": []}
            src_tables = store_sync._source_tables(snap)
            result = store_sync._merge(snap, params, task, src_tables)
            assert result["rows"] >= 1
            conn = store_db.store_conn()
            try:
                row = conn.execute(
                    "SELECT path FROM favorites WHERE seq=?", (seq,)).fetchone()
                assert row and row["path"] == path
            finally:
                conn.close()
        finally:
            with store_db.store_tx() as c:
                c.execute("DELETE FROM favorites WHERE seq=?", (seq,))
