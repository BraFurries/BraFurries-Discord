"""Daily reward with streak (/eco diario), BraFurries-Discord#16.

Settings come from the site (API → config_economy.daily_*, Database#116);
0 coins = off. One claim per America/Sao_Paulo day: the member's row in
economy_daily_claims is locked and the balance is credited in the same
transaction, so double clicks never pay twice. Missing a day resets the streak.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class DailyOutcome:
    status: str  # "claimed" | "already" | "disabled" | "unavailable"
    reward: int = 0
    streak: int = 0
    best_streak: int = 0
    next_reward: int = 0


def compute_claim(last_date: date | None, streak: int, today: date, *, base: int, bonus: int, max_days: int) -> tuple[int, int] | None:
    """(new_streak, reward) for a claim today, or None if already claimed today."""

    if last_date == today:
        return None
    new_streak = streak + 1 if last_date == today - timedelta(days=1) else 1
    return new_streak, reward_for(new_streak, base=base, bonus=bonus, max_days=max_days)


def reward_for(streak: int, *, base: int, bonus: int, max_days: int) -> int:
    """Day 1 pays base; each consecutive day adds bonus, up to max_days."""

    return base + bonus * (min(streak, max(1, max_days)) - 1)


def claim_daily(guild_id: int, member: Any, today: date) -> DailyOutcome:
    from core.database import _adjust_user_balance_by_user_id, includeUser, pooled_connection
    import mysql.connector

    user_id = includeUser(member, guild_id)
    try:
        with pooled_connection() as cursor:
            cursor.execute(
                "SELECT daily_reward_coins, daily_streak_bonus, daily_streak_max_days "
                "FROM config_economy WHERE server_guild_id = %s",
                (guild_id,),
            )
            config = cursor.fetchone() or {}
            base = int(config.get("daily_reward_coins") or 0)
            bonus = int(config.get("daily_streak_bonus") or 0)
            max_days = int(config.get("daily_streak_max_days") or 7)
            if base <= 0:
                return DailyOutcome("disabled")
            cursor.execute(
                """
                SELECT last_claim_date, streak_days, best_streak_days, total_claims
                FROM economy_daily_claims WHERE guild_id = %s AND discord_user_id = %s FOR UPDATE
                """,
                (guild_id, member.id),
            )
            row = cursor.fetchone()
            last_date = row.get("last_claim_date") if row else None
            streak = int(row.get("streak_days") or 0) if row else 0
            result = compute_claim(last_date, streak, today, base=base, bonus=bonus, max_days=max_days)
            if result is None:
                return DailyOutcome("already", streak=streak, best_streak=int(row.get("best_streak_days") or streak),
                                    next_reward=reward_for(streak + 1, base=base, bonus=bonus, max_days=max_days))
            new_streak, reward = result
            best = max(new_streak, int(row.get("best_streak_days") or 0) if row else 0)
            if row is None:
                # First claim: the primary key stops a simultaneous second click before it pays.
                cursor.execute(
                    """
                    INSERT INTO economy_daily_claims
                      (guild_id, discord_user_id, last_claim_date, streak_days, best_streak_days,
                       total_claims, last_reward, updated_at)
                    VALUES (%s, %s, %s, %s, %s, 1, %s, UTC_TIMESTAMP(6))
                    """,
                    (guild_id, member.id, today, new_streak, best, reward),
                )
            else:
                cursor.execute(
                    """
                    UPDATE economy_daily_claims
                    SET last_claim_date = %s, streak_days = %s, best_streak_days = %s,
                        total_claims = total_claims + 1, last_reward = %s, updated_at = UTC_TIMESTAMP(6)
                    WHERE guild_id = %s AND discord_user_id = %s
                    """,
                    (today, new_streak, best, reward, guild_id, member.id),
                )
            _adjust_user_balance_by_user_id(cursor, guild_id, user_id, reward)
            return DailyOutcome("claimed", reward=reward, streak=new_streak, best_streak=best,
                                next_reward=reward_for(new_streak + 1, base=base, bonus=bonus, max_days=max_days))
    except mysql.connector.IntegrityError:
        return DailyOutcome("already")
    except mysql.connector.Error as error:
        if getattr(error, "errno", None) in (1054, 1146):  # migration not applied yet
            return DailyOutcome("unavailable")
        raise
