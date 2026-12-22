import asyncio
from unittest.mock import patch

with patch("mysql.connector.pooling.MySQLConnectionPool"):
    from core import command_alert_policy as policy, command_incidents as incidents, database


def setup_function():
    policy.reset()


def test_first_alert_goes_out_then_repeats_are_held_back_and_counted():
    assert policy.decide("f", now=0).send is True
    assert policy.decide("f", now=60).send is False
    assert policy.decide("f", now=120).send is False
    later = policy.decide("f", now=policy.WINDOW_SECONDS + 1)
    assert later.send is True and later.held_back == 2
    assert policy.decide("other", now=61).send is True
    assert policy.decide(None, now=62).send is True


def test_headline_marks_new_regression_and_volume():
    assert policy.headline({"previous_status": None, "occurrences": 1, "members": 1, "servers": 1}, 0) == "🆕 Erro novo"
    text = policy.headline({"previous_status": "RESOLVED", "occurrences": 5, "members": 3, "servers": 2}, 4)
    assert text.startswith("🔁 Voltou a acontecer depois de marcado como corrigido")
    assert "5 vezes, 3 membros, 2 servidores" in text
    assert "4 alertas repetidos segurados" in text
    assert policy.headline({"previous_status": "OPEN", "occurrences": 2, "members": 1, "servers": 1}, 0).startswith("Erro recorrente")
    assert policy.headline(None, 0) is None


def _incident():
    return {"kind": "SLASH", "invocation_id": 123456789012, "guild_id": 1, "channel_id": 2,
            "discord_user_id": 3, "command_name": "eventos", "error_type": "KeyError",
            "error_fingerprint": "a" * 40, "error_summary": "x"}


def test_report_records_then_sends_with_headline_and_holds_repeats(monkeypatch):
    executed, sent = [], []

    async def execute(query, params=()):
        executed.append(query)
        return 1

    async def fetchall(query, params=()):
        if "LIMIT 1" in query:
            return [{"status": "RESOLVED"}]
        return [{"occurrences": 3, "members": 2, "servers": 1}]

    async def send(text):
        sent.append(text)

    monkeypatch.setattr(database, "async_execute", execute)
    monkeypatch.setattr(database, "async_fetchall", fetchall)
    monkeypatch.setitem(incidents._state, "disabled_until", 0.0)
    monkeypatch.setitem(incidents._state, "last_prune", 10**12)

    assert asyncio.run(policy.report_command_failure(_incident(), "Coddy apresentou um erro", send)) is True
    assert asyncio.run(policy.report_command_failure(_incident(), "Coddy apresentou um erro", send)) is False
    assert any("INSERT IGNORE INTO coddy_command_incidents" in q for q in executed)
    assert len(sent) == 1
    assert sent[0].startswith("🔁 Voltou a acontecer")
    assert sent[0].endswith("Coddy apresentou um erro")


def test_alert_still_goes_out_when_database_is_unavailable(monkeypatch):
    sent = []

    async def broken(*args, **kwargs):
        raise RuntimeError("db down")

    async def send(text):
        sent.append(text)

    monkeypatch.setattr(database, "async_execute", broken)
    monkeypatch.setattr(database, "async_fetchall", broken)
    monkeypatch.setitem(incidents._state, "disabled_until", 0.0)
    assert asyncio.run(policy.report_command_failure(_incident(), "texto", send)) is True
    assert sent == ["texto"]
    assert asyncio.run(policy.report_command_failure(None, "sem interação", send)) is True
    assert sent[-1] == "sem interação"
