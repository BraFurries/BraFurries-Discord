"""Discord events that change a pending Portaria form without any staff action."""
from __future__ import annotations

import logging

import discord
from discord.ext import commands

from core.portaria_clarification import handle_deleted_channel
from core.portaria_departure import reject_departed_applicant

logger = logging.getLogger(__name__)


class PortariaCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member) -> None:
        if member.bot or member.id == self.bot.user.id:
            return
        try:
            await reject_departed_applicant(self.bot, member.guild, member.id)
        except Exception:
            logger.exception("Portaria departure deferred guild=%s", member.guild.id)

    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel: discord.abc.GuildChannel) -> None:
        if not isinstance(channel, discord.TextChannel):
            return
        try:
            await handle_deleted_channel(self.bot, channel.guild, channel.id)
        except Exception:
            logger.exception("Portaria deleted ticket channel deferred guild=%s", channel.guild.id)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(PortariaCog(bot))
