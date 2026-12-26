"""Anti-spam: detects flood, repeated messages, mass mentions and outside invites.

The site (API) stores the settings; Coddy reads them with a short cache, keeps a small
in-memory window per member (message ids and a hash, never the text), deletes the spam,
applies a Discord timeout and records an incident. Incidents of the last 24 h double the
timeout when escalation is on. The only setting changed here is a role exemption, when
the site asks to clone a role.
"""

from __future__ import annotations

import hashlib
import logging
import re
import time
import unicodedata
from collections import deque
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

import discord

log = logging.getLogger(__name__)

SETTINGS_TTL = 60.0
INVITE_TTL = 3600.0
INVITE_MISS_TTL = 600.0
# After acting, new messages from the same person are only deleted (no second incident).
COOLDOWN = 15.0
MAX_TRACKED = 60
MAX_TIMEOUT = 40320  # Discord limit: 28 days.
ESCALATION_WINDOW_HOURS = 24
MAX_ROLE_EXEMPTIONS = 50  # Same limit the site enforces.
KIND_LABELS = {
    "FLOOD": "muitas mensagens em pouco tempo",
    "REPEAT": "a mesma mensagem repetida",
    "MENTIONS": "menções em massa",
    "INVITE": "convite de outro servidor",
}
INVITE_RE = re.compile(
    r"(?:https?://)?(?:www\.)?(?:discord\.gg|discord(?:app)?\.com/invite)/([A-Za-z0-9-]{2,32})",
    re.IGNORECASE,
)
URL_RE = re.compile(r"https?://", re.IGNORECASE)
ZERO_WIDTH = dict.fromkeys(map(ord, "\u200b\u200c\u200d\u2060\ufeff"))


def _connection():
    from core.database import pooled_connection

    return pooled_connection()


# ------------------------------------------------------------------ settings


@dataclass(frozen=True)
class Settings:
    guild_id: int
    flood: tuple[int, int] | None  # (messages, seconds)
    repeat: tuple[int, int] | None
    mentions_max: int | None
    invites: bool
    timeout_minutes: int
    escalate: bool
    exempt_roles: frozenset[int] = frozenset()
    exempt_channels: frozenset[int] = frozenset()
    allowed_invites: frozenset[str] = frozenset()
    staff_roles: frozenset[int] = frozenset()

    @property
    def window(self) -> int:
        return max(self.flood[1] if self.flood else 0, self.repeat[1] if self.repeat else 0)


def settings_from_row(row: dict, exemptions: list[dict], staff_roles: list[int]) -> Settings | None:
    """Active settings, or None when the module (or every detection) is off."""

    if not row or not row.get("enabled"):
        return None
    by_kind: dict[str, set[str]] = {"ROLE": set(), "CHANNEL": set(), "INVITE": set()}
    for item in exemptions:
        by_kind.setdefault(item["kind"], set()).add(str(item["value"]))
    settings = Settings(
        guild_id=int(row["guild_id"]),
        flood=(int(row["flood_messages"]), int(row["flood_seconds"])) if row.get("flood_enabled") else None,
        repeat=(int(row["repeat_messages"]), int(row["repeat_seconds"])) if row.get("repeat_enabled") else None,
        mentions_max=int(row["mentions_max"]) if row.get("mentions_enabled") else None,
        invites=bool(row.get("invites_enabled")),
        timeout_minutes=int(row["timeout_minutes"]),
        escalate=bool(row.get("escalate")),
        exempt_roles=frozenset(int(v) for v in by_kind["ROLE"]),
        exempt_channels=frozenset(int(v) for v in by_kind["CHANNEL"]),
        allowed_invites=frozenset(by_kind["INVITE"]),
        staff_roles=frozenset(staff_roles),
    )
    if not (settings.flood or settings.repeat or settings.mentions_max or settings.invites):
        return None
    return settings


def _staff_roles(guild_id: int) -> list[int]:
    from core.database import getStaffRoles

    try:
        return list(getStaffRoles(guild_id))
    except Exception:  # staff roles only widen exemptions; never block the module
        log.exception("Anti-spam: não consegui ler os cargos da staff de %s", guild_id)
        return []


def load_settings(guild_id: int) -> Settings | None:
    with _connection() as cursor:
        cursor.execute(
            """
            SELECT s.* FROM discord_antispam_settings s
            JOIN community_discord cd ON cd.community_id = s.community_id AND cd.guild_id = s.guild_id
            WHERE s.guild_id = %s
            """,
            (guild_id,),
        )
        row = cursor.fetchone()
        if not row or not row.get("enabled"):
            return None
        cursor.execute("SELECT kind, value FROM discord_antispam_exemptions WHERE settings_id = %s", (row["id"],))
        exemptions = cursor.fetchall() or []
    return settings_from_row(row, exemptions, _staff_roles(guild_id))


def exempt_role_ids(guild_id: int) -> set[int] | None:
    """Exempt roles even while the module is off, or None when it was never configured."""

    with _connection() as cursor:
        cursor.execute("SELECT id FROM discord_antispam_settings WHERE guild_id = %s", (guild_id,))
        row = cursor.fetchone()
        if not row:
            return None
        cursor.execute(
            "SELECT value FROM discord_antispam_exemptions WHERE settings_id = %s AND kind = 'ROLE'", (row["id"],))
        return {int(item["value"]) for item in cursor.fetchall() or []}


class ExemptionLimitError(Exception):
    pass


def set_role_exemption(guild_id: int, role_id: int, exempt: bool) -> None:
    with _connection() as cursor:
        # The site rewrites the whole list under this same lock.
        cursor.execute("SELECT guild_id FROM community_discord WHERE guild_id = %s FOR UPDATE", (guild_id,))
        cursor.fetchall()
        cursor.execute("SELECT id FROM discord_antispam_settings WHERE guild_id = %s", (guild_id,))
        row = cursor.fetchone()
        if not row:
            raise LookupError("antispam_not_configured")
        key = (row["id"], str(role_id))
        if not exempt:
            cursor.execute(
                "DELETE FROM discord_antispam_exemptions WHERE settings_id = %s AND kind = 'ROLE' AND value = %s", key)
            return
        cursor.execute(
            "SELECT value FROM discord_antispam_exemptions WHERE settings_id = %s AND kind = 'ROLE'", (row["id"],))
        current = {str(item["value"]) for item in cursor.fetchall() or []}
        if str(role_id) in current:
            return
        if len(current) >= MAX_ROLE_EXEMPTIONS:
            raise ExemptionLimitError
        cursor.execute(
            "INSERT INTO discord_antispam_exemptions (settings_id, kind, value) VALUES (%s, 'ROLE', %s)", key)


class SettingsCache:
    def __init__(self, loader=load_settings, ttl: float = SETTINGS_TTL, clock=time.monotonic):
        self._loader = loader
        self._ttl = ttl
        self._clock = clock
        self._items: dict[int, tuple[float, Settings | None]] = {}

    def get(self, guild_id: int) -> Settings | None:
        now = self._clock()
        cached = self._items.get(guild_id)
        if cached and cached[0] > now:
            return cached[1]
        try:
            value = self._loader(guild_id)
        except Exception:
            log.exception("Anti-spam: falha ao ler a configuração de %s", guild_id)
            # Keep the last known state for a while instead of hammering the database.
            value = cached[1] if cached else None
        self._items[guild_id] = (now + self._ttl, value)
        return value


# ------------------------------------------------------------------ pure detection


def repeat_key(content: str, attachments: list[tuple[str, int]]) -> str | None:
    """Hash of the normalized text plus attachments; None for short chatter like "oi"."""

    text = unicodedata.normalize("NFKC", content or "").translate(ZERO_WIDTH).casefold()
    text = " ".join(text.split())
    if len(text) < 6 and not attachments and not URL_RE.search(text):
        return None
    raw = text + "|" + "|".join(f"{name}:{size}" for name, size in sorted(attachments))
    return hashlib.sha256(raw.encode()).hexdigest()


def mention_count(raw_mentions: list[int], raw_role_mentions: list[int], author_id: int) -> int:
    return len({m for m in raw_mentions if m != author_id}) + len(set(raw_role_mentions))


def invite_codes(content: str) -> list[str]:
    seen: list[str] = []
    for code in INVITE_RE.findall(content or ""):
        if code not in seen:
            seen.append(code)
    return seen


@dataclass
class Entry:
    at: float
    channel_id: int
    message_id: int
    key: str | None


@dataclass
class Detection:
    kind: str
    messages: list[tuple[int, int]]  # (channel_id, message_id)


@dataclass
class Tracker:
    """Recent messages per (guild, member). Only ids and hashes are kept."""

    entries: dict[tuple[int, int], deque] = field(default_factory=dict)
    cooldown: dict[tuple[int, int], float] = field(default_factory=dict)
    _seen: int = 0

    def in_cooldown(self, guild_id: int, user_id: int, now: float) -> bool:
        until = self.cooldown.get((guild_id, user_id))
        return until is not None and until > now

    def start_cooldown(self, guild_id: int, user_id: int, now: float) -> None:
        self.cooldown[(guild_id, user_id)] = now + COOLDOWN
        self.entries.pop((guild_id, user_id), None)

    def observe(self, settings: Settings, user_id: int, entry: Entry) -> Detection | None:
        key = (settings.guild_id, user_id)
        window = settings.window
        if window <= 0:
            return None
        items = self.entries.setdefault(key, deque(maxlen=MAX_TRACKED))
        items.append(entry)
        while items and entry.at - items[0].at > window:
            items.popleft()
        self._seen += 1
        if self._seen % 500 == 0:
            self.prune(entry.at)

        if settings.flood:
            count, seconds = settings.flood
            recent = [item for item in items if entry.at - item.at <= seconds]
            if len(recent) >= count:
                return Detection("FLOOD", [(item.channel_id, item.message_id) for item in recent])
        if settings.repeat and entry.key:
            count, seconds = settings.repeat
            same = [item for item in items if item.key == entry.key and entry.at - item.at <= seconds]
            if len(same) >= count:
                return Detection("REPEAT", [(item.channel_id, item.message_id) for item in same])
        return None

    def prune(self, now: float, horizon: float = 600.0) -> None:
        for key in [k for k, items in self.entries.items() if not items or now - items[-1].at > horizon]:
            del self.entries[key]
        for key in [k for k, until in self.cooldown.items() if until <= now]:
            del self.cooldown[key]


def timeout_minutes(settings: Settings, previous_incidents: int) -> int:
    minutes = settings.timeout_minutes
    if settings.escalate and previous_incidents > 0:
        minutes = minutes * (2 ** min(previous_incidents, 15))
    return min(minutes, MAX_TIMEOUT)


def is_exempt(settings: Settings, member: Any, channel: Any) -> bool:
    if getattr(member, "bot", False):
        return True
    guild = getattr(member, "guild", None)
    if guild is not None and getattr(guild, "owner_id", None) == member.id:
        return True
    perms = getattr(member, "guild_permissions", None)
    if perms is not None and (perms.administrator or perms.manage_guild or perms.manage_messages):
        return True
    role_ids = {role.id for role in getattr(member, "roles", [])}
    if role_ids & (settings.exempt_roles | settings.staff_roles):
        return True
    places = {getattr(channel, "id", None), getattr(channel, "parent_id", None), getattr(channel, "category_id", None)}
    parent = getattr(channel, "parent", None)
    if parent is not None:
        places.add(getattr(parent, "category_id", None))
    return bool(places & settings.exempt_channels)


# ------------------------------------------------------------------ invites


class InviteResolver:
    """Which server an invite code points to, cached. None = unknown or expired invite."""

    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._items: dict[str, tuple[float, int | None]] = {}

    async def guild_of(self, bot: Any, code: str) -> int | None:
        now = self._clock()
        cached = self._items.get(code)
        if cached and cached[0] > now:
            return cached[1]
        try:
            invite = await bot.fetch_invite(code, with_counts=False, with_expiration=False)
            guild = getattr(invite, "guild", None)
            value = getattr(guild, "id", None)
            self._items[code] = (now + INVITE_TTL, value)
        except discord.NotFound:
            value = None
            self._items[code] = (now + INVITE_MISS_TTL, None)
        # Other HTTP errors (rate limits, outages) propagate: we must not punish on our own failure.
        return value

    async def is_outside(self, bot: Any, settings: Settings, code: str) -> bool:
        if code in settings.allowed_invites:
            return False
        target = await self.guild_of(bot, code)
        if target == settings.guild_id:
            return False
        for allowed in settings.allowed_invites:
            try:
                if target is not None and await self.guild_of(bot, allowed) == target:
                    return False
            except discord.HTTPException:
                continue
        return True


# ------------------------------------------------------------------ storage


def previous_incidents(guild_id: int, user_id: int) -> int:
    with _connection() as cursor:
        cursor.execute(
            "SELECT COUNT(*) AS total FROM discord_antispam_incidents WHERE guild_id = %s AND user_id = %s"
            f" AND created_at > UTC_TIMESTAMP(6) - INTERVAL {ESCALATION_WINDOW_HOURS} HOUR",
            (guild_id, user_id),
        )
        row = cursor.fetchone() or {}
        return int(row.get("total") or 0)


def record_incident(guild_id: int, user_id: int, user_name: str | None, kind: str, channel_id: int,
                    deleted: int, minutes: int | None, error: str | None) -> None:
    with _connection() as cursor:
        cursor.execute(
            """
            INSERT INTO discord_antispam_incidents
              (guild_id, user_id, user_name, kind, channel_id, deleted_count, timeout_minutes, action_error, created_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, UTC_TIMESTAMP(6))
            """,
            (guild_id, user_id, (user_name or "")[:100] or None, kind, channel_id, min(deleted, 32767), minutes,
             (error or "")[:255] or None),
        )


def purge_old_incidents(days: int = 30) -> int:
    with _connection() as cursor:
        cursor.execute(
            f"DELETE FROM discord_antispam_incidents WHERE created_at < UTC_TIMESTAMP(6) - INTERVAL {int(days)} DAY"
            " LIMIT 5000"
        )
        return cursor.rowcount or 0


# ------------------------------------------------------------------ actions


async def delete_messages(guild: discord.Guild, messages: list[tuple[int, int]]) -> tuple[int, str | None]:
    by_channel: dict[int, list[int]] = {}
    for channel_id, message_id in messages:
        ids = by_channel.setdefault(channel_id, [])
        if message_id not in ids:
            ids.append(message_id)
    deleted, error = 0, None
    for channel_id, ids in by_channel.items():
        channel = guild.get_channel_or_thread(channel_id)
        if channel is None:
            continue
        try:
            if len(ids) == 1:
                await channel.get_partial_message(ids[0]).delete()
            else:
                await channel.delete_messages([discord.Object(id=i) for i in ids[:100]])
            deleted += len(ids)
        except discord.NotFound:
            deleted += len(ids)  # already gone
        except discord.Forbidden:
            error = "Sem permissão para apagar mensagens"
        except discord.HTTPException:
            log.exception("Anti-spam: falha ao apagar mensagens em %s", channel_id)
            error = error or "Falha ao apagar mensagens"
    return deleted, error


def reason_text(kind: str, channel: Any, deleted: int, minutes: int, previous: int) -> str:
    where = f" em #{getattr(channel, 'name', 'canal')}" if channel is not None else ""
    repeat = f"; {previous + 1}ª ocorrência em 24 h" if previous else ""
    return f"Anti-spam: {KIND_LABELS.get(kind, kind)}{where}; {deleted} mensagem(ns) apagada(s){repeat}"[:500]


async def punish(member: discord.Member, settings: Settings, minutes: int, reason: str) -> str | None:
    guild = member.guild
    me = guild.me
    if me is None or not me.guild_permissions.moderate_members:
        return "Sem permissão de Moderar membros"
    if member.top_role >= me.top_role:
        return "O cargo da pessoa está acima do Coddy"
    try:
        await member.timeout(timedelta(minutes=minutes), reason=reason)
    except discord.Forbidden:
        return "O Discord recusou o castigo"
    except discord.HTTPException:
        log.exception("Anti-spam: falha ao castigar %s em %s", member.id, guild.id)
        return "Falha ao aplicar o castigo"
    return None


async def report_failure(member: discord.Member, kind: str, channel: Any, deleted: int, error: str) -> None:
    """The timeout log only appears when a timeout happens; say it when it could not."""

    from core.database import getLogConfig
    from core.log_layout import user_log, write_log

    try:
        config = getLogConfig(member.guild.id, "mute")
        if not config or not config.get("enabled") or not config.get("log_channel"):
            return
        target = member.guild.get_channel_or_thread(int(config["log_channel"]))
        if target is None:
            return
        entry = user_log("Anti-spam: castigo não aplicado", discord.Color.orange(), member)
        entry.add_block("Motivo", KIND_LABELS.get(kind, kind) + (f" em {channel.mention}" if channel else ""))
        entry.add_block("Mensagens apagadas", str(deleted))
        entry.add_block("Problema", error)
        await write_log(target, [entry])
    except Exception:
        log.exception("Anti-spam: falha ao registrar no log de %s", member.guild.id)
