"""Copy one Discord role onto another: settings, channel overwrites, AutoMod and anti-spam.

The clone mirrors the source: an overwrite or exemption that only the
destination has is removed. An existing destination keeps its name, position and
members. Raw permission bits are used throughout, because discord.py drops the
permissions it does not know yet.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
from hashlib import sha256
from typing import Any, Awaitable, Callable

import discord
from discord.http import Route

from core import antispam
from core.bulk_role_assignment import BulkRolePreviewError, _require_bulk_role_access

logger = logging.getLogger(__name__)

MAX_GUILD_ROLES = 250
MAX_AUTOMOD_EXEMPT_ROLES = 20
ADMINISTRATOR = discord.Permissions(administrator=True).value

Progress = Callable[[int, int, int], Awaitable[None]]


def require_role_clone_access(
    guild: discord.Guild, actor_id: int, source_id: int, target_id: int | None
) -> tuple[discord.Role, discord.Role | None]:
    if source_id == target_id:
        raise BulkRolePreviewError("identical_source_and_destination")
    actor = guild.get_member(actor_id)
    if actor is None:
        raise BulkRolePreviewError("actor_not_in_guild")
    if actor_id != guild.owner_id and not actor.guild_permissions.administrator:
        raise PermissionError("role_clone_requires_administrator")
    source = guild.get_role(source_id)
    if source is None:
        raise BulkRolePreviewError("role_not_found")
    # A managed role (bot, booster) cannot be edited, but it can be a model.
    if source.is_default():
        raise BulkRolePreviewError("role_not_assignable")
    bot = guild.me
    if bot is None or not bot.guild_permissions.manage_roles:
        raise PermissionError("bot_cannot_manage_roles")
    if not bot.top_role > source:
        raise PermissionError("role_above_bot")
    if actor_id != guild.owner_id and not actor.top_role > source:
        raise PermissionError("role_above_actor")
    target = None if target_id is None else _require_bulk_role_access(guild, actor_id, target_id)
    return source, target


def _overwrite(channel: Any, role_id: int | None) -> tuple[int, int] | None:
    if role_id is None:
        return None
    for item in channel._overwrites:
        if item.id == role_id:
            return int(item.allow), int(item.deny)
    return None


def _channel_issue(guild: discord.Guild, channel: Any, wanted: tuple[int, int] | None) -> str | None:
    """Why Discord would refuse this overwrite, or None when the Coddy can write it."""
    if guild.me.guild_permissions.administrator:
        return None
    here = channel.permissions_for(guild.me)
    if not here.view_channel or not here.manage_roles:
        return "NO_CHANNEL_ACCESS"
    allow, deny = wanted or (0, 0)
    if (allow | deny) & ~guild.me.guild_permissions.value:
        return "MISSING_PERMISSION"
    return None


def _role_settings(raw: dict[str, Any]) -> dict[str, Any]:
    colors = raw.get("colors") or {}
    return {
        "permissions": str(raw.get("permissions") or "0"),
        "color": int(raw.get("color") or 0),
        "secondary": colors.get("secondary_color"),
        "tertiary": colors.get("tertiary_color"),
        "hoist": bool(raw.get("hoist")),
        "mentionable": bool(raw.get("mentionable")),
        "icon": raw.get("icon"),
        "emoji": raw.get("unicode_emoji"),
    }


async def build_role_clone_plan(
    guild: discord.Guild, actor_id: int, source_id: int, target_id: int | None
) -> dict[str, Any]:
    """Read the live state and list exactly what the clone has to change."""
    source, target = require_role_clone_access(guild, actor_id, source_id, target_id)
    http = guild._state.http
    raw_roles = {int(role["id"]): role for role in await http.get_roles(guild.id)}
    if source.id not in raw_roles or (target is not None and target.id not in raw_roles):
        raise BulkRolePreviewError("role_not_found")
    settings = _role_settings(raw_roles[source.id])
    issues: list[dict[str, str]] = []

    channels = []
    for channel in sorted(guild.channels, key=lambda item: item.id):
        wanted = _overwrite(channel, source.id)
        current = _overwrite(channel, target_id)
        if wanted == current:
            continue
        reason = _channel_issue(guild, channel, wanted)
        if reason:
            issues.append({"kind": "CHANNEL", "name": channel.name, "reason": reason})
            continue
        channels.append({"id": channel.id, "name": channel.name, "wanted": wanted, "current": current})

    rules = []
    if guild.me.guild_permissions.administrator or guild.me.guild_permissions.manage_guild:
        for rule in await http.get_auto_moderation_rules(guild.id):
            exempt = {int(role_id) for role_id in rule.get("exempt_roles", [])}
            wanted_exempt = source.id in exempt
            if wanted_exempt == (target_id in exempt):
                continue
            if wanted_exempt and len(exempt) >= MAX_AUTOMOD_EXEMPT_ROLES:
                issues.append({"kind": "AUTOMOD", "name": rule["name"], "reason": "EXEMPT_LIMIT"})
                continue
            rules.append({"id": int(rule["id"]), "name": rule["name"], "exempt": wanted_exempt})
    else:
        issues.append({"kind": "AUTOMOD", "name": "", "reason": "MISSING_PERMISSION"})

    # Coddy's own anti-spam: None means there is nothing to change.
    antispam_exempt = None
    exempt_roles = await asyncio.to_thread(antispam.exempt_role_ids, guild.id)
    if exempt_roles is not None and (source.id in exempt_roles) != (target_id in exempt_roles):
        antispam_exempt = source.id in exempt_roles
        if antispam_exempt and len(exempt_roles) >= antispam.MAX_ROLE_EXEMPTIONS:
            antispam_exempt = None
            issues.append({"kind": "ANTISPAM", "name": "", "reason": "ANTISPAM_LIMIT"})

    blockers = []
    missing = int(settings["permissions"]) & ~guild.me.guild_permissions.value
    missing_names: list[str] = []
    if missing and not guild.me.guild_permissions.administrator:
        blockers.append("BOT_MISSING_PERMISSIONS")
        missing_names = [name for name, value in discord.Permissions(missing) if value]
    if target is None and len(raw_roles) >= MAX_GUILD_ROLES:
        blockers.append("ROLE_LIMIT")

    snapshot = {
        "guild": guild.id, "source": source.id, "target": target_id, "settings": settings,
        "targetSettings": None if target is None else _role_settings(raw_roles[target.id]),
        "channels": channels, "rules": rules, "antispam": antispam_exempt,
        "issues": issues, "blockers": blockers,
    }
    return {
        "source": source, "target": target, "settings": settings,
        "channels": channels, "rules": rules, "antispam": antispam_exempt, "issues": issues,
        "blockers": blockers, "missingPermissions": missing_names,
        "fingerprint": sha256(json.dumps(snapshot, sort_keys=True).encode("utf-8")).hexdigest(),
    }


def _step_count(plan: dict[str, Any]) -> int:
    return len(plan["channels"]) + len(plan["rules"]) + (plan["antispam"] is not None) + 1


def role_clone_preview(guild: discord.Guild, plan: dict[str, Any]) -> dict[str, Any]:
    source, target = plan["source"], plan["target"]
    permissions = int(plan["settings"]["permissions"])
    return {
        "guildId": str(guild.id),
        "sourceRoleId": str(source.id),
        "sourceRoleName": source.name,
        "targetRoleId": None if target is None else str(target.id),
        "targetRoleName": None if target is None else target.name,
        "targetMembers": 0 if target is None else len(target.members),
        "permissionCount": bin(permissions).count("1"),
        "administrator": bool(permissions & ADMINISTRATOR),
        "channels": [
            {"name": item["name"], "action": "REMOVE" if item["wanted"] is None else "SET"}
            for item in plan["channels"]
        ],
        "automodRules": [
            {"name": rule["name"], "action": "SET" if rule["exempt"] else "REMOVE"}
            for rule in plan["rules"]
        ],
        "antispam": {None: None, True: "SET", False: "REMOVE"}[plan["antispam"]],
        "issues": plan["issues"],
        "blockers": plan["blockers"],
        "missingPermissions": plan["missingPermissions"],
        "steps": _step_count(plan),
        "fingerprint": plan["fingerprint"],
    }


def _settings_payload(settings: dict[str, Any]) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "permissions": settings["permissions"],
        "hoist": settings["hoist"],
        "mentionable": settings["mentionable"],
    }
    if settings["secondary"] is None:
        payload["color"] = settings["color"]
    else:
        payload["colors"] = {
            "primary_color": settings["color"],
            "secondary_color": settings["secondary"],
            "tertiary_color": settings["tertiary"],
        }
    return payload


async def _copy_icon(guild: discord.Guild, source: discord.Role, target_id: int,
                     settings: dict[str, Any], reason: str) -> None:
    icon = None
    if settings["icon"]:
        data = await source.icon.read()
        icon = f"data:{discord.utils._get_mime_type_for_image(data)};base64,{base64.b64encode(data).decode('ascii')}"
    await guild._state.http.edit_role(
        guild.id, target_id, reason=reason, icon=icon,
        unicode_emoji=None if icon else settings["emoji"],
    )


async def _place_below(guild: discord.Guild, source_id: int, target_id: int, reason: str) -> None:
    raw = await guild._state.http.get_roles(guild.id)
    # Same order Discord shows: on a tie, the older role is the higher one.
    ordered = [int(role["id"]) for role in sorted(raw, key=lambda role: (role["position"], -int(role["id"])))
               if int(role["id"]) not in (target_id, guild.id)]
    ordered.insert(ordered.index(source_id), target_id)
    last = ordered.index(source_id)
    await guild._state.http.move_role_position(
        guild.id, [{"id": role_id, "position": index}
                   for index, role_id in enumerate(ordered[:last + 1], start=1)], reason=reason,
    )


async def apply_role_clone(
    guild: discord.Guild,
    plan: dict[str, Any],
    *,
    new_role_name: str | None,
    reason: str,
    check_access: Callable[[], None],
    on_created: Callable[[int], Awaitable[None]],
    on_progress: Progress,
) -> dict[str, Any]:
    """Apply a verified plan. Single failures are collected; the rest still happens.

    Guild permissions go last, so people already in the destination never hold
    them before the channel denials that go with them.
    """
    http = guild._state.http
    source = plan["source"]
    created = plan["target"] is None
    if created:
        # Born without permissions; everything else follows the same path below.
        raw = await http.create_role(guild.id, reason=reason, name=new_role_name, permissions="0")
        target_id = int(raw["id"])
        await on_created(target_id)
    else:
        target_id = plan["target"].id

    issues = list(plan["issues"])
    done = failed = 0
    total = _step_count(plan)

    async def step(kind: str, name: str, action: Awaitable[Any]) -> bool:
        nonlocal failed
        try:
            await action
            return True
        except discord.HTTPException:
            failed += 1
            issues.append({"kind": kind, "name": name, "reason": "DISCORD_REFUSED"})
            return False

    for item in plan["channels"]:
        check_access()
        if item["wanted"] is None:
            action = http.delete_channel_permissions(item["id"], target_id, reason=reason)
        else:
            allow, deny = item["wanted"]
            action = http.edit_channel_permissions(
                item["id"], target_id, str(allow), str(deny), 0, reason=reason)
        done += await step("CHANNEL", item["name"], action)
        await on_progress(done, failed, total)

    for rule in plan["rules"]:
        check_access()

        async def edit_rule(rule=rule) -> None:
            # The list is replaced as a whole, so start from its current content.
            live = await http.get_auto_moderation_rule(guild.id, rule["id"])
            exempt = [role_id for role_id in live.get("exempt_roles", []) if int(role_id) != target_id]
            if rule["exempt"]:
                exempt.append(str(target_id))
            await http.edit_auto_moderation_rule(guild.id, rule["id"], reason=reason, exempt_roles=exempt)

        done += await step("AUTOMOD", rule["name"], edit_rule())
        await on_progress(done, failed, total)

    if plan["antispam"] is not None:
        check_access()
        try:
            await asyncio.to_thread(antispam.set_role_exemption, guild.id, target_id, plan["antispam"])
            done += 1
        except Exception as exc:  # A database problem here must not stop the rest of the copy.
            limit = isinstance(exc, antispam.ExemptionLimitError)
            if not limit:
                logger.exception("Role clone: anti-spam exemption was not saved for guild %s", guild.id)
            failed += 1
            issues.append({"kind": "ANTISPAM", "name": "", "reason": "ANTISPAM_LIMIT" if limit else "NOT_SAVED"})
        await on_progress(done, failed, total)

    check_access()
    settings = plan["settings"]
    route = Route("PATCH", "/guilds/{guild_id}/roles/{role_id}", guild_id=guild.id, role_id=target_id)
    done += await step("ROLE", "", http.request(route, json=_settings_payload(settings), reason=reason))
    target_has_icon = not created and (plan["target"].icon or plan["target"].unicode_emoji)
    if settings["icon"] or settings["emoji"] or target_has_icon:
        await step("ICON", "", _copy_icon(guild, source, target_id, settings, reason))
    if created:
        await step("POSITION", "", _place_below(guild, source.id, target_id, reason))
    await on_progress(done, failed, total)
    return {"targetRoleId": target_id, "created": created, "done": done,
            "failed": failed, "total": total, "issues": issues}
