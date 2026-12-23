"""Groups quick role changes of a member into a single log entry."""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

import discord

from core.user_log_embed import add_authors, new_user_log, user_label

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

    def moves(self) -> list[tuple[str, bool]]:
        """Added, then removed; a role that went back to how it was shows both moves in order."""
        added, removed, reverted = [], [], []
        for name, first, last in self.roles.values():
            if first != last:
                reverted += [(name, first), (name, last)]
            else:
                (added if last else removed).append((name, last))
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
        entry.name = user_label(after)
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


def _role_diff(moves: list[tuple[str, bool]]) -> str:
    """Discord paints "+" lines green and "-" lines red; mentions do not work inside the block."""
    lines: list[str] = []
    size = 0
    for index, (name, added) in enumerate(moves):
        # A backtick in the name could close the block.
        line = f"{'+' if added else '-'} {' '.join(name.replace('`', 'ˋ').split())}"
        if size + len(line) > LIST_LIMIT:
            lines.append(f"e mais {len(moves) - index}")
            break
        lines.append(line)
        size += len(line) + 1
    return "```diff\n" + "\n".join(lines) + "\n```"


def build_role_change_embed(entry: PendingRoleChange) -> discord.Embed:
    moves = entry.moves()
    kinds = {added for _, added in moves}
    color = discord.Color.blurple() if len(kinds) > 1 else discord.Color.green() if True in kinds else discord.Color.red()
    embed = new_user_log("Alteração de cargos", color, user_id=entry.member_id, label=entry.name, avatar_url=entry.avatar_url)
    embed.description = _role_diff(moves)
    add_authors(embed, entry.member_id, entry.authors)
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
