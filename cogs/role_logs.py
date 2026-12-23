"""Log of role changes, sent after a short wait so quick changes arrive together."""
from __future__ import annotations

import asyncio
import logging

import discord
from discord.ext import commands

from core.database import getLogConfig
from core.log_targets import resolve_log_target
from core.role_change_log import LOG_TYPE, RoleChangeBuffer, build_role_change_embed, pack_embeds

logger = logging.getLogger(__name__)
# Lets the members of a bulk change share messages instead of going one by one.
MIN_SEND_INTERVAL = 5.0
SHUTDOWN_TIMEOUT = 5.0


class RoleLogsCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self.buffer = RoleChangeBuffer()
        self._workers: dict[int, asyncio.Task[None]] = {}

    async def cog_unload(self) -> None:
        workers = list(self._workers.values())
        self._workers.clear()
        for worker in workers:
            worker.cancel()
        await asyncio.gather(*workers, return_exceptions=True)
        # A restart must not swallow what was still waiting.
        try:
            await asyncio.wait_for(
                asyncio.gather(*(self._send_ready(guild_id, everything=True) for guild_id in self.buffer.guild_ids())),
                SHUTDOWN_TIMEOUT)
        except asyncio.TimeoutError:
            logger.warning("Role change logs still pending at shutdown were dropped")

    @commands.Cog.listener()
    async def on_member_update(self, before: discord.Member, after: discord.Member) -> None:
        if self.buffer.record(before, after):
            self._ensure_worker(after.guild.id)

    @commands.Cog.listener()
    async def on_audit_log_entry_create(self, entry: discord.AuditLogEntry) -> None:
        target_id = getattr(entry.target, "id", None)
        if entry.action is not discord.AuditLogAction.member_role_update or target_id is None or not entry.user_id:
            return
        self.buffer.record_author(entry.guild.id, target_id, entry.user_id, entry.reason)
        self._ensure_worker(entry.guild.id)

    def _ensure_worker(self, guild_id: int) -> None:
        if guild_id not in self._workers:
            self._workers[guild_id] = asyncio.create_task(self._run(guild_id))

    async def _run(self, guild_id: int) -> None:
        try:
            while (due := self.buffer.next_due(guild_id)) is not None:
                await asyncio.sleep(max(MIN_SEND_INTERVAL, due - self.buffer.clock()))
                await self._send_ready(guild_id)
        finally:
            self._workers.pop(guild_id, None)

    async def _send_ready(self, guild_id: int, *, everything: bool = False) -> None:
        entries = self.buffer.take(guild_id, everything=everything)
        guild = self.bot.get_guild(guild_id)
        if not entries or guild is None:
            return
        try:
            config = await asyncio.to_thread(getLogConfig, guild_id, LOG_TYPE)
            if not config or not config.get("enabled") or not config.get("log_channel"):
                return
            channel = await resolve_log_target(guild, config["log_channel"])
            if channel is None:
                return
            for embeds in pack_embeds(build_role_change_embed(guild, entry) for entry in entries):
                await channel.send(embeds=embeds, allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException as exc:
            logger.warning("Role change log not sent: guild=%s status=%s", guild_id, exc.status)
        except Exception:
            logger.exception("Role change log failed: guild=%s", guild_id)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(RoleLogsCog(bot))
