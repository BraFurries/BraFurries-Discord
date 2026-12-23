import asyncio
from types import SimpleNamespace
from unittest.mock import patch

with patch("mysql.connector.pooling.MySQLConnectionPool"):
    from core import portaria_welcome
import discord

MEMBER = SimpleNamespace(id=7, mention="<@7>", display_name="Ana", name="ana")


class Cursor:
    def __init__(self, row=None, error=None):
        self.row, self.error = row, error

    def execute(self, query, params=()):
        if self.error:
            raise self.error

    def fetchone(self):
        return self.row


class Ctx:
    def __init__(self, cursor):
        self.cursor = cursor

    def __enter__(self):
        return self.cursor

    def __exit__(self, *exc):
        return False


def _use(monkeypatch, cursor):
    monkeypatch.setattr(portaria_welcome, "_connection", lambda: Ctx(cursor))


class Channel:
    def __init__(self, fail=None):
        self.sent, self.fail = [], fail

    async def send(self, content, allowed_mentions=None):
        if self.fail:
            raise self.fail
        self.sent.append((content, allowed_mentions))


def _guild(channel):
    return SimpleNamespace(id=1, name="Toca dos Lobos", get_channel=lambda channel_id: channel)


def test_placeholders_and_a_mention_even_without_the_placeholder():
    assert portaria_welcome.render("Bem-vindo(a), {membro}! Leia as regras de {servidor}, {nome}.", MEMBER, "Toca") == \
        "Bem-vindo(a), <@7>! Leia as regras de Toca, Ana."
    assert portaria_welcome.render("Chegou mais um!", MEMBER, "Toca") == "<@7> Chegou mais um!"


def test_posts_in_the_configured_channel_mentioning_only_the_member(monkeypatch):
    _use(monkeypatch, Cursor({"boas_vindas_aprovacao_ativa": 1, "boas_vindas_aprovacao_canal_id": 55,
                              "boas_vindas_aprovacao_mensagem": "Oi {membro} @everyone"}))
    channel = Channel()
    assert asyncio.run(portaria_welcome.send_approval_welcome(_guild(channel), MEMBER)) is True
    content, mentions = channel.sent[0]
    assert content == "Oi <@7> @everyone"
    assert mentions.everyone is False and mentions.roles is False and mentions.users == [MEMBER]


def test_off_missing_columns_or_send_failure_never_raise(monkeypatch):
    channel = Channel()
    _use(monkeypatch, Cursor({"boas_vindas_aprovacao_ativa": 0, "boas_vindas_aprovacao_canal_id": 55,
                              "boas_vindas_aprovacao_mensagem": "Oi"}))
    assert asyncio.run(portaria_welcome.send_approval_welcome(_guild(channel), MEMBER)) is False
    _use(monkeypatch, Cursor(error=Exception(1054, "Unknown column")))
    assert asyncio.run(portaria_welcome.send_approval_welcome(_guild(channel), MEMBER)) is False
    assert channel.sent == []
    _use(monkeypatch, Cursor({"boas_vindas_aprovacao_ativa": 1, "boas_vindas_aprovacao_canal_id": 55,
                              "boas_vindas_aprovacao_mensagem": "Oi"}))
    forbidden = discord.Forbidden(SimpleNamespace(status=403, reason="Forbidden"), "Missing Permissions")
    assert asyncio.run(portaria_welcome.send_approval_welcome(_guild(Channel(fail=forbidden)), MEMBER)) is False
