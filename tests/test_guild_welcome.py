import asyncio
from types import SimpleNamespace

import discord

from core import guild_welcome


def setup_function():
    guild_welcome.reset()


class Person:
    def __init__(self, id_, name="Ana", fail=None, bot=False):
        self.id, self.display_name, self.bot, self.fail, self.sent = id_, name, bot, fail, []

    async def send(self, embed=None):
        if self.fail:
            raise self.fail
        self.sent.append(embed)


def _forbidden():
    return discord.Forbidden(SimpleNamespace(status=403, reason="Forbidden"), "Cannot send messages to this user")


def _guild(entries=(), owner=None, audit_error=None):
    async def audit_logs(limit, action):
        if audit_error:
            raise audit_error
        assert action == discord.AuditLogAction.bot_add
        for entry in entries:
            yield entry

    return SimpleNamespace(id=555, name="Toca dos Lobos", owner=owner, owner_id=getattr(owner, "id", None),
                           audit_logs=audit_logs)


BOT = SimpleNamespace(user=SimpleNamespace(id=1))


def test_panel_link_goes_straight_to_the_server_when_the_community_is_known():
    assert guild_welcome.panel_url(7, 555) == "https://coddy.brafurries.com.br/servidores/7/555"
    assert guild_welcome.panel_url(None, 555) == "https://coddy.brafurries.com.br/servidores"


def test_message_introduces_the_site_and_the_first_steps():
    embed = guild_welcome.build_welcome("Toca", "Ana", "https://coddy.brafurries.com.br/servidores/7/555")
    text = embed.title + embed.description + "".join(f.name + f.value for f in embed.fields)
    assert "Oi, Ana!" in text and "/servidores/7/555" in text
    for step in ("Administrador", "cargos da equipe", "logs", "Portaria", "/termos", "/privacidade"):
        assert step in text


def test_dm_goes_to_whoever_added_the_bot():
    adder, owner = Person(10, "Ana"), Person(20, "Dono")
    entry = SimpleNamespace(target=SimpleNamespace(id=1), user=adder)
    guild = _guild([entry], owner=owner)
    assert asyncio.run(guild_welcome.send_welcome(BOT, guild, 7, now=0)) is True
    assert len(adder.sent) == 1 and owner.sent == []
    assert "/servidores/7/555" in adder.sent[0].description


def test_falls_back_to_owner_when_dm_is_closed_or_audit_log_is_hidden():
    adder, owner = Person(10, fail=_forbidden()), Person(20, "Dono")
    entry = SimpleNamespace(target=SimpleNamespace(id=1), user=adder)
    assert asyncio.run(guild_welcome.send_welcome(BOT, _guild([entry], owner=owner), now=0)) is True
    assert len(owner.sent) == 1

    guild_welcome.reset()
    owner2 = Person(30, "Dona")
    assert asyncio.run(guild_welcome.send_welcome(BOT, _guild(owner=owner2, audit_error=_forbidden()), now=0)) is True
    assert len(owner2.sent) == 1


def test_no_repeat_for_a_quick_remove_and_re_add():
    owner = Person(20)
    guild = _guild(owner=owner)
    assert asyncio.run(guild_welcome.send_welcome(BOT, guild, now=0)) is True
    assert asyncio.run(guild_welcome.send_welcome(BOT, guild, now=60)) is False
    assert asyncio.run(guild_welcome.send_welcome(BOT, guild, now=25 * 3600)) is True
    assert len(owner.sent) == 2


def test_everyone_closed_is_logged_not_raised():
    owner = Person(20, fail=_forbidden())
    assert asyncio.run(guild_welcome.send_welcome(BOT, _guild(owner=owner), now=0)) is False
