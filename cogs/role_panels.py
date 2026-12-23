"""Role panels runtime: publishes panels configured on the site and handles their clicks."""

from __future__ import annotations

import logging

import discord
from discord.ext import commands, tasks

from core import role_panels


class RolePanels(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def cog_load(self) -> None:
        if not self.publish_tick.is_running():
            self.publish_tick.start()

    def cog_unload(self) -> None:
        self.publish_tick.cancel()

    # Short interval: someone just saved the panel on the site and is waiting to see it.
    @tasks.loop(seconds=20)
    async def publish_tick(self) -> None:
        await role_panels.publish_due(self.bot)

    @publish_tick.before_loop
    async def _wait_ready(self) -> None:
        await self.bot.wait_until_ready()

    @publish_tick.error
    async def _tick_error(self, error: BaseException) -> None:
        logging.exception("Loop de painéis de cargos falhou", exc_info=error)

    @commands.Cog.listener()
    async def on_interaction(self, interaction: discord.Interaction) -> None:
        if interaction.type is not discord.InteractionType.component:
            return
        parsed = role_panels.parse_custom_id((interaction.data or {}).get("custom_id") or "")
        if parsed is None:
            return
        try:
            await role_panels.handle(interaction, *parsed)
        except Exception:
            logging.exception("Falha ao aplicar o painel de cargos %s", parsed[0])
            try:
                if interaction.response.is_done():
                    await interaction.followup.send("Algo deu errado. Tente de novo em instantes.", ephemeral=True)
                else:
                    await interaction.response.send_message("Algo deu errado. Tente de novo em instantes.",
                                                            ephemeral=True)
            except discord.HTTPException:
                pass


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(RolePanels(bot))
