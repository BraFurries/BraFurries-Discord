"""Role clone tests use only fake guilds; never connect to Discord."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import discord
import pytest

from core import antispam
from core.bulk_role_assignment import BulkRolePreviewError
from core.role_clone import apply_role_clone, build_role_clone_plan, role_clone_preview
from core.role_tool_runtime import RoleToolRuntime

SOURCE, TARGET, NEW = 55, 66, 700
UNKNOWN_BIT = 1 << 60  # A permission this discord.py version has never heard of.


@pytest.fixture(autouse=True)
def exemptions(monkeypatch):
    """Anti-spam never configured by default; tests replace the set when they need it."""
    state = {"roles": None, "writes": []}
    monkeypatch.setattr(antispam, "exempt_role_ids", lambda guild_id: state["roles"])
    monkeypatch.setattr(antispam, "set_role_exemption", lambda *args: state["writes"].append(args))
    return state


class FakeRole:
    def __init__(self, id, name, position, managed=False):
        self.id, self.name, self.position, self.managed = id, name, position, managed
        self.members, self.icon, self.unicode_emoji = [], None, None

    def is_default(self):
        return False

    def __gt__(self, other):
        return self.position > other.position


def channel(id, name, overwrites, **bot_here):
    here = {"view_channel": True, "manage_roles": True, **bot_here}
    return SimpleNamespace(
        id=id, name=name,
        _overwrites=[SimpleNamespace(id=role, allow=allow, deny=deny) for role, (allow, deny) in overwrites.items()],
        permissions_for=lambda member: SimpleNamespace(**here),
    )


def raw_role(id, position, **extra):
    return {"id": str(id), "position": position, "permissions": "0", "color": 0, "hoist": False,
            "mentionable": False, "icon": None, "unicode_emoji": None, **extra}


def fixture(*, bot_permissions=None, rules=None):
    source, target = FakeRole(SOURCE, "Moderador", 4), FakeRole(TARGET, "Trainee", 2)
    actor = SimpleNamespace(id=101, top_role=FakeRole(100, "Admin", 15),
                            guild_permissions=SimpleNamespace(administrator=True))
    calls = []

    def record(name, result=None):
        async def run(*args, **kwargs):
            calls.append((name, args, kwargs))
            return result
        return AsyncMock(side_effect=run)

    rules = rules if rules is not None else [
        {"id": "1", "name": "Links", "exempt_roles": [str(SOURCE), "9"]},
        {"id": "2", "name": "Palavras", "exempt_roles": [str(TARGET), "9"]},
        {"id": "3", "name": "Spam", "exempt_roles": ["9"]},
    ]
    http = SimpleNamespace(
        get_roles=AsyncMock(return_value=[
            raw_role(777, 0), raw_role(NEW, 1), raw_role(TARGET, 2),
            raw_role(SOURCE, 4, permissions=str(UNKNOWN_BIT | 8192), color=255, hoist=True,
                     colors={"primary_color": 255, "secondary_color": 9, "tertiary_color": None}),
        ]),
        get_auto_moderation_rules=AsyncMock(return_value=rules),
        get_auto_moderation_rule=AsyncMock(
            side_effect=lambda guild_id, rule_id: _find(rules, rule_id)),
        edit_auto_moderation_rule=record("rule"),
        edit_channel_permissions=record("channel"),
        delete_channel_permissions=record("remove"),
        create_role=record("create", {"id": str(NEW)}),
        move_role_position=record("move"),
        edit_role=record("icon"),
        request=record("settings"),
    )
    guild = SimpleNamespace(
        id=777, owner_id=999, _state=SimpleNamespace(http=http),
        channels=[
            channel(1, "geral", {SOURCE: (UNKNOWN_BIT, 2048)}),
            channel(2, "igual", {SOURCE: (1024, 0), TARGET: (1024, 0)}),
            channel(3, "só do destino", {TARGET: (1024, 0)}),
            channel(4, "sem nada", {9: (1024, 0)}),
        ],
        me=SimpleNamespace(top_role=FakeRole(200, "Coddy", 20),
                           guild_permissions=bot_permissions or discord.Permissions(administrator=True, manage_roles=True)),
        get_member=lambda uid: actor if uid == 101 else None,
        get_role=lambda rid: {SOURCE: source, TARGET: target}.get(rid),
    )
    return guild, http, calls


def _find(rules, rule_id):
    return next(rule for rule in rules if int(rule["id"]) == rule_id)


async def clone(guild, target_id, **overrides):
    plan = await build_role_clone_plan(guild, 101, SOURCE, target_id)
    options = {"new_role_name": None if target_id else "Novo", "reason": "teste",
               "check_access": lambda: None, "on_created": AsyncMock(), "on_progress": AsyncMock(), **overrides}
    return await apply_role_clone(guild, plan, **options), options


def test_preview_lists_only_real_differences_and_never_writes():
    async def scenario():
        guild, http, calls = fixture()
        preview = role_clone_preview(guild, await build_role_clone_plan(guild, 101, SOURCE, TARGET))
        assert preview["channels"] == [{"name": "geral", "action": "SET"},
                                       {"name": "só do destino", "action": "REMOVE"}]
        assert preview["automodRules"] == [{"name": "Links", "action": "SET"},
                                           {"name": "Palavras", "action": "REMOVE"}]
        assert preview["permissionCount"] == 2
        assert preview["steps"] == 5
        assert calls == []
    asyncio.run(scenario())


def test_existing_destination_mirrors_the_source_and_gets_guild_permissions_last():
    async def scenario():
        guild, http, calls = fixture()
        result, options = await clone(guild, TARGET)
        assert [name for name, *_ in calls] == ["channel", "remove", "rule", "rule", "settings"]
        # Raw bits: permissions unknown to discord.py are copied too.
        assert calls[0][1] == (1, TARGET, str(UNKNOWN_BIT), "2048", 0)
        assert calls[1][1] == (3, TARGET)
        assert calls[2][2]["exempt_roles"] == [str(SOURCE), "9", str(TARGET)]
        assert calls[3][2]["exempt_roles"] == ["9"]
        assert calls[4][2]["json"] == {
            "permissions": str(UNKNOWN_BIT | 8192), "hoist": True, "mentionable": False,
            "colors": {"primary_color": 255, "secondary_color": 9, "tertiary_color": None},
        }
        assert result["issues"] == [] and result["done"] == result["total"] == 5
        options["on_created"].assert_not_awaited()
    asyncio.run(scenario())


def test_new_role_is_born_without_permissions_and_placed_right_below_the_source():
    async def scenario():
        guild, http, calls = fixture()
        result, options = await clone(guild, None)
        assert calls[0][0] == "create"
        assert calls[0][2] == {"reason": "teste", "name": "Novo", "permissions": "0"}
        options["on_created"].assert_awaited_once_with(NEW)
        assert calls[-1][0] == "move"
        assert calls[-1][1][1] == [{"id": TARGET, "position": 1}, {"id": NEW, "position": 2},
                                   {"id": SOURCE, "position": 3}]
        assert result["created"] and result["targetRoleId"] == NEW
    asyncio.run(scenario())


def test_one_refused_channel_is_reported_and_does_not_stop_the_copy():
    async def scenario():
        guild, http, calls = fixture()
        http.edit_channel_permissions = AsyncMock(
            side_effect=discord.HTTPException(SimpleNamespace(status=403, reason="Forbidden"), "não"))
        result, _ = await clone(guild, TARGET)
        assert result["issues"] == [{"kind": "CHANNEL", "name": "geral", "reason": "DISCORD_REFUSED"}]
        assert result["failed"] == 1
        assert calls[-1][0] == "settings"
    asyncio.run(scenario())


def test_limited_coddy_blocks_missing_permissions_and_reports_what_it_cannot_reach():
    async def scenario():
        guild, http, _ = fixture(bot_permissions=discord.Permissions(manage_roles=True))
        guild.channels[2] = channel(3, "privado", {SOURCE: (0, 0)}, view_channel=False)
        plan = await build_role_clone_plan(guild, 101, SOURCE, None)
        assert plan["blockers"] == ["BOT_MISSING_PERMISSIONS"]
        assert plan["missingPermissions"] == ["manage_messages"]
        reasons = {(issue["name"], issue["reason"]) for issue in plan["issues"]}
        assert ("privado", "NO_CHANNEL_ACCESS") in reasons
        assert ("geral", "MISSING_PERMISSION") in reasons
        assert ("", "MISSING_PERMISSION") in reasons
        http.get_auto_moderation_rules.assert_not_awaited()
    asyncio.run(scenario())


def test_automod_rule_with_a_full_exemption_list_is_reported():
    async def scenario():
        full = [str(SOURCE)] + [str(1000 + index) for index in range(19)]
        guild, *_ = fixture(rules=[{"id": "1", "name": "Links", "exempt_roles": full}])
        plan = await build_role_clone_plan(guild, 101, SOURCE, TARGET)
        assert plan["rules"] == []
        assert plan["issues"] == [{"kind": "AUTOMOD", "name": "Links", "reason": "EXEMPT_LIMIT"}]
    asyncio.run(scenario())


def test_hierarchy_and_identity_are_enforced():
    async def scenario():
        guild, *_ = fixture()
        with pytest.raises(BulkRolePreviewError, match="identical"):
            await build_role_clone_plan(guild, 101, SOURCE, SOURCE)
        guild.get_member(101).top_role = FakeRole(1, "Baixo", 3)
        with pytest.raises(PermissionError, match="role_above_actor"):
            await build_role_clone_plan(guild, 101, SOURCE, None)
        guild.get_member(101).guild_permissions.administrator = False
        with pytest.raises(PermissionError, match="administrator"):
            await build_role_clone_plan(guild, 101, SOURCE, None)
    asyncio.run(scenario())


def test_worker_refuses_a_stale_preview_without_touching_discord():
    async def scenario():
        guild, http, calls = fixture()
        runtime = RoleToolRuntime(Mock())
        job = {"id": 3, "guild_id": 777, "community_id": 5, "actor_discord_user_id": 101,
               "operation_type": "ROLE_CLONE", "source_role_id": SOURCE, "role_id": TARGET,
               "new_role_name": None, "preview_fingerprint": "a" * 64}
        runtime._mark_interrupted = AsyncMock()
        runtime._heartbeat = AsyncMock()
        await runtime._run(guild, job)
        runtime._mark_interrupted.assert_awaited_once_with(job, "CLONE_PREVIEW_CHANGED")
        assert calls == [] and "clone_started" not in job

        plan = await build_role_clone_plan(guild, 101, SOURCE, TARGET)
        runtime._progress, runtime._complete = AsyncMock(), AsyncMock()
        await runtime._run(guild, {**job, "preview_fingerprint": plan["fingerprint"]})
        assert runtime._complete.await_args.args[1] == "SUCCEEDED"
        assert runtime._complete.await_args.kwargs["result"] == {"created": False, "issues": []}
    asyncio.run(scenario())


def test_antispam_exemption_follows_the_source_in_both_directions(exemptions):
    async def scenario():
        guild, *_ = fixture()
        exemptions["roles"] = {SOURCE}
        plan = await build_role_clone_plan(guild, 101, SOURCE, None)
        preview = role_clone_preview(guild, plan)
        assert preview["antispam"] == "SET" and preview["steps"] == 5
        result, _ = await clone(guild, None)
        assert exemptions["writes"] == [(777, NEW, True)]
        assert result["done"] == result["total"] == 5

        exemptions["roles"] = {TARGET}
        assert role_clone_preview(
            guild, await build_role_clone_plan(guild, 101, SOURCE, TARGET))["antispam"] == "REMOVE"
        await clone(guild, TARGET)
        assert exemptions["writes"][-1] == (777, TARGET, False)

        # Already equal, or never configured: nothing to do and nothing is created.
        exemptions["writes"].clear()
        for roles in (None, set(), {SOURCE, TARGET}):
            exemptions["roles"] = roles
            await clone(guild, TARGET)
        assert exemptions["writes"] == []
    asyncio.run(scenario())


def test_antispam_failure_is_reported_and_the_role_is_still_copied(exemptions, monkeypatch):
    async def scenario():
        guild, _, calls = fixture()
        exemptions["roles"] = {SOURCE} | set(range(1, 50))
        plan = await build_role_clone_plan(guild, 101, SOURCE, TARGET)
        assert plan["antispam"] is None
        assert {"kind": "ANTISPAM", "name": "", "reason": "ANTISPAM_LIMIT"} in plan["issues"]

        exemptions["roles"] = {SOURCE}
        monkeypatch.setattr(antispam, "set_role_exemption", Mock(side_effect=RuntimeError("banco fora")))
        result, _ = await clone(guild, TARGET)
        assert result["issues"] == [{"kind": "ANTISPAM", "name": "", "reason": "NOT_SAVED"}]
        assert calls[-1][0] == "settings"
    asyncio.run(scenario())
