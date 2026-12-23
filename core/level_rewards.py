"""Prizes for reaching levels.

``user_level.rewards_level`` is the highest level already settled. It moves together with
``current_level`` in the statement that changes the level, so a member with no record starts
from the level they had, and a restart between leveling up and being paid loses nothing.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

import discord

from core.economy_settings import EconomySettings, get_economy_settings

REASON_PREFIX = "Recompensa do nível"
# Assignments run left to right: rewards_level still sees the previous current_level.
KEEP_REWARDS_LEVEL_SQL = "rewards_level = COALESCE(rewards_level, current_level)"


@dataclass(frozen=True)
class Prize:
    level: int
    coins: int = 0
    role_name: str | None = None
    role_seconds: int = 0
    item_name: str | None = None


def _connection():
    from core.database import pooled_connection

    return pooled_connection()


def applies_to(reward: Mapping[str, Any], level: int) -> bool:
    value = int(reward["level_value"])
    return level % value == 0 if reward["trigger_type"] == "EVERY" else level == value


def settle_level_rewards(guild_id: int, user_id: int, discord_user_id: int) -> list[Prize]:
    """Deliver what the member still has to receive. Safe to call again at any time."""
    settings = get_economy_settings(guild_id)
    with _connection() as cursor:
        cursor.execute(
            "SELECT current_level, rewards_level FROM user_level WHERE user_id = %s AND server_guild_id = %s FOR UPDATE",
            (user_id, guild_id),
        )
        row = cursor.fetchone()
        if not row or row["rewards_level"] is None or int(row["rewards_level"]) >= int(row["current_level"]):
            return []
        settled, reached = int(row["rewards_level"]), int(row["current_level"])
        cursor.execute(
            """
            SELECT id, trigger_type, level_value, coins, role_id, role_name, role_seconds, store_item_id
            FROM guild_level_rewards WHERE guild_id = %s AND archived_at IS NULL ORDER BY level_value, id
            """,
            (guild_id,),
        )
        rewards = cursor.fetchall() or []
        cursor.execute("SELECT level_reconcile_required FROM config_levels WHERE server_guild_id = %s", (guild_id,))
        if int((cursor.fetchone() or {}).get("level_reconcile_required") or 0):
            rewards = []  # The curve just changed: this jump was not earned.
        prizes = []
        for level in range(settled + 1, reached + 1) if rewards else ():
            for reward in rewards:
                if applies_to(reward, level):
                    prize = _deliver(cursor, settings, reward, level, guild_id, user_id, discord_user_id)
                    if prize is not None:
                        prizes.append(prize)
        cursor.execute(
            "UPDATE user_level SET rewards_level = %s WHERE user_id = %s AND server_guild_id = %s",
            (reached, user_id, guild_id),
        )
        return prizes


def _deliver(cursor, settings: EconomySettings, reward: Mapping[str, Any], level: int, guild_id: int,
             user_id: int, discord_user_id: int) -> Prize | None:
    from core import database

    cursor.execute(
        "INSERT IGNORE INTO guild_level_reward_grants (reward_id, discord_user_id, level) VALUES (%s, %s, %s)",
        (reward["id"], discord_user_id, level),
    )
    if cursor.rowcount != 1:
        return None  # Already paid before XP went down and up again.
    grant_id = cursor.lastrowid
    community_id = database._get_community_id(cursor, guild_id)

    coins = int(reward["coins"] or 0) if settings.enabled else 0
    if coins:
        database._adjust_user_balance_by_user_id(cursor, guild_id, user_id, coins)
    if reward["role_id"]:
        database._grant_store_temporary_role_in(
            cursor, community_id=community_id, guild_id=guild_id, discord_user_id=discord_user_id,
            buyer_user_id=user_id, role_id=int(reward["role_id"]), duration_seconds=int(reward["role_seconds"]),
            item_name="", reason=f"{REASON_PREFIX} {level}",
        )
    item_name = None
    if reward["store_item_id"]:
        item_name = _deliver_item(cursor, int(reward["store_item_id"]), community_id, guild_id, user_id, discord_user_id)
    if not (coins or reward["role_id"] or item_name):
        return None
    cursor.execute(
        "UPDATE guild_level_reward_grants SET coins = %s, role_id = %s, store_item_id = %s WHERE id = %s",
        (coins, reward["role_id"], reward["store_item_id"] if item_name else None, grant_id),
    )
    return Prize(level, coins, reward["role_name"] if reward["role_id"] else None,
                 int(reward["role_seconds"] or 0), item_name)


def _deliver_item(cursor, item_id: int, community_id: int, guild_id: int, user_id: int,
                  discord_user_id: int) -> str | None:
    """Put a store item in the inventory without charging or using stock; None when it cannot be given."""
    from core import database

    cursor.execute(
        """
        SELECT item_name, allow_multiple + 0 AS allow_multiple, is_service + 0 AS is_service,
               service_type, service_guild_id, service_role_id
        FROM community_store
        WHERE id = %s AND community_id = %s AND archived_at IS NULL AND COALESCE(owner_user_id, 0) = 0
        """,
        (item_id, community_id),
    )
    item = cursor.fetchone()
    if not item:
        return None
    if item["service_type"] == "EQUIPPABLE_ROLE" and int(item["service_guild_id"] or 0) == guild_id:
        cursor.execute(
            """
            INSERT IGNORE INTO economy_owned_roles
              (community_id, guild_id, owner_user_id, discord_user_id, role_id, store_item_id, equipped, sync_status)
            VALUES (%s, %s, %s, %s, %s, %s, 1, 'PENDING')
            """,
            (community_id, guild_id, user_id, discord_user_id, item["service_role_id"], item_id),
        )
        return item["item_name"] if cursor.rowcount == 1 else None
    if item["service_type"] or int(item["is_service"] or 0):
        return None
    owned = database._get_inventory_entry(cursor, community_id, user_id, item_id, lock=True)
    if owned and not int(item["allow_multiple"] or 0):
        return None
    database._set_inventory_quantity(cursor, community_id, user_id, item_id, int(owned["quantity"]) + 1 if owned else 1)
    return item["item_name"]


def pending_members(guild_ids: Iterable[int], limit: int = 50) -> list[tuple[int, int, int]]:
    """(guild, user, Discord account) whose level went up without being settled."""
    ids = sorted({int(guild_id) for guild_id in guild_ids})
    if not ids:
        return []
    with _connection() as cursor:
        cursor.execute(
            f"""
            SELECT ul.server_guild_id, ul.user_id, MIN(ud.discord_user_id) AS discord_user_id
            FROM user_level ul JOIN user_discord ud ON ud.user_id = ul.user_id
            WHERE ul.rewards_level < ul.current_level AND ul.server_guild_id IN ({", ".join(["%s"] * len(ids))})
            GROUP BY ul.server_guild_id, ul.user_id LIMIT %s
            """,
            (*ids, limit),
        )
        return [(int(row["server_guild_id"]), int(row["user_id"]), int(row["discord_user_id"]))
                for row in cursor.fetchall() or []]


def _duration(seconds: int) -> str:
    hours = seconds // 3600
    amount, unit = (hours // 24, "dia") if hours % 24 == 0 else (hours, "hora")
    return f"{amount} {unit}{'' if amount == 1 else 's'}"


def describe_prizes(guild_id: int, prizes: list[Prize]) -> str:
    """One line for the level-up message, or empty when nothing was won."""
    parts = []
    coins = sum(prize.coins for prize in prizes)
    if coins:
        parts.append(get_economy_settings(guild_id).amount(coins))
    roles: dict[str, int] = {}
    items: dict[str, int] = {}
    for prize in prizes:
        if prize.role_name:
            roles[prize.role_name] = roles.get(prize.role_name, 0) + prize.role_seconds
        if prize.item_name:
            items[prize.item_name] = items.get(prize.item_name, 0) + 1
    parts += [f"cargo **{discord.utils.escape_markdown(name)}** por {_duration(seconds)}" for name, seconds in roles.items()]
    parts += [f"{amount}x **{discord.utils.escape_markdown(name.strip())}**" for name, amount in items.items()]
    return "🎁 Recompensa: " + ", ".join(parts) if parts else ""
