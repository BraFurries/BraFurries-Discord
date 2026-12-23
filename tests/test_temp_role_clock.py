import asyncio
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

with patch("mysql.connector.pooling.MySQLConnectionPool"):
    from core import database
    from core.temp_role_clock import expiry_utc_sql, local_to_utc


def test_wall_time_becomes_utc():
    assert local_to_utc(datetime(2026, 12, 25, 10, 0)) == datetime(2026, 12, 25, 13, 0)
    aware = datetime(2026, 12, 25, 10, 0, tzinfo=timezone(timedelta(hours=-3)))
    assert local_to_utc(aware) == datetime(2026, 12, 25, 13, 0)


def test_each_row_is_read_with_its_own_clock():
    sql = expiry_utc_sql("t")
    assert "COALESCE(t.expiry_clock, IF(t.grant_source = 'MANUAL', 'UTC', 'LOCAL')) = 'UTC'" in sql
    assert "t.expiring_date + INTERVAL 3 HOUR" in sql
    assert expiry_utc_sql().startswith("(CASE WHEN COALESCE(expiry_clock")


class Cursor:
    def __init__(self, rows, many=None):
        self.rows = list(rows)
        self.many = many or []
        self.executed = []

    def execute(self, query, params=None):
        self.executed.append((" ".join(query.split()), params))

    def fetchone(self):
        return self.rows.pop(0) if self.rows else None

    def fetchall(self):
        return self.many


def _assign(monkeypatch, cursor_rows, keepers, wall_time):
    first = Cursor(cursor_rows)
    second = Cursor([], keepers)
    cursors = iter([first, second])

    @contextmanager
    def connection():
        yield next(cursors)

    monkeypatch.setattr(database, "pooled_connection", connection)
    monkeypatch.setattr(database, "includeUser", lambda *a, **k: 42)
    role = SimpleNamespace(id=55)
    member = SimpleNamespace(id=700, roles=[role], add_roles=AsyncMock(), remove_roles=AsyncMock())
    ok = asyncio.run(database._assignTempRoleLocked(9, member, role, wall_time, "Aniversário"))
    return ok, second


def test_new_legacy_grants_are_stored_in_utc_and_marked(monkeypatch):
    ok, cursor = _assign(monkeypatch, [{"id": 3, "community_id": 2}, {"id": 8}], [], datetime(2026, 12, 25, 10, 0))
    assert ok
    query, params = next((q, p) for q, p in cursor.executed if q.startswith("INSERT INTO user_temp_roles"))
    assert "'UTC'" in query
    assert params[3] == datetime(2026, 12, 25, 13, 0)


def test_extending_compares_and_writes_in_utc(monkeypatch):
    # The keeper's expiry comes back already in UTC (read through expiry_utc_sql).
    keeper = {"id": 12, "expiring_date": datetime(2026, 12, 25, 12, 0), "reason": "Aniversário"}
    ok, cursor = _assign(monkeypatch, [{"id": 3, "community_id": 2}, {"id": 8}], [keeper], datetime(2026, 12, 25, 10, 0))
    assert ok
    select = next(q for q, _ in cursor.executed if q.startswith("SELECT id,"))
    assert "COALESCE(expiry_clock" in select
    update = next((q, p) for q, p in cursor.executed if q.startswith("UPDATE user_temp_roles SET expiring_date"))
    assert "expiry_clock = 'UTC'" in update[0]
    assert update[1][0] == datetime(2026, 12, 25, 13, 0)

    # 09:00 wall time = 12:00 UTC: not later than the keeper, so nothing changes.
    keeper = {"id": 12, "expiring_date": datetime(2026, 12, 25, 12, 0), "reason": "Aniversário"}
    ok, cursor = _assign(monkeypatch, [{"id": 3, "community_id": 2}, {"id": 8}], [keeper], datetime(2026, 12, 25, 9, 0))
    assert not any(q.startswith("UPDATE user_temp_roles SET expiring_date") for q, _ in cursor.executed)
