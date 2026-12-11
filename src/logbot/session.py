"""会话存储：sqlite，按 渠道+群ID 隔离 agent 会话。

现网 bot 只有全局单会话，不同群的消息互相污染上下文；
这里改为 (channel, conversation_id) 维度存储，每个群各自保持对话连续性。
"""

from __future__ import annotations

import sqlite3
import threading
import time
from contextlib import closing
from pathlib import Path

from logbot.errors import ConfigError


def parse_db_path(url: str) -> str:
    """解析 sqlite:///logbot.db 形式的连接串为文件路径；也接受裸路径。"""
    if url.startswith("sqlite:///"):
        return url[len("sqlite:///") :] or "logbot.db"
    if url.startswith("sqlite://"):
        return url[len("sqlite://") :]
    return url


class SessionStore:
    """按 (渠道, 会话ID) 存取 agent 的 session_id。

    线程安全：每次操作使用独立短连接 + 进程内互斥锁
    （agent 调用在 executor 线程执行，重置指令在事件循环线程执行）。
    """

    def __init__(self, db_url: str = "sqlite:///logbot.db"):
        self._path = parse_db_path(db_url)
        if self._path == ":memory:":
            raise ConfigError("session.db 不支持 :memory:，请使用文件路径")
        parent = Path(self._path).expanduser().resolve().parent
        parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        with self._connect() as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS sessions ("
                " channel TEXT NOT NULL,"
                " conversation_id TEXT NOT NULL,"
                " session_id TEXT NOT NULL,"
                " updated_at REAL NOT NULL,"
                " PRIMARY KEY (channel, conversation_id))"
            )
            conn.commit()

    def _connect(self):
        return closing(sqlite3.connect(self._path))

    def get(self, channel: str, conversation_id: str) -> str | None:
        """读取会话 ID；不存在返回 None。"""
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT session_id FROM sessions WHERE channel = ? AND conversation_id = ?",
                (channel, conversation_id),
            ).fetchone()
        return row[0] if row else None

    def save(self, channel: str, conversation_id: str, session_id: str) -> None:
        """写入/更新会话 ID（UPSERT）。"""
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO sessions (channel, conversation_id, session_id, updated_at)"
                " VALUES (?, ?, ?, ?)"
                " ON CONFLICT(channel, conversation_id)"
                " DO UPDATE SET session_id = excluded.session_id, updated_at = excluded.updated_at",
                (channel, conversation_id, session_id, time.time()),
            )
            conn.commit()

    def delete(self, channel: str, conversation_id: str) -> None:
        """删除会话（"重置"指令 / 会话污染降级时调用）。"""
        with self._lock, self._connect() as conn:
            conn.execute(
                "DELETE FROM sessions WHERE channel = ? AND conversation_id = ?",
                (channel, conversation_id),
            )
            conn.commit()
