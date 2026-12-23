"""Groups quick role changes of a member into a single log entry."""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable

import discord

from core.log_layout import LogLayout, user_label

LOG_TYPE = "role"
# Send once the member stops changing for this long...
QUIET_SECONDS = 15.0
# ...but never hold a busy member for longer than this.
MAX_WAIT_SECONDS = 180.0
LIST_LIMIT = 1500


# (guild, member, role) -> until when. Mass adjustments made by Coddy itself would bury the log.
_silenced: dict[tuple[int, int, int], float] = {}


def silence_roles(guild_id: int, member_id: int, role_ids: list[int], seconds: float = 60.0) -> None:
    moment = time.monotonic()
    for key in [key for key, until in _silenced.items() if until < moment]:
        del _silenced[key]
    _silenced.update({(guild_id, member_id, role_id): moment + seconds for role_id in role_ids})


def _is_silenced(guild_id: int, member_id: int, role_id: int) -> bool:
    return _silenced.get((guild_id, member_id, role_id), 0.0) > time.monotonic()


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
        moves = [move for move in moves if not _is_silenced(after.guild.id, after.id, move[0])]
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


def build_role_change_log(entry: PendingRoleChange) -> LogLayout:
    moves = entry.moves()
    kinds = {added for _, added in moves}
    color = discord.Color.blurple() if len(kinds) > 1 else discord.Color.green() if True in kinds else discord.Color.red()
    log = LogLayout("Alteração de cargos", color, entry.member_id, entry.name, entry.avatar_url)
    log.blocks.append(_role_diff(moves))
    log.add_authors(entry.authors)
    return log
