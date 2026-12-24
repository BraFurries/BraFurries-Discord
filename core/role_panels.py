"""Role panels: a message with buttons or a select menu where members pick roles.

Database V20261223_006. The API is the control plane (it writes panels and bumps
desired_revision); this module is the runtime: it publishes or edits the message,
records message_id/applied_revision, and handles clicks, always reading the panel
fresh from the database. Clicks are routed by custom_id (cogs/role_panels.py), so
they keep working after a restart.

custom_id formats: ``rolepanel:<panel_id>:<role_id>`` (button) and
``rolepanel:<panel_id>:select`` (select menu).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

import discord

log = logging.getLogger(__name__)

PREFIX = "rolepanel:"
COLOR = 0x8A3594


def _connection():
    from core.database import pooled_connection

    return pooled_connection()


# ------------------------------------------------------------------ reading


def load_panel(panel_id: int) -> dict | None:
    """The live panel with its options in display order (None when removed or unknown)."""

    with _connection() as cursor:
        cursor.execute(
            """
            SELECT p.* FROM discord_role_panels p
            JOIN community_discord cd ON cd.community_id = p.community_id AND cd.guild_id = p.guild_id
            WHERE p.id = %s
            """,
            (panel_id,),
        )
        panel = cursor.fetchone()
        if not panel:
            return None
        cursor.execute(
            "SELECT role_id, label, description, emoji FROM discord_role_panel_options"
            " WHERE panel_id = %s ORDER BY position",
            (panel_id,),
        )
        panel["options"] = cursor.fetchall() or []
        return panel


def _due(limit: int) -> list[int]:
    with _connection() as cursor:
        cursor.execute(
            """
            SELECT p.id FROM discord_role_panels p
            JOIN community_discord cd ON cd.community_id = p.community_id AND cd.guild_id = p.guild_id
                 AND cd.active = 1
            WHERE p.applied_revision < p.desired_revision
              AND (p.last_sync_error IS NULL OR p.last_synced_at IS NULL
                   OR p.last_synced_at < UTC_TIMESTAMP(6) - INTERVAL 2 MINUTE)
            ORDER BY p.updated_at, p.id
            LIMIT %s
            """,
            (max(1, min(limit, 50)),),
        )
        return [int(row["id"]) for row in cursor.fetchall() or []]


def _member_level(guild_id: int, member: Any) -> int:
    from core.database import includeUser

    user_id = includeUser(member, guild_id)
    with _connection() as cursor:
        cursor.execute(
            "SELECT current_level FROM user_level WHERE user_id = %s AND server_guild_id = %s",
            (user_id, guild_id),
        )
        return int((cursor.fetchone() or {}).get("current_level") or 0)


# ------------------------------------------------------------------ message


def _choice_text(panel: dict) -> str:
    total = len(panel["options"])
    limit = panel.get("max_choices")
    if limit == 1:
        return "Escolha um. Escolher outro troca o atual."
    if limit and limit < total:
        return f"Escolha até {limit}."
    return "Escolha quantos quiser."


def render(panel: dict) -> tuple[discord.Embed, discord.ui.View]:
    lines = []
    if panel.get("description"):
        lines.append(panel["description"])
        lines.append("")
    if panel["style"] == "BUTTONS":
        lines.append(_choice_text(panel) + " Clique de novo para tirar.")
    else:
        lines.append(_choice_text(panel) + " Desmarque no menu para tirar.")
    embed = discord.Embed(title=panel["title"], description="\n".join(lines), color=COLOR)
    requirements = []
    if panel.get("required_role_id"):
        requirements.append(f"cargo <@&{int(panel['required_role_id'])}>")
    if panel.get("required_min_level"):
        requirements.append(f"nível {int(panel['required_min_level'])}")
    if requirements:
        embed.add_field(name="Quem pode usar", value=" e ".join(requirements), inline=False)

    view = discord.ui.View(timeout=None)
    if panel["style"] == "BUTTONS":
        for index, option in enumerate(panel["options"]):
            view.add_item(discord.ui.Button(
                label=option["label"][:80],
                emoji=option.get("emoji") or None,
                style=discord.ButtonStyle.secondary,
                custom_id=f"{PREFIX}{panel['id']}:{int(option['role_id'])}",
                row=index // 5,
            ))
    else:
        options = [
            discord.SelectOption(
                label=option["label"][:100],
                value=str(int(option["role_id"])),
                description=(option.get("description") or None),
                emoji=option.get("emoji") or None,
            )
            for option in panel["options"]
        ]
        limit = panel.get("max_choices") or len(options)
        view.add_item(discord.ui.Select(
            custom_id=f"{PREFIX}{panel['id']}:select",
            placeholder="Escolha seus cargos",
            min_values=0,
            max_values=max(1, min(limit, len(options))),
            options=options,
        ))
    view.stop()  # Clicks are routed by custom_id in cogs/role_panels.py.
    return embed, view


# ------------------------------------------------------------------ publishing


def _finish(panel: dict, *, message_id: int | None, error: str | None) -> None:
    """Compare-and-set on desired_revision: a newer edit from the site is published next time."""

    with _connection() as cursor:
        if error:
            cursor.execute(
                "UPDATE discord_role_panels SET last_sync_error = %s, last_synced_at = UTC_TIMESTAMP(6)"
                " WHERE id = %s AND desired_revision = %s",
                (error[:255], panel["id"], panel["desired_revision"]),
            )
        else:
            cursor.execute(
                "UPDATE discord_role_panels SET message_id = %s, applied_revision = desired_revision,"
                " last_sync_error = NULL, last_synced_at = UTC_TIMESTAMP(6)"
                " WHERE id = %s AND desired_revision = %s",
                (message_id, panel["id"], panel["desired_revision"]),
            )


async def publish(bot, panel_id: int) -> None:
    panel = load_panel(panel_id)
    if panel is None:
        return
    message_id = int(panel["message_id"]) if panel.get("message_id") else None
    try:
        guild = bot.get_guild(int(panel["guild_id"]))
        if guild is None:
            raise LookupError("Servidor indisponível para o Coddy")
        channel = guild.get_channel(int(panel["channel_id"]))
        if panel.get("deleted_at"):
            if channel is not None and message_id:
                try:
                    await channel.get_partial_message(message_id).delete()
                except discord.NotFound:
                    pass
            _finish(panel, message_id=None, error=None)
            return
        if channel is None or not isinstance(channel, (discord.TextChannel,)):
            raise LookupError("Canal não encontrado")
        mine = channel.permissions_for(guild.me)
        if not (mine.view_channel and mine.send_messages and mine.embed_links):
            raise PermissionError("O Coddy não pode enviar mensagens com embed nesse canal")
        embed, view = render(panel)
        sent = None
        if message_id:
            try:
                sent = await channel.get_partial_message(message_id).edit(embed=embed, view=view)
            except discord.NotFound:
                sent = None  # Deleted in Discord: post it again.
        if sent is None:
            sent = await channel.send(embed=embed, view=view)
        _finish(panel, message_id=int(sent.id), error=None)
    except (LookupError, PermissionError) as exc:
        _finish(panel, message_id=message_id, error=str(exc))
    except discord.Forbidden:
        _finish(panel, message_id=message_id, error="O Discord recusou: confira as permissões do Coddy no canal")
    except Exception:
        log.exception("Falha ao publicar o painel de cargos %s", panel_id)
        _finish(panel, message_id=message_id, error="Erro inesperado ao publicar; o Coddy tentará de novo")


async def publish_due(bot, limit: int = 10) -> None:
    try:
        due = _due(limit)
    except Exception:
        log.exception("Não foi possível ler os painéis de cargos pendentes")
        return
    for panel_id in due:
        await publish(bot, panel_id)


# ------------------------------------------------------------------ clicks


@dataclass
class Change:
    add: list[int]
    remove: list[int]
    refused: str | None = None


def plan_button(panel: dict, held: set[int], role_id: int) -> Change:
    """Toggle one role, keeping the panel's limit (1 swaps, N refuses when full)."""

    roles = [int(option["role_id"]) for option in panel["options"]]
    if role_id not in roles:
        return Change([], [], "Esta opção não existe mais no painel.")
    if role_id in held:
        return Change([], [role_id])
    mine = [role for role in roles if role in held]
    limit = panel.get("max_choices")
    if limit == 1:
        return Change([role_id], mine)
    if limit and len(mine) >= limit:
        return Change([], [], f"Você já tem {limit} cargos deste painel. Tire um antes de escolher outro.")
    return Change([role_id], [])


def plan_select(panel: dict, held: set[int], chosen: list[int]) -> Change:
    """The menu says the whole choice for this panel: add what is new, remove what was unchecked."""

    roles = [int(option["role_id"]) for option in panel["options"]]
    wanted = [role for role in roles if role in set(chosen)]
    limit = panel.get("max_choices")
    if limit and len(wanted) > limit:
        return Change([], [], f"Escolha no máximo {limit}.")
    return Change([role for role in wanted if role not in held],
                  [role for role in roles if role in held and role not in wanted])


def missing_requirements(panel: dict, member_role_ids: set[int], level: int) -> list[str]:
    missing = []
    if panel.get("required_role_id") and int(panel["required_role_id"]) not in member_role_ids:
        missing.append(f"ter o cargo <@&{int(panel['required_role_id'])}>")
    if panel.get("required_min_level") and level < int(panel["required_min_level"]):
        missing.append(f"estar no nível {int(panel['required_min_level'])} (você está no {level})")
    return missing


def parse_custom_id(custom_id: str) -> tuple[int, str] | None:
    """(panel_id, "select" | role id as text) or None when it is not a panel component."""

    if not custom_id or not custom_id.startswith(PREFIX):
        return None
    parts = custom_id[len(PREFIX):].split(":")
    if len(parts) != 2 or not parts[0].isdigit() or not (parts[1] == "select" or parts[1].isdigit()):
        return None
    return int(parts[0]), parts[1]


async def handle(interaction: discord.Interaction, panel_id: int, target: str) -> None:
    import asyncio

    await interaction.response.defer(ephemeral=True, thinking=True)
    guild = interaction.guild
    member = interaction.user
    panel = await asyncio.to_thread(load_panel, panel_id)
    if panel is None or panel.get("deleted_at") or guild is None or int(panel["guild_id"]) != guild.id:
        await interaction.followup.send("Este painel não está mais ativo.", ephemeral=True)
        return
    if not isinstance(member, discord.Member):
        await interaction.followup.send("Não consegui identificar você neste servidor.", ephemeral=True)
        return
    held = {role.id for role in member.roles}
    level = 0
    if panel.get("required_min_level"):
        level = await asyncio.to_thread(_member_level, guild.id, member)
    missing = missing_requirements(panel, held, level)
    if missing:
        await interaction.followup.send("Para usar este painel, você precisa " + " e ".join(missing) + ".",
                                        ephemeral=True)
        return

    if target == "select":
        values = (interaction.data or {}).get("values") or []
        change = plan_select(panel, held, [int(value) for value in values if str(value).isdigit()])
    else:
        change = plan_button(panel, held, int(target))
    if change.refused:
        await interaction.followup.send(change.refused, ephemeral=True)
        return
    if not change.add and not change.remove:
        await interaction.followup.send("Nada mudou nos seus cargos.", ephemeral=True)
        return

    me = guild.me
    roles = {role_id: guild.get_role(role_id) for role_id in change.add + change.remove}
    unusable = [role_id for role_id, role in roles.items()
                if role is None or role.managed or me is None or role >= me.top_role]
    if me is None or not me.guild_permissions.manage_roles or unusable:
        await interaction.followup.send(
            "O Coddy não consegue mexer em um desses cargos agora. Avise a equipe do servidor.", ephemeral=True)
        return
    reason = f"BraFurries: painel de cargos #{panel_id}"
    try:
        if change.remove:
            await member.remove_roles(*(roles[role_id] for role_id in change.remove), reason=reason)
        if change.add:
            await member.add_roles(*(roles[role_id] for role_id in change.add), reason=reason)
    except discord.Forbidden:
        await interaction.followup.send("O Discord não deixou o Coddy mudar seus cargos. Avise a equipe.",
                                        ephemeral=True)
        return
    parts = []
    if change.add:
        parts.append("Agora você tem " + ", ".join(f"<@&{role_id}>" for role_id in change.add) + ".")
    if change.remove:
        parts.append("Tirei " + ", ".join(f"<@&{role_id}>" for role_id in change.remove) + ".")
    await interaction.followup.send(" ".join(parts), ephemeral=True)
