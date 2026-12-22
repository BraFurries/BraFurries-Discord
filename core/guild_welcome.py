"""Welcome DM to whoever added the Coddy to a server (launch onboarding).

Introduces the Coddy site, links straight to the new server's panel and lists
the first steps (the same ones shown in the site's "Primeiros passos" card).
Best effort: never blocks or fails the guild join. The adder comes from the
audit log (needs "View Audit Log"); otherwise the server owner gets it.
"""

from __future__ import annotations

import logging
import time
from typing import Any

import discord

logger = logging.getLogger(__name__)

SITE_URL = "https://coddy.brafurries.com.br"
_RESEND_AFTER_SECONDS = 24 * 3600
_sent_at: dict[int, float] = {}


def panel_url(community_id: Any, guild_id: int) -> str:
    if isinstance(community_id, int) and not isinstance(community_id, bool) and community_id > 0:
        return f"{SITE_URL}/servidores/{community_id}/{guild_id}"
    return f"{SITE_URL}/servidores"


def build_welcome(guild_name: str, member_name: str | None, url: str) -> discord.Embed:
    greeting = f"Oi, {member_name}!" if member_name else "Oi!"
    embed = discord.Embed(
        title=f"O Coddy chegou ao {guild_name} 🎉",
        description=(
            f"{greeting} Obrigado por adicionar o Coddy.\n\n"
            "Tudo do Coddy se configura pelo site, sem precisar decorar comandos. "
            "Entre com a mesma conta do Discord e o servidor já aparece lá:\n"
            f"**[Abrir o painel do servidor]({url})**"
        ),
        color=0x29B6E8,
    )
    embed.add_field(
        name="Primeiros passos",
        value=(
            "1. Dê ao cargo do Coddy a permissão de **Administrador** e coloque-o acima dos outros cargos.\n"
            "2. Defina os **cargos da equipe** (Moderação & Acesso).\n"
            "3. Ative os **logs** do servidor.\n"
            "4. Configure a **Portaria**, se quiser aprovar a entrada de novos membros."
        ),
        inline=False,
    )
    embed.add_field(
        name="Ajuda",
        value=(
            f"[Documentação]({SITE_URL}/docs) · [Termos de Uso]({SITE_URL}/termos) · "
            f"[Privacidade]({SITE_URL}/privacidade)"
        ),
        inline=False,
    )
    embed.set_footer(text="Coddy · um projeto da BraFurries")
    return embed


async def _who_added(guild: discord.Guild, bot_user_id: int) -> discord.abc.User | None:
    try:
        async for entry in guild.audit_logs(limit=10, action=discord.AuditLogAction.bot_add):
            if getattr(entry.target, "id", None) == bot_user_id and entry.user and not entry.user.bot:
                return entry.user
    except (discord.Forbidden, discord.HTTPException):
        pass  # no "View Audit Log": fall back to the owner
    return None


async def send_welcome(bot: Any, guild: discord.Guild, community_id: Any = None, *, now: float | None = None) -> bool:
    """DM the adder (or the owner). Returns True when a DM was delivered."""

    now = time.monotonic() if now is None else now
    last = _sent_at.get(guild.id)
    if last is not None and now - last < _RESEND_AFTER_SECONDS:
        return False  # quick remove/re-add: don't repeat the same DM
    _sent_at[guild.id] = now

    candidates: list[Any] = []
    adder = await _who_added(guild, bot.user.id)
    if adder is not None:
        candidates.append(adder)
    owner = guild.owner
    if owner is None and guild.owner_id:
        try:
            owner = await bot.fetch_user(guild.owner_id)
        except discord.HTTPException:
            owner = None
    if owner is not None and all(c.id != owner.id for c in candidates):
        candidates.append(owner)

    url = panel_url(community_id, guild.id)
    for person in candidates:
        try:
            name = getattr(person, "display_name", None) or getattr(person, "name", None)
            await person.send(embed=build_welcome(guild.name, name, url))
            logger.info("Boas-vindas enviadas (guild=%s, usuário=%s)", guild.id, person.id)
            return True
        except discord.Forbidden:
            continue  # DMs closed: try the next person
        except discord.HTTPException as error:
            logger.warning("Falha ao enviar boas-vindas (guild=%s, status=%s)", guild.id, error.status)
            continue
    logger.info("Boas-vindas não entregues (guild=%s): DMs fechadas ou sem destinatário", guild.id)
    return False


def reset() -> None:
    _sent_at.clear()
