import asyncio
import importlib
import sys
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import discord
import pytest

from core.log_layout import IS_COMPONENTS_V2, LogLayout, user_label, user_log, write_log


def person(ident=5, name="titioderg", display="Titio"):
    return SimpleNamespace(id=ident, name=name, display_name=display, bot=False, mention=f"<@{ident}>",
                           display_avatar=SimpleNamespace(url="https://cdn.example/a.png"))


def destination(*results):
    request = AsyncMock(side_effect=results or None, return_value={"id": "900"})
    return SimpleNamespace(id=30, _state=SimpleNamespace(http=SimpleNamespace(request=request))), request


def authors(entries):
    log = user_log("Teste", discord.Color.red(), person())
    log.add_authors(entries)
    return log.blocks[0].removeprefix("**Feito por**\n") if log.blocks else None


def test_header_has_name_and_username_once():
    assert user_label(person()) == "Titio (titioderg)"
    assert user_label(person(display="titioderg")) == "titioderg"
    assert user_label(discord.Object(id=9)) == "Usuário 9"
    log = user_log("Teste", discord.Color.red(), discord.Object(id=9))
    assert log.header == "**Usuário 9**\n### Teste" and log.avatar_url is None


def test_authors_only_when_someone_else_took_part():
    assert authors({}) is None
    assert authors({5: ["motivo"]}) is None
    assert authors({77: []}) == "<@77>"
    assert authors({77: ["Autorole"], 5: []}) == "<@77>: Autorole\nA própria pessoa"


def test_line_splits_what_happened_from_the_details():
    log = user_log("Mensagem editada", discord.Color.gold(), person())
    log.top.append("Canal: <#3>")
    log.add_block("Antes", "a")
    box = log.to_component()
    assert [part["type"] for part in box["components"]] == [9, 14, 10, 10]
    assert box["components"][0]["components"][0]["content"].endswith("### Mensagem editada\nCanal: <#3>")
    assert box["components"][0]["accessory"]["media"]["url"] == "https://cdn.example/a.png"
    assert box["components"][-1]["content"].startswith("-# <@5> • ID: 5 • <t:")


def test_text_never_passes_the_limit_and_keeps_the_footer():
    log = user_log("Teste", discord.Color.red(), person())
    for _ in range(6):
        log.add_block("Campo", "x" * 5000)
    assert sum(map(len, log.texts())) <= 4000 and "ID: 5" in log.texts()[-1]


def test_send_and_edit_never_notify_anyone():
    channel, request = destination()
    log = LogLayout("Call (Geral)", discord.Color.blurple(), blocks=["**Titio** (<@5>)"])
    assert asyncio.run(write_log(channel, [log])) == 900
    asyncio.run(write_log(channel, [log], 900))
    (sent, edited) = request.await_args_list
    assert sent.args[0].method == "POST" and edited.args[0].url.endswith("/channels/30/messages/900")
    for call in (sent, edited):
        assert call.kwargs["json"]["flags"] == IS_COMPONENTS_V2
        assert call.kwargs["json"]["allowed_mentions"] == {"parse": []}
    assert "embeds" not in sent.kwargs["json"] and edited.kwargs["json"]["embeds"] == []


def test_refused_layout_falls_back_to_an_embed():
    refused = discord.HTTPException(SimpleNamespace(status=400, reason="Bad Request"), "invalid")
    channel, request = destination(refused, {"id": "901"})
    log = user_log("Mensagem editada", discord.Color.gold(), person())
    log.add_block("Antes", "a")
    assert asyncio.run(write_log(channel, [log])) == 901
    payload = request.await_args.kwargs["json"]
    assert "flags" not in payload and "**Antes**" in payload["embeds"][0]["description"]


def test_other_failures_are_not_hidden():
    denied = discord.Forbidden(SimpleNamespace(status=403, reason="Forbidden"), "no")
    channel, request = destination(denied)
    with pytest.raises(discord.Forbidden):
        asyncio.run(write_log(channel, [user_log("Teste", discord.Color.red(), person())]))
    assert request.await_count == 1


def load_events():
    database = SimpleNamespace(getLogConfig=Mock(return_value={"enabled": 1, "log_channel": 30}), getStaffRoles=Mock())
    with patch.dict(sys.modules, {"core.database": database}):
        sys.modules.pop("core.discord_events", None)
        module = importlib.import_module("core.discord_events")
    sys.modules.pop("core.discord_events", None)
    return module


async def no_audit(**_kwargs):
    for entry in ():
        yield entry


@pytest.mark.parametrize("kind", ["profile", "warn", "ban", "mute", "mute_unknown", "edit", "delete", "delete_with_previous"])
def test_every_user_log_shares_the_layout(kind):
    events = load_events()
    channel = Mock(spec=discord.TextChannel)
    write = AsyncMock()
    guild = SimpleNamespace(id=1, fetch_channel=AsyncMock(return_value=channel), audit_logs=no_audit)
    member, moderator = person(), person(77, "mod", "Mod")
    place = SimpleNamespace(id=3, mention="<#3>")

    def message(content):
        return SimpleNamespace(id=1, guild=guild, author=member, channel=place, content=content, attachments=[],
                               embeds=[], edited_at=content, jump_url="https://discord.com/x")

    until = events.now() + timedelta(hours=1)
    calls = {
        "profile": lambda: events.logProfileChange(None, guild, member, {"Apelido": ("a", "b")}),
        "warn": lambda: events.logWarn(guild, member, moderator, "spam", 1),
        "ban": lambda: events.logBan(guild, member, moderator, reason="spam", valid_until=None, can_appeal=True),
        "mute": lambda: events.logMute(guild, member, until, events.now(), moderator=moderator, reason="spam"),
        "mute_unknown": lambda: events.logMute(guild, member, until, events.now()),
        "edit": lambda: events.logMessageEdit(message("a"), message("b")),
        "delete": lambda: events.logMessageDelete(message("a")),
    }
    previous = AsyncMock(return_value=message("antes") if kind == "delete_with_previous" else None)
    calls["delete_with_previous"] = calls["delete"]
    with patch.object(events, "write_log", write), patch.object(events, "_get_previous_message", previous):
        asyncio.run(calls[kind]())
    [log] = write.await_args.args[1]
    top = {"profile": [], "edit": ["<#3> > [Ver mensagem](https://discord.com/x)"],
           "delete": ["<#3>"], "delete_with_previous": ["<#3> > [Mensagem anterior](https://discord.com/x)"]}.get(kind, [])
    assert log.top == top and log.label == "Titio (titioderg)"
    assert log.footer.startswith("-# <@5> • ID: 5 • ")
    expected = {"warn": "<@77>", "ban": "<@77>", "mute": "<@77>", "mute_unknown": "Desconhecido"}.get(kind)
    assert (f"**Feito por**\n{expected}" in log.blocks) is (expected is not None)
    assert abs(discord.utils.utcnow() - log.created_at) < timedelta(minutes=1)
