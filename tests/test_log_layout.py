import asyncio
import importlib
import sys
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import discord
import pytest

from core.log_layout import DIVIDER, LogLayout, user_label, user_log, write_log


def person(ident=5, name="titioderg", display="Titio"):
    return SimpleNamespace(id=ident, name=name, display_name=display, bot=False, mention=f"<@{ident}>",
                           display_avatar=SimpleNamespace(url="https://cdn.example/a.png"))


def authors(entries):
    log = user_log("Teste", discord.Color.red(), person())
    log.add_authors(entries)
    return dict(log.blocks).get("Feito por")


def test_header_has_name_and_username_once():
    assert user_label(person()) == "Titio (titioderg)"
    assert user_label(person(display="titioderg")) == "titioderg"
    assert user_label(discord.Object(id=9)) == "Usuário 9"
    log = user_log("Teste", discord.Color.red(), discord.Object(id=9))
    assert log.to_embed().author.name == "Usuário 9" and log.avatar_url is None


def test_authors_only_when_someone_else_took_part():
    assert authors({}) is None
    assert authors({5: ["motivo"]}) is None
    assert authors({77: []}) == "<@77>"
    assert authors({77: ["Autorole"], 5: []}) == "<@77>: Autorole\nA própria pessoa"


def test_line_splits_what_happened_from_the_details():
    log = user_log("Mensagem editada", discord.Color.gold(), person())
    log.top.append("Canal: <#3>")
    log.add_block("Antes", "a")
    log.add_block("Depois", "b")
    embed = log.to_embed()
    assert embed.author.name == "Titio (titioderg)" and embed.author.icon_url and embed.author.url is None
    assert embed.description == f"Canal: <#3>\n{DIVIDER}"
    assert [(item.name, item.value) for item in embed.fields] == [("Antes", "a"), ("Depois", "b\n-# <@5>")]
    assert embed.footer.text == "ID: 5"


def test_member_line_follows_the_list_when_there_are_no_details():
    log = user_log("Teste", discord.Color.red(), person())
    log.body = "lista"
    assert log.to_embed().description == f"{DIVIDER}\nlista\n-# <@5>"
    call = LogLayout("Call (Geral)", discord.Color.blurple(), body="x" * 9000).to_embed()
    assert len(call.description) <= 4096 and call.author.name is None and call.footer.text is None


def test_long_code_does_not_swallow_the_member_line():
    log = user_log("Teste", discord.Color.red(), person())
    log.add_block("Depois", "```" + "x" * 5000 + "```")
    [item] = log.to_embed().fields
    assert len(item.value) <= 1024 and item.value.endswith("…\n```\n-# <@5>")


def test_send_and_edit():
    partial = SimpleNamespace(edit=AsyncMock())
    channel = SimpleNamespace(send=AsyncMock(return_value=SimpleNamespace(id=900)),
                              get_partial_message=Mock(return_value=partial))
    log = LogLayout("Call (Geral)", discord.Color.blurple(), body="**Titio** (<@5>)")
    assert asyncio.run(write_log(channel, [log])) == 900
    assert channel.send.await_args.kwargs["allowed_mentions"].users is False
    assert asyncio.run(write_log(channel, [log], 900)) == 900
    channel.get_partial_message.assert_called_once_with(900)
    assert len(partial.edit.await_args.kwargs["embeds"]) == 1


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
    top = {"profile": [], "edit": ["<#3> > [Mensagem editada](https://discord.com/x)"],
           "delete": ["<#3>"], "delete_with_previous": ["<#3> > [Mensagem anterior](https://discord.com/x)"]}.get(kind, [])
    assert log.top == top and log.label == "Titio (titioderg)"
    assert "Membro" not in str(log.to_embed().to_dict())
    expected = {"warn": "<@77>", "ban": "<@77>", "mute": "<@77>", "mute_unknown": "Desconhecido"}.get(kind)
    assert dict(log.blocks).get("Feito por") == expected
    assert abs(discord.utils.utcnow() - log.created_at) < timedelta(minutes=1)
