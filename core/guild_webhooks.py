"""Guild webhooks commanded by the API: list, create, delete, send, read and edit.

Discord is the only store of webhooks. Tokens and webhook URLs never leave this
process: they are not returned, logged or persisted. Only webhooks created by
this bot can be used or deleted, so integrations of other people stay untouched.
The API validates the message; this module enforces live Discord permissions.
"""
from __future__ import annotations

import base64
import binascii
import re
from datetime import datetime
from typing import Any

import discord

MAX_AVATAR_BYTES = 512 * 1024
_CHANNEL_TYPES = (discord.ChannelType.text, discord.ChannelType.news)
_AVATAR_PATTERN = re.compile(r"data:image/(?:png|jpeg|gif);base64,([A-Za-z0-9+/]+={0,2})")
_IMAGE_SIGNATURES = (b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"GIF87a", b"GIF89a")
_FORBIDDEN_NAMES = ("clyde", "discord")


def _snowflake(value: Any) -> int:
    if not isinstance(value, str) or not value.isascii() or not value.isdecimal() or len(value) > 19:
        raise ValueError("invalid_identifier")
    parsed = int(value)
    if not 0 < parsed <= 9_223_372_036_854_775_807:
        raise ValueError("invalid_identifier")
    return parsed


def _optional_text(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("invalid_message")
    return value if value.strip() else None


def _optional_url(value: Any) -> str | None:
    url = _optional_text(value)
    if url is not None and not re.fullmatch(r"https?://\S+", url):
        raise ValueError("invalid_url")
    return url


def _webhook_name(value: Any) -> str:
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= 80:
        raise ValueError("invalid_webhook_name")
    name = value.strip()
    if any(word in name.casefold() for word in _FORBIDDEN_NAMES):
        raise ValueError("invalid_webhook_name")
    return name


def _avatar(value: Any) -> bytes | None:
    if value is None:
        return None
    match = _AVATAR_PATTERN.fullmatch(value) if isinstance(value, str) else None
    if match is None or len(match.group(1)) > MAX_AVATAR_BYTES * 4 // 3 + 4:
        raise ValueError("invalid_avatar")
    try:
        data = base64.b64decode(match.group(1), validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("invalid_avatar") from exc
    if len(data) > MAX_AVATAR_BYTES or not data.startswith(_IMAGE_SIGNATURES):
        raise ValueError("invalid_avatar")
    return data


def _actor(guild: discord.Guild, actor_id: int) -> discord.Member:
    member = guild.get_member(actor_id)
    if member is None:
        raise PermissionError("guild_access_denied")
    return member


def _can_use(channel, member) -> bool:
    permissions = channel.permissions_for(member)
    return bool(permissions.view_channel and permissions.manage_webhooks)


def _channel(guild: discord.Guild, channel_id: int | None, actor: discord.Member):
    """Resolve a channel where both the person and the bot manage webhooks."""
    channel = guild.get_channel(channel_id) if channel_id is not None else None
    if channel is None or channel.type not in _CHANNEL_TYPES:
        raise LookupError("channel_not_found")
    if not _can_use(channel, actor):
        raise PermissionError("actor_missing_manage_webhooks")
    if not _can_use(channel, guild.me):
        raise PermissionError("bot_missing_manage_webhooks")
    return channel


def _is_own(bot: discord.Client, webhook: discord.Webhook) -> bool:
    return bool(
        webhook.type is discord.WebhookType.incoming
        and webhook.token
        and webhook.user is not None
        and webhook.user.id == bot.user.id
    )


def _describe(webhook: discord.Webhook, channel) -> dict:
    return {
        "id": str(webhook.id),
        "name": webhook.name,
        "channelId": str(channel.id),
        "channelName": channel.name,
        "avatarUrl": str(webhook.avatar.url) if webhook.avatar else None,
    }


async def _own_webhook(bot: discord.Client, guild: discord.Guild, webhook_id: str, actor):
    webhook = await bot.fetch_webhook(_snowflake(webhook_id))
    # The same answer for another guild and for someone else's webhook.
    if webhook.guild_id != guild.id or not _is_own(bot, webhook):
        raise LookupError("webhook_not_found")
    return webhook, _channel(guild, webhook.channel_id, actor)


async def list_webhooks(bot: discord.Client, guild: discord.Guild, actor_id: int) -> dict:
    actor = _actor(guild, actor_id)
    channels = {}
    for _category, grouped in guild.by_category():
        for channel in grouped:
            if channel.type in _CHANNEL_TYPES and _can_use(channel, actor) and _can_use(channel, guild.me):
                channels[channel.id] = channel
    # Listing the guild's webhooks needs the guild-wide permission.
    bot_can_manage = bool(guild.me.guild_permissions.manage_webhooks)
    webhooks = await guild.webhooks() if bot_can_manage else []
    return {
        "guildId": str(guild.id),
        "botCanManage": bot_can_manage,
        "channels": [
            {
                "id": str(channel.id),
                "name": channel.name,
                "canMentionEveryone": bool(channel.permissions_for(actor).mention_everyone),
            }
            for channel in channels.values()
        ] if bot_can_manage else [],
        "webhooks": sorted(
            (
                _describe(webhook, channels[webhook.channel_id])
                for webhook in webhooks
                if webhook.channel_id in channels and _is_own(bot, webhook)
            ),
            key=lambda item: ((item["name"] or "").casefold(), int(item["id"])),
        ),
    }


async def create_webhook(guild: discord.Guild, actor_id: int, payload: Any) -> dict:
    if not isinstance(payload, dict):
        raise ValueError("invalid_webhook")
    actor = _actor(guild, actor_id)
    name = _webhook_name(payload.get("name"))
    avatar = _avatar(payload.get("avatar"))
    channel = _channel(guild, _snowflake(payload.get("channelId")), actor)
    webhook = await channel.create_webhook(
        name=name, avatar=avatar, reason=f"Criado pelo painel do Coddy por {actor} ({actor.id})",
    )
    return _describe(webhook, channel)


async def delete_webhook(bot: discord.Client, guild: discord.Guild, actor_id: int, webhook_id: str) -> dict:
    actor = _actor(guild, actor_id)
    webhook, channel = await _own_webhook(bot, guild, webhook_id, actor)
    await webhook.delete(reason=f"Excluído pelo painel do Coddy por {actor} ({actor.id})")
    return _describe(webhook, channel)


def build_embed(data: Any) -> discord.Embed:
    if not isinstance(data, dict):
        raise ValueError("invalid_embed")
    color = data.get("color")
    if color is not None and (type(color) is not int or not 0 <= color <= 0xFFFFFF):
        raise ValueError("invalid_embed")
    timestamp = _optional_text(data.get("timestamp"))
    parsed_timestamp = None
    if timestamp is not None:
        parsed_timestamp = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
        if parsed_timestamp.tzinfo is None:
            raise ValueError("invalid_embed")
    embed = discord.Embed(
        title=_optional_text(data.get("title")),
        description=_optional_text(data.get("description")),
        url=_optional_url(data.get("url")),
        color=color,
        timestamp=parsed_timestamp,
    )
    author = _optional_text(data.get("authorName"))
    if author is not None:
        embed.set_author(
            name=author,
            url=_optional_url(data.get("authorUrl")),
            icon_url=_optional_url(data.get("authorIconUrl")),
        )
    footer = _optional_text(data.get("footerText"))
    if footer is not None:
        embed.set_footer(text=footer, icon_url=_optional_url(data.get("footerIconUrl")))
    if (thumbnail := _optional_url(data.get("thumbnailUrl"))) is not None:
        embed.set_thumbnail(url=thumbnail)
    if (image := _optional_url(data.get("imageUrl"))) is not None:
        embed.set_image(url=image)
    fields = data.get("fields") or []
    if not isinstance(fields, list) or len(fields) > 25:
        raise ValueError("invalid_embed")
    for field in fields:
        name = _optional_text(field.get("name")) if isinstance(field, dict) else None
        value = _optional_text(field.get("value")) if isinstance(field, dict) else None
        if name is None or value is None:
            raise ValueError("invalid_embed")
        embed.add_field(name=name, value=value, inline=field.get("inline") is True)
    return embed


async def send_webhook_message(
    bot: discord.Client, guild: discord.Guild, actor_id: int, webhook_id: str, payload: Any,
) -> dict:
    if not isinstance(payload, dict):
        raise ValueError("invalid_message")
    actor = _actor(guild, actor_id)
    content, embeds = _message_body(payload)
    overrides = {}
    if payload.get("username") is not None:
        overrides["username"] = _webhook_name(payload["username"])
    avatar_url = _optional_url(payload.get("avatarUrl"))
    if avatar_url is not None:
        overrides["avatar_url"] = avatar_url

    webhook, channel = await _own_webhook(bot, guild, webhook_id, actor)
    mentions = discord.AllowedMentions.none()
    if payload.get("allowMentions") is True:
        # A webhook must not give anyone a ping they could not send themselves.
        if not channel.permissions_for(actor).mention_everyone:
            raise PermissionError("actor_missing_mention_everyone")
        mentions = discord.AllowedMentions(everyone=True, users=True, roles=True)
    if content is not None:
        overrides["content"] = content
    if embeds:
        overrides["embeds"] = embeds
    message = await webhook.send(allowed_mentions=mentions, wait=True, **overrides)
    return {
        "webhookId": str(webhook.id),
        "channelId": str(channel.id),
        "messageId": str(message.id),
    }


def _message_body(payload: Any) -> tuple[str | None, list[discord.Embed]]:
    if not isinstance(payload, dict):
        raise ValueError("invalid_message")
    content = _optional_text(payload.get("content"))
    raw_embeds = payload.get("embeds") or []
    if not isinstance(raw_embeds, list) or len(raw_embeds) > 10:
        raise ValueError("invalid_message")
    embeds = [build_embed(item) for item in raw_embeds]
    if content is None and not embeds:
        raise ValueError("invalid_message")
    return content, embeds


def describe_embed(embed: discord.Embed) -> dict:
    """The inverse of build_embed, in the API contract."""
    return {
        "title": embed.title,
        "description": embed.description,
        "url": embed.url,
        "color": embed.color.value if embed.color is not None else None,
        "timestamp": embed.timestamp.isoformat() if embed.timestamp is not None else None,
        "authorName": embed.author.name,
        "authorUrl": embed.author.url,
        "authorIconUrl": embed.author.icon_url,
        "footerText": embed.footer.text,
        "footerIconUrl": embed.footer.icon_url,
        "thumbnailUrl": embed.thumbnail.url,
        "imageUrl": embed.image.url,
        "fields": [
            {"name": field.name, "value": field.value, "inline": bool(field.inline)}
            for field in embed.fields
        ],
    }


async def _sent_message(bot, guild, actor_id: int, channel_id: str, message_id: str):
    """Find which of the bot's webhooks in the channel sent the message."""
    channel = _channel(guild, _snowflake(channel_id), _actor(guild, actor_id))
    target = _snowflake(message_id)
    for webhook in await channel.webhooks():
        if not _is_own(bot, webhook):
            continue
        try:
            return channel, webhook, await webhook.fetch_message(target)
        except discord.NotFound:
            continue
    raise LookupError("message_not_found")


def _describe_message(channel, webhook, message) -> dict:
    return {
        "webhookId": str(webhook.id),
        "channelId": str(channel.id),
        "channelName": channel.name,
        "messageId": str(message.id),
        "authorName": message.author.name,
        "content": message.content or None,
        # Discord adds link previews as embeds of other types; they are not ours.
        "embeds": [describe_embed(embed) for embed in message.embeds if embed.type == "rich"],
    }


async def read_webhook_message(bot, guild, actor_id: int, channel_id: str, message_id: str) -> dict:
    return _describe_message(*await _sent_message(bot, guild, actor_id, channel_id, message_id))


async def edit_webhook_message(bot, guild, actor_id: int, channel_id: str, message_id: str, payload: Any) -> dict:
    content, embeds = _message_body(payload)
    channel, webhook, message = await _sent_message(bot, guild, actor_id, channel_id, message_id)
    edited = await webhook.edit_message(
        message.id, content=content, embeds=embeds, allowed_mentions=discord.AllowedMentions.none(),
    )
    return _describe_message(channel, webhook, edited)
