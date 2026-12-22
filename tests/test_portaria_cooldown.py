from datetime import datetime, timezone
from unittest.mock import patch

with patch("mysql.connector.pooling.MySQLConnectionPool"):
    from core import portaria_cooldown


class Cursor:
    def __init__(self, rows=None, error=None):
        self.rows, self.error, self.queries = list(rows or []), error, []

    def execute(self, query, params=()):
        if self.error:
            raise self.error
        self.queries.append((query, params))

    def fetchone(self):
        return self.rows.pop(0) if self.rows else None


class Pool:
    def __init__(self, cursor):
        self.cursor = cursor

    def __enter__(self):
        return self.cursor

    def __exit__(self, *exc):
        return False


def _use(monkeypatch, cursor):
    monkeypatch.setattr(portaria_cooldown, "_connection", lambda: Pool(cursor))


def test_no_wait_when_disabled_or_never_rejected(monkeypatch):
    _use(monkeypatch, Cursor([{"cooldown_reprovacao_ativo": 0, "cooldown_reprovacao_horas": 24}]))
    assert portaria_cooldown.fetch_cooldown(1, 2, 3) is None
    _use(monkeypatch, Cursor([{"cooldown_reprovacao_ativo": 1, "cooldown_reprovacao_horas": 24}, {"seconds_left": None}]))
    assert portaria_cooldown.fetch_cooldown(1, 2, 3) is None


def test_wait_counts_only_manual_portaria_rejections_and_is_computed_in_the_database(monkeypatch):
    cursor = Cursor([{"cooldown_reprovacao_ativo": 1, "cooldown_reprovacao_horas": 48}, {"seconds_left": 3600}])
    _use(monkeypatch, cursor)
    until = portaria_cooldown.fetch_cooldown(10, 20, 30)
    assert until is not None and 3500 < (until - datetime.now(timezone.utc)).total_seconds() <= 3600
    query, params = cursor.queries[1]
    assert "ff.type = 'portaria'" in query and "fd.decided_by <> %s" in query and "NOW()" in query
    assert params == (48, 10, 20, 30)


def test_expired_wait_and_missing_columns_never_block(monkeypatch):
    _use(monkeypatch, Cursor([{"cooldown_reprovacao_ativo": 1, "cooldown_reprovacao_horas": 24}, {"seconds_left": -5}]))
    assert portaria_cooldown.fetch_cooldown(1, 2, 3) is None
    _use(monkeypatch, Cursor(error=Exception(1054, "Unknown column 'cooldown_reprovacao_ativo'")))
    assert portaria_cooldown.fetch_cooldown(1, 2, 3) is None


def test_message_uses_discord_timestamps():
    until = datetime(2026, 12, 23, 15, 0, tzinfo=timezone.utc)
    text = portaria_cooldown.blocked_message(until)
    stamp = int(until.timestamp())
    assert f"<t:{stamp}:f>" in text and f"<t:{stamp}:R>" in text
