"""Apply Discord roles linked to internal Community Team roles.

BraFurries-API decides ``desired`` (who must hold which Discord role); Coddy only
applies it and reports the outcome through a compare-and-set lease on
``community_team_discord_role_sync.version``. Coddy never writes ``desired``,
never touches members without a row (they are only reported by the API) and
never operates across guilds. No DDL here.
"""
from __future__ import annotations

import logging

import discord

from core.auto_join_roles import is_sensitive
from core.database import pooled_connection
from core.temp_role_locks import temp_role_lock

log = logging.getLogger(__name__)

# A member outside the guild is normal (the role is applied when they join);
# retry that slowly instead of every few minutes. Member join re-queues at once.
ABSENT_MEMBER_RETRY_HOURS = 6
FAILED_RETRY_MINUTES = 5
APPLIED_RECHECK_MINUTES = 10


def _due_rows(limit: int = 25) -> list[dict]:
    with pooled_connection() as cursor:
        cursor.execute(
            f"""SELECT s.id,s.community_id,s.guild_id,s.discord_user_id,s.discord_role_id,
                       s.desired,s.sync_status,s.version
               FROM community_team_discord_role_sync s
               JOIN community_discord cd ON cd.community_id=s.community_id
                    AND cd.guild_id=s.guild_id AND cd.active=1
               WHERE s.sync_status='PENDING'
                  -- last_checked_at is written by Coddy in UTC; updated_at follows the
                  -- server's local clock (CURRENT_TIMESTAMP) and must not be compared to UTC.
                  OR (s.sync_status='FAILED' AND (s.last_checked_at IS NULL OR (
                        (s.last_error_code='MEMBER_NOT_IN_GUILD'
                         AND s.last_checked_at<UTC_TIMESTAMP(6)-INTERVAL {ABSENT_MEMBER_RETRY_HOURS} HOUR)
                     OR (COALESCE(s.last_error_code,'')<>'MEMBER_NOT_IN_GUILD'
                         AND s.last_checked_at<UTC_TIMESTAMP(6)-INTERVAL {FAILED_RETRY_MINUTES} MINUTE))))
                  OR (s.sync_status='APPLIED' AND s.desired=1
                      AND (s.last_checked_at IS NULL OR
                           s.last_checked_at<UTC_TIMESTAMP(6)-INTERVAL {APPLIED_RECHECK_MINUTES} MINUTE))
                  OR (s.sync_status='PROCESSING'
                      AND s.last_checked_at<UTC_TIMESTAMP(6)-INTERVAL 5 MINUTE)
               ORDER BY CASE WHEN s.sync_status='PENDING' THEN 0
                             WHEN s.sync_status='PROCESSING' THEN 1
                             WHEN s.sync_status='FAILED' THEN 2 ELSE 3 END,
                        s.last_checked_at,s.id
               LIMIT %s""",
            (max(1, min(limit, 100)),),
        )
        return cursor.fetchall() or []


def _claim(row: dict) -> int | None:
    """CAS lease: an API recomputation in between invalidates this attempt."""
    with pooled_connection() as cursor:
        cursor.execute(
            """UPDATE community_team_discord_role_sync
               SET sync_status='PROCESSING',last_checked_at=UTC_TIMESTAMP(6),version=version+1
               WHERE id=%s AND community_id=%s AND guild_id=%s AND version=%s
                 AND desired=%s AND sync_status=%s
                 AND (sync_status<>'PROCESSING' OR
                      last_checked_at<UTC_TIMESTAMP(6)-INTERVAL 5 MINUTE)""",
            (row["id"], row["community_id"], row["guild_id"], row["version"],
             row["desired"], row["sync_status"]),
        )
        return int(row["version"]) + 1 if cursor.rowcount == 1 else None


def _finish(row: dict, claimed_version: int, error: str | None) -> bool:
    with pooled_connection() as cursor:
        cursor.execute(
            """UPDATE community_team_discord_role_sync
               SET sync_status=%s,last_error_code=%s,
                   applied_at=CASE WHEN %s IS NULL THEN UTC_TIMESTAMP(6) ELSE applied_at END,
                   last_checked_at=UTC_TIMESTAMP(6),version=version+1
               WHERE id=%s AND community_id=%s AND guild_id=%s AND version=%s
                 AND desired=%s AND sync_status='PROCESSING'""",
            ("FAILED" if error else "APPLIED", error, error,
             row["id"], row["community_id"], row["guild_id"], claimed_version, row["desired"]),
        )
        return cursor.rowcount == 1


def _temporary_grant_requires(row: dict) -> bool:
    """An active manual temporary grant keeps the role even after the team link drops."""
    with pooled_connection() as cursor:
        cursor.execute(
            """SELECT 1 FROM user_temp_roles
               WHERE community_id=%s AND guild_id=%s AND discord_user_id=%s AND role_id=%s
                 AND grant_source='MANUAL' AND status='ACTIVE'
                 AND expiring_date>UTC_TIMESTAMP(6) LIMIT 1""",
            (row["community_id"], row["guild_id"], row["discord_user_id"], row["discord_role_id"]),
        )
        return cursor.fetchone() is not None


def _sensitive_link_confirmed(row: dict) -> bool:
    """A Discord role with administrative permissions needs an explicit admin/owner link."""
    with pooled_connection() as cursor:
        cursor.execute(
            """SELECT 1 FROM community_team_role_discord_roles
               WHERE community_id=%s AND guild_id=%s AND discord_role_id=%s
                 AND is_sensitive=1 AND sensitive_confirmed_at IS NOT NULL LIMIT 1""",
            (row["community_id"], row["guild_id"], row["discord_role_id"]),
        )
        return cursor.fetchone() is not None


def team_role_required(guild_id: int, discord_user_id: int, role_id: int) -> bool:
    """Used by temporary-role expiry: never remove a role an internal team role requires."""
    with pooled_connection() as cursor:
        cursor.execute(
            """SELECT 1 FROM community_team_discord_role_sync s
               JOIN community_discord cd ON cd.community_id=s.community_id
                    AND cd.guild_id=s.guild_id AND cd.active=1
               WHERE s.guild_id=%s AND s.discord_user_id=%s AND s.discord_role_id=%s
                 AND s.desired=1 LIMIT 1""",
            (int(guild_id), int(discord_user_id), int(role_id)),
        )
        return cursor.fetchone() is not None


def requeue_member(guild_id: int, discord_user_id: int) -> int:
    """Member joined: apply their desired roles now instead of waiting for a retry."""
    with pooled_connection() as cursor:
        cursor.execute(
            """UPDATE community_team_discord_role_sync s
               JOIN community_discord cd ON cd.community_id=s.community_id
                    AND cd.guild_id=s.guild_id AND cd.active=1
               SET s.sync_status='PENDING',s.last_error_code=NULL,s.version=s.version+1
               WHERE s.guild_id=%s AND s.discord_user_id=%s AND s.desired=1
                 AND s.sync_status<>'PROCESSING'""",
            (int(guild_id), int(discord_user_id)),
        )
        return cursor.rowcount


async def _resolve_member(guild, user_id: int):
    member = guild.get_member(user_id)
    if member is not None:
        return member
    try:
        return await guild.fetch_member(user_id)
    except discord.NotFound:
        return None
    except discord.Forbidden:
        raise ValueError("MEMBER_LOOKUP_FORBIDDEN")
    except discord.HTTPException:
        raise ValueError("MEMBER_LOOKUP_FAILED")


async def reconcile_row(bot, row: dict) -> None:
    guild_id = int(row["guild_id"])
    user_id = int(row["discord_user_id"])
    role_id = int(row["discord_role_id"])
    desired = bool(row["desired"])
    # Same in-process lock as temporary grants: one lifecycle per member × role.
    async with temp_role_lock(guild_id, user_id, role_id):
        claimed = _claim(row)
        if claimed is None:
            return
        error: str | None = None
        try:
            guild = bot.get_guild(guild_id)
            if guild is None:
                raise ValueError("GUILD_UNAVAILABLE")
            role = guild.get_role(role_id)
            if role is None:
                # Nothing to remove when the role no longer exists.
                if desired:
                    raise ValueError("ROLE_NOT_FOUND")
            else:
                member = await _resolve_member(guild, user_id)
                if member is None:
                    if desired:
                        raise ValueError("MEMBER_NOT_IN_GUILD")
                    # Absent member on removal: no Discord effect left to perform.
                else:
                    bot_member = guild.me
                    if bot_member is None or not bot_member.guild_permissions.manage_roles:
                        raise ValueError("MISSING_MANAGE_ROLES")
                    if role.managed or role.is_default() or role >= bot_member.top_role:
                        raise ValueError("ROLE_HIERARCHY")
                    if desired:
                        if role not in member.roles:
                            # Administrative permissions only through a link a
                            # Community admin or the owner confirmed as sensitive;
                            # a role edited on Discord after linking is refused.
                            if is_sensitive(role) and not _sensitive_link_confirmed(row):
                                raise ValueError("ROLE_SENSITIVE_PERMISSIONS")
                            await member.add_roles(
                                role, reason=f"BraFurries: cargo interno vinculado #{row['id']}")
                    elif role in member.roles and not _temporary_grant_requires(row):
                        await member.remove_roles(
                            role, reason=f"BraFurries: cargo interno removido #{row['id']}")
        except ValueError as exc:
            error = str(exc)
        except Exception:
            error = "DISCORD_OPERATION_ERROR"
            log.exception("Team role sync failed guild=%s row=%s", guild_id, row["id"])
        try:
            finished = _finish(row, claimed, error)
        except Exception:
            log.exception("Team role sync result persistence failed guild=%s row=%s",
                          guild_id, row["id"])
            finished = False
        if not finished:
            log.info("Team role sync superseded or requires retry guild=%s row=%s",
                     guild_id, row["id"])
        elif error and error != "MEMBER_NOT_IN_GUILD":
            log.warning("Team role sync awaiting retry guild=%s row=%s reason=%s",
                        guild_id, row["id"], error)


async def reconcile_team_roles(bot, *, limit: int = 25) -> None:
    try:
        rows = _due_rows(limit)
    except Exception:
        log.exception("Cannot load team role Discord desired state")
        return
    for row in rows:
        await reconcile_row(bot, row)

