"""One look for every Coddy log: what happened, a line, the details and who it is about.

Plain embeds on purpose: only they show the small picture beside the name. Discord has no
dividing line for embeds, so it is drawn with text.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import discord

# Short enough to stay on one line on a phone.
DIVIDER = "-# " + "─" * 24
MAX_EMBEDS = 10
# Discord counts every embed of a message towards a 6000 character limit.
MAX_MESSAGE_CHARS = 5500
FIELD_LIMIT = 1024
MAX_AUTHORS = 4
MAX_REASON = 180


def user_label(user: Any) -> str:
    """Display name with the username in parentheses, or only one when they match."""
    username = getattr(user, "name", None) or f"Usuário {getattr(user, 'id', 'desconhecido')}"
    display = getattr(user, "display_name", None) or username
    return username if display == username else f"{display} ({username})"


def _cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _close_code(text: str) -> str:
    """A message cut inside a code block would swallow what comes after it."""
    return text + "\n```" if text.count("```") % 2 else text


@dataclass
class LogLayout:
    title: str
    color: discord.Color
    user_id: int | None = None
    label: str = ""
    avatar_url: str | None = None
    # Above the line: where it happened.
    top: list[str] = field(default_factory=list)
    # Right below the line, for logs that are one list.
    body: str = ""
    # Named details. Each one is its own field, so broken markdown never leaks into the next.
    blocks: list[tuple[str, str]] = field(default_factory=list)
    created_at: datetime = field(default_factory=discord.utils.utcnow)

    def add_block(self, name: str, value: str) -> None:
        self.blocks.append((name, value))

    def add_authors(self, authors: Mapping[int, Sequence[str]]) -> None:
        """Add "Feito por" unless the person acted alone on themselves."""
        if not any(author_id != self.user_id for author_id in authors):
            return
        lines = []
        for author_id, reasons in list(authors.items())[:MAX_AUTHORS]:
            reason = discord.utils.escape_markdown(_cut(" ".join("; ".join(reasons).split()), MAX_REASON))
            person = "A própria pessoa" if author_id == self.user_id else f"<@{author_id}>"
            lines.append(f"{person}: {reason}" if reason else person)
        self.add_block("Feito por", "\n".join(lines))

    def to_embed(self) -> discord.Embed:
        embed = discord.Embed(title=self.title[:256], color=self.color, timestamp=self.created_at)
        description = "\n".join([*self.top, DIVIDER, *([self.body] if self.body else [])])
        if self.user_id is None:
            member = ""
        else:
            embed.set_author(name=self.label[:256], icon_url=self.avatar_url)
            embed.set_footer(text=f"ID: {self.user_id}")
            # Footers are plain text; this small line sits right above and opens the server profile.
            member = f"\n-# <@{self.user_id}>"
        embed.description = _cut(description, 4000) + ("" if self.blocks else member)
        for index, (name, value) in enumerate(self.blocks):
            tail = member if index == len(self.blocks) - 1 else ""
            embed.add_field(name=name, value=_close_code(_cut(value, FIELD_LIMIT - len(tail) - 4)) + tail, inline=False)
        return embed


def user_log(title: str, color: discord.Color, user: Any) -> LogLayout:
    avatar = getattr(user, "display_avatar", None)
    return LogLayout(title, color, user.id, user_label(user), avatar.url if avatar else None)


def pack_logs(logs: Sequence[LogLayout]) -> list[list[LogLayout]]:
    """One message carries several people, so bulk changes do not flood the channel."""
    messages: list[list[LogLayout]] = []
    size = 0
    for log in logs:
        length = len(log.to_embed())
        if not messages or len(messages[-1]) == MAX_EMBEDS or size + length > MAX_MESSAGE_CHARS:
            messages.append([])
            size = 0
        messages[-1].append(log)
        size += length
    return messages


async def write_log(channel: Any, logs: Sequence[LogLayout], message_id: int | None = None) -> int:
    """Send the logs in one message, or update an existing one, and return its id."""
    embeds = [log.to_embed() for log in logs]
    if message_id is None:
        return (await channel.send(embeds=embeds, allowed_mentions=discord.AllowedMentions.none())).id
    await channel.get_partial_message(message_id).edit(content=None, embeds=embeds)
    return message_id
