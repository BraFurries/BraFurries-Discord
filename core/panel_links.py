"""Admin commands whose settings moved to the Coddy site point there instead of
writing the database directly (Discord#11/#19): the site goes through the API,
which checks permissions and records the change in the server's Activity."""

from __future__ import annotations

import asyncio
import logging

from core.guild_welcome import SITE_URL, panel_url

logger = logging.getLogger(__name__)


def _community_id(guild_id: int) -> int | None:
    from core.database import getCommunityId

    try:
        return getCommunityId(guild_id)
    except Exception:  # unlinked guild or database hiccup: fall back to the server list
        logger.info("Comunidade não encontrada para o link do painel (guild=%s)", guild_id)
        return None


def section_url(guild_id: int | None, section: str, community_id: int | None = None) -> str:
    if not guild_id:
        return f"{SITE_URL}/servidores"
    base = panel_url(community_id, guild_id)
    return f"{base}/{section}" if community_id else base


async def moved_to_panel_message(guild_id: int | None, label: str, section: str) -> str:
    community_id = await asyncio.to_thread(_community_id, guild_id) if guild_id else None
    url = section_url(guild_id, section, community_id)
    return (
        f"⚙️ **{label}** agora se configura pelo painel do Coddy, "
        f"onde a mudança fica registrada na Atividade do servidor:\n{url}"
    )
