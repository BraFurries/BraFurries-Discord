"""Buttons and questions of the forms created on the Coddy site."""
from __future__ import annotations

import logging

import discord
from discord.ext import commands

from core.guild_forms import OPEN_PREFIX, SEND_PREFIX, FormRefusal, open_form, post_response, submit_form

logger = logging.getLogger(__name__)


class GuildFormsCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @commands.Cog.listener()
    async def on_interaction(self, interaction: discord.Interaction) -> None:
        prefix = {
            discord.InteractionType.component: OPEN_PREFIX, discord.InteractionType.modal_submit: SEND_PREFIX,
        }.get(interaction.type)
        data = interaction.data or {}
        custom_id = str(data.get("custom_id") or "")
        if prefix is None or not custom_id.startswith(prefix) or not custom_id[len(prefix):].isdecimal():
            return
        if interaction.guild is None or not isinstance(interaction.user, discord.Member):
            return
        target = int(custom_id[len(prefix):])
        await (self._open if prefix == OPEN_PREFIX else self._submit)(interaction, target)

    async def _open(self, interaction: discord.Interaction, form_id: int) -> None:
        # A modal must be the first answer to the click, so this cannot be deferred.
        try:
            await interaction.response.send_modal(open_form(interaction.guild.id, form_id, interaction.user))
        except FormRefusal as refusal:
            await interaction.response.send_message(str(refusal), ephemeral=True)
        except discord.NotFound:
            logger.warning("Form click expired: guild=%s form=%s", interaction.guild.id, form_id)
        except Exception:
            logger.exception("Form could not be opened: guild=%s form=%s", interaction.guild.id, form_id)
            if not interaction.response.is_done():
                await interaction.response.send_message(
                    "Não consegui abrir o formulário agora. Tente de novo em instantes.", ephemeral=True)

    async def _submit(self, interaction: discord.Interaction, version_id: int) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            response_id = submit_form(
                interaction.guild.id, version_id, interaction.user, interaction.id, interaction.data.get("components"))
        except FormRefusal as refusal:
            await interaction.followup.send(str(refusal), ephemeral=True)
            return
        except Exception as exc:
            # Only the type: a driver error may carry the answers.
            logger.error("Form response not saved: guild=%s version=%s error=%s",
                         interaction.guild.id, version_id, type(exc).__name__)
            await interaction.followup.send("Não consegui salvar sua resposta agora. Tente de novo em instantes.", ephemeral=True)
            return
        await interaction.followup.send("Resposta enviada! Obrigado.", ephemeral=True)
        try:
            await post_response(interaction.guild, response_id)
        except Exception as exc:
            logger.warning("Form response %s saved but not posted: %s", response_id, type(exc).__name__)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(GuildFormsCog(bot))
