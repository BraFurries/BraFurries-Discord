import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

with patch("mysql.connector.pooling.MySQLConnectionPool"):
    from core import command_incidents, database
from core.command_incidents import fingerprint, incident_from_interaction, record_command_incident, summarize_error


def interaction(**overrides):
    base = dict(
        id=1180000000000987654,
        guild_id=880000000000000001,
        channel_id=770000000000000001,
        user=SimpleNamespace(id=660000000000000001),
        command=SimpleNamespace(name="eventos", qualified_name="eventos listar"),
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def test_summary_masks_emails_and_long_numbers_and_drops_tracebacks():
    error = ValueError("Usuário ana@exemplo.com (660000000000000001) não encontrado\nTraceback (most recent call last)")
    assert summarize_error(error) == "Usuário <email> (#) não encontrado"
    assert len(summarize_error(RuntimeError("x" * 900))) == 300
    assert summarize_error(RuntimeError("")) is None


def test_fingerprint_groups_the_same_failure_with_different_values():
    a = fingerprint("eventos", KeyError("Unknown column 'events.starting_datetime' at row 12"))
    b = fingerprint("eventos", KeyError("Unknown column 'events.ending' at row 99"))
    assert a == b and len(a) == 40
    assert fingerprint("eventos", ValueError("Unknown column 'x' at row 1")) != a
    assert fingerprint("saldo", KeyError("Unknown column 'x' at row 1")) != a


def test_incident_carries_only_ids_command_and_masked_error():
    incident = incident_from_interaction(interaction(), RuntimeError("token abc123456789 inválido"))
    assert incident == {
        "kind": "SLASH",
        "invocation_id": 1180000000000987654,
        "guild_id": 880000000000000001,
        "channel_id": 770000000000000001,
        "discord_user_id": 660000000000000001,
        "command_name": "eventos listar",
        "error_type": "RuntimeError",
        "error_fingerprint": incident["error_fingerprint"],
        "error_summary": "token abc# inválido",
    }
    assert incident_from_interaction(interaction(id=None), RuntimeError("x")) is None
    dm = incident_from_interaction(interaction(guild_id=None, channel_id=None), RuntimeError("x"))
    assert dm["guild_id"] is None


def test_recording_is_idempotent_sql_and_never_raises(monkeypatch):
    command_incidents._state.update(disabled_until=0.0, last_prune=10**12)
    execute = AsyncMock(return_value=1)
    monkeypatch.setattr(database, "async_execute", execute)
    incident = incident_from_interaction(interaction(), RuntimeError("boom"))
    assert asyncio.run(record_command_incident(incident)) is True
    query, params = execute.call_args.args
    assert "INSERT IGNORE INTO coddy_command_incidents" in query
    assert "community_discord" in query
    assert params[0] == "SLASH" and params[1] == 1180000000000987654 and params[2] == params[3] == 880000000000000001

    execute.side_effect = RuntimeError("db down")
    assert asyncio.run(record_command_incident(incident)) is False


def test_missing_table_pauses_recording(monkeypatch):
    command_incidents._state.update(disabled_until=0.0, last_prune=10**12)
    execute = AsyncMock(side_effect=Exception(1146, "Table doesn't exist"))
    monkeypatch.setattr(database, "async_execute", execute)
    incident = incident_from_interaction(interaction(), RuntimeError("boom"))
    assert asyncio.run(record_command_incident(incident)) is False
    assert asyncio.run(record_command_incident(incident)) is False
    assert execute.await_count == 1
    command_incidents._state["disabled_until"] = 0.0


# --- opt-in notifications (V2, Coddy side) ---------------------------------
import discord
from core import command_incident_notifier as notifier


def _row(id_, user, message="Corrigimos o /eventos, pode tentar de novo!", **extra):
    row = dict(id=id_, version=0, invocation_id=1180000000000000000 + id_, guild_id=880000000000000001,
               discord_user_id=user, command_name="eventos", notification_message=message,
               notification_attempts=0)
    row.update(extra)
    return row


class FakeDb:
    def __init__(self, rows, claim=True):
        self.rows = rows
        self.claim = claim
        self.updates = []

    async def fetchall(self, query, params=()):
        return self.rows

    async def execute(self, query, params=()):
        self.updates.append((" ".join(query.split()), params))
        if "SET notification_status = 'SENDING'" in query:
            return 1 if self.claim else 0
        return 1


def _bot(user):
    return SimpleNamespace(get_guild=lambda _id: SimpleNamespace(name="BraFurries"),
                           get_user=lambda _id: user, fetch_user=AsyncMock(return_value=user))


def _run(monkeypatch, rows, user, claim=True):
    db = FakeDb(rows, claim)
    monkeypatch.setattr(database, "async_fetchall", db.fetchall)
    monkeypatch.setattr(database, "async_execute", db.execute)
    sent = asyncio.run(notifier.deliver_incident_notifications(_bot(user)))
    return sent, db


def test_one_dm_per_member_and_message_marks_every_incident_sent(monkeypatch):
    user = SimpleNamespace(send=AsyncMock())
    sent, db = _run(monkeypatch, [_row(1, 42), _row(2, 42), _row(3, 43, message="Outra mensagem")], user)
    assert sent == 2
    assert user.send.await_count == 2
    first_dm = user.send.await_args_list[0].args[0]
    assert first_dm.startswith("Mensagem da equipe de **BraFurries**")
    assert "Corrigimos o /eventos" in first_dm and "C-000001" in first_dm and "C-000002" in first_dm
    sent_updates = [params for query, params in db.updates if "SET notification_status = 'SENT'" in query]
    assert sent_updates == [(1, 2), (3,)]


def test_closed_dms_and_unknown_users_are_recorded_as_failures(monkeypatch):
    response = SimpleNamespace(status=403, reason="Forbidden")
    user = SimpleNamespace(send=AsyncMock(side_effect=discord.Forbidden(response, "Cannot send messages")))
    sent, db = _run(monkeypatch, [_row(1, 42)], user)
    assert sent == 0
    assert ("FAILED", "DM_CLOSED", 1) in [params for query, params in db.updates if "notification_error" in query]


def test_temporary_errors_retry_then_give_up(monkeypatch):
    response = SimpleNamespace(status=500, reason="err")
    user = SimpleNamespace(send=AsyncMock(side_effect=discord.HTTPException(response, "boom")))
    _, db = _run(monkeypatch, [_row(1, 42, notification_attempts=0)], user)
    assert ("PENDING", "DISCORD_RETRY", 1) in [p for q, p in db.updates if "notification_error" in q]
    _, db = _run(monkeypatch, [_row(1, 42, notification_attempts=2)], user)
    assert ("FAILED", "DISCORD_ERROR", 1) in [p for q, p in db.updates if "notification_error" in q]


def test_rows_claimed_elsewhere_are_not_sent_twice(monkeypatch):
    user = SimpleNamespace(send=AsyncMock())
    sent, _ = _run(monkeypatch, [_row(1, 42)], user, claim=False)
    assert sent == 0
    user.send.assert_not_awaited()
