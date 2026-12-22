"""When and how to alert staff on Telegram about a failed command (API#126).

Every failure is still recorded in ``coddy_command_incidents``; this module only
decides the Telegram side so a broken command does not flood the channel:

* the first occurrence of a failure (same fingerprint) is always sent;
* repeats within ``WINDOW_SECONDS`` are held back and counted, and the next
  alert after the window says how many were held back;
* the alert headline says whether the failure is new, recurring, or came back
  after staff marked it as fixed in the panel (regression).

State is in memory (a restart only means one extra alert). The database lookup
is best effort: without it the alert is still sent, just without the headline.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)

WINDOW_SECONDS = 30 * 60
_MAX_TRACKED = 500

# fingerprint -> {"last": monotonic seconds of the last alert sent, "held": repeats held back}
_sent: dict[str, dict[str, float]] = {}


@dataclass(frozen=True)
class AlertDecision:
    send: bool
    held_back: int = 0


def decide(fingerprint: str | None, *, now: float | None = None) -> AlertDecision:
    """Send the first alert of a failure, then at most one per window."""

    if not fingerprint:
        return AlertDecision(True)
    now = time.monotonic() if now is None else now
    state = _sent.get(fingerprint)
    if state is not None and now - state["last"] < WINDOW_SECONDS:
        state["held"] += 1
        return AlertDecision(False)
    held = int(state["held"]) if state else 0
    if state is None and len(_sent) >= _MAX_TRACKED:
        oldest = min(_sent, key=lambda key: _sent[key]["last"])
        _sent.pop(oldest, None)
    _sent[fingerprint] = {"last": now, "held": 0}
    return AlertDecision(True, held)


def reset() -> None:
    _sent.clear()


async def failure_context(fingerprint: str, invocation_id: int | None) -> dict[str, Any] | None:
    """Status of the same failure before this one and its volume in the last 24h."""

    from core.database import async_fetchall

    try:
        previous = await async_fetchall(
            """
            SELECT status FROM coddy_command_incidents
             WHERE error_fingerprint = %s AND (%s IS NULL OR invocation_id <> %s)
             ORDER BY occurred_at DESC, id DESC LIMIT 1
            """,
            (fingerprint, invocation_id, invocation_id),
        )
        volume = await async_fetchall(
            """
            SELECT COUNT(*) AS occurrences,
                   COUNT(DISTINCT discord_user_id) AS members,
                   COUNT(DISTINCT guild_id) AS servers
              FROM coddy_command_incidents
             WHERE error_fingerprint = %s AND occurred_at >= UTC_TIMESTAMP(6) - INTERVAL 1 DAY
            """,
            (fingerprint,),
        )
    except Exception as error:
        logger.warning("Contexto do alerta indisponível (tipo=%s)", type(error).__name__)
        return None
    row = volume[0] if volume else {}
    return {
        "previous_status": previous[0]["status"] if previous else None,
        "occurrences": int(row.get("occurrences") or 0),
        "members": int(row.get("members") or 0),
        "servers": int(row.get("servers") or 0),
    }


def _plural(count: int, one: str, many: str) -> str:
    return f"{count} {one if count == 1 else many}"


def headline(context: dict[str, Any] | None, held_back: int) -> str | None:
    """First line of the alert; None when nothing useful is known."""

    parts: list[str] = []
    if context is not None:
        previous = context.get("previous_status")
        if previous is None:
            parts.append("🆕 Erro novo")
        elif previous == "RESOLVED":
            parts.append("🔁 Voltou a acontecer depois de marcado como corrigido")
        elif previous == "IGNORED":
            parts.append("Erro já conhecido (marcado como ignorado)")
        else:
            parts.append("Erro recorrente")
        if context.get("occurrences", 0) > 1:
            parts.append(
                "nas últimas 24h: "
                + _plural(context["occurrences"], "vez", "vezes")
                + ", "
                + _plural(context.get("members", 0), "membro", "membros")
                + ", "
                + _plural(context.get("servers", 0), "servidor", "servidores")
            )
    if held_back:
        parts.append(_plural(held_back, "alerta repetido segurado", "alertas repetidos segurados") + " nos últimos 30 min")
    return " · ".join(parts) or None


async def report_command_failure(incident: dict[str, Any] | None, alert_text: str, send) -> bool:
    """Record the incident, then send (or hold back) the Telegram alert.

    ``send`` is an async callable receiving the final text. Never raises.
    """

    from core.command_incidents import record_command_incident

    recorded = False
    try:
        recorded = await record_command_incident(incident)
    except Exception:
        logger.exception("Falha inesperada ao gravar incidente")
    fp = incident.get("error_fingerprint") if incident else None
    decision = decide(fp)
    if not decision.send:
        return False
    context = await failure_context(fp, incident.get("invocation_id")) if recorded and fp else None
    title = headline(context, decision.held_back)
    try:
        await send(f"{title}\n{alert_text}" if title else alert_text)
    except Exception as error:
        logger.error("Falha ao enviar alerta de erro (tipo=%s)", type(error).__name__)
        return False
    return True
