"""Anti-spam runtime: watches messages and acts on what the site's settings ask for."""

from __future__ import annotations

import asyncio
import logging
import time

import discord
from discord.ext import commands, tasks

from core import antispam
from core.log_layout import user_label


class AntiSpam(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.settings = antispam.SettingsCache(self._load)
        self.tracker = antispam.Tracker()
        self.invites = antispam.InviteResolver()

    @staticmethod
    def _load(guild_id: int):
        return antispam.load_settings(guild_id)

    async def cog_load(self) -> None:
        if not self.purge_tick.is_running():
            self.purge_tick.start()

    def cog_unload(self) -> None:
        self.purge_tick.cancel()

    @tasks.loop(hours=1)
    async def purge_tick(self) -> None:
        await asyncio.to_thread(antispam.purge_old_incidents)

    @purge_tick.before_loop
    async def _wait_ready(self) -> None:
        await self.bot.wait_until_ready()

    @purge_tick.error
    async def _purge_error(self, error: BaseException) -> None:
        logging.exception("Limpeza das ocorrências do anti-spam falhou", exc_info=error)

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if message.guild is None or message.author.bot or message.webhook_id is not None:
            return
        member = message.author
        if not isinstance(member, discord.Member):
            return
        settings = self.settings.get(message.guild.id)
        if settings is None or antispam.is_exempt(settings, member, message.channel):
            return
        try:
            await self._check(settings, member, message)
        except Exception:
            logging.exception("Anti-spam falhou na mensagem %s", message.id)

    async def _check(self, settings: antispam.Settings, member: discord.Member, message: discord.Message) -> None:
        now = time.monotonic()
        here = [(message.channel.id, message.id)]
        if self.tracker.in_cooldown(message.guild.id, member.id, now):
            # Already handled: whatever still arrives before the timeout lands is removed.
            await antispam.delete_messages(message.guild, here)
            return

        detection: antispam.Detection | None = None
        if settings.mentions_max and antispam.mention_count(
            message.raw_mentions, message.raw_role_mentions, member.id
        ) >= settings.mentions_max:
            detection = antispam.Detection("MENTIONS", here)
        if detection is None and settings.invites:
            for code in antispam.invite_codes(message.content):
                try:
                    outside = await self.invites.is_outside(self.bot, settings, code)
                except discord.HTTPException:
                    logging.warning("Anti-spam: não consegui consultar o convite %s", code)
                    continue
                if outside:
                    detection = antispam.Detection("INVITE", here)
                    break
        if detection is None:
            key = antispam.repeat_key(
                message.content, [(a.filename, a.size) for a in message.attachments]
            )
            detection = self.tracker.observe(
                settings, member.id, antispam.Entry(now, message.channel.id, message.id, key)
            )
        if detection is not None:
            self.tracker.start_cooldown(message.guild.id, member.id, now)
            await self._act(settings, member, message.channel, detection)

    async def _act(self, settings, member: discord.Member, channel, detection: antispam.Detection) -> None:
        deleted, delete_error = await antispam.delete_messages(member.guild, detection.messages)
        previous = await asyncio.to_thread(antispam.previous_incidents, member.guild.id, member.id)
        minutes = antispam.timeout_minutes(settings, previous)
        reason = antispam.reason_text(detection.kind, channel, deleted, minutes, previous)
        punish_error = await antispam.punish(member, settings, minutes, reason)
        error = "; ".join(e for e in (delete_error, punish_error) if e) or None
        await asyncio.to_thread(
            antispam.record_incident, member.guild.id, member.id, user_label(member), detection.kind,
            channel.id, deleted, None if punish_error else minutes, error,
        )
        if punish_error:
            await antispam.report_failure(member, detection.kind, channel, deleted, error)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(AntiSpam(bot))
