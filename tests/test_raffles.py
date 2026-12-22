"""Raffles: Discord and database doubles only."""
import asyncio
import importlib
import json
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import discord
import pytest
from aiohttp.test_utils import make_mocked_request

with patch("mysql.connector.pooling.MySQLConnectionPool"):
    from core import raffles
    from core.economy_settings import EconomySettings
    from cogs.raffles import RafflesCog
    from message_services.bot_status_api import BotStatusApi

NOW = datetime(2026, 12, 22, tzinfo=timezone.utc)


def raffle(**overrides):
    return {
        "id": 5, "guild_id": 555, "channel_id": 777, "message_id": 888, "title": "Arte", "description": None,
        "prize": "Um headshot", "prize_coins": 0, "prize_role_id": None, "prize_role_seconds": None, "winner_count": 1,
        "entry_price": 0, "required_role_id": None, "min_level": None, "min_member_days": None,
        "ends_at": datetime(2026, 12, 24, 21), "status": "OPEN", "ended": 0, "entry_count": 3, "winners": [], **overrides,
    }


def member(*role_ids, days=100, uid=42):
    return SimpleNamespace(id=uid, roles=[SimpleNamespace(id=item) for item in role_ids],
                           joined_at=datetime.now(timezone.utc) - timedelta(days=days), bot=False)


class Cursor:
    def __init__(self, *rows):
        self.rows = list(rows)
        self.executed = []

    def execute(self, query, params=None):
        self.executed.append((" ".join(query.split()), params))

    def fetchone(self):
        return self.rows.pop(0)

    def ran(self, text):
        return [params for query, params in self.executed if text in query]


@contextmanager
def db(cursor, economy=EconomySettings(), account=None):
    @contextmanager
    def connection(*_):
        yield cursor

    # Other suites reload core.database: always patch the module an import finds now.
    with patch("mysql.connector.pooling.MySQLConnectionPool"):
        database = importlib.import_module("core.database")
    with patch.object(database, "pooled_connection", connection), \
            patch.object(database, "includeUser", return_value=7), \
            patch.object(database, "_ensure_economy_entry", return_value=account or {"id": 1, "bank_balance": 100}) as entry, \
            patch.object(raffles, "get_economy_settings", return_value=economy):
        yield entry


def test_entry_locks_the_raffle_before_charging_and_records_the_amount():
    cursor = Cursor(raffle(entry_price=30), None)
    with db(cursor) as account:
        assert raffles.enter_raffle(555, 5, member()) == {"joined": True, "price": 30}
    assert "FOR UPDATE" in cursor.executed[0][0] and cursor.executed[0][1] == (5, 555)
    assert account.call_args.kwargs == {"lock": True}
    assert cursor.ran("UPDATE user_economy") == [(70, 1)]
    assert cursor.ran("INSERT INTO guild_raffle_entries") == [(5, 7, 42, 30)]


def test_second_click_never_charges_again():
    cursor = Cursor(raffle(entry_price=30), {"paid_amount": 30})
    with db(cursor):
        assert raffles.enter_raffle(555, 5, member())["joined"] is False
    assert not cursor.ran("UPDATE user_economy") and not cursor.ran("INSERT")


@pytest.mark.parametrize("row", [None, raffle(status="DRAWN"), raffle(status="PUBLISHING"), raffle(ended=1)])
def test_closed_raffle_accepts_nobody_and_lets_nobody_leave(row):
    for action in (lambda: raffles.enter_raffle(555, 5, member()), lambda: raffles.leave_raffle(555, 5, 42)):
        cursor = Cursor(row)
        with db(cursor), pytest.raises(raffles.RaffleRefusal):
            action()
        assert len(cursor.executed) == 1


def test_refusals_explain_and_change_nothing():
    cases = [
        (Cursor(raffle(entry_price=300), None), EconomySettings(), "você tem"),
        (Cursor(raffle(entry_price=30), None), EconomySettings(enabled=False), "desativada"),
        (Cursor(raffle(min_level=10), None, {"current_level": 4}), EconomySettings(), "nível 10 (você está no 4)"),
        (Cursor(raffle(required_role_id=9), None), EconomySettings(), "<@&9>"),
    ]
    for cursor, economy, text in cases:
        with db(cursor, economy), pytest.raises(raffles.RaffleRefusal, match=None) as refusal:
            raffles.enter_raffle(555, 5, member(1))
        assert text in str(refusal.value)
        assert not cursor.ran("UPDATE user_economy") and not cursor.ran("INSERT")


def test_requirements_use_role_level_and_days_in_the_guild():
    rules = raffle(required_role_id=9, min_level=5, min_member_days=30)
    assert raffles.missing_requirements(rules, member(9, days=30), 5) == []
    assert len(raffles.missing_requirements(rules, member(days=29), 4)) == 3


def test_leaving_returns_exactly_what_was_paid():
    cursor = Cursor(raffle(entry_price=99), {"user_id": 7, "paid_amount": 30})
    with db(cursor):
        assert raffles.leave_raffle(555, 5, 42) == 30
    assert cursor.ran("UPDATE user_economy") == [(30, 1)]
    assert cursor.ran("DELETE FROM guild_raffle_entries") == [(5, 7)]
    with db(Cursor(raffle(), None)):
        assert raffles.leave_raffle(555, 5, 42) is None


def fields(row):
    async def render():
        return raffles.render_raffle(row)

    with patch.object(raffles, "get_economy_settings", return_value=EconomySettings()):
        embed, view = asyncio.run(render())
    return {field.name: field.value for field in embed.fields}, view.children[0]


def test_message_follows_the_state_of_the_raffle():
    shown, button = fields(raffle(entry_price=30, prize_coins=50, prize_role_id=8, prize_role_seconds=604800, min_level=3))
    assert "<@&8> por 7 dias" in shown["Prêmio"] and "**50**" in shown["Prêmio"]
    assert "**30**" in shown["Entrada"] and shown["Requisitos"] == "Nível 3"
    assert button.custom_id == "raffle:join:5" and not button.disabled
    shown, button = fields(raffle(status="DRAWN", winners=[42]))
    assert shown["Vencedor"] == "<@42>" and button.disabled
    shown, button = fields(raffle(status="CANCELLED"))
    assert "devolvidas" in shown["Sorteio cancelado"] and button.disabled


def guild(channel_perms=None, actor=True):
    permissions = channel_perms or SimpleNamespace(view_channel=True, send_messages=True, embed_links=True)
    partial = SimpleNamespace(edit=AsyncMock())
    channel = SimpleNamespace(
        id=777, type=discord.ChannelType.text, permissions_for=lambda _: permissions,
        send=AsyncMock(return_value=SimpleNamespace(id=999)), get_partial_message=lambda _: partial)
    return SimpleNamespace(
        id=555, me=SimpleNamespace(id=1), owner_id=42, get_channel=lambda cid: channel if cid == 777 else None,
        get_member=lambda uid: SimpleNamespace(id=uid, bot=False, guild_permissions=SimpleNamespace(manage_guild=True))
        if actor and uid == 42 else None,
        fetch_member=AsyncMock(side_effect=discord.NotFound(Mock(status=404, reason="x"), "x")),
    ), channel, partial


def run(coroutine, row):
    with patch.object(raffles, "get_raffle", return_value=row), \
            patch.object(raffles, "get_economy_settings", return_value=EconomySettings()):
        return asyncio.run(coroutine)


def test_publishing_requires_permissions_and_the_right_state():
    place, channel, _ = guild()
    assert run(raffles.publish_raffle(place, 42, 5), raffle(status="PUBLISHING")) == {"messageId": "999"}
    assert channel.send.await_args.kwargs["allowed_mentions"].roles is False
    with pytest.raises(ValueError):
        run(raffles.publish_raffle(place, 42, 5), raffle())
    place, channel, _ = guild(SimpleNamespace(view_channel=True, send_messages=False, embed_links=True))
    with pytest.raises(PermissionError, match="bot_cannot_send"):
        run(raffles.publish_raffle(place, 42, 5), raffle(status="PUBLISHING"))
    channel.send.assert_not_awaited()


def test_announcement_only_notifies_the_winners_even_if_the_message_was_deleted():
    place, channel, partial = guild()
    partial.edit.side_effect = discord.NotFound(Mock(status=404, reason="x"), "x")
    run(raffles.announce_raffle(place, 5, {"winners": ["42", "43"], "redraw": False}),
        raffle(status="DRAWN", title="@everyone"))
    sent = channel.send.await_args
    assert "<@42> <@43>" in sent.args[0]
    mentions = sent.kwargs["allowed_mentions"]
    assert mentions.everyone is False and [item.id for item in mentions.users] == [42, 43]
    for bad in (None, {}, {"winners": [42]}, {"winners": ["1"] * 21}):
        with pytest.raises(ValueError):
            run(raffles.announce_raffle(place, 5, bad), raffle(status="DRAWN"))


def test_people_who_left_are_not_present():
    place, *_ = guild()
    assert asyncio.run(raffles.present_members(place, {"users": ["42", "43"]})) == {"present": ["42"]}


def call(effect, payload, bot_guild, token="internal", row=None):
    bot = SimpleNamespace(is_ready=lambda: True, get_guild=lambda gid: bot_guild if gid == 555 else None)
    api = BotStatusApi(bot, "127.0.0.1", 8080, token=token, initialized_getter=lambda: True)
    request = make_mocked_request("POST", "/x", match_info={"guild_id": "555", "raffle_id": "5", "effect": effect})
    request.json = AsyncMock(return_value=payload)
    response = run(api._handle_raffle_effect(request), row or raffle(status="DRAWN"))
    return response.status, json.loads(response.text)


def test_endpoint_separates_refusal_from_unknown_outcome():
    place, channel, _ = guild()
    assert call("announce", {"winners": ["42"]}, place)[0] == 200
    assert call("announce", {"winners": ["42"]}, place, token=None)[0] == 503
    channel.send.side_effect = discord.Forbidden(Mock(status=403, reason="x"), "x")
    assert call("announce", {"winners": ["42"]}, place) == (403, {"error": "bot_cannot_send"})
    channel.send.side_effect = asyncio.TimeoutError()
    assert call("announce", {"winners": ["42"]}, place) == (503, {"error": "discord_uncertain"})


def click(custom_id, **patches):
    interaction = Mock()
    interaction.type = discord.InteractionType.component
    interaction.data = {"custom_id": custom_id}
    interaction.guild = SimpleNamespace(id=555)
    interaction.user = Mock(spec=discord.Member)
    interaction.user.id = 42
    interaction.response.defer = AsyncMock()
    interaction.followup.send = AsyncMock()

    async def go():
        cog = RafflesCog(Mock())
        cog._schedule_refresh = Mock()
        with patch.multiple("cogs.raffles", get_economy_settings=lambda _: EconomySettings(), **patches):
            await cog.on_interaction(interaction)
        return cog

    return interaction, asyncio.run(go())


def test_button_answers_only_the_person_and_refreshes_the_count():
    interaction, cog = click("raffle:join:5", enter_raffle=Mock(return_value={"joined": True, "price": 30}))
    text, kwargs = interaction.followup.send.await_args.args[0], interaction.followup.send.await_args.kwargs
    assert "**30**" in text and kwargs["ephemeral"] is True
    assert kwargs["view"].children[0].custom_id == "raffle:leave:5"
    cog._schedule_refresh.assert_called_once()

    interaction, cog = click("raffle:join:5", enter_raffle=Mock(side_effect=raffles.RaffleRefusal("motivo")))
    assert interaction.followup.send.await_args.args[0] == "motivo"
    cog._schedule_refresh.assert_not_called()

    interaction, _ = click("raffle:leave:5", leave_raffle=Mock(return_value=30))
    assert "voltaram" in interaction.followup.send.await_args.args[0]

    interaction, _ = click("form_flow:5")
    interaction.response.defer.assert_not_awaited()
