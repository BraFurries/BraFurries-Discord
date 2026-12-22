"""Durable history of failed Coddy commands (BraFurries-API#126 V1).

One row per failed invocation in ``coddy_command_incidents`` (idempotent on
kind + invocation id), with the Community resolved from the guild. Never stores
command arguments, tokens or tracebacks: only the exception class, a grouping
fingerprint and a short masked summary. Recording is best effort and never
blocks the reply to the user.
"""

from __future__ import annotations

import hashlib
import logging
import re
import time
from typing import Any

logger = logging.getLogger(__name__)

RETENTION_DAYS = 90
SUMMARY_LIMIT = 300
_PRUNE_INTERVAL_SECONDS = 6 * 3600
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_LONG_NUMBER = re.compile(r"\d{5,}")
_DIGITS = re.compile(r"\d+")
_QUOTED = re.compile(r"'[^']*'|\"[^\"]*\"")
_SPACES = re.compile(r"\s+")

_state = {"disabled_until": 0.0, "last_prune": 0.0}


def _first_line(error: object) -> str:
    text = str(error or "").strip()
    return text.splitlines()[0] if text else ""


def summarize_error(error: object) -> str | None:
    """Short, masked description: no e-mails or long numbers (IDs, phones, tokens)."""

    text = _LONG_NUMBER.sub("#", _EMAIL.sub("<email>", _first_line(error)))
    text = _SPACES.sub(" ", text).strip()
    if not text:
        return None
    return text if len(text) <= SUMMARY_LIMIT else text[: SUMMARY_LIMIT - 1] + "…"


def fingerprint(command_name: str, error: object) -> str:
    """Groups the same failure: command + class + message without numbers or quoted values."""

    normalized = _DIGITS.sub("#", _QUOTED.sub("?", _EMAIL.sub("<email>", _first_line(error).lower())))
    normalized = _SPACES.sub(" ", normalized).strip()[:200]
    raw = f"{command_name}|{type(error).__name__}|{normalized}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


def _snowflake(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def incident_from_interaction(interaction: Any, error: object, *, kind: str = "SLASH") -> dict[str, Any] | None:
    invocation_id = _snowflake(getattr(interaction, "id", None))
    if invocation_id is None:
        return None
    command = getattr(interaction, "command", None)
    command_name = (getattr(command, "qualified_name", None) or getattr(command, "name", None) or "desconhecido")[:100]
    guild = getattr(interaction, "guild", None)
    channel = getattr(interaction, "channel", None)
    user = getattr(interaction, "user", None) or getattr(interaction, "author", None)
    return {
        "kind": kind,
        "invocation_id": invocation_id,
        "guild_id": _snowflake(getattr(interaction, "guild_id", None)) or _snowflake(getattr(guild, "id", None)),
        "channel_id": _snowflake(getattr(interaction, "channel_id", None)) or _snowflake(getattr(channel, "id", None)),
        "discord_user_id": _snowflake(getattr(user, "id", None)),
        "command_name": command_name,
        "error_type": type(error).__name__[:120],
        "error_fingerprint": fingerprint(command_name, error),
        "error_summary": summarize_error(error),
    }


async def record_command_incident(incident: dict[str, Any] | None) -> bool:
    """Insert the incident; returns False (and logs) on any failure without raising."""

    if not incident or time.monotonic() < _state["disabled_until"]:
        return False
    from core.database import async_execute

    try:
        await async_execute(
            """
            INSERT IGNORE INTO coddy_command_incidents
              (invocation_kind, invocation_id, community_id, guild_id, channel_id, discord_user_id,
               command_name, error_type, error_fingerprint, error_summary, occurred_at)
            VALUES (%s, %s,
                    (SELECT cd.community_id FROM community_discord cd WHERE cd.guild_id = %s LIMIT 1),
                    %s, %s, %s, %s, %s, %s, %s, UTC_TIMESTAMP(6))
            """,
            (
                incident["kind"], incident["invocation_id"], incident["guild_id"], incident["guild_id"],
                incident["channel_id"], incident["discord_user_id"], incident["command_name"],
                incident["error_type"], incident["error_fingerprint"], incident["error_summary"],
            ),
        )
    except Exception as error:  # never let telemetry break the error path
        if getattr(error, "args", None) and error.args and error.args[0] == 1146:
            # Table missing: migration not applied yet. Retry in 10 minutes.
            _state["disabled_until"] = time.monotonic() + 600
            logger.warning("Tabela coddy_command_incidents ausente; incidentes não serão gravados por 10 min.")
        else:
            logger.warning("Falha ao gravar incidente de comando (tipo=%s)", type(error).__name__)
        return False
    await _maybe_prune()
    return True


async def _maybe_prune() -> None:
    now = time.monotonic()
    if now - _state["last_prune"] < _PRUNE_INTERVAL_SECONDS:
        return
    _state["last_prune"] = now
    from core.database import async_execute

    try:
        await async_execute(
            "DELETE FROM coddy_command_incidents WHERE occurred_at < UTC_TIMESTAMP(6) - INTERVAL %s DAY LIMIT 1000",
            (RETENTION_DAYS,),
        )
    except Exception as error:
        logger.warning("Falha ao limpar incidentes antigos (tipo=%s)", type(error).__name__)
