"""Temporary roles currently active for a member, for the inventory view.

Read only: every temporary role (store, raffle, birthday, bump, staff) lives in
user_temp_roles; nothing is copied into the inventory. Portaria access roles
(Visitante, Carteirinha provisória) are access control, not something the
member "received", so they are left out.

Remaining time is computed in SQL against UTC, reading each row's expiry with
its own clock (core.temp_role_clock).
"""

from __future__ import annotations

import logging

from core.temp_role_clock import expiry_utc_sql

log = logging.getLogger(__name__)

STORE_PREFIX = "Compra na loja do Coddy:"
RAFFLE_PREFIX = "Prêmio do sorteio:"
FIXED_ORIGINS = {
    "Aniversário": "Aniversário",
    "Bump Individual Reward": "Recompensa de bump",
    "Bump Monthly Top 3 Reward": "Top 3 do bump no mês",
}
STAFF_ORIGIN = "Dado pela equipe"


def origin_label(reason: str | None) -> str:
    """Where the role came from, without exposing free-text staff reasons."""

    text = (reason or "").strip()
    if text.startswith(STORE_PREFIX):
        return "Loja: " + text[len(STORE_PREFIX):].strip()
    if text.startswith(RAFFLE_PREFIX):
        return "Sorteio: " + text[len(RAFFLE_PREFIX):].strip()
    if text.startswith("Recompensa do nível "):
        return text
    return FIXED_ORIGINS.get(text, STAFF_ORIGIN)


def _connection():
    from core.database import pooled_connection

    return pooled_connection()


ACTIVE_SQL = """
    SELECT role_id, reason, remaining_seconds FROM (
      SELECT t.role_id, t.reason,
             TIMESTAMPDIFF(SECOND, UTC_TIMESTAMP(6), """ + expiry_utc_sql("t") + """) AS remaining_seconds
      FROM user_temp_roles t
      JOIN community_discord cd ON cd.id = t.disc_community_id
      LEFT JOIN user_discord ud ON ud.id = t.disc_user_id
      LEFT JOIN portaria_base_config p ON p.server_guild_id = cd.guild_id
      WHERE cd.guild_id = %s AND COALESCE(t.discord_user_id, ud.discord_user_id) = %s
        AND t.status = 'ACTIVE'
        AND t.role_id NOT IN (IFNULL(p.visitante_role_id, 0), IFNULL(p.acesso_provisorio_role_id, 0))
    ) active
    WHERE remaining_seconds > 0
    ORDER BY remaining_seconds DESC
"""


def list_active_temporary_roles(guild_id: int, discord_user_id: int) -> list[dict]:
    """One entry per role (the longest grant wins), longest first. Empty on error."""

    try:
        with _connection() as cursor:
            cursor.execute(ACTIVE_SQL, (guild_id, discord_user_id))
            rows = cursor.fetchall() or []
    except Exception:
        log.exception("Não foi possível listar os cargos temporários ativos guild=%s", guild_id)
        return []
    seen: set[int] = set()
    result: list[dict] = []
    for row in rows:
        role_id = int(row["role_id"])
        if role_id in seen:
            continue
        seen.add(role_id)
        result.append({
            "role_id": role_id,
            "origin": origin_label(row.get("reason")),
            "remaining_seconds": int(row["remaining_seconds"]),
        })
    return result
