"""Groups quick role changes of a member into a single log entry."""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

import discord

LOG_TYPE = "role"
# Send once the member stops changing for this long...
QUIET_SECONDS = 30.0
# ...but never hold a busy member for longer than this.
MAX_WAIT_SECONDS = 180.0
MAX_EMBEDS = 10
# Discord counts every embed of a message towards a 6000 character limit.
MAX_MESSAGE_CHARS = 5500
FIELD_LIMIT = 1024


@dataclass
class PendingRoleChange:
    member_id: int
    first_at: float
    last_at: float
    name: str = ""
    avatar_url: str | None = None
    # role id -> [name, first move, last move]; True means added.
    roles: dict[int, list[Any]] = field(default_factory=dict)
    # author id -> reasons, in the order they happened.
    authors: dict[int, list[str]] = field(default_factory=dict)

    @property
    def due_at(self) -> float:
        return min(self.last_at + QUIET_SECONDS, self.first_at + MAX_WAIT_SECONDS)

    def split(self) -> tuple[list[tuple[int, str]], list[tuple[int, str]], list[tuple[int, str]]]:
        """Added, removed and the ones that went back to how they were."""
        added, removed, reverted = [], [], []
        for role_id, (name, first, last) in self.roles.items():
            (reverted if first != last else added if last else removed).append((role_id, name))
        return added, removed, reverted


class RoleChangeBuffer:
    """In-memory only and always keyed by guild, so servers never mix."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self.clock = clock
        self._guilds: dict[int, dict[int, PendingRoleChange]] = {}

    def _entry(self, guild_id: int, member_id: int) -> PendingRoleChange:
        moment = self.clock()
        entry = self._guilds.setdefault(guild_id, {}).setdefault(
            member_id, PendingRoleChange(member_id, moment, moment))
        entry.last_at = moment
        return entry

    def record(self, before: discord.Member, after: discord.Member) -> bool:
        old = {role.id: role.name for role in before.roles}
        new = {role.id: role.name for role in after.roles}
        moves = [(role_id, name, True) for role_id, name in new.items() if role_id not in old]
        moves += [(role_id, name, False) for role_id, name in old.items() if role_id not in new]
        if not moves:
            return False
        entry = self._entry(after.guild.id, after.id)
        entry.name = str(after)
        entry.avatar_url = after.display_avatar.url
        for role_id, name, added in moves:
            known = entry.roles.setdefault(role_id, [name, added, added])
            known[2] = added
        return True

    def record_author(self, guild_id: int, member_id: int, author_id: int, reason: str | None) -> None:
        # Discord may deliver the audit entry before or after the member update.
        reasons = self._entry(guild_id, member_id).authors.setdefault(author_id, [])
        if reason and reason not in reasons:
            reasons.append(reason)

    def guild_ids(self) -> list[int]:
        return list(self._guilds)

    def next_due(self, guild_id: int) -> float | None:
        return min((entry.due_at for entry in self._guilds.get(guild_id, {}).values()), default=None)

    def take(self, guild_id: int, *, everything: bool = False) -> list[PendingRoleChange]:
        """Remove and return what is ready; author-only entries are dropped."""
        entries = self._guilds.get(guild_id, {})
        moment = self.clock()
        ready = [entry for entry in entries.values() if everything or entry.due_at <= moment]
        for entry in ready:
            del entries[entry.member_id]
        if not entries:
            self._guilds.pop(guild_id, None)
        return [entry for entry in ready if entry.roles]


def _role_lines(guild: discord.Guild, roles: list[tuple[int, str]]) -> str:
    text = ""
    for index, (role_id, name) in enumerate(roles):
        # A role deleted while waiting would show as an unknown mention.
        line = f"<@&{role_id}>" if guild.get_role(role_id) else discord.utils.escape_markdown(name)
        rest = f"\ne mais {len(roles) - index}"
        if len(text) + len(line) + 1 + len(rest) > FIELD_LIMIT:
            return text + rest
        text += ("\n" if text else "") + line
    return text


def build_role_change_embed(guild: discord.Guild, entry: PendingRoleChange) -> discord.Embed:
    added, removed, reverted = entry.split()
    color = discord.Color.green() if added and not removed else (
        discord.Color.red() if removed and not added else discord.Color.blurple())
    embed = discord.Embed(title="Alteração de cargos", description=f"<@{entry.member_id}>",
                          color=color, timestamp=discord.utils.utcnow())
    embed.set_author(name=entry.name[:256], icon_url=entry.avatar_url)
    embed.set_footer(text=f"ID: {entry.member_id}")
    for title, roles in (("Adicionados", added), ("Removidos", removed), ("Mudaram e voltaram ao que eram", reverted)):
        if roles:
            embed.add_field(name=f"{title} ({len(roles)})", value=_role_lines(guild, roles), inline=False)
    if entry.authors:
        lines = []
        for author_id, reasons in entry.authors.items():
            reason = discord.utils.escape_markdown("; ".join(reasons))
            if len(reason) > 200:
                reason = reason[:199] + "…"
            lines.append(f"<@{author_id}>" + (f": {reason}" if reason else ""))
        embed.add_field(name="Feito por", value="\n".join(lines[:4]), inline=False)
    return embed


def pack_embeds(embeds: Iterable[discord.Embed]) -> list[list[discord.Embed]]:
    """One message carries several members, so bulk changes do not flood the channel."""
    messages: list[list[discord.Embed]] = []
    size = 0
    for embed in embeds:
        if not messages or len(messages[-1]) == MAX_EMBEDS or size + len(embed) > MAX_MESSAGE_CHARS:
            messages.append([])
            size = 0
        messages[-1].append(embed)
        size += len(embed)
    return messages
