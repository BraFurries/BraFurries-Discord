"""Portaria form follows its ticket and the applicant; no Discord or real DB."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import discord
import pytest

from cogs import portaria as cog
from core import portaria_clarification as tickets
from core import portaria_departure as departure
from core import portaria_views as views

GUILD, USER, FORM, CHANNEL, BOT = 222, 777, 7, 555, 1
OPEN = {"id": 42, "submission_id": FORM, "status": "OPEN", "discord_channel_id": CHANNEL,
        "applicant_discord_user_id": USER, "requested_by_discord_user_id": 9, "closed_by_discord_user_id": None}
CLOSED = {**OPEN, "status": "CLOSED", "closed_by_discord_user_id": 8}
PENDING = {"id": FORM, "flow_id": 3, "user_id": USER, "guild_id": GUILD, "channel_id": 99, "message_id": 44}


def not_found():
    return discord.NotFound(Mock(status=404, reason="Not Found"), "gone")


def view(state):
    async def make():
        return views.PortariaDecisionView(FORM, guild_id=GUILD, state=state)
    return asyncio.run(make())


def card(state):
    """A Discord message currently showing the given state."""
    embed = discord.Embed(title="Registro da portaria")
    embed.add_field(name="Nome", value="Fox")
    text = views._clarification_text(state[1])
    if text:
        embed.add_field(name="Esclarecimento", value=text, inline=False)
    return SimpleNamespace(
        id=44, embeds=[embed], edit=AsyncMock(), delete=AsyncMock(), channel=SimpleNamespace(id=99),
        components=[SimpleNamespace(children=list(view(state).children))])


def world(message, *, channels=None, member=True):
    form_channel = SimpleNamespace(id=99, fetch_message=AsyncMock(return_value=message))
    known = {99: form_channel, **(channels or {})}
    guild = SimpleNamespace(
        id=GUILD, get_channel=known.get, fetch_channel=AsyncMock(side_effect=not_found()),
        get_member=lambda _: object() if member else None, fetch_member=AsyncMock(side_effect=not_found()))
    bot = SimpleNamespace(user=SimpleNamespace(id=BOT, mention="<@1>"), add_view=Mock(), get_guild=lambda _: guild)
    return bot, guild


def ticket_channel():
    applicant, staff = discord.Object(USER), discord.Object(9)
    return SimpleNamespace(id=CHANNEL, overwrites={applicant: "a", staff: "b"}, edit=AsyncMock(), send=AsyncMock())


def test_open_ticket_locks_the_decision_and_offers_the_ticket():
    buttons = view((True, OPEN))
    assert [(b.label, b.disabled) for b in buttons.children] == [
        ("Aprovar", True), ("Reprovar", True), ("Abrir esclarecimento", False), ("Encerrar esclarecimento", False)]
    assert buttons.children[2].url == f"https://discord.com/channels/{GUILD}/{CHANNEL}"
    assert buttons.is_persistent()
    # Turning the feature off in the site must not hide a ticket that is still open.
    assert len(view((False, OPEN)).children) == 4


@pytest.mark.parametrize("ticket", [None, CLOSED, {**OPEN, "status": "FAILED"},
                                    {**OPEN, "status": "REQUESTED", "discord_channel_id": None}])
def test_without_an_open_ticket_the_form_can_be_decided(ticket):
    assert [(b.label, b.disabled) for b in view((True, ticket)).children] == [
        ("Aprovar", False), ("Reprovar", False), ("Solicitar esclarecimentos", False)]


@pytest.mark.parametrize("before,after,labels,text", [
    (None, OPEN, 4, "Em andamento, aberto por <@9>"),
    (OPEN, CLOSED, 3, "Encerrado por <@8>"),
])
def test_card_follows_the_ticket_and_keeps_the_answers(monkeypatch, before, after, labels, text):
    message = card((True, before))
    bot, guild = world(message)
    monkeypatch.setattr(views, "get_form_submission", lambda _: {**PENDING, "status": "pending"})
    monkeypatch.setattr(views, "ticket_settings", lambda _: {"clarification_tickets_enabled": 1})
    monkeypatch.setattr(views, "form_ticket", lambda *_: after)
    asyncio.run(views.refresh_card(bot, guild, FORM))
    edit = message.edit.await_args.kwargs
    assert len(edit["view"].children) == labels
    assert [(f.name, f.value) for f in edit["embeds"][0].fields] == [("Nome", "Fox"), ("Esclarecimento", text)]
    bot.add_view.assert_called_once_with(edit["view"], message_id=44)


def test_card_already_up_to_date_is_not_edited():
    message = card((True, OPEN))
    bot, _ = world(message)

    async def update():
        return await views._update_card(bot, message, FORM, GUILD, (True, OPEN))
    assert asyncio.run(update()) is None
    message.edit.assert_not_awaited()


def patch_departure(monkeypatch, ticket, *, forms=(PENDING,), claimed=True):
    log = []
    monkeypatch.setattr(departure, "list_pending_forms", lambda *_: list(forms))
    monkeypatch.setattr(departure, "release_unopened_ticket", lambda *args: log.append(("release", *args)))
    monkeypatch.setattr(departure, "form_ticket", lambda *_: ticket)
    monkeypatch.setattr(departure, "record_form_decision", lambda *args: log.append(("decision", *args)))
    monkeypatch.setattr(tickets, "claim_automatic_close",
                        lambda *args: log.append(("claim", args[0])) or claimed)
    monkeypatch.setattr(tickets, "mark_closed", lambda *args: log.append(("closed", args[0])) or True)
    monkeypatch.setattr(views, "get_form_flow", lambda *_: {})
    return log


def test_departure_closes_the_ticket_first_then_rejects_as_the_coddy(monkeypatch):
    log = patch_departure(monkeypatch, OPEN)
    message, channel = card((True, OPEN)), ticket_channel()
    bot, guild = world(message, channels={CHANNEL: channel}, member=False)
    assert asyncio.run(departure.reject_departed_applicant(bot, guild, USER)) == 1
    assert log == [("release", GUILD, USER), ("claim", 42), ("closed", 42), ("decision", FORM, "rejected", BOT)]
    assert [target.id for target in channel.edit.await_args.kwargs["overwrites"]] == [9]
    assert "reprovada automaticamente" in channel.send.await_args.args[0]
    edit = message.edit.await_args.kwargs
    assert edit["view"] is None
    fields = {f.name: f.value for f in edit["embeds"][0].fields}
    assert fields["Rejeitado por"] == "<@1>" and fields["Motivo da reprovação"] == departure.LEFT_REASON


def test_departure_without_ticket_moves_to_the_rejected_channel(monkeypatch):
    patch_departure(monkeypatch, None)

    class TextChannel(SimpleNamespace):
        pass
    monkeypatch.setattr(views.discord, "TextChannel", TextChannel)
    monkeypatch.setattr(views, "get_form_flow", lambda *_: {"rejected_target_channel_id": 88})
    rejected = TextChannel(id=88, send=AsyncMock())
    message = card((True, None))
    bot, guild = world(message, channels={88: rejected}, member=False)
    asyncio.run(departure.reject_departed_applicant(bot, guild, USER))
    rejected.send.assert_awaited_once()
    message.delete.assert_awaited_once()

    # The rejected channel refuses: the form at least stops looking pending.
    rejected.send = AsyncMock(side_effect=discord.Forbidden(Mock(status=403, reason="no"), "no"))
    asyncio.run(departure.reject_departed_applicant(bot, guild, USER))
    assert message.edit.await_args.kwargs["view"] is None


def test_departure_waits_when_the_ticket_is_busy_and_respects_a_staff_decision(monkeypatch):
    log = patch_departure(monkeypatch, {**OPEN, "status": "OPENING"}, claimed=False)
    bot, guild = world(card((True, None)), channels={CHANNEL: ticket_channel()}, member=False)
    assert asyncio.run(departure.reject_departed_applicant(bot, guild, USER)) == 0
    assert not [entry for entry in log if entry[0] == "decision"]

    patch_departure(monkeypatch, None)
    monkeypatch.setattr(departure, "record_form_decision", Mock(side_effect=ValueError("já analisado")))
    message = card((True, None))
    bot, guild = world(message, member=False)
    assert asyncio.run(departure.reject_departed_applicant(bot, guild, USER)) == 0
    message.edit.assert_not_awaited()


def test_deleted_ticket_channel_releases_the_form(monkeypatch):
    log, refreshed = [], []
    bot, guild = world(card((True, OPEN)))
    monkeypatch.setattr(tickets, "ticket_by_channel", lambda *_: OPEN)
    monkeypatch.setattr(tickets, "claim_automatic_close", lambda *args: log.append(args[3]) or True)
    monkeypatch.setattr(tickets, "mark_closed", lambda *args: log.append("closed") or True)
    monkeypatch.setattr(tickets, "_refresh_cards", AsyncMock(side_effect=lambda *args: refreshed.append(args[2])))
    asyncio.run(tickets.handle_deleted_channel(bot, guild, CHANNEL))
    assert log == [tickets.CHANNEL_DELETED_REASON, "closed"] and refreshed == [USER]

    # An unavailable Discord is not a deleted channel.
    log.clear()
    guild.fetch_channel = AsyncMock(side_effect=discord.Forbidden(Mock(status=403, reason="no"), "no"))
    with pytest.raises(discord.Forbidden):
        asyncio.run(tickets.handle_deleted_channel(bot, guild, CHANNEL))
    assert log == []


def test_periodic_check_rejects_whoever_left_while_the_coddy_was_offline(monkeypatch):
    left = AsyncMock(return_value=1)
    monkeypatch.setattr(departure, "reject_departed_applicant", left)
    monkeypatch.setattr(views, "list_pending_portaria_submissions", lambda: [PENDING])
    bot, guild = world(card((True, None)), member=False)
    asyncio.run(views.sync_pending_portaria_clarification_buttons(bot))
    left.assert_awaited_once_with(bot, guild, USER)

    # Discord failing to answer never counts as having left.
    left.reset_mock()
    guild.fetch_member = AsyncMock(side_effect=discord.HTTPException(Mock(status=500, reason="x"), "x"))
    asyncio.run(views.sync_pending_portaria_clarification_buttons(bot))
    left.assert_not_awaited()


def test_staff_closes_the_ticket_from_the_form(monkeypatch):
    calls = []
    channel = ticket_channel()
    bot, guild = world(card((True, OPEN)), channels={CHANNEL: channel})
    monkeypatch.setattr(tickets, "_is_staff", lambda _: True)
    monkeypatch.setattr(tickets, "get_ticket", lambda *_: OPEN)
    monkeypatch.setattr(tickets, "claim_close", lambda *_: True)
    monkeypatch.setattr(tickets, "mark_closed", lambda *_: calls.append("closed") or True)
    monkeypatch.setattr(tickets, "_refresh_cards", AsyncMock(side_effect=lambda *_: calls.append("card")))

    async def submit(from_card):
        modal = tickets.PortariaClarificationCloseModal(42, from_card=from_card)
        modal.reason._value = "Tudo esclarecido"
        await modal.on_submit(SimpleNamespace(
            guild=guild, client=bot, channel=SimpleNamespace(id=99), user=SimpleNamespace(id=9, mention="<@9>"),
            response=SimpleNamespace(defer=AsyncMock()), followup=SimpleNamespace(send=AsyncMock())))
    asyncio.run(submit(False))
    assert calls == []  # A ticket button only works inside its own channel.
    asyncio.run(submit(True))
    assert calls == ["closed", "card"]
    channel.edit.assert_awaited_once()


def test_events_never_break_the_gateway(monkeypatch):
    left = AsyncMock(side_effect=RuntimeError("banco fora"))
    monkeypatch.setattr(cog, "reject_departed_applicant", left)
    instance = cog.PortariaCog(SimpleNamespace(user=SimpleNamespace(id=BOT)))
    guild = SimpleNamespace(id=GUILD)
    asyncio.run(instance.on_member_remove(SimpleNamespace(bot=False, id=USER, guild=guild)))
    asyncio.run(instance.on_member_remove(SimpleNamespace(bot=True, id=5, guild=guild)))
    left.assert_awaited_once()
