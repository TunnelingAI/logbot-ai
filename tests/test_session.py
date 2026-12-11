"""会话存储测试：sqlite 按 渠道+群ID 隔离。"""

import pytest

from logbot.errors import ConfigError
from logbot.session import SessionStore, parse_db_path


def test_parse_db_path():
    assert parse_db_path("sqlite:///logbot.db") == "logbot.db"
    assert parse_db_path("sqlite:////abs/path.db") == "/abs/path.db"
    assert parse_db_path("sqlite:///:memory:") == ":memory:"
    assert parse_db_path("plain/path.db") == "plain/path.db"


def test_memory_rejected():
    with pytest.raises(ConfigError, match=":memory:"):
        SessionStore("sqlite:///:memory:")


def test_save_get_delete(tmp_path):
    store = SessionStore(f"sqlite:///{(tmp_path / 'sess.db').as_posix()}")
    assert store.get("dingtalk", "c1") is None

    store.save("dingtalk", "c1", "ses_001")
    assert store.get("dingtalk", "c1") == "ses_001"

    # UPSERT：同 key 覆盖
    store.save("dingtalk", "c1", "ses_002")
    assert store.get("dingtalk", "c1") == "ses_002"

    store.delete("dingtalk", "c1")
    assert store.get("dingtalk", "c1") is None


def test_isolation_between_conversations(tmp_path):
    """不同群/渠道各自独立会话，互不污染（现网单会话问题的修复点）。"""
    store = SessionStore(f"sqlite:///{(tmp_path / 'sess.db').as_posix()}")
    store.save("dingtalk", "group-a", "ses_a")
    store.save("dingtalk", "group-b", "ses_b")
    store.save("wecom", "group-a", "ses_w")
    assert store.get("dingtalk", "group-a") == "ses_a"
    assert store.get("dingtalk", "group-b") == "ses_b"
    assert store.get("wecom", "group-a") == "ses_w"
    store.delete("dingtalk", "group-a")
    assert store.get("dingtalk", "group-b") == "ses_b"
    assert store.get("wecom", "group-a") == "ses_w"


def test_persistence_across_instances(tmp_path):
    """进程重启后会话仍在（sqlite 落盘）。"""
    url = f"sqlite:///{(tmp_path / 'sess.db').as_posix()}"
    SessionStore(url).save("dingtalk", "c1", "ses_keep")
    assert SessionStore(url).get("dingtalk", "c1") == "ses_keep"
