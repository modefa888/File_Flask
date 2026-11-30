"""用户账号服务测试：注册校验、密码哈希、封禁、密码版本。对应 app/services/common/users.py。"""
import pytest

from app.services.common import users


@pytest.fixture()
def fresh_user_db():
    """每个用例重置 users 表（含管理员播种），保证用例互不影响。"""
    from app.services.common.store_db import store_tx
    with store_tx() as c:
        c.execute("DELETE FROM users")
    users._table_ready = False
    users._seed_admin()
    yield
    users._table_ready = False


class TestCreateUser:
    def test_create_ok(self, fresh_user_db):
        err = users.create_user("tester", "secret123")
        assert err is None
        assert users.user_exists("tester")

    def test_duplicate_rejected(self, fresh_user_db):
        users.create_user("dup", "secret123")
        assert users.create_user("dup", "other123") is not None

    def test_username_too_short(self, fresh_user_db):
        assert users.create_user("a", "secret123") is not None

    def test_username_illegal_chars(self, fresh_user_db):
        assert users.create_user("bad name!", "secret123") is not None

    def test_password_too_short(self, fresh_user_db):
        assert users.create_user("tester", "123") is not None


class TestVerifyUser:
    def test_verify_ok(self, fresh_user_db):
        users.create_user("alice", "secret123")
        info = users.verify_user("alice", "secret123")
        assert info and info["role"] == "member"

    def test_verify_wrong_password(self, fresh_user_db):
        users.create_user("bob", "secret123")
        assert users.verify_user("bob", "wrongpass") is None

    def test_verify_unknown_user(self, fresh_user_db):
        assert users.verify_user("nobody", "whatever") is None

    def test_no_plaintext_hash(self, fresh_user_db):
        """密码必须以哈希落库，不能出现明文。"""
        users.create_user("hashchk", "plaintext-pw")
        import sqlite3
        from app.services.common.store_db import _STORE_DB_FILE
        conn = sqlite3.connect(_STORE_DB_FILE)
        try:
            row = conn.execute(
                "SELECT pw_hash FROM users WHERE username='hashchk'").fetchone()
        finally:
            conn.close()
        assert row and "plaintext-pw" not in row[0]
        assert row[0].startswith(("pbkdf2:", "scrypt:"))


class TestBan:
    def test_banned_user_cannot_login(self, fresh_user_db):
        users.create_user("banned1", "secret123")
        assert users.verify_user("banned1", "secret123") is not None
        users.set_banned("banned1", True)
        assert users.verify_user("banned1", "secret123") is None
        assert users.is_banned("banned1")
        users.set_banned("banned1", False)
        assert users.verify_user("banned1", "secret123") is not None


class TestPasswordChange:
    def test_change_password(self, fresh_user_db):
        users.create_user("carol", "secret123")
        err = users.change_own_password("carol", "secret123", "newpass99")
        assert err is None
        assert users.verify_user("carol", "newpass99") is not None
        # 旧密码立即失效
        assert users.verify_user("carol", "secret123") is None

    def test_change_with_wrong_old_password(self, fresh_user_db):
        users.create_user("dave", "secret123")
        err = users.change_own_password("dave", "wrongold", "newpass99")
        assert err is not None
        assert users.verify_user("dave", "secret123") is not None

    def test_pw_ver_increments(self, fresh_user_db):
        users.create_user("erin", "secret123")
        v0 = users.get_password_version("erin")
        users.change_own_password("erin", "secret123", "newpass99")
        v1 = users.get_password_version("erin")
        assert v1 == v0 + 1
