"""The Discord role of a member's level: only the highest one reached, swapped by Coddy.

There is no per-member state to go stale: every pass compares the level in the database with
the roles the member has. That covers joining, curve changes and edits to the list.
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterable
from dataclasses import dataclass

import discord

from core.role_change_log import silence_roles
from core.temp_role_clock import expiry_utc_sql

logger = logging.getLogger(__name__)
SWEEP_LIMIT = 60


@dataclass(frozen=True)
class LevelRole:
    id: int
    role_id: int
    min_level: int
    retired: bool = False


def _connection():
    from core.database import pooled_connection

    return pooled_connection()


def load_level_roles(guild_ids: Iterable[int]) -> dict[int, list[LevelRole]]:
    ids = sorted({int(guild_id) for guild_id in guild_ids})
    if not ids:
        return {}
    with _connection() as cursor:
        cursor.execute(
            f"""
            SELECT id, guild_id, role_id, min_level, retired_at IS NOT NULL AS retired
            FROM guild_level_roles WHERE guild_id IN ({", ".join(["%s"] * len(ids))}) ORDER BY guild_id, min_level
            """,
            tuple(ids),
        )
        result: dict[int, list[LevelRole]] = {}
        for row in cursor.fetchall() or []:
            result.setdefault(int(row["guild_id"]), []).append(
                LevelRole(int(row["id"]), int(row["role_id"]), int(row["min_level"]), bool(row["retired"])))
        return result


def _load_members(guild_id: int, role_ids: list[int]) -> tuple[dict[int, int], set[tuple[int, int]], int | None]:
    """Levels by Discord account, roles held for another reason, and the Portaria visitor role."""
    from core.database import getGuildMemberNotVerifiedRoleId

    marks = ", ".join(["%s"] * len(role_ids))
    with _connection() as cursor:
        cursor.execute(
            """
            SELECT ud.discord_user_id, ul.current_level FROM user_level ul
            JOIN user_discord ud ON ud.user_id = ul.user_id WHERE ul.server_guild_id = %s
            """,
            (guild_id,),
        )
        levels = {int(row["discord_user_id"]): int(row["current_level"] or 0) for row in cursor.fetchall() or []}
        cursor.execute(
            f"""
            SELECT discord_user_id, role_id FROM user_temp_roles
            WHERE guild_id = %s AND status = 'ACTIVE' AND discord_user_id IS NOT NULL
              AND role_id IN ({marks}) AND {expiry_utc_sql()} > UTC_TIMESTAMP(6)
            UNION SELECT discord_user_id, role_id FROM economy_owned_roles
            WHERE guild_id = %s AND equipped = 1 AND role_id IN ({marks})
            """,
            (guild_id, *role_ids, guild_id, *role_ids),
        )
        kept = {(int(row["discord_user_id"]), int(row["role_id"])) for row in cursor.fetchall() or []}
    return levels, kept, getGuildMemberNotVerifiedRoleId(guild_id)


def _forget_retired(level_role_id: int) -> None:
    with _connection() as cursor:
        cursor.execute("DELETE FROM guild_level_roles WHERE id = %s AND retired_at IS NOT NULL", (level_role_id,))


def role_for_level(roles: list[LevelRole], level: int) -> int | None:
    reached = [item for item in roles if not item.retired and item.min_level <= level]
    return max(reached, key=lambda item: item.min_level).role_id if reached else None


def planned_change(member: discord.Member, roles: list[LevelRole], level: int, *,
                   kept: set[tuple[int, int]] = frozenset(), visitor_role_id: int | None = None):
    """(role id to add or None, roles to remove). Nothing for who is not fully in the server yet."""
    held = {role.id: role for role in member.roles}
    if member.bot or member.pending or (visitor_role_id and visitor_role_id in held):
        return None, []
    wanted = role_for_level(roles, level)
    extra = [held[item.role_id] for item in roles
             if item.role_id in held and item.role_id != wanted and (member.id, item.role_id) not in kept]
    return (wanted if wanted is not None and wanted not in held else None), extra


def _usable(guild: discord.Guild, role: discord.Role | None) -> bool:
    me = guild.me
    return bool(role and me and me.guild_permissions.manage_roles and not role.managed and role < me.top_role)


async def apply_change(member: discord.Member, add_id: int | None, remove: list[discord.Role], level: int, *,
                       quiet: bool = False) -> bool:
    """Add before removing, so nobody is left without a level role if Discord fails midway."""
    guild = member.guild
    add = guild.get_role(add_id) if add_id else None
    if add_id and not _usable(guild, add):
        logger.warning("Level role unavailable: guild=%s role=%s", guild.id, add_id)
        return False
    remove = [role for role in remove if _usable(guild, role)]
    if quiet:
        silence_roles(guild.id, member.id, [role.id for role in (*remove, *([add] if add else []))])
    reason = f"BraFurries: cargo do nível {level}"
    if add:
        await member.add_roles(add, reason=reason)
    if remove:
        await member.remove_roles(*remove, reason=reason)
    return True


async def sync_member(member: discord.Member, level: int) -> None:
    """Right after a level change; the periodic pass repeats whatever fails here."""
    roles = (await asyncio.to_thread(load_level_roles, [member.guild.id])).get(member.guild.id)
    if not roles:
        return
    _, kept, visitor = await asyncio.to_thread(_load_members, member.guild.id, [item.role_id for item in roles])
    add, remove = planned_change(member, roles, level, kept=kept, visitor_role_id=visitor)
    if add or remove:
        await apply_change(member, add, remove, level)


async def sweep_guild(guild: discord.Guild, roles: list[LevelRole], limit: int = SWEEP_LIMIT) -> int:
    """Fix up to ``limit`` members and forget retired roles nobody has anymore."""
    levels, kept, visitor = await asyncio.to_thread(_load_members, guild.id, [item.role_id for item in roles])
    changed = 0
    for member in list(guild.members):
        if changed >= limit:
            return changed
        level = levels.get(member.id, 0)
        add, remove = planned_change(member, roles, level, kept=kept, visitor_role_id=visitor)
        if not add and not remove:
            continue
        changed += 1
        try:
            await apply_change(member, add, remove, level, quiet=True)
        except discord.NotFound:
            continue
        except discord.DiscordException as exc:
            # Rate limit or permission: the rest of the pass would fail the same way.
            logger.warning("Level role pass interrupted: guild=%s error=%s", guild.id, type(exc).__name__)
            return changed
    if guild.chunked:
        for item in roles:
            role = guild.get_role(item.role_id) if item.retired else None
            if item.retired and (role is None or not role.members):
                await asyncio.to_thread(_forget_retired, item.id)
    return changed
