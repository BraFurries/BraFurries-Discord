"""Groups quick role changes of a member into a single log entry."""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

import discord

LOG_TYPE = "role"
# Send once the member stops changing for this long...
QUIET_SECONDS = 15.0
# ...but never hold a busy member for longer than this.
MAX_WAIT_SECONDS = 180.0
MAX_EMBEDS = 10
# Discord counts every embed of a message towards a 6000 character limit.
MAX_MESSAGE_CHARS = 5500
LIST_LIMIT = 2000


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

    def moves(self) -> list[tuple[int, str, bool]]:
        """Added, then removed; a role that went back to how it was shows both moves in order."""
        added, removed, reverted = [], [], []
        for role_id, (name, first, last) in self.roles.items():
            if first != last:
                reverted += [(role_id, name, first), (role_id, name, last)]
            else:
                (added if last else removed).append((role_id, name, last))
        return added + removed + reverted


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
        entry.name = after.display_name if after.display_name == after.name else f"{after.display_name} ({after.name})"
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


def _role_lines(guild: discord.Guild, moves: list[tuple[int, str, bool]]) -> str:
    text = ""
    for index, (role_id, name, added) in enumerate(moves):
        # A role deleted while waiting would show as an unknown mention.
        role = f"<@&{role_id}>" if guild.get_role(role_id) else discord.utils.escape_markdown(name)
        line = f"{'➕' if added else '➖'} {role}"
        rest = f"\ne mais {len(moves) - index}"
        if len(text) + len(line) + 1 + len(rest) > LIST_LIMIT:
            return text + rest
        text += ("\n" if text else "") + line
    return text


def _authors_text(guild: discord.Guild, entry: PendingRoleChange) -> str:
    people = []
    for author_id, reasons in list(entry.authors.items())[:4]:
        member = guild.get_member(author_id)
        reason = "; ".join(reasons)
        reason = reason[:119] + "…" if len(reason) > 120 else reason
        people.append((member.display_name if member else str(author_id)) + (f" ({reason})" if reason else ""))
    return "Por " + ", ".join(people) if people else ""


def build_role_change_embed(guild: discord.Guild, entry: PendingRoleChange) -> discord.Embed:
    moves = entry.moves()
    kinds = {added for _, _, added in moves}
    color = discord.Color.blurple() if len(kinds) > 1 else discord.Color.green() if True in kinds else discord.Color.red()
    embed = discord.Embed(description=_role_lines(guild, moves), color=color, timestamp=discord.utils.utcnow())
    # Names instead of mentions: the link still opens the profile.
    embed.set_author(name=entry.name[:256], icon_url=entry.avatar_url,
                     url=f"https://discord.com/users/{entry.member_id}")
    embed.set_footer(text=" • ".join(filter(None, (_authors_text(guild, entry), f"ID: {entry.member_id}"))))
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
