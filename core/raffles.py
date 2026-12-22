"""Raffles of a guild: message, entries and announcement.

BraFurries-API creates, draws and cancels; Coddy publishes the message and
records entries. Entering locks the raffle row before the balance, the same
order the API uses, so nobody enters (or is charged by) a closed raffle.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import discord

from core.economy_settings import get_economy_settings

JOIN_PREFIX = "raffle:join:"
LEAVE_PREFIX = "raffle:leave:"
CLOSED_TEXT = "Este sorteio não está mais aberto."
_CHANNEL_TYPES = (discord.ChannelType.text, discord.ChannelType.news)
_COLORS = {"OPEN": 0x8A3594, "DRAWN": 0x047857}


class RaffleRefusal(Exception):
    """A reason shown to the person who clicked."""


def raffle_button(prefix: str, raffle_id: int, label: str, style, *, disabled: bool = False) -> discord.ui.View:
    # Clicks are routed by custom_id in cogs/raffles.py, so they survive restarts.
    view = discord.ui.View(timeout=None)
    view.add_item(discord.ui.Button(label=label, style=style, custom_id=f"{prefix}{raffle_id}", disabled=disabled))
    view.stop()
    return view


def get_raffle(guild_id: int, raffle_id: int) -> dict | None:
    from core.database import pooled_connection

    with pooled_connection() as cursor:
        cursor.execute(
            """SELECT r.*, (SELECT COUNT(*) FROM guild_raffle_entries e WHERE e.raffle_id=r.id) AS entry_count
               FROM guild_raffles r WHERE r.id=%s AND r.guild_id=%s""",
            (raffle_id, guild_id),
        )
        raffle = cursor.fetchone()
        if raffle:
            cursor.execute(
                "SELECT discord_user_id FROM guild_raffle_winners WHERE raffle_id=%s AND status='ACTIVE' ORDER BY id",
                (raffle_id,),
            )
            raffle["winners"] = [int(row["discord_user_id"]) for row in cursor.fetchall() or []]
        return raffle


def _lock_open(cursor, guild_id: int, raffle_id: int) -> dict:
    cursor.execute(
        """SELECT *, ends_at<=UTC_TIMESTAMP(6) AS ended FROM guild_raffles
           WHERE id=%s AND guild_id=%s FOR UPDATE""",
        (raffle_id, guild_id),
    )
    raffle = cursor.fetchone()
    if not raffle or raffle["status"] != "OPEN" or raffle["ended"]:
        raise RaffleRefusal(CLOSED_TEXT)
    return raffle


def missing_requirements(raffle: dict, member: discord.Member, level: int, now: datetime | None = None) -> list[str]:
    missing = []
    role_id = raffle.get("required_role_id")
    if role_id and all(role.id != int(role_id) for role in member.roles):
        missing.append(f"ter o cargo <@&{role_id}>")
    if raffle.get("min_level") and level < int(raffle["min_level"]):
        missing.append(f"estar no nível {raffle['min_level']} (você está no {level})")
    days = raffle.get("min_member_days")
    if days:
        joined = member.joined_at
        if joined is None or ((now or datetime.now(timezone.utc)) - joined).days < int(days):
            missing.append(f"estar no servidor há {days} dias")
    return missing


def enter_raffle(guild_id: int, raffle_id: int, member: discord.Member) -> dict:
    """Record the entry and charge it atomically. ``joined`` is False when already in."""
    from core.database import _ensure_economy_entry, includeUser, pooled_connection

    user_id = includeUser(member, guild_id)
    economy = get_economy_settings(guild_id)
    with pooled_connection() as cursor:
        raffle = _lock_open(cursor, guild_id, raffle_id)
        price = int(raffle["entry_price"] or 0)
        cursor.execute(
            "SELECT paid_amount FROM guild_raffle_entries WHERE raffle_id=%s AND user_id=%s", (raffle_id, user_id),
        )
        if cursor.fetchone():
            return {"joined": False, "price": price}
        level = 0
        if raffle.get("min_level"):
            cursor.execute(
                "SELECT current_level FROM user_level WHERE user_id=%s AND server_guild_id=%s", (user_id, guild_id),
            )
            level = int((cursor.fetchone() or {}).get("current_level") or 0)
        missing = missing_requirements(raffle, member, level)
        if missing:
            raise RaffleRefusal("Para participar, você precisa " + " e ".join(missing) + ".")
        if price:
            if not economy.enabled:
                raise RaffleRefusal("A economia deste servidor está desativada, então não dá para pagar a entrada.")
            account = _ensure_economy_entry(cursor, user_id, guild_id, lock=True)
            balance = int(account["bank_balance"] or 0)
            if balance < price:
                raise RaffleRefusal(
                    f"A entrada custa {economy.amount(price)} e você tem {economy.amount(balance)}.")
            cursor.execute("UPDATE user_economy SET bank_balance=%s WHERE id=%s", (balance - price, account["id"]))
        cursor.execute(
            """INSERT INTO guild_raffle_entries (raffle_id,user_id,discord_user_id,paid_amount,created_at)
               VALUES (%s,%s,%s,%s,UTC_TIMESTAMP(6))""",
            (raffle_id, user_id, member.id, price),
        )
    return {"joined": True, "price": price}


def leave_raffle(guild_id: int, raffle_id: int, discord_user_id: int) -> int | None:
    """Give up an open raffle. Returns the coins given back, or None when not in it."""
    from core.database import _ensure_economy_entry, pooled_connection

    with pooled_connection() as cursor:
        _lock_open(cursor, guild_id, raffle_id)
        cursor.execute(
            "SELECT user_id,paid_amount FROM guild_raffle_entries WHERE raffle_id=%s AND discord_user_id=%s",
            (raffle_id, discord_user_id),
        )
        entry = cursor.fetchone()
        if not entry:
            return None
        paid = int(entry["paid_amount"] or 0)
        if paid:
            account = _ensure_economy_entry(cursor, int(entry["user_id"]), guild_id, lock=True)
            cursor.execute(
                "UPDATE user_economy SET bank_balance=bank_balance+%s WHERE id=%s", (paid, account["id"]))
        cursor.execute(
            "DELETE FROM guild_raffle_entries WHERE raffle_id=%s AND user_id=%s", (raffle_id, entry["user_id"]))
        return paid


def _duration(seconds: int) -> str:
    for size, one, many in ((86400, "dia", "dias"), (3600, "hora", "horas"), (60, "minuto", "minutos")):
        if seconds % size == 0:
            amount = seconds // size
            return f"{amount} {one if amount == 1 else many}"
    return f"{seconds} segundos"


def render_raffle(raffle: dict) -> tuple[discord.Embed, discord.ui.View]:
    guild_id, status = int(raffle["guild_id"]), raffle["status"]
    # A raffle being published already shows how it looks when open.
    is_open = status in ("PUBLISHING", "OPEN")
    economy = get_economy_settings(guild_id)
    embed = discord.Embed(
        title=f"🎉 {raffle['title']}",
        description=raffle.get("description") or None,
        color=_COLORS["OPEN"] if is_open else _COLORS.get(status, 0x6B7280),
    )
    prize = [raffle["prize"]]
    if raffle.get("prize_coins"):
        prize.append(economy.amount(int(raffle["prize_coins"])))
    if raffle.get("prize_role_id"):
        prize.append(f"<@&{raffle['prize_role_id']}> por {_duration(int(raffle['prize_role_seconds']))}")
    embed.add_field(name="Prêmio", value="\n".join(prize), inline=False)

    count = int(raffle.get("entry_count") or 0)
    if status == "DRAWN":
        winners = raffle.get("winners") or []
        embed.add_field(
            name="Vencedor" if len(winners) == 1 else "Vencedores",
            value=" ".join(f"<@{user_id}>" for user_id in winners) or "Ninguém pôde ser sorteado",
            inline=False,
        )
    elif status == "CANCELLED":
        embed.add_field(name="Sorteio cancelado", value="As entradas pagas foram devolvidas.", inline=False)
    else:
        ends = int(raffle["ends_at"].replace(tzinfo=timezone.utc).timestamp())
        embed.add_field(name="Sorteio", value=f"<t:{ends}:f> (<t:{ends}:R>)", inline=False)
        embed.add_field(name="Vencedores", value=str(raffle["winner_count"]))
        price = int(raffle.get("entry_price") or 0)
        embed.add_field(name="Entrada", value=economy.amount(price) if price else "Grátis")
        rules = []
        if raffle.get("required_role_id"):
            rules.append(f"Cargo <@&{raffle['required_role_id']}>")
        if raffle.get("min_level"):
            rules.append(f"Nível {raffle['min_level']}")
        if raffle.get("min_member_days"):
            rules.append(f"{raffle['min_member_days']} dias no servidor")
        if rules:
            embed.add_field(name="Requisitos", value="\n".join(rules), inline=False)
    embed.set_footer(text=f"{count} participante" + ("" if count == 1 else "s"))
    return embed, raffle_button(
        JOIN_PREFIX, int(raffle["id"]), "Participar" if is_open else "Encerrado",
        discord.ButtonStyle.primary if is_open else discord.ButtonStyle.secondary, disabled=not is_open,
    )


def _required(guild: discord.Guild, raffle_id: int) -> dict:
    raffle = get_raffle(int(guild.id), raffle_id)
    if raffle is None:
        raise LookupError("raffle_not_found")
    return raffle


def _writable_channel(guild: discord.Guild, channel_id: int, actor: discord.Member | None = None):
    channel = guild.get_channel(channel_id)
    if channel is None or channel.type not in _CHANNEL_TYPES:
        raise LookupError("channel_not_found")
    mine = channel.permissions_for(guild.me)
    if not (mine.view_channel and mine.send_messages and mine.embed_links):
        raise PermissionError("bot_cannot_send")
    if actor is not None:
        theirs = channel.permissions_for(actor)
        if not (theirs.view_channel and theirs.send_messages):
            raise PermissionError("actor_cannot_send")
    return channel


async def publish_raffle(guild: discord.Guild, actor_id: int, raffle_id: int) -> dict:
    raffle = _required(guild, raffle_id)
    if raffle["status"] != "PUBLISHING":
        raise ValueError("invalid_raffle_state")
    actor = guild.get_member(actor_id)
    if actor is None:
        raise PermissionError("guild_access_denied")
    channel = _writable_channel(guild, int(raffle["channel_id"]), actor)
    embed, view = render_raffle(raffle)
    message = await channel.send(embed=embed, view=view, allowed_mentions=discord.AllowedMentions.none())
    return {"messageId": str(message.id)}


async def refresh_raffle(guild: discord.Guild, raffle_id: int) -> dict:
    """Redraw the published message from the current state. Safe to repeat."""
    raffle = _required(guild, raffle_id)
    channel = guild.get_channel(int(raffle["channel_id"]))
    if channel is None or not raffle.get("message_id"):
        raise LookupError("message_not_found")
    embed, view = render_raffle(raffle)
    await channel.get_partial_message(int(raffle["message_id"])).edit(embed=embed, view=view)
    return {"messageId": str(raffle["message_id"])}


async def announce_raffle(guild: discord.Guild, raffle_id: int, payload: Any) -> dict:
    """Close the message and congratulate the given winners, once per API request."""
    raffle = _required(guild, raffle_id)
    winners = _user_ids(payload, "winners", 20)
    channel = _writable_channel(guild, int(raffle["channel_id"]))
    try:
        await refresh_raffle(guild, raffle_id)
    except (LookupError, discord.NotFound):
        pass  # Someone deleted the original message; the result is still announced.
    if not winners:
        text = f"O sorteio **{raffle['title']}** terminou, mas ninguém pôde ser sorteado."
    else:
        people = " ".join(f"<@{user_id}>" for user_id in winners)
        opening = "🎉 Novo sorteio! Parabéns" if payload.get("redraw") is True else "🎉 Parabéns"
        text = f"{opening}, {people}! Resultado do sorteio **{raffle['title']}**: {raffle['prize']}"
    reference = None
    if raffle.get("message_id"):
        reference = discord.MessageReference(
            message_id=int(raffle["message_id"]), channel_id=channel.id, guild_id=guild.id, fail_if_not_exists=False)
    message = await channel.send(
        text, reference=reference,
        allowed_mentions=discord.AllowedMentions(
            everyone=False, roles=False, replied_user=False, users=[discord.Object(user_id) for user_id in winners]),
    )
    return {"messageId": str(message.id)}


async def present_members(guild: discord.Guild, payload: Any) -> dict:
    """Which of the people drawn are still in the guild."""
    present = []
    for user_id in _user_ids(payload, "users", 50):
        member = guild.get_member(user_id)
        if member is None:
            try:
                member = await guild.fetch_member(user_id)
            except discord.NotFound:
                continue
        if not member.bot:
            present.append(str(user_id))
    return {"present": present}


def _user_ids(payload: Any, key: str, limit: int) -> list[int]:
    values = payload.get(key) if isinstance(payload, dict) else None
    if not isinstance(values, list) or len(values) > limit:
        raise ValueError("invalid_raffle_request")
    if any(not isinstance(item, str) or not item.isascii() or not item.isdecimal() for item in values):
        raise ValueError("invalid_raffle_request")
    return [int(item) for item in values]
