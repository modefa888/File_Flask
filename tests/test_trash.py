"""回收站与删除历史测试：文件名消毒、LIKE 前缀转义、删除历史读写、索引同步。

对应模块：app/services/common/trash.py。
"""
import os

import pytest

from app.services.common import trash


class TestSafeFilename:
    def test_illegal_chars_replaced(self):
        safe = trash._safe_filename('a<b>c:"d/e\\f|g?h*i.txt')
        for ch in '<>:"/\\|?*':
            assert ch not in safe

    def test_newline_and_tab_replaced(self):
        assert "\n" not in trash._safe_filename("a\nb\tc.txt")
        assert "\t" not in trash._safe_filename("a\nb\tc.txt")

    def test_dots_stripped(self):
        assert trash._safe_filename("...hidden...") == "hidden"
        assert trash._safe_filename("..") == "unnamed"

    def test_empty_becomes_unnamed(self):
        assert trash._safe_filename("") == "unnamed"
        assert trash._safe_filename("..") == "unnamed"
        # 纯非法字符：全部替换为下划线
        assert trash._safe_filename("///") == "___"

    def test_long_name_truncated(self):
        assert len(trash._safe_filename("长" * 500)) <= 180


class TestLikePrefix:
    def test_basic(self):
        assert trash._like_prefix("/data/dir") == "/data/dir/%"

    def test_escapes_like_wildcards(self):
        # % 与 _ 是 LIKE 通配符、\ 是转义符，都必须转义，
        # 否则 "/data/dir_a" 的子树查询会误匹配 "/data/dirXa"
        assert trash._like_prefix("/data/dir_100%") == "/data/dir\\_100\\%/%"

    def test_escapes_backslash_first(self):
        assert trash._like_prefix("a\\b") == "a\\\\b/%"


class TestDeleteHistory:
    def _sample(self, i=0):
        return {
            "id": f"test-{i}",
            "original_path": f"/tmp/base/file{i}.txt",
            "trash_path": os.path.join(trash._TRASH_DIR, f"test-{i}"),
            "name": f"file{i}.txt",
            "is_dir": False,
            "size": 123 + i,
            "deleted_at": 1700000000 + i,
        }

    def test_roundtrip(self):
        items = [self._sample(0), self._sample(1)]
        trash._save_delete_history(items)
        loaded = trash._load_delete_history()
        assert len(loaded) == 2
        assert loaded[0]["id"] == "test-0"
        assert loaded[0]["original_path"] == "/tmp/base/file0.txt"
        assert loaded[1]["size"] == 124
        assert loaded[1]["is_dir"] is False

    def test_overwrite_semantics(self):
        """整表覆盖写入：保存一条新列表后旧记录不再出现。"""
        trash._save_delete_history([self._sample(0)])
        trash._save_delete_history([self._sample(2)])
        loaded = trash._load_delete_history()
        assert [x["id"] for x in loaded] == ["test-2"]

    def test_skips_non_dict_entries(self):
        trash._save_delete_history([self._sample(3), "garbage", None])
        loaded = trash._load_delete_history()
        assert [x["id"] for x in loaded] == ["test-3"]

    def test_dir_flag(self):
        item = self._sample(9)
        item["is_dir"] = True
        trash._save_delete_history([item])
        assert trash._load_delete_history()[0]["is_dir"] is True


class TestIndexSyncAfterDelete:
    """删除后索引同步：移除子树记录并增量修正统计。"""

    @pytest.fixture()
    def indexed_tree(self):
        import sqlite3

        from app.services.common.db import (
            _INDEX_SCHEMA, _get_index_conn, _INDEX_DB_FILE,
        )
        # _get_index_conn 在主库文件不存在时故意返回内存空库（防清空后误建假库），
        # 测试需要持久库，先显式在磁盘上建出文件
        conn = sqlite3.connect(_INDEX_DB_FILE)
        conn.executescript(_INDEX_SCHEMA)
        conn.commit()
        conn.close()

        conn = _get_index_conn()
        rows = [
            ("/tmp/base/a.txt", "a.txt", 100, 0),
            ("/tmp/base/sub", "sub", 0, 1),
            ("/tmp/base/sub/x.txt", "x.txt", 200, 0),
            ("/other/keep.txt", "keep.txt", 500, 0),
        ]
        try:
            conn.execute("DELETE FROM index_files")
            conn.execute("DELETE FROM index_meta")
            conn.execute("INSERT OR REPLACE INTO index_meta VALUES ('total_files','2')")
            conn.execute("INSERT OR REPLACE INTO index_meta VALUES ('total_dirs','1')")
            conn.execute("INSERT OR REPLACE INTO index_meta VALUES ('total_size','300')")
            for path, name, size, is_dir in rows:
                conn.execute(
                    "INSERT OR REPLACE INTO index_files "
                    "(abs_path, name, size, is_dir, mtime, parent_dir) VALUES (?,?,?,?,0,'')",
                    (path, name, size, is_dir))
            conn.commit()
        finally:
            conn.close()
        yield rows

    def test_subtree_removed_and_meta_adjusted(self, indexed_tree):
        trash._update_index_after_delete(["/tmp/base"])
        from app.services.common.db import _get_index_conn
        conn = _get_index_conn()
        try:
            left = {r[0] for r in
                    conn.execute("SELECT abs_path FROM index_files").fetchall()}
            meta = {r[0]: int(r[1]) for r in
                    conn.execute("SELECT key, value FROM index_meta").fetchall()}
        finally:
            conn.close()
        # /tmp/base 子树（3 条）被清掉，/other 保留
        assert left == {"/other/keep.txt"}
        assert meta["total_files"] == 0
        assert meta["total_dirs"] == 0
        assert meta["total_size"] == 0

    def test_untouched_path_no_effect(self, indexed_tree):
        trash._update_index_after_delete(["/not/in/index"])
        from app.services.common.db import _get_index_conn
        conn = _get_index_conn()
        try:
            n = conn.execute("SELECT COUNT(*) FROM index_files").fetchone()[0]
            meta = {r[0]: int(r[1]) for r in
                    conn.execute("SELECT key, value FROM index_meta").fetchall()}
        finally:
            conn.close()
        assert n == 4
        assert meta["total_files"] == 2 and meta["total_dirs"] == 1 and meta["total_size"] == 300

    def test_empty_input_noop(self, indexed_tree):
        trash._update_index_after_delete([])
        from app.services.common.db import _get_index_conn
        conn = _get_index_conn()
        try:
            n = conn.execute("SELECT COUNT(*) FROM index_files").fetchone()[0]
        finally:
            conn.close()
        assert n == 4
