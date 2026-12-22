"""Buttons of the raffles created on the Coddy site."""
from __future__ import annotations

import asyncio
import logging

import discord
from discord.ext import commands

from core.economy_settings import get_economy_settings
from core.raffles import (
    JOIN_PREFIX, LEAVE_PREFIX, RaffleRefusal, enter_raffle, leave_raffle, raffle_button, refresh_raffle,
)

logger = logging.getLogger(__name__)
COUNT_REFRESH_SECONDS = 10


class RafflesCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self._refreshes: dict[int, asyncio.Task] = {}

    def cog_unload(self) -> None:
        for task in self._refreshes.values():
            task.cancel()

    @commands.Cog.listener()
    async def on_interaction(self, interaction: discord.Interaction) -> None:
        if interaction.type is not discord.InteractionType.component:
            return
        custom_id = str((interaction.data or {}).get("custom_id") or "")
        prefix = next((item for item in (JOIN_PREFIX, LEAVE_PREFIX) if custom_id.startswith(item)), None)
        if prefix is None or not custom_id[len(prefix):].isdecimal():
            return
        if interaction.guild is None or not isinstance(interaction.user, discord.Member):
            return
        raffle_id = int(custom_id[len(prefix):])
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            await (self._join if prefix == JOIN_PREFIX else self._leave)(interaction, raffle_id)
        except RaffleRefusal as refusal:
            await interaction.followup.send(str(refusal), ephemeral=True)
        except Exception:
            logger.exception("Raffle click failed: guild=%s raffle=%s", interaction.guild.id, raffle_id)
            await interaction.followup.send(
                "Não consegui registrar agora. Clique em Participar de novo para conferir se você entrou.",
                ephemeral=True)

    async def _join(self, interaction: discord.Interaction, raffle_id: int) -> None:
        result = enter_raffle(interaction.guild.id, raffle_id, interaction.user)
        leave = raffle_button(LEAVE_PREFIX, raffle_id, "Sair do sorteio", discord.ButtonStyle.secondary)
        if not result["joined"]:
            await interaction.followup.send("Você já está participando.", view=leave, ephemeral=True)
            return
        self._schedule_refresh(interaction.guild, raffle_id)
        paid = ""
        if result["price"]:
            paid = f" A entrada custou {get_economy_settings(interaction.guild.id).amount(result['price'])}."
        await interaction.followup.send(f"Você está participando! Boa sorte.{paid}", view=leave, ephemeral=True)

    async def _leave(self, interaction: discord.Interaction, raffle_id: int) -> None:
        refunded = leave_raffle(interaction.guild.id, raffle_id, interaction.user.id)
        if refunded is None:
            await interaction.followup.send("Você não está participando deste sorteio.", ephemeral=True)
            return
        self._schedule_refresh(interaction.guild, raffle_id)
        back = f" {get_economy_settings(interaction.guild.id).amount(refunded)} voltaram para você." if refunded else ""
        await interaction.followup.send(f"Você saiu do sorteio.{back}", ephemeral=True)

    def _schedule_refresh(self, guild: discord.Guild, raffle_id: int) -> None:
        """Update the participant count at most once every few seconds."""
        if raffle_id in self._refreshes:
            return

        async def refresh() -> None:
            try:
                await asyncio.sleep(COUNT_REFRESH_SECONDS)
                # Clicks from now on need another refresh.
                self._refreshes.pop(raffle_id, None)
                await refresh_raffle(guild, raffle_id)
            except (LookupError, discord.HTTPException) as exc:
                logger.info("Raffle %s message not refreshed: %s", raffle_id, type(exc).__name__)
            except Exception:
                logger.exception("Raffle %s message refresh failed", raffle_id)

        self._refreshes[raffle_id] = asyncio.create_task(refresh(), name=f"raffle-refresh-{raffle_id}")


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(RafflesCog(bot))
