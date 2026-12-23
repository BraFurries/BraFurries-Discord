"""Keeps level roles right and pays level rewards that a restart left behind."""
from __future__ import annotations

import asyncio
import logging

from discord.ext import commands, tasks

from core.level_rewards import pending_members, settle_level_rewards
from core.level_roles import load_level_roles, sweep_guild

logger = logging.getLogger(__name__)


class LevelRolesCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self._seen_pending: set[tuple[int, int, int]] = set()

    async def cog_load(self) -> None:
        self.role_tick.start()
        self.reward_tick.start()

    async def cog_unload(self) -> None:
        self.role_tick.cancel()
        self.reward_tick.cancel()

    @tasks.loop(minutes=1)
    async def role_tick(self) -> None:
        try:
            configured = await asyncio.to_thread(load_level_roles, [guild.id for guild in self.bot.guilds])
        except Exception:
            logger.exception("Level roles could not be loaded")
            return
        for guild_id, roles in configured.items():
            guild = self.bot.get_guild(guild_id)
            if guild is None:
                continue
            try:
                await sweep_guild(guild, roles)
            except Exception:
                logger.exception("Level role pass failed: guild=%s", guild_id)

    @tasks.loop(minutes=1)
    async def reward_tick(self) -> None:
        try:
            pending = set(await asyncio.to_thread(pending_members, [guild.id for guild in self.bot.guilds]))
        except Exception:
            logger.exception("Pending level rewards could not be loaded")
            return
        # Seen twice: the normal path, which also announces, already had its chance.
        due, self._seen_pending = pending & self._seen_pending, pending
        for guild_id, user_id, discord_user_id in due:
            try:
                await asyncio.to_thread(settle_level_rewards, guild_id, user_id, discord_user_id)
            except Exception:
                logger.exception("Pending level reward failed: guild=%s", guild_id)

    @role_tick.before_loop
    @reward_tick.before_loop
    async def _ready(self) -> None:
        await self.bot.wait_until_ready()


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(LevelRolesCog(bot))
