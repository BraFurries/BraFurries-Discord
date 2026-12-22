"""Welcome message when a Portaria form is approved with full access.

Configured on the site (Portaria > Entrada; API → portaria_base_config
.boas_vindas_aprovacao_*, Database#117). Posted in the chosen channel,
mentioning the member. Provisional access does not get it (Fernando's call).
Placeholders: {membro} (mention), {nome} (display name), {servidor}.
Best effort: never undoes or delays the approval itself.
"""

from __future__ import annotations

import logging
from typing import Any

import discord

logger = logging.getLogger(__name__)

PLACEHOLDERS = ("{membro}", "{nome}", "{servidor}")


def render(template: str, member: Any, guild_name: str) -> str:
    text = template.replace("{membro}", member.mention)
    text = text.replace("{nome}", getattr(member, "display_name", None) or getattr(member, "name", ""))
    text = text.replace("{servidor}", guild_name)
    if "{membro}" not in template:
        # Without the placeholder the member would not know it is for them.
        text = f"{member.mention} {text}"
    return text[:2000]


def _connection():
    from core.database import pooled_connection

    return pooled_connection()


def fetch_config(guild_id: int) -> dict | None:
    """{channel_id, message} when enabled; None when off, missing columns or on error."""

    try:
        with _connection() as cursor:
            cursor.execute(
                "SELECT boas_vindas_aprovacao_ativa, boas_vindas_aprovacao_canal_id, boas_vindas_aprovacao_mensagem "
                "FROM portaria_base_config WHERE server_guild_id = %s",
                (guild_id,),
            )
            row = cursor.fetchone() or {}
    except Exception as error:  # migration pending (1054) or DB hiccup
        logger.warning("Boas-vindas da Portaria indisponível (guild=%s, tipo=%s)", guild_id, type(error).__name__)
        return None
    if not int(row.get("boas_vindas_aprovacao_ativa") or 0):
        return None
    channel_id = row.get("boas_vindas_aprovacao_canal_id")
    message = (row.get("boas_vindas_aprovacao_mensagem") or "").strip()
    if not channel_id or not message:
        return None
    return {"channel_id": int(channel_id), "message": message}


async def send_approval_welcome(guild: discord.Guild, member: discord.Member) -> bool:
    import asyncio

    config = await asyncio.to_thread(fetch_config, guild.id)
    if config is None:
        return False
    channel = guild.get_channel(config["channel_id"])
    if channel is None:
        try:
            channel = await guild.fetch_channel(config["channel_id"])
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            channel = None
    if channel is None or not hasattr(channel, "send"):
        logger.warning("Canal de boas-vindas da Portaria não encontrado (guild=%s)", guild.id)
        return False
    try:
        await channel.send(
            render(config["message"], member, guild.name),
            allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=[member]),
        )
        return True
    except (discord.Forbidden, discord.HTTPException) as error:
        logger.warning("Falha ao enviar boas-vindas da Portaria (guild=%s, tipo=%s)", guild.id, type(error).__name__)
        return False
