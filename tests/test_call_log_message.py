import asyncio
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import discord

import cogs.records as record_module


def failure(kind, status):
    return kind(SimpleNamespace(status=status, reason="x"), "x")


def refresh(monkeypatch, message_id, *results):
    cog = record_module.RecordsCog.__new__(record_module.RecordsCog)
    cog.call_logs = {7: {5: [(datetime(2026, 1, 1, 10), None)]}}
    cog.call_log_messages = {7: message_id} if message_id else {}
    cog._call_log_destination = AsyncMock(return_value=SimpleNamespace(id=30))
    cog._persist_call_log_state = Mock()
    write = AsyncMock(side_effect=results)
    monkeypatch.setattr(record_module, "write_log", write)
    guild = SimpleNamespace(id=1, get_channel=lambda _ident: None,
                            get_member=lambda _ident: SimpleNamespace(display_name="Titio", mention="<@5>"))
    asyncio.run(cog._refresh_call_log(guild, 7))
    cog._persist_call_log_state.assert_called_once_with(1, 7)
    return cog.call_log_messages, write


def test_first_refresh_sends_and_the_next_ones_edit(monkeypatch):
    messages, write = refresh(monkeypatch, None, 900)
    assert messages == {7: 900} and write.await_args.args[2] is None
    [log] = write.await_args.args[1]
    assert log.title == "Call (Canal 7)" and log.blocks == ["**Titio** (<@5>)\nPeríodos: 10:00 - agora"]
    messages, write = refresh(monkeypatch, 900, 900)
    assert messages == {7: 900} and write.await_args.args[2] == 900


def test_deleted_message_is_replaced(monkeypatch):
    messages, write = refresh(monkeypatch, 900, failure(discord.NotFound, 404), 901)
    assert messages == {7: 901} and write.await_count == 2


def test_temporary_failure_keeps_the_message(monkeypatch):
    messages, _ = refresh(monkeypatch, 900, failure(discord.HTTPException, 503))
    assert messages == {7: 900}


def test_refused_message_is_forgotten(monkeypatch):
    messages, _ = refresh(monkeypatch, 900, failure(discord.HTTPException, 400))
    assert messages == {}
