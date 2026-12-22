"""Wait time before a new Portaria form after a staff rejection (Discord#12).

Configured on the site (API, `portaria_base_config.cooldown_reprovacao_*`,
Database#115). Enforced from the latest *manual* rejection of a Portaria form
for this member in this guild (`form_decisions.decided_at`, decided_by != bot),
so it survives restarts with no state of its own. Automatic rejections (account
too new) don't count. If the columns don't exist yet, or the lookup fails, the
form opens as before: the feature is opt-in and must never lock members out.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

logger = logging.getLogger(__name__)


def blocked_message(until: datetime) -> str:
    stamp = int(until.timestamp())
    return (
        "Sua ficha anterior foi recusada há pouco. Você poderá enviar uma nova ficha "
        f"a partir de <t:{stamp}:f> (<t:{stamp}:R>). Se tiver dúvidas, fale com a equipe do servidor."
    )


def _connection():
    from core.database import pooled_connection

    return pooled_connection()


def fetch_cooldown(guild_id: int, user_id: int, bot_user_id: int) -> datetime | None:
    """Return when the member may send a new form, if a wait is active right now."""

    try:
        with _connection() as cursor:
            cursor.execute(
                "SELECT cooldown_reprovacao_ativo, cooldown_reprovacao_horas "
                "FROM portaria_base_config WHERE server_guild_id = %s",
                (guild_id,),
            )
            config = cursor.fetchone()
            if not config or not int(config.get("cooldown_reprovacao_ativo") or 0):
                return None
            hours = int(config.get("cooldown_reprovacao_horas") or 0)
            # Compared inside the database (NOW() and decided_at share the session
            # time zone), so the result doesn't depend on the server's TZ setting.
            cursor.execute(
                """
                SELECT TIMESTAMPDIFF(SECOND, NOW(), MAX(fd.decided_at) + INTERVAL %s HOUR) AS seconds_left
                FROM form_decisions fd
                INNER JOIN form_submissions fs ON fs.id = fd.submission_id
                INNER JOIN form_flows ff ON ff.id = fs.flow_id
                WHERE ff.type = 'portaria'
                  AND fs.guild_id = %s AND fs.user_id = %s
                  AND fd.decision = 'rejected' AND fd.decided_by <> %s
                """,
                (hours, guild_id, user_id, bot_user_id),
            )
            row = cursor.fetchone() or {}
    except Exception as error:  # missing columns before the migration, or DB hiccup
        logger.warning("Espera da Portaria indisponível (guild=%s, tipo=%s)", guild_id, type(error).__name__)
        return None
    return until_from_seconds(row.get("seconds_left"))


def until_from_seconds(seconds_left, *, now: datetime | None = None) -> datetime | None:
    if seconds_left is None or int(seconds_left) <= 0:
        return None
    return (now or datetime.now(timezone.utc)) + timedelta(seconds=int(seconds_left))
