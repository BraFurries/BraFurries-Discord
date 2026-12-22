"""Opt-in DMs about fixed command failures (BraFurries-API#126 V2, Coddy side).

The API marks incidents ``PENDING`` with the staff's message when someone asks
to notify the affected members; nothing is sent automatically. Coddy claims
each row with a version CAS (``SENDING``), sends at most one DM per member and
message (rows are grouped), and records ``SENT`` or ``FAILED`` with a reason.
Temporary Discord failures go back to ``PENDING`` up to MAX_ATTEMPTS.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from types import SimpleNamespace
from typing import Any

import discord

from core.command_error_alerts import incident_reference

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 3


def group_pending(rows: list[dict[str, Any]]) -> dict[tuple[int, str], list[dict[str, Any]]]:
    """One DM per (member, message), whatever the number of incidents behind it."""

    groups: dict[tuple[int, str], list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        user_id = row.get("discord_user_id")
        message = (row.get("notification_message") or "").strip()
        if user_id and message:
            groups[(int(user_id), message)].append(row)
    return groups


def render_dm(message: str, rows: list[dict[str, Any]], guild_name: str | None) -> str:
    codes = sorted({incident_reference(SimpleNamespace(id=int(row["invocation_id"]))) for row in rows})
    commands = sorted({f"/{row['command_name']}" for row in rows if row.get("command_name")})
    origin = f"Mensagem da equipe de **{guild_name}**" if guild_name else "Mensagem da equipe do servidor"
    context = f"Sobre o erro em {', '.join(commands)}" if commands else "Sobre um erro de comando"
    return f"{origin}, enviada pelo Coddy:\n\n{message[:1500]}\n\n-# {context} ({', '.join(codes)})."


async def _claim(row: dict[str, Any]) -> bool:
    from core.database import async_execute

    claimed = await async_execute(
        """
        UPDATE coddy_command_incidents
        SET notification_status = 'SENDING', notification_attempts = notification_attempts + 1,
            version = version + 1
        WHERE id = %s AND version = %s AND notification_status = 'PENDING'
        """,
        (row["id"], row["version"]),
    )
    return claimed == 1


async def _finish(ids: list[int], status: str, error: str | None = None) -> None:
    from core.database import async_execute

    placeholders = ", ".join(["%s"] * len(ids))
    if status == "SENT":
        query = f"""
            UPDATE coddy_command_incidents
            SET notification_status = 'SENT', notified_at = UTC_TIMESTAMP(6), notification_error = NULL,
                version = version + 1
            WHERE id IN ({placeholders}) AND notification_status = 'SENDING'
        """
        params: tuple = tuple(ids)
    else:
        query = f"""
            UPDATE coddy_command_incidents
            SET notification_status = %s, notification_error = %s, version = version + 1
            WHERE id IN ({placeholders}) AND notification_status = 'SENDING'
        """
        params = (status, error, *ids)
    await async_execute(query, params)


async def deliver_incident_notifications(bot: Any, limit: int = 20) -> int:
    """Send pending notifications. Returns the number of DMs sent."""

    from core.database import async_fetchall

    try:
        rows = await async_fetchall(
            """
            SELECT id, version, invocation_id, guild_id, discord_user_id, command_name,
                   notification_message, notification_attempts
            FROM coddy_command_incidents
            WHERE notification_status = 'PENDING'
            ORDER BY notification_requested_at, id
            LIMIT %s
            """,
            (int(limit),),
        )
    except Exception as error:
        if not (getattr(error, "args", None) and error.args and error.args[0] == 1146):
            logger.warning("Falha ao ler avisos de incidentes (tipo=%s)", type(error).__name__)
        return 0

    sent = 0
    for (user_id, message), group in group_pending(rows).items():
        claimed = [row for row in group if await _claim(row)]
        if not claimed:
            continue
        ids = [int(row["id"]) for row in claimed]
        guild = bot.get_guild(int(claimed[0]["guild_id"])) if claimed[0].get("guild_id") else None
        try:
            user = bot.get_user(user_id) or await bot.fetch_user(user_id)
            await user.send(render_dm(message, claimed, getattr(guild, "name", None)))
        except discord.NotFound:
            await _finish(ids, "FAILED", "USER_NOT_FOUND")
            continue
        except discord.Forbidden:
            await _finish(ids, "FAILED", "DM_CLOSED")
            continue
        except (discord.HTTPException, OSError) as error:
            attempts = max(int(row.get("notification_attempts") or 0) for row in claimed) + 1
            if attempts >= MAX_ATTEMPTS:
                await _finish(ids, "FAILED", "DISCORD_ERROR")
            else:
                await _finish(ids, "PENDING", "DISCORD_RETRY")
            logger.warning("Falha temporária ao enviar aviso de incidente (tipo=%s)", type(error).__name__)
            continue
        await _finish(ids, "SENT")
        sent += 1
    return sent
