"""Team role → Discord role reconciliation; all effects mocked, no Discord or DB."""
import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import discord
import pytest

with patch("mysql.connector.pooling.MySQLConnectionPool"):
    from core import team_role_discord_reconciler as worker
from core.team_role_holders import RoleHoldersError, build_role_holders


class Role:
    id = 50
    managed = False
    members: list = []

    def __init__(self, sensitive=False):
        self.permissions = SimpleNamespace(administrator=sensitive)

    def is_default(self):
        return False

    def __ge__(self, other):
        return False


@asynccontextmanager
async def no_lock(*args):
    yield


def make_guild(*, present=False, member_exists=True, sensitive=False):
    role = Role(sensitive)
    member = SimpleNamespace(id=7, roles=[role] if present else [],
                             add_roles=AsyncMock(), remove_roles=AsyncMock())

    async def fetch_member(user_id):
        raise discord.NotFound(SimpleNamespace(status=404, reason="nf"), "missing")

    guild = SimpleNamespace(
        id=1,
        get_role=lambda role_id: role if role_id == 50 else None,
        get_member=lambda user_id: member if (member_exists and user_id == 7) else None,
        fetch_member=fetch_member,
        me=SimpleNamespace(top_role=SimpleNamespace(),
                           guild_permissions=SimpleNamespace(manage_roles=True)))
    return guild, role, member


def row(desired=True):
    return dict(id=9, community_id=4, guild_id=1, discord_user_id=7, discord_role_id=50,
                desired=int(desired), sync_status="PENDING", version=1)


def prepare(monkeypatch, guild, *, temporary=False, confirmed=False):
    claimed = Mock(return_value=2)
    finished = Mock(return_value=True)
    monkeypatch.setattr(worker, "temp_role_lock", no_lock)
    monkeypatch.setattr(worker, "_claim", claimed)
    monkeypatch.setattr(worker, "_finish", finished)
    monkeypatch.setattr(worker, "_temporary_grant_requires", lambda _row: temporary)
    monkeypatch.setattr(worker, "_sensitive_link_confirmed", lambda _row: confirmed)
    monkeypatch.setattr(worker, "is_sensitive", lambda role: role.permissions.administrator)
    bot = SimpleNamespace(get_guild=lambda gid: guild if gid == 1 else None)
    return bot, claimed, finished


def error_of(finished):
    return finished.call_args.args[2]


def test_desired_role_is_added(monkeypatch):
    guild, role, member = make_guild()
    bot, claim, finish = prepare(monkeypatch, guild)
    asyncio.run(worker.reconcile_row(bot, row()))
    member.add_roles.assert_awaited_once()
    assert error_of(finish) is None


def test_desired_role_already_present_is_not_added_again(monkeypatch):
    guild, role, member = make_guild(present=True)
    bot, _, finish = prepare(monkeypatch, guild)
    asyncio.run(worker.reconcile_row(bot, row()))
    member.add_roles.assert_not_awaited()
    assert error_of(finish) is None


def test_member_outside_guild_waits_without_discord_effect(monkeypatch):
    guild, role, member = make_guild(member_exists=False)
    bot, _, finish = prepare(monkeypatch, guild)
    asyncio.run(worker.reconcile_row(bot, row()))
    member.add_roles.assert_not_awaited()
    assert error_of(finish) == "MEMBER_NOT_IN_GUILD"


def test_removal_of_absent_member_completes(monkeypatch):
    guild, role, member = make_guild(member_exists=False)
    bot, _, finish = prepare(monkeypatch, guild)
    asyncio.run(worker.reconcile_row(bot, row(desired=False)))
    assert error_of(finish) is None


def test_undesired_role_is_removed(monkeypatch):
    guild, role, member = make_guild(present=True)
    bot, _, finish = prepare(monkeypatch, guild)
    asyncio.run(worker.reconcile_row(bot, row(desired=False)))
    member.remove_roles.assert_awaited_once()
    assert error_of(finish) is None


def test_active_temporary_grant_keeps_the_role(monkeypatch):
    guild, role, member = make_guild(present=True)
    bot, _, finish = prepare(monkeypatch, guild, temporary=True)
    asyncio.run(worker.reconcile_row(bot, row(desired=False)))
    member.remove_roles.assert_not_awaited()
    assert error_of(finish) is None


def test_sensitive_role_needs_a_confirmed_link(monkeypatch):
    guild, role, member = make_guild(sensitive=True)
    bot, _, finish = prepare(monkeypatch, guild)
    asyncio.run(worker.reconcile_row(bot, row()))
    member.add_roles.assert_not_awaited()
    assert error_of(finish) == "ROLE_SENSITIVE_PERMISSIONS"


def test_missing_role_fails_only_when_it_must_be_added(monkeypatch):
    guild, role, member = make_guild()
    guild.get_role = lambda role_id: None
    bot, _, finish = prepare(monkeypatch, guild)
    asyncio.run(worker.reconcile_row(bot, row()))
    assert error_of(finish) == "ROLE_NOT_FOUND"
    asyncio.run(worker.reconcile_row(bot, row(desired=False)))
    assert error_of(finish) is None


def test_superseded_row_never_touches_discord(monkeypatch):
    guild, role, member = make_guild()
    bot, claim, finish = prepare(monkeypatch, guild)
    claim.return_value = None
    asyncio.run(worker.reconcile_row(bot, row()))
    member.add_roles.assert_not_awaited()
    finish.assert_not_called()


def test_unavailable_guild_is_reported(monkeypatch):
    guild, role, member = make_guild()
    bot, _, finish = prepare(monkeypatch, guild)
    asyncio.run(worker.reconcile_row(bot, {**row(), "guild_id": 99}))
    assert error_of(finish) == "GUILD_UNAVAILABLE"


def test_role_holders_exclude_bots_and_require_full_cache():
    people = [SimpleNamespace(id=3, bot=False), SimpleNamespace(id=2, bot=True), SimpleNamespace(id=1, bot=False)]
    role = SimpleNamespace(id=50, members=people, is_default=lambda: False)
    guild = SimpleNamespace(id=1, chunked=True, get_role=lambda role_id: role if role_id == 50 else None)
    assert build_role_holders(guild, 50) == {"guildId": "1", "roleId": "50", "memberIds": ["1", "3"]}
    guild.chunked = False
    with pytest.raises(RoleHoldersError) as exc:
        build_role_holders(guild, 50)
    assert exc.value.code == "member_cache_incomplete"
    with pytest.raises(RoleHoldersError):
        build_role_holders(SimpleNamespace(id=1, chunked=True, get_role=lambda _id: None), 50)


def test_sensitive_role_is_granted_through_a_confirmed_link(monkeypatch):
    guild, role, member = make_guild(sensitive=True)
    bot, _, finish = prepare(monkeypatch, guild, confirmed=True)
    asyncio.run(worker.reconcile_row(bot, row()))
    member.add_roles.assert_awaited_once()
    assert error_of(finish) is None
