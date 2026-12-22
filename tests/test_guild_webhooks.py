"""Guild webhooks: Discord doubles only, no network or database."""
import asyncio
import base64
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import discord
import pytest
from aiohttp.test_utils import make_mocked_request

from core.guild_webhooks import (
    build_embed, create_webhook, delete_webhook, describe_embed, edit_webhook_message,
    list_webhooks, read_webhook_message, send_webhook_message,
)
from message_services.bot_status_api import BotStatusApi

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 20
PNG_URL = "data:image/png;base64," + base64.b64encode(PNG).decode()
BOT_ID = 13
ACTOR_ID = 42


def perms(**overrides):
    return SimpleNamespace(**{
        "view_channel": True, "manage_webhooks": True, "mention_everyone": True,
        "manage_guild": True, "administrator": False, **overrides,
    })


def make_webhook(webhook_id=900, **overrides):
    return SimpleNamespace(**{
        "id": webhook_id, "name": "Avisos", "type": discord.WebhookType.incoming,
        "token": "super-secret", "user": SimpleNamespace(id=BOT_ID), "guild_id": 555,
        "channel_id": 777, "avatar": None, "url": "https://discord.com/api/webhooks/900/super-secret",
        "send": AsyncMock(return_value=SimpleNamespace(id=888)), "delete": AsyncMock(), **overrides,
    })


def setup(actor=None, bot_perms=None, webhooks=None):
    actor_perms, own_perms = actor or perms(), bot_perms or perms()
    me = SimpleNamespace(id=BOT_ID, guild_permissions=own_perms)
    person = SimpleNamespace(id=ACTOR_ID, guild_permissions=actor_perms)
    webhooks = [make_webhook()] if webhooks is None else webhooks
    channel = SimpleNamespace(
        id=777, name="anuncios", type=discord.ChannelType.text,
        permissions_for=lambda member: own_perms if member is me else actor_perms,
        create_webhook=AsyncMock(return_value=make_webhook(901, name="Novo")),
    )
    voice = SimpleNamespace(id=778, name="voz", type=discord.ChannelType.voice)
    guild = SimpleNamespace(
        id=555, owner_id=1, me=me, webhooks=AsyncMock(return_value=webhooks),
        get_member=lambda uid: person if uid == ACTOR_ID else None,
        get_channel=lambda cid: {777: channel, 778: voice}.get(cid),
        by_category=lambda: [(None, [channel, voice])],
    )

    async def fetch(webhook_id):
        for item in webhooks:
            if item.id == webhook_id:
                return item
        raise discord.NotFound(Mock(status=404, reason="x"), "x")

    bot = SimpleNamespace(
        user=SimpleNamespace(id=BOT_ID), fetch_webhook=AsyncMock(side_effect=fetch),
        is_ready=lambda: True, get_guild=lambda gid: guild if gid == 555 else None,
    )
    return bot, guild, channel, webhooks


def test_list_shows_only_own_webhooks_and_never_leaks_the_token():
    bot, guild, _, _ = setup(webhooks=[
        make_webhook(900),
        make_webhook(901, user=SimpleNamespace(id=99)),
        make_webhook(902, type=discord.WebhookType.channel_follower, token=None),
        make_webhook(903, channel_id=779),
    ])
    result = asyncio.run(list_webhooks(bot, guild, ACTOR_ID))
    assert [item["id"] for item in result["webhooks"]] == ["900"]
    assert [item["id"] for item in result["channels"]] == ["777"]
    assert "super-secret" not in json.dumps(result)


def test_list_without_bot_permission_reports_it_instead_of_calling_discord():
    bot, guild, _, _ = setup(bot_perms=perms(manage_webhooks=False))
    result = asyncio.run(list_webhooks(bot, guild, ACTOR_ID))
    assert result["botCanManage"] is False and result["webhooks"] == [] and result["channels"] == []
    guild.webhooks.assert_not_awaited()


def test_create_sends_name_avatar_and_author_to_discord():
    _, guild, channel, _ = setup()
    result = asyncio.run(create_webhook(guild, ACTOR_ID, {"channelId": "777", "name": " Novo ", "avatar": PNG_URL}))
    assert result["id"] == "901" and "super-secret" not in json.dumps(result)
    kwargs = channel.create_webhook.await_args.kwargs
    assert kwargs["name"] == "Novo" and kwargs["avatar"] == PNG
    assert str(ACTOR_ID) in kwargs["reason"]


@pytest.mark.parametrize("patch", [
    {"name": ""}, {"name": "x" * 81}, {"name": "Discord oficial"}, {"name": "CLYDE"},
    {"channelId": 777}, {"channelId": "0"},
    {"avatar": "https://example.com/a.png"},
    {"avatar": "data:image/png;base64," + base64.b64encode(b"<svg></svg>").decode()},
])
def test_create_rejects_invalid_input_before_discord(patch):
    _, guild, channel, _ = setup()
    with pytest.raises(ValueError):
        asyncio.run(create_webhook(guild, ACTOR_ID, {"channelId": "777", "name": "Novo", **patch}))
    channel.create_webhook.assert_not_awaited()


def test_manage_guild_alone_does_not_grant_webhooks():
    bot, guild, channel, webhooks = setup(actor=perms(manage_webhooks=False))
    with pytest.raises(PermissionError, match="actor_missing_manage_webhooks"):
        asyncio.run(create_webhook(guild, ACTOR_ID, {"channelId": "777", "name": "Novo"}))
    with pytest.raises(PermissionError):
        asyncio.run(send_webhook_message(bot, guild, ACTOR_ID, "900", {"content": "Oi"}))
    with pytest.raises(PermissionError):
        asyncio.run(delete_webhook(bot, guild, ACTOR_ID, "900"))
    channel.create_webhook.assert_not_awaited()
    webhooks[0].send.assert_not_awaited()
    webhooks[0].delete.assert_not_awaited()


@pytest.mark.parametrize("override", [{"guild_id": 556}, {"user": SimpleNamespace(id=99)}, {"user": None}])
def test_webhook_of_another_guild_or_author_is_not_found(override):
    webhook = make_webhook(**override)
    bot, guild, _, _ = setup(webhooks=[webhook])
    with pytest.raises(LookupError, match="webhook_not_found"):
        asyncio.run(send_webhook_message(bot, guild, ACTOR_ID, "900", {"content": "Oi"}))
    with pytest.raises(LookupError, match="webhook_not_found"):
        asyncio.run(delete_webhook(bot, guild, ACTOR_ID, "900"))
    webhook.send.assert_not_awaited()
    webhook.delete.assert_not_awaited()


def test_send_builds_the_complete_embed_without_mentions_by_default():
    bot, guild, _, webhooks = setup()
    result = asyncio.run(send_webhook_message(bot, guild, ACTOR_ID, "900", {
        "content": "Olá @everyone", "username": "Raposa", "avatarUrl": "https://e.com/a.png",
        "embeds": [{
            "title": "T", "description": "D", "url": "https://e.com", "color": 0x8A3594,
            "timestamp": "2026-12-22T12:00:00.000Z",
            "authorName": "A", "authorIconUrl": "https://e.com/i.png",
            "footerText": "F", "thumbnailUrl": "https://e.com/t.png", "imageUrl": "https://e.com/b.png",
            "fields": [{"name": "N", "value": "V", "inline": True}],
        }],
    }))
    assert result == {"webhookId": "900", "channelId": "777", "messageId": "888"}
    kwargs = webhooks[0].send.await_args.kwargs
    assert kwargs["wait"] is True and kwargs["username"] == "Raposa"
    assert kwargs["allowed_mentions"].everyone is False and kwargs["allowed_mentions"].roles is False
    embed = kwargs["embeds"][0].to_dict()
    assert embed["color"] == 0x8A3594 and embed["author"]["name"] == "A"
    assert embed["footer"]["text"] == "F" and embed["image"]["url"] == "https://e.com/b.png"
    assert embed["fields"] == [{"name": "N", "value": "V", "inline": True}]
    assert embed["timestamp"].startswith("2026-12-22T12:00:00")


def test_mentions_require_the_persons_own_permission():
    bot, guild, _, webhooks = setup(actor=perms(mention_everyone=False))
    with pytest.raises(PermissionError, match="actor_missing_mention_everyone"):
        asyncio.run(send_webhook_message(bot, guild, ACTOR_ID, "900", {"content": "@everyone", "allowMentions": True}))
    webhooks[0].send.assert_not_awaited()
    bot, guild, _, webhooks = setup()
    asyncio.run(send_webhook_message(bot, guild, ACTOR_ID, "900", {"content": "@everyone", "allowMentions": True}))
    assert webhooks[0].send.await_args.kwargs["allowed_mentions"].everyone is True


@pytest.mark.parametrize("payload", [
    None, {}, {"content": "  "}, {"content": 1}, {"embeds": [{}] * 11}, {"embeds": ["x"]},
    {"content": "Oi", "avatarUrl": "javascript:alert(1)"}, {"content": "Oi", "username": "discord"},
])
def test_send_rejects_invalid_messages(payload):
    bot, guild, _, webhooks = setup()
    with pytest.raises(ValueError):
        asyncio.run(send_webhook_message(bot, guild, ACTOR_ID, "900", payload))
    webhooks[0].send.assert_not_awaited()


@pytest.mark.parametrize("data", [
    {"color": 0x1000000}, {"color": True}, {"timestamp": "2026-12-22T12:00:00"},
    {"imageUrl": "file:///etc/passwd"}, {"fields": [{"name": "", "value": "V"}]}, {"fields": [{}] * 26},
])
def test_embed_rejects_invalid_values(data):
    with pytest.raises(ValueError):
        build_embed({"title": "T", **data})


def call(bot, payload, token="internal", actor=ACTOR_ID):
    api = BotStatusApi(bot, "127.0.0.1", 8080, token=token, initialized_getter=lambda: True)
    request = make_mocked_request("POST", "/x", match_info={
        "guild_id": "555", "discord_user_id": str(actor), "webhook_id": "900"})
    request.json = AsyncMock(return_value=payload)
    response = asyncio.run(api._handle_webhook_send(request))
    return response.status, json.loads(response.text)


def http_error(status, code=0):
    return discord.HTTPException(Mock(status=status, reason="x"), {"code": code, "message": "x"})


@pytest.mark.parametrize("failure, status, code", [
    (http_error(400, 50035), 422, "discord_rejected"),
    (http_error(429), 409, "discord_rate_limited"),
    (http_error(500), 503, "discord_uncertain"),
    (asyncio.TimeoutError(), 503, "discord_uncertain"),
])
def test_endpoint_separates_rejection_from_uncertain_delivery(failure, status, code):
    webhook = make_webhook(send=AsyncMock(side_effect=failure))
    bot, *_ = setup(webhooks=[webhook])
    assert call(bot, {"content": "Oi"}) == (status, {"error": code})


def test_endpoint_requires_token_and_guild_access():
    bot, *_ = setup()
    assert call(bot, {"content": "Oi"}, token=None)[0] == 503
    assert call(bot, {"content": "Oi"}, actor=43)[0] == 403
    assert call(bot, {"content": "Oi"})[0] == 200


def not_found():
    return discord.NotFound(Mock(status=404, reason="x"), "x")


def sent_message(**overrides):
    link_preview = discord.Embed(title="Prévia do link")
    link_preview.type = "link"
    return SimpleNamespace(**{
        "id": 888, "content": "Olá", "author": SimpleNamespace(name="Raposa"),
        "embeds": [discord.Embed(title="T", color=0x8A3594), link_preview], **overrides,
    })


def with_message(webhook, channel, others=()):
    webhook.fetch_message = AsyncMock(return_value=sent_message())
    webhook.edit_message = AsyncMock(return_value=sent_message(content="Nova", embeds=[]))
    channel.webhooks = AsyncMock(return_value=[*others, webhook])


def test_embed_survives_reading_and_sending_again():
    data = {
        "title": "T", "description": "D", "url": "https://e.com", "color": 0x8A3594,
        "timestamp": "2026-12-22T12:00:00+00:00", "authorName": "A", "authorUrl": "https://e.com/a",
        "authorIconUrl": "https://e.com/i.png", "footerText": "F", "footerIconUrl": "https://e.com/f.png",
        "thumbnailUrl": "https://e.com/t.png", "imageUrl": "https://e.com/b.png",
        "fields": [{"name": "N", "value": "V", "inline": True}],
    }
    assert describe_embed(build_embed(data)) == data


def test_read_finds_the_sending_webhook_and_ignores_link_previews():
    bot, guild, channel, webhooks = setup()
    stranger = make_webhook(901, user=SimpleNamespace(id=99), fetch_message=AsyncMock())
    sibling = make_webhook(902, fetch_message=AsyncMock(side_effect=not_found()))
    with_message(webhooks[0], channel, others=[stranger, sibling])
    result = asyncio.run(read_webhook_message(bot, guild, ACTOR_ID, "777", "888"))
    assert result["webhookId"] == "900" and result["content"] == "Olá"
    assert [embed["title"] for embed in result["embeds"]] == ["T"]
    assert "super-secret" not in json.dumps(result)
    stranger.fetch_message.assert_not_awaited()


def test_edit_replaces_content_and_embeds_without_mentions():
    bot, guild, channel, webhooks = setup()
    with_message(webhooks[0], channel)
    result = asyncio.run(edit_webhook_message(bot, guild, ACTOR_ID, "777", "888", {"content": "Nova"}))
    assert result["content"] == "Nova"
    call_args = webhooks[0].edit_message.await_args
    assert call_args.args == (888,)
    assert call_args.kwargs["content"] == "Nova" and call_args.kwargs["embeds"] == []
    assert call_args.kwargs["allowed_mentions"].everyone is False


def test_message_of_someone_else_or_without_permission_is_never_edited():
    bot, guild, channel, webhooks = setup()
    webhooks[0].fetch_message = AsyncMock(side_effect=not_found())
    webhooks[0].edit_message = AsyncMock()
    channel.webhooks = AsyncMock(return_value=webhooks)
    with pytest.raises(LookupError, match="message_not_found"):
        asyncio.run(edit_webhook_message(bot, guild, ACTOR_ID, "777", "888", {"content": "Nova"}))
    bot, guild, channel, webhooks = setup(actor=perms(manage_webhooks=False))
    channel.webhooks = AsyncMock()
    with pytest.raises(PermissionError):
        asyncio.run(read_webhook_message(bot, guild, ACTOR_ID, "777", "888"))
    channel.webhooks.assert_not_awaited()
