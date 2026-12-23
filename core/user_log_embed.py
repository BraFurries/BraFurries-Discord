"""One look for every log about a person: who it is on top, who did it at the end."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

import discord

MAX_AUTHORS = 4
MAX_REASON = 180


def user_label(user: Any) -> str:
    """Display name with the username in parentheses, or only one when they match."""
    username = getattr(user, "name", None) or f"Usuário {getattr(user, 'id', 'desconhecido')}"
    display = getattr(user, "display_name", None) or username
    return username if display == username else f"{display} ({username})"


def new_user_log(title: str, color: discord.Color, *, user_id: int, label: str, avatar_url: str | None) -> discord.Embed:
    # Aware UTC: Discord converts to each viewer. A naive local time would be shifted by the host zone.
    embed = discord.Embed(title=title, color=color, timestamp=discord.utils.utcnow())
    # The name opens the profile, so the body needs no mention of the same person.
    embed.set_author(name=label[:256], icon_url=avatar_url, url=f"https://discord.com/users/{user_id}")
    embed.set_footer(text=f"ID: {user_id}")
    return embed


def user_log(title: str, color: discord.Color, user: Any) -> discord.Embed:
    avatar = getattr(user, "display_avatar", None)
    return new_user_log(title, color, user_id=user.id, label=user_label(user), avatar_url=avatar.url if avatar else None)


def add_authors(embed: discord.Embed, user_id: int, authors: Mapping[int, Sequence[str]]) -> None:
    """Add "Feito por" unless the person acted alone on themselves."""
    if not any(author_id != user_id for author_id in authors):
        return
    lines = []
    for author_id, reasons in list(authors.items())[:MAX_AUTHORS]:
        reason = " ".join("; ".join(reasons).split())
        reason = discord.utils.escape_markdown(reason[:MAX_REASON - 1] + "…" if len(reason) > MAX_REASON else reason)
        person = "A própria pessoa" if author_id == user_id else f"<@{author_id}>"
        lines.append(f"{person}: {reason}" if reason else person)
    embed.add_field(name="Feito por", value="\n".join(lines)[:1024], inline=False)
