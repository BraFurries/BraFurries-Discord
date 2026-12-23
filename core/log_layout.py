"""One look for every Coddy log: what happened, a line, the details and the small print.

The dividing line only exists in Discord's Components V2 messages, which discord.py 2.3.2
cannot build, so the payload goes through the library's own HTTP client (same rate limits).
"""
from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import discord

logger = logging.getLogger(__name__)
IS_COMPONENTS_V2 = 1 << 15
CONTAINER, SECTION, TEXT, THUMBNAIL, SEPARATOR = 17, 9, 10, 11, 14
# Discord's limits for one message, with some room left in the text.
MAX_COMPONENTS = 40
MAX_TEXT = 3900
MAX_BLOCK = 1024
MAX_AUTHORS = 4
MAX_REASON = 180


def user_label(user: Any) -> str:
    """Display name with the username in parentheses, or only one when they match."""
    username = getattr(user, "name", None) or f"Usuário {getattr(user, 'id', 'desconhecido')}"
    display = getattr(user, "display_name", None) or username
    return username if display == username else f"{display} ({username})"


def _cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit - 1] + "…"


@dataclass
class LogLayout:
    title: str
    color: discord.Color
    user_id: int | None = None
    label: str = ""
    avatar_url: str | None = None
    # Above the line: where it happened or to whom.
    top: list[str] = field(default_factory=list)
    # Below the line. Each one is its own component, so broken markdown never leaks into the next.
    blocks: list[str] = field(default_factory=list)
    shows_member: bool = False
    created_at: datetime = field(default_factory=discord.utils.utcnow)

    def add_member(self) -> None:
        self.top.append(f"Membro: <@{self.user_id}>")
        self.shows_member = True

    def add_block(self, name: str, value: str) -> None:
        self.blocks.append(f"**{name}**\n{_cut(value, MAX_BLOCK)}")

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

    @property
    def header(self) -> str:
        name = f"**{discord.utils.escape_markdown(_cut(self.label, 200))}**\n" if self.label else ""
        return "\n".join([f"{name}### {self.title}", *self.top])

    @property
    def footer(self) -> str:
        if self.user_id is None:
            return ""
        # The mention opens the server profile; the timestamp follows each viewer's clock.
        member = "" if self.shows_member else f"<@{self.user_id}> • "
        return f"-# {member}ID: {self.user_id} • <t:{int(self.created_at.timestamp())}:f>"

    def texts(self) -> list[str]:
        """Header, blocks and footer, always within the text limit of one message."""
        footer = self.footer
        room = MAX_TEXT - len(self.header) - len(footer)
        blocks = []
        for block in self.blocks:
            if room <= 1:
                break
            blocks.append(_cut(block, room))
            room -= len(blocks[-1])
        return [self.header, *blocks, *([footer] if footer else [])]

    def to_component(self) -> dict[str, Any]:
        header, *details = [{"type": TEXT, "content": text} for text in self.texts()]
        if self.avatar_url:
            header = {"type": SECTION, "components": [header],
                      "accessory": {"type": THUMBNAIL, "media": {"url": self.avatar_url}}}
        divider = [{"type": SEPARATOR, "divider": True, "spacing": 1}] if details else []
        return {"type": CONTAINER, "accent_color": self.color.value, "components": [header, *divider, *details]}

    def to_embed(self) -> dict[str, Any]:
        embed = discord.Embed(title=self.title, color=self.color, timestamp=self.created_at,
                              description="\n\n".join(["\n".join(self.top), *self.texts()[1:]]).strip())
        if self.label:
            embed.set_author(name=self.label[:256], icon_url=self.avatar_url)
        return embed.to_dict()


def user_log(title: str, color: discord.Color, user: Any) -> LogLayout:
    avatar = getattr(user, "display_avatar", None)
    return LogLayout(title, color, user.id, user_label(user), avatar.url if avatar else None)


def _count(component: dict[str, Any]) -> int:
    children = [*component.get("components", ()), *([component["accessory"]] if "accessory" in component else [])]
    return 1 + sum(map(_count, children))


def pack_logs(logs: Sequence[LogLayout]) -> list[list[LogLayout]]:
    """One message carries several people, so bulk changes do not flood the channel."""
    messages: list[list[LogLayout]] = []
    components = size = 0
    for log in logs:
        count, length = _count(log.to_component()), sum(map(len, log.texts()))
        if not messages or components + count > MAX_COMPONENTS or size + length > MAX_TEXT:
            messages.append([])
            components = size = 0
        messages[-1].append(log)
        components += count
        size += length
    return messages


async def write_log(channel: Any, logs: Sequence[LogLayout], message_id: int | None = None) -> int:
    """Send the logs in one message, or update an existing one, and return its id."""
    http = channel._state.http
    if message_id is None:
        route = discord.http.Route("POST", "/channels/{channel_id}/messages", channel_id=channel.id)
        clean: dict[str, Any] = {}
    else:
        route = discord.http.Route("PATCH", "/channels/{channel_id}/messages/{message_id}",
                                   channel_id=channel.id, message_id=message_id)
        # A call log that started as an embed becomes the new format on its next update.
        clean = {"content": None, "embeds": []}
    # Unlike embeds, these texts would notify whoever they mention.
    quiet = {"allowed_mentions": {"parse": []}}
    try:
        data = await http.request(route, json={
            **clean, **quiet, "flags": IS_COMPONENTS_V2, "components": [log.to_component() for log in logs]})
    except discord.HTTPException as exc:
        if exc.status != 400:
            raise
        # A log must not be lost because Discord refused the layout.
        logger.error("Log layout refused, using an embed: channel=%s code=%s", channel.id, exc.code)
        data = await http.request(route, json={**quiet, "embeds": [log.to_embed() for log in logs]})
    return int(data["id"])
