"""Equippable store roles: bought once, equipped or unequipped by the member.

Database#118 (economy_owned_roles). The API (site) and Coddy (/cargos) only
record the desired state and mark the row PENDING; this module is the only
place that touches Discord for these roles.

Safety rules, same spirit as the temporary role reconciler:
* role_added_by_bot=1 only when Coddy added the role; unequipping never removes
  a role the member already had for another reason;
* never remove while the member holds the same role as an active temporary
  grant, or while an internal team role requires it;
* compare-and-set on ``version``: a change made meanwhile from the site or
  Discord wins and is processed on the next pass.
"""

from __future__ import annotations

import logging
from typing import Any

import discord

from core.temp_role_locks import temp_role_lock
from core.temp_role_clock import expiry_utc_sql

log = logging.getLogger(__name__)

MAX_LISTED = 20


def _connection():
    from core.database import pooled_connection

    return pooled_connection()


def _owner_user_id(guild_id: int, member: Any) -> int:
    from core.database import includeUser

    return includeUser(member, guild_id)


# ------------------------------------------------------------------ member side


def list_member_roles(guild_id: int, member: Any) -> list[dict]:
    """The member's equippable roles in this server (by platform user, like the site)."""

    owner = _owner_user_id(guild_id, member)
    with _connection() as cursor:
        cursor.execute(
            """
            SELECT eor.id, eor.role_id, eor.equipped, eor.sync_status,
                   COALESCE(NULLIF(TRIM(cs.item_name), ''), 'Cargo da loja') AS name
            FROM economy_owned_roles eor
            LEFT JOIN community_store cs ON cs.id = eor.store_item_id
            WHERE eor.guild_id = %s AND eor.owner_user_id = %s
            ORDER BY name, eor.id
            """,
            (guild_id, owner),
        )
        return cursor.fetchall() or []


def set_equipped(guild_id: int, member: Any, owned_role_id: int, equipped: bool) -> bool:
    """Record the member's choice; False when the role is not theirs in this server."""

    owner = _owner_user_id(guild_id, member)
    value = 1 if equipped else 0
    with _connection() as cursor:
        cursor.execute(
            """
            UPDATE economy_owned_roles
            SET equipped = %s, sync_status = 'PENDING', last_error_code = NULL, version = version + 1
            WHERE id = %s AND guild_id = %s AND owner_user_id = %s
              AND (equipped <> %s OR sync_status = 'FAILED')
            """,
            (value, owned_role_id, guild_id, owner, value),
        )
        cursor.execute(
            "SELECT 1 FROM economy_owned_roles WHERE id = %s AND guild_id = %s AND owner_user_id = %s",
            (owned_role_id, guild_id, owner),
        )
        return cursor.fetchone() is not None


def requeue_member(guild_id: int, discord_user_id: int) -> int:
    """A member who comes back lost every role on leaving: re-apply what is equipped."""

    with _connection() as cursor:
        cursor.execute(
            """
            UPDATE economy_owned_roles
            SET sync_status = 'PENDING', role_added_by_bot = 0, last_error_code = NULL, version = version + 1
            WHERE guild_id = %s AND discord_user_id = %s AND equipped = 1
            """,
            (guild_id, discord_user_id),
        )
        return int(cursor.rowcount or 0)


# ------------------------------------------------------------------ reconciler


def _due(limit: int, *, guild_id: int | None = None, discord_user_id: int | None = None) -> list[dict]:
    member_filter = ""
    args: list[Any] = []
    if guild_id is not None and discord_user_id is not None:
        member_filter = " AND eor.guild_id = %s AND eor.discord_user_id = %s"
        args = [guild_id, discord_user_id]
    with _connection() as cursor:
        cursor.execute(
            f"""
            SELECT eor.id, eor.community_id, eor.guild_id, eor.discord_user_id, eor.role_id,
                   eor.equipped, eor.sync_status, eor.role_added_by_bot, eor.version
            FROM economy_owned_roles eor
            JOIN community_discord cd ON cd.community_id = eor.community_id
                 AND cd.guild_id = eor.guild_id AND cd.active = 1
            WHERE (eor.sync_status = 'PENDING'
                   OR (eor.sync_status IN ('FAILED', 'PROCESSING')
                       AND eor.updated_at < UTC_TIMESTAMP(6) - INTERVAL 5 MINUTE)){member_filter}
            ORDER BY eor.sync_status = 'PENDING' DESC, eor.updated_at, eor.id
            LIMIT %s
            """,
            (*args, max(1, min(limit, 100))),
        )
        return cursor.fetchall() or []


def _claim(row: dict) -> int | None:
    with _connection() as cursor:
        cursor.execute(
            """
            UPDATE economy_owned_roles SET sync_status = 'PROCESSING', version = version + 1
            WHERE id = %s AND version = %s AND sync_status = %s
            """,
            (row["id"], row["version"], row["sync_status"]),
        )
        return int(row["version"]) + 1 if cursor.rowcount == 1 else None


def _finish(row: dict, claimed: int, *, added: bool, error: str | None) -> bool:
    with _connection() as cursor:
        cursor.execute(
            """
            UPDATE economy_owned_roles
            SET sync_status = %s, last_error_code = %s, role_added_by_bot = %s,
                applied_at = CASE WHEN %s IS NULL THEN UTC_TIMESTAMP(6) ELSE applied_at END,
                version = version + 1
            WHERE id = %s AND version = %s AND sync_status = 'PROCESSING'
            """,
            ("FAILED" if error else "APPLIED", error, int(added), error, row["id"], claimed),
        )
        return cursor.rowcount == 1


def _remember_added(row: dict) -> None:
    """The member changed their mind meanwhile: keep the fact that Coddy added the role."""

    with _connection() as cursor:
        cursor.execute("UPDATE economy_owned_roles SET role_added_by_bot = 1 WHERE id = %s", (row["id"],))


def _held_by_temporary_grant(row: dict) -> bool:
    with _connection() as cursor:
        cursor.execute(
            """
            SELECT 1 FROM user_temp_roles
            WHERE community_id = %s AND guild_id = %s AND discord_user_id = %s AND role_id = %s
              AND status = 'ACTIVE' AND """ + expiry_utc_sql() + """ > UTC_TIMESTAMP(6) LIMIT 1
            """,
            (row["community_id"], row["guild_id"], row["discord_user_id"], row["role_id"]),
        )
        return cursor.fetchone() is not None


def _team_role_required(guild_id: int, user_id: int, role_id: int) -> bool:
    from core.team_role_discord_reconciler import team_role_required

    return team_role_required(guild_id, user_id, role_id)


async def reconcile_owned_role(bot, row: dict) -> None:
    guild_id = int(row["guild_id"])
    user_id = int(row["discord_user_id"])
    role_id = int(row["role_id"])
    equipped = bool(row["equipped"])
    async with temp_role_lock(guild_id, user_id, role_id):
        claimed = _claim(row)
        if claimed is None:
            return
        added = bool(row["role_added_by_bot"])
        added_now = False
        error: str | None = None
        try:
            guild = bot.get_guild(guild_id)
            if guild is None:
                raise ValueError("GUILD_UNAVAILABLE")
            role = guild.get_role(role_id)
            member = guild.get_member(user_id)
            if member is None:
                try:
                    member = await guild.fetch_member(user_id)
                except discord.NotFound:
                    member = None  # Not in the server: requeued when they come back.
                except discord.HTTPException:
                    raise ValueError("MEMBER_LOOKUP_FAILED")
            if member is None:
                added = False
            elif role is None:
                if equipped:
                    raise ValueError("ROLE_NOT_FOUND")
            else:
                me = guild.me
                if me is None or not me.guild_permissions.manage_roles:
                    raise ValueError("MISSING_MANAGE_ROLES")
                if role.managed or role.is_default() or role >= me.top_role:
                    raise ValueError("ROLE_HIERARCHY")
                if equipped:
                    if role not in member.roles:
                        await member.add_roles(role, reason=f"BraFurries: cargo equipado #{row['id']}")
                        added = True
                        added_now = True
                elif role in member.roles:
                    if (added and not _held_by_temporary_grant(row)
                            and not _team_role_required(guild_id, user_id, role_id)):
                        await member.remove_roles(role, reason=f"BraFurries: cargo desequipado #{row['id']}")
                    added = False
                else:
                    added = False
        except ValueError as exc:
            error = str(exc)
        except discord.Forbidden:
            error = "DISCORD_FORBIDDEN"
        except Exception:
            error = "DISCORD_OPERATION_ERROR"
            log.exception("Store role sync failed guild=%s owned=%s", guild_id, row["id"])
        try:
            finished = _finish(row, claimed, added=added, error=error)
        except Exception:
            log.exception("Store role result persistence failed guild=%s owned=%s", guild_id, row["id"])
            finished = False
        if not finished and added_now:
            try:
                _remember_added(row)
            except Exception:
                log.exception("Store role ownership may need review guild=%s owned=%s", guild_id, row["id"])
        if error:
            log.warning("Store role awaiting retry guild=%s owned=%s reason=%s", guild_id, row["id"], error)


async def reconcile_store_roles(bot, *, limit: int = 20, guild_id: int | None = None,
                                discord_user_id: int | None = None) -> None:
    try:
        rows = _due(limit, guild_id=guild_id, discord_user_id=discord_user_id)
    except Exception:
        log.exception("Cannot load equippable store roles")
        return
    for row in rows:
        await reconcile_owned_role(bot, row)
