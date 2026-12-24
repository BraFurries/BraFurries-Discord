"""Discord runtime for API-authorized durable guild role operations.

Only the API creates jobs and chooses their guild/Community. The bot verifies
the actor, guild, permission hierarchy and stored request again before effects.
Persistence is shared with the API solely for technical execution/progress.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any

import discord

from core.bulk_role_assignment import (
    BulkRolePreviewError, _require_bulk_role_access, build_bulk_role_preview,
)
from core.role_clone import apply_role_clone, build_role_clone_plan, require_role_clone_access
from core.role_migration import build_role_migration_preview, require_role_migration_access
from contextlib import asynccontextmanager


@asynccontextmanager
async def role_tool_connection():
    # The database module creates a synchronous pool at import time. Importing
    # it during HTTP app/test collection would require a live MariaDB.
    from core.database import async_pooled_connection
    async with async_pooled_connection() as cursor:
        yield cursor

logger = logging.getLogger(__name__)
SOURCE_BOT_IDS = {
    "Dyno": 155149108183695360,
    "Loritta": 297153970613387264,
    "mee6": 159985870458322944,
}


class RoleToolRuntimeError(ValueError):
    pass


class RoleToolRuntime:
    def __init__(self, bot: discord.Client):
        self.bot = bot
        self.tasks: dict[int, asyncio.Task] = {}

    @staticmethod
    def _authorized_admin(guild: discord.Guild, discord_user_id: int) -> None:
        actor = guild.get_member(discord_user_id)
        if actor is None:
            raise PermissionError("actor_not_in_guild")
        if guild.owner_id != discord_user_id and not actor.guild_permissions.administrator:
            raise PermissionError("role_tool_requires_administrator")

    @staticmethod
    async def _read_job(guild_id: int, operation_id: int) -> dict | None:
        async with role_tool_connection() as cur:
            await cur.execute(
                """SELECT o.id, o.guild_id, o.community_id, o.actor_user_id, o.actor_discord_user_id,
                          o.operation_type, o.role_id, o.source_role_id, o.new_role_name, o.channel_id, o.source_bot,
                          o.source_operation_id, o.role_key, o.preview_fingerprint,
                          o.expected_count, o.progress_current, o.status
                   FROM guild_role_tool_operations o
                   JOIN community_discord cd
                     ON cd.guild_id=o.guild_id AND cd.community_id=o.community_id
                    AND cd.active=1
                   WHERE o.id=%s AND o.guild_id=%s""",
                (operation_id, guild_id),
            )
            return await cur.fetchone()

    @staticmethod
    async def _read_source(job: dict) -> dict:
        async with role_tool_connection() as cur:
            await cur.execute(
                """SELECT result_json FROM guild_role_tool_operations
                   WHERE id=%s AND guild_id=%s AND community_id=%s
                     AND operation_type='RECOVERY_SCAN' AND status='READY'""",
                (job["source_operation_id"], job["guild_id"], job["community_id"]),
            )
            row = await cur.fetchone()
        if not row or not row["result_json"]:
            raise RoleToolRuntimeError("source_scan_unavailable")
        return json.loads(row["result_json"])

    @staticmethod
    async def _claim(job: dict) -> bool:
        async with role_tool_connection() as cur:
            await cur.execute(
                """UPDATE guild_role_tool_operations
                   SET status='RUNNING', started_at=CURRENT_TIMESTAMP(6)
                   WHERE id=%s AND guild_id=%s AND community_id=%s
                     AND status='PENDING'""",
                (job["id"], job["guild_id"], job["community_id"]),
            )
            return cur.rowcount == 1

    @staticmethod
    async def _progress(job: dict, *, current: int, total: int,
                        added: int, skipped: int, failed: int,
                        scanned: int = 0, removed: int = 0) -> None:
        async with role_tool_connection() as cur:
            await cur.execute(
                """UPDATE guild_role_tool_operations
                   SET progress_current=%s, progress_total=%s, added_count=%s,
                       skipped_count=%s, failed_count=%s, scanned_count=%s,
                       removed_count=%s
                   WHERE id=%s AND guild_id=%s AND status='RUNNING'""",
                (current, total, added, skipped, failed, scanned, removed,
                 job["id"], job["guild_id"]),
            )
            if cur.rowcount != 1:
                raise RoleToolRuntimeError("JOB_NOT_RUNNING")

    @staticmethod
    async def _complete(job: dict, status: str, *, current: int = 0,
                        total: int = 0, added: int = 0, skipped: int = 0,
                        failed: int = 0, scanned: int = 0, removed: int = 0,
                        result: dict | None = None, error: str | None = None) -> None:
        if status not in {"READY", "SUCCEEDED", "PARTIAL", "FAILED"}:
            raise ValueError("invalid_final_status")
        body = json.dumps(result, ensure_ascii=False, separators=(",", ":")) if result is not None else None
        async with role_tool_connection() as cur:
            await cur.execute(
                """UPDATE guild_role_tool_operations
                   SET status=%s, progress_current=%s, progress_total=%s,
                       added_count=%s, skipped_count=%s, failed_count=%s,
                       scanned_count=%s, removed_count=%s, result_json=%s, error_code=%s,
                       finished_at=CURRENT_TIMESTAMP(6)
                   WHERE id=%s AND guild_id=%s AND community_id=%s AND status='RUNNING'""",
                (status, current, total, added, skipped, failed, scanned, removed, body, error,
                 job["id"], job["guild_id"], job["community_id"]),
            )
            if cur.rowcount == 1:
                await cur.execute(
                    """INSERT INTO guild_role_tool_audit
                           (operation_id,community_id,guild_id,actor_user_id,event_type,detail)
                       VALUES (%s,%s,%s,%s,%s,%s)""",
                    (job["id"], job["community_id"], job["guild_id"],
                     job["actor_user_id"], status, error),
                )

    async def dispatch(self, guild: discord.Guild, actor_id: int, operation_id: int) -> dict:
        job = await self._read_job(guild.id, operation_id)
        if not job or job["actor_discord_user_id"] != actor_id:
            raise RoleToolRuntimeError("role_operation_not_found")
        if job["status"] != "PENDING":
            raise RoleToolRuntimeError("role_operation_not_pending")
        if guild.id in self.tasks and not self.tasks[guild.id].done():
            raise RoleToolRuntimeError("another_role_operation_running")

        # The API verified admin access before persisting the request.
        # Claim and run runtime preconditions in the worker so a role removed
        # between API and Coddy cannot strand a PENDING guild-wide lock.
        if not await self._claim(job):
            raise RoleToolRuntimeError("role_operation_already_claimed")

        task = asyncio.create_task(self._run(guild, job),
                                   name=f"role_tool_{guild.id}_{operation_id}")
        self.tasks[guild.id] = task
        task.add_done_callback(lambda completed: self._done(guild.id, completed))
        return {"accepted": True, "operationId": operation_id, "status": "RUNNING"}

    def _done(self, guild_id: int, task: asyncio.Task) -> None:
        if self.tasks.get(guild_id) is task:
            self.tasks.pop(guild_id, None)
        if not task.cancelled():
            try:
                task.result()
            except Exception:
                logger.exception("Unhandled role-tool worker failure for guild %s", guild_id)

    @staticmethod
    async def _heartbeat(job: dict, worker: asyncio.Task) -> None:
        try:
            while True:
                await asyncio.sleep(15)
                async with role_tool_connection() as cur:
                    await cur.execute(
                        """UPDATE guild_role_tool_operations
                           SET updated_at=CURRENT_TIMESTAMP(6)
                           WHERE id=%s AND guild_id=%s AND status='RUNNING'""",
                        (job["id"], job["guild_id"]),
                    )
                    if cur.rowcount != 1:
                        raise RoleToolRuntimeError("HEARTBEAT_JOB_NOT_RUNNING")
        except asyncio.CancelledError:
            raise
        except Exception:
            # A stale reaper may release this guild's unique active slot.
            # Never continue changing roles after losing the DB heartbeat.
            logger.exception("Role-tool heartbeat stopped for operation %s", job["id"])
            worker.cancel()

    async def _run(self, guild: discord.Guild, job: dict) -> None:
        heartbeat = asyncio.create_task(self._heartbeat(job, asyncio.current_task()))
        try:
            self._authorized_admin(guild, job["actor_discord_user_id"])
            if job["operation_type"] in ("BULK_ADD", "RECOVERY_APPLY"):
                _require_bulk_role_access(guild, job["actor_discord_user_id"], int(job["role_id"]))
            elif job["operation_type"] == "ROLE_MIGRATE":
                require_role_migration_access(
                    guild, job["actor_discord_user_id"],
                    int(job["source_role_id"]), int(job["role_id"])
                )
            elif job["operation_type"] == "ROLE_CLONE":
                self._require_clone_access(guild, job)
            elif job["operation_type"] == "RECOVERY_SCAN":
                channel = guild.get_channel(int(job["channel_id"]))
                if not isinstance(channel, discord.TextChannel):
                    raise RoleToolRuntimeError("RECOVERY_CHANNEL_NOT_FOUND")
                me = guild.me
                permissions = channel.permissions_for(me) if me else None
                if not permissions or not (permissions.view_channel and permissions.read_message_history):
                    raise PermissionError("BOT_CANNOT_READ_HISTORY")
            else:
                raise RoleToolRuntimeError("UNSUPPORTED_OPERATION")
            if job["operation_type"] == "BULK_ADD":
                await self._run_bulk(guild, job)
            elif job["operation_type"] == "ROLE_MIGRATE":
                await self._run_migration(guild, job)
            elif job["operation_type"] == "ROLE_CLONE":
                await self._run_clone(guild, job)
            elif job["operation_type"] == "RECOVERY_SCAN":
                await self._run_scan(guild, job)
            else:
                await self._run_recovery(guild, job)
        except asyncio.CancelledError:
            # Cancellation while shutting down must preserve partial progress.
            await self._mark_interrupted(job, "RUNTIME_CANCELLED")
            raise
        except Exception as exc:
            logger.exception("Role tool operation %s failed", job["id"])
            error = str(exc) if isinstance(exc, (RoleToolRuntimeError, BulkRolePreviewError, PermissionError)) else "RUNTIME_ERROR"
            await self._mark_interrupted(job, error[:96])
        finally:
            heartbeat.cancel()
            await asyncio.gather(heartbeat, return_exceptions=True)

    async def _mark_interrupted(self, job: dict, error: str) -> None:
        async with role_tool_connection() as cur:
            await cur.execute(
                """SELECT progress_current, progress_total, added_count,
                          skipped_count, failed_count, scanned_count, removed_count
                   FROM guild_role_tool_operations
                   WHERE id=%s AND guild_id=%s""",
                (job["id"], job["guild_id"]),
            )
            r = await cur.fetchone() or {}
        added = int(r.get("added_count") or 0)
        # A failed/cancelled write job may already have mutated Discord roles
        # beyond the last persisted checkpoint. Never claim zero side effects.
        removed = int(r.get("removed_count") or 0)
        maybe_changed = (job["operation_type"] in {"BULK_ADD", "RECOVERY_APPLY", "ROLE_MIGRATE"}
                         or bool(job.get("clone_started")))
        await self._complete(job, "PARTIAL" if added or removed or maybe_changed else "FAILED",
                             current=int(r.get("progress_current") or 0),
                             total=int(r.get("progress_total") or 0),
                             added=added, skipped=int(r.get("skipped_count") or 0),
                             failed=int(r.get("failed_count") or 0),
                             scanned=int(r.get("scanned_count") or 0),
                             removed=removed, error=error)

    async def _assign_members(self, guild: discord.Guild, job: dict,
                              role: discord.Role, member_ids: list[int],
                              *, allow_missing: bool) -> None:
        total = len(member_ids)
        added = skipped = failed = current = 0
        last_update = time.monotonic()
        # Discord API rate limits are handled by discord.py; modest parallelism
        # reduces contention with ordinary community operations.
        semaphore = asyncio.Semaphore(3)
        queue: asyncio.Queue[int] = asyncio.Queue()
        for member_id in member_ids:
            queue.put_nowait(member_id)

        async def worker() -> None:
            nonlocal added, skipped, failed, current, last_update
            async with semaphore:
                while True:
                    try:
                        member_id = queue.get_nowait()
                    except asyncio.QueueEmpty:
                        return
                    try:
                        # Permission/hierarchy checks use the local Discord cache.
                        # Check each member to stop immediately on revoked access.
                        _require_bulk_role_access(
                            guild, job["actor_discord_user_id"], role.id
                        )
                        member = guild.get_member(member_id)
                        if member is None and allow_missing:
                            try:
                                member = await guild.fetch_member(member_id)
                            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                                member = None
                        if member is None or member.bot:
                            skipped += 1
                        elif role in member.roles:
                            skipped += 1
                        else:
                            try:
                                await member.add_roles(
                                    role,
                                    reason=f"BraFurries painel: operação {job['id']}",
                                )
                                added += 1
                            except (discord.Forbidden, discord.HTTPException):
                                failed += 1
                    finally:
                        current += 1
                        now = time.monotonic()
                        if current == total or (current % 25 == 0 and now - last_update >= 2):
                            last_update = now
                            await self._progress(job, current=current, total=total,
                                added=added, skipped=skipped, failed=failed)
                        queue.task_done()

        # TaskGroup cancels and joins *all* remaining member workers when
        # one fails. gather() would return early while other tasks continue
        # mutating Discord after the operation has been marked terminal.
        async with asyncio.TaskGroup() as workers:
            for _ in range(min(3, total)):
                workers.create_task(worker())
        await self._complete(job, "PARTIAL" if failed else "SUCCEEDED",
                             current=current, total=total,
                             added=added, skipped=skipped, failed=failed)

    async def _run_bulk(self, guild: discord.Guild, job: dict) -> None:
        role = _require_bulk_role_access(guild, job["actor_discord_user_id"], job["role_id"])
        if not guild.chunked:
            await asyncio.wait_for(guild.chunk(cache=True), timeout=30)
        preview = build_bulk_role_preview(guild, job["actor_discord_user_id"], job["role_id"])
        if preview["fingerprint"] != job["preview_fingerprint"]:
            raise RoleToolRuntimeError("PREVIEW_CHANGED")
        if preview["eligible"] != job["expected_count"]:
            raise RoleToolRuntimeError("MEMBER_COUNT_CHANGED")
        member_ids = [
            member.id for member in sorted(guild.members, key=lambda m: m.id)
            if not member.bot and role not in member.roles
        ]
        await self._assign_members(guild, job, role, member_ids, allow_missing=False)

    async def _run_migration(self, guild: discord.Guild, job: dict) -> None:
        actor_id = int(job["actor_discord_user_id"])
        source_id = int(job["source_role_id"])
        destination_id = int(job["role_id"])
        source, destination = require_role_migration_access(
            guild, actor_id, source_id, destination_id
        )
        if not guild.chunked:
            await asyncio.wait_for(guild.chunk(cache=True), timeout=30)
        preview = build_role_migration_preview(guild, actor_id, source_id, destination_id)
        if preview["fingerprint"] != job["preview_fingerprint"]:
            raise RoleToolRuntimeError("MIGRATION_PREVIEW_CHANGED")
        if preview["sourceMembers"] != job["expected_count"]:
            raise RoleToolRuntimeError("MIGRATION_MEMBER_COUNT_CHANGED")

        member_ids = [
            member.id for member in sorted(guild.members, key=lambda m: m.id)
            if not member.bot and source in member.roles
        ]
        added = removed = skipped = failed = 0
        total = len(member_ids)
        last_update = time.monotonic()

        # Deliberately process sequentially: removing the original role before
        # the destination was successfully added would revoke user access.
        for index, member_id in enumerate(member_ids, start=1):
            require_role_migration_access(guild, actor_id, source_id, destination_id)
            member = guild.get_member(member_id)
            if member is None or member.bot or source not in member.roles:
                skipped += 1
            else:
                if destination not in member.roles:
                    try:
                        await member.add_roles(
                            destination, reason=f"BraFurries painel: migração {job['id']}"
                        )
                        added += 1
                    except (discord.Forbidden, discord.HTTPException):
                        failed += 1
                        # Safety invariant: never remove source when add failed.
                        continue_removal = False
                    else:
                        continue_removal = True
                else:
                    continue_removal = True
                if continue_removal:
                    # Revalidate permissions if they changed during the add.
                    require_role_migration_access(guild, actor_id, source_id, destination_id)
                    try:
                        await member.remove_roles(
                            source, reason=f"BraFurries painel: migração {job['id']}"
                        )
                        removed += 1
                    except (discord.Forbidden, discord.HTTPException):
                        failed += 1
            now = time.monotonic()
            if index == total or index % 10 == 0 or now - last_update >= 2:
                last_update = now
                await self._progress(
                    job, current=index, total=total, added=added, removed=removed,
                    skipped=skipped, failed=failed
                )

        await self._complete(
            job, "PARTIAL" if failed else "SUCCEEDED",
            current=total, total=total, added=added, removed=removed,
            skipped=skipped, failed=failed
        )

    @staticmethod
    def _require_clone_access(guild: discord.Guild, job: dict) -> None:
        target_id = job["role_id"]
        require_role_clone_access(
            guild, int(job["actor_discord_user_id"]), int(job["source_role_id"]),
            None if target_id is None else int(target_id),
        )

    @staticmethod
    async def _store_created_role(job: dict, role_id: int) -> None:
        async with role_tool_connection() as cur:
            await cur.execute(
                """UPDATE guild_role_tool_operations SET role_id=%s
                   WHERE id=%s AND guild_id=%s AND community_id=%s
                     AND status='RUNNING' AND role_id IS NULL""",
                (role_id, job["id"], job["guild_id"], job["community_id"]),
            )
            if cur.rowcount != 1:
                raise RoleToolRuntimeError("JOB_NOT_RUNNING")

    async def _run_clone(self, guild: discord.Guild, job: dict) -> None:
        target_id = None if job["role_id"] is None else int(job["role_id"])
        plan = await build_role_clone_plan(
            guild, int(job["actor_discord_user_id"]), int(job["source_role_id"]), target_id)
        if plan["fingerprint"] != job["preview_fingerprint"]:
            raise RoleToolRuntimeError("CLONE_PREVIEW_CHANGED")
        if plan["blockers"]:
            raise RoleToolRuntimeError(plan["blockers"][0])
        last_update = time.monotonic()

        async def progress(done: int, failed: int, total: int) -> None:
            nonlocal last_update
            if done + failed >= total or time.monotonic() - last_update >= 2:
                last_update = time.monotonic()
                await self._progress(job, current=min(done + failed, total), total=total,
                                     added=done, skipped=0, failed=failed)

        # From here on an interruption may leave part of the copy applied.
        job["clone_started"] = True
        result = await apply_role_clone(
            guild, plan, new_role_name=job["new_role_name"],
            reason=f"BraFurries painel: clonagem {job['id']}",
            check_access=lambda: self._require_clone_access(guild, job),
            on_created=lambda role_id: self._store_created_role(job, role_id),
            on_progress=progress,
        )
        await self._complete(
            job, "PARTIAL" if result["issues"] else "SUCCEEDED",
            current=result["total"], total=result["total"], added=result["done"],
            skipped=len(plan["issues"]), failed=result["failed"],
            result={"created": result["created"], "issues": result["issues"]},
        )

    async def _run_scan(self, guild: discord.Guild, job: dict) -> None:
        # Reuse the existing parsers; never invent a separate recovery grammar.
        parser = self.bot.get_cog("Import")
        if parser is None:
            raise RoleToolRuntimeError("RECOVERY_PARSER_UNAVAILABLE")
        bot_name = job["source_bot"]
        if bot_name not in SOURCE_BOT_IDS:
            raise RoleToolRuntimeError("UNSUPPORTED_LOG_BOT")
        channel = guild.get_channel(job["channel_id"])
        if not isinstance(channel, discord.TextChannel):
            raise RoleToolRuntimeError("RECOVERY_CHANNEL_NOT_FOUND")

        roles_by_id = {role.id: role for role in guild.roles}
        roles_by_name = {}
        for role in guild.roles:
            roles_by_name.setdefault(parser._normalize_role_name(role.name), []).append(role)

        entries = {}
        scanned = matched = 0
        last_update = time.monotonic()
        async for message in channel.history(limit=None, oldest_first=True):
            scanned += 1
            if scanned > 150000:
                raise RoleToolRuntimeError("LOG_HISTORY_LIMIT_EXCEEDED")
            if parser._is_message_from_selected_bot(message, bot_name, SOURCE_BOT_IDS[bot_name]):
                matched += 1
                result = parser._process_recovery_message(
                    bot_name, message, roles_by_id, roles_by_name, entries
                )
                if result:
                    raise RoleToolRuntimeError("UNRECOGNIZED_ROLE_LOG")
            if scanned % 250 == 0:
                await asyncio.sleep(0)
                if time.monotonic() - last_update >= 2:
                    await self._progress(job, current=scanned, total=scanned,
                                         added=0, skipped=0, failed=0, scanned=scanned)
                    last_update = time.monotonic()

        role_entries = []
        for key, item in sorted(entries.items(), key=lambda i: i[1].display_name.casefold()):
            role_entries.append({
                "key": key,
                "name": item.display_name[:120],
                "foundRoleId": str(item.server_role.id) if item.server_role else None,
                "roleIdFromLog": str(item.role_id_from_log) if item.role_id_from_log else None,
                "ambiguous": item.is_name_ambiguous,
                "memberIds": sorted(item.member_ids),
            })
        snapshot = {
            "bot": bot_name, "channelId": str(channel.id),
            "messagesScanned": scanned, "botMessagesFound": matched,
            "roleEntries": role_entries,
        }
        if len(json.dumps(snapshot, ensure_ascii=False).encode("utf-8")) > 8_000_000:
            raise RoleToolRuntimeError("RECOVERY_SNAPSHOT_TOO_LARGE")
        await self._complete(job, "READY", current=scanned, total=scanned,
                             scanned=scanned, result=snapshot)

    async def _run_recovery(self, guild: discord.Guild, job: dict) -> None:
        snapshot = await self._read_source(job)
        selected = next(
            (role for role in snapshot.get("roleEntries", [])
             if role.get("key") == job["role_key"]), None
        )
        if selected is None:
            raise RoleToolRuntimeError("ROLE_NOT_FOUND_IN_SCAN")
        role = _require_bulk_role_access(guild, job["actor_discord_user_id"], job["role_id"])
        member_ids = selected["memberIds"]
        if not isinstance(member_ids, list) or len(member_ids) != job["expected_count"]:
            raise RoleToolRuntimeError("RECOVERY_SNAPSHOT_CHANGED")
        if len(set(member_ids)) != len(member_ids):
            raise RoleToolRuntimeError("DUPLICATE_RECOVERY_MEMBER")
        await self._assign_members(guild, job, role, member_ids, allow_missing=True)
