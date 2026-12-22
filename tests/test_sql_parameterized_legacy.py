"""Legacy queries that used to interpolate values into SQL (staff/member text)."""
import ast
import re
from pathlib import Path
from unittest.mock import patch

import pytest

with patch("mysql.connector.pooling.MySQLConnectionPool"):
    from core import database
from schemas.enums.server_messages import ServerMessagesEnum


class Cursor:
    def __init__(self, existing=None):
        self.existing, self.calls = existing, []

    def execute(self, query, params=None):
        self.calls.append((query, params))

    def fetchone(self):
        return self.existing


class Ctx:
    def __init__(self, cursor):
        self.cursor = cursor

    def __enter__(self):
        return self.cursor

    def __exit__(self, *exc):
        return False


INJECTION = "x'); DROP TABLE users; -- "


@pytest.mark.parametrize("existing", [None, {"id": 1}])
def test_server_message_text_is_bound_not_interpolated(monkeypatch, existing):
    cursor = Cursor(existing)
    monkeypatch.setattr(database, "pooled_connection", lambda *a, **k: Ctx(cursor))
    assert database.setServerMessage(123, "birthday", INJECTION) is True
    for query, params in cursor.calls:
        assert INJECTION not in query and "DROP TABLE" not in query
    assert INJECTION in cursor.calls[-1][1]


def test_server_message_type_is_whitelisted(monkeypatch):
    monkeypatch.setattr(database, "pooled_connection", lambda *a, **k: Ctx(Cursor()))
    with pytest.raises(ValueError):
        database.setServerMessage(1, "birthday = 'x', bump", "oi")
    assert database._server_message_column(ServerMessagesEnum.BUMP) == "bump"


def test_no_quoted_value_interpolation_left_in_database_sql():
    src = Path("core/database.py").read_text(encoding="utf-8")
    offenders = []
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, ast.JoinedStr):
            seg = ast.get_source_segment(src, node) or ""
            if re.search(r"\b(SELECT|INSERT|UPDATE|DELETE)\b", seg) and re.search(r"'\{[^}]+\}'", seg):
                offenders.append(node.lineno)
    assert offenders == []
