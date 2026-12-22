"""Economy settings managed from the Coddy site (config_economy).

The API writes the settings; Coddy reads them here with a short cache so hot
paths (every chat message) never hit the database. Missing rows or a schema
without the 2026-12-22 columns fall back to today's behaviour.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from threading import RLock

import mysql.connector

DEFAULT_CURRENCY_NAME = "moedas"
DEFAULT_CURRENCY_SYMBOL = "🪙"
DEFAULT_MESSAGE_COOLDOWN_SECONDS = 60
CACHE_TTL_SECONDS = 60


@dataclass(frozen=True)
class EconomySettings:
    enabled: bool = True
    currency_name: str = DEFAULT_CURRENCY_NAME
    currency_symbol: str = DEFAULT_CURRENCY_SYMBOL
    transfer_tax_percent: float = 0.0
    coins_per_message: int = 0
    daily_message_cap: int = 0
    message_cooldown_seconds: int = DEFAULT_MESSAGE_COOLDOWN_SECONDS

    def amount(self, value: int, *, bold: bool = True) -> str:
        """``🪙 **10** moedas`` with the guild's currency."""

        number = f"**{value}**" if bold else str(value)
        prefix = f"{self.currency_symbol} " if self.currency_symbol else ""
        return f"{prefix}{number} {self.currency_name}"

    @property
    def message_rewards_enabled(self) -> bool:
        return self.enabled and self.coins_per_message > 0 and self.daily_message_cap > 0

    def transfer_tax(self, amount: int) -> int:
        """Coins withheld from a transfer of ``amount`` (rounded down)."""

        if amount <= 0 or self.transfer_tax_percent <= 0:
            return 0
        return min(amount, int(amount * self.transfer_tax_percent // 100))


_cache: dict[int, tuple[float, EconomySettings]] = {}
_lock = RLock()


def _int(value, fallback: int, minimum: int = 0) -> int:
    try:
        return max(minimum, int(value)) if value is not None else fallback
    except (TypeError, ValueError):
        return fallback


def _float(value, fallback: float, low: float, high: float) -> float:
    try:
        return min(high, max(low, float(value))) if value is not None else fallback
    except (TypeError, ValueError):
        return fallback


def settings_from_row(row: dict | None) -> EconomySettings:
    if not row:
        return EconomySettings()
    name = str(row.get("currency_name") or "").strip() or DEFAULT_CURRENCY_NAME
    symbol_raw = row.get("currency_prefix")
    symbol = DEFAULT_CURRENCY_SYMBOL if symbol_raw is None else str(symbol_raw).strip()
    enabled_raw = row.get("economy_enabled", 1)
    return EconomySettings(
        enabled=bool(int(enabled_raw)) if enabled_raw is not None else True,
        currency_name=name,
        currency_symbol=symbol,
        transfer_tax_percent=_float(row.get("transfer_tax"), 0.0, 0.0, 50.0),
        coins_per_message=_int(row.get("message_points"), 0),
        daily_message_cap=_int(row.get("daily_max_points"), 0),
        message_cooldown_seconds=_int(
            row.get("message_cooldown_seconds"), DEFAULT_MESSAGE_COOLDOWN_SECONDS
        ),
    )


def _load(guild_id: int) -> EconomySettings:
    from core.database import pooled_connection

    try:
        with pooled_connection() as cursor:
            try:
                cursor.execute(
                    """
                    SELECT currency_name, currency_prefix, transfer_tax, message_points,
                           daily_max_points, economy_enabled, message_cooldown_seconds
                    FROM config_economy WHERE server_guild_id = %s
                    """,
                    (guild_id,),
                )
            except mysql.connector.Error as error:
                if getattr(error, "errno", None) != 1054:  # unknown column: migration pending
                    raise
                cursor.execute(
                    """
                    SELECT currency_name, currency_prefix, transfer_tax, message_points,
                           daily_max_points
                    FROM config_economy WHERE server_guild_id = %s
                    """,
                    (guild_id,),
                )
            row = cursor.fetchone()
    except mysql.connector.Error:
        logging.warning("Falha ao ler config_economy da guild %s; usando padrão.", guild_id, exc_info=True)
        return EconomySettings()
    settings = settings_from_row(row)
    if row and "economy_enabled" not in row:
        # Before the migration the site settings do not exist: keep legacy behaviour.
        settings = EconomySettings(
            currency_name=settings.currency_name,
            currency_symbol=settings.currency_symbol,
        )
    return settings


def get_economy_settings(guild_id: int, *, refresh: bool = False) -> EconomySettings:
    now = time.monotonic()
    with _lock:
        cached = _cache.get(int(guild_id))
        if cached and not refresh and cached[0] > now:
            return cached[1]
    settings = _load(int(guild_id))
    with _lock:
        _cache[int(guild_id)] = (now + CACHE_TTL_SECONDS, settings)
    return settings


def invalidate_economy_settings(guild_id: int | None = None) -> None:
    with _lock:
        if guild_id is None:
            _cache.clear()
        else:
            _cache.pop(int(guild_id), None)


def is_economy_enabled(guild_id: int) -> bool:
    return get_economy_settings(guild_id).enabled
