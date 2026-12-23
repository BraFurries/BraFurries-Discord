import asyncio
import importlib
import sys
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import discord
import pytest

from core.user_log_embed import add_authors, user_label, user_log


def person(ident=5, name="titioderg", display="Titio"):
    return SimpleNamespace(id=ident, name=name, display_name=display, bot=False, mention=f"<@{ident}>",
                           display_avatar=SimpleNamespace(url="https://cdn.example/a.png"))


def fields(embed):
    return {item.name: item.value for item in embed.fields}


def authors(entries):
    embed = user_log("Teste", discord.Color.red(), person())
    add_authors(embed, 5, entries)
    return fields(embed).get("Feito por")


def test_header_has_name_and_username_once():
    assert user_label(person()) == "Titio (titioderg)"
    assert user_label(person(display="titioderg")) == "titioderg"
    assert user_label(discord.Object(id=9)) == "Usuário 9"
    embed = user_log("Teste", discord.Color.red(), discord.Object(id=9))
    assert embed.author.name == "Usuário 9" and embed.footer.text == "ID: 9"


def test_authors_only_when_someone_else_took_part():
    assert authors({}) is None
    assert authors({5: ["motivo"]}) is None
    assert authors({77: []}) == "<@77>"
    assert authors({77: ["Autorole"], 5: []}) == "<@77>: Autorole\nA própria pessoa"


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


@pytest.mark.parametrize("kind", ["profile", "warn", "ban", "mute", "mute_unknown", "edit", "delete"])
def test_every_user_log_shares_the_layout_and_the_right_time(kind):
    events = load_events()
    channel = Mock(spec=discord.TextChannel)
    channel.send = AsyncMock()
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
    asyncio.run(calls[kind]())
    embed = channel.send.await_args.kwargs["embed"]
    assert embed.author.name == "Titio (titioderg)" and embed.footer.text == "ID: 5"
    assert "Membro" not in fields(embed)
    expected = {"warn": "<@77>", "ban": "<@77>", "mute": "<@77>", "mute_unknown": "Desconhecido"}.get(kind)
    assert fields(embed).get("Feito por") == expected
    assert abs(discord.utils.utcnow() - embed.timestamp) < timedelta(minutes=1)
