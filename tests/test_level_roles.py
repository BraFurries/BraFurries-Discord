"""Level roles and the level-change path: Discord and database doubles only."""
import asyncio
import importlib
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import discord

with patch("mysql.connector.pooling.MySQLConnectionPool"):
    from core import level_roles, role_change_log
    from core.economy_settings import EconomySettings
    from core.level_rewards import Prize, applies_to, describe_prizes
    from core.level_roles import LevelRole, planned_change, role_for_level

ROLES = [LevelRole(1, 105, 5), LevelRole(2, 110, 10), LevelRole(3, 120, 20, retired=True)]


class Role(SimpleNamespace):
    managed = False

    def __lt__(self, other):
        return self.position < other.position

    __hash__ = object.__hash__


def role(ident, position=1):
    return Role(id=ident, name=f"Cargo {ident}", position=position)


def guild(*members, chunked=True):
    roles = {ident: role(ident) for ident in (1, 105, 110, 120, 900)}
    for item in roles.values():
        item.members = [person for person in members if item.id in {held.id for held in person.roles}]
    me = SimpleNamespace(top_role=role(999, 50), guild_permissions=SimpleNamespace(manage_roles=True))
    result = SimpleNamespace(id=1, me=me, members=list(members), chunked=chunked, get_role=roles.get)
    for person in members:
        person.guild = result
    return result


def member(ident, *role_ids, **extra):
    return SimpleNamespace(**{"id": ident, "bot": False, "pending": False, "roles": [role(item) for item in role_ids],
                              "add_roles": AsyncMock(), "remove_roles": AsyncMock(), **extra})


def plan(person, level, **options):
    add, remove = planned_change(person, ROLES, level, **options)
    return add, [item.id for item in remove]


def test_only_the_highest_level_reached_counts():
    assert [role_for_level(ROLES, level) for level in (0, 4, 5, 9, 10, 99)] == [None, None, 105, 105, 110, 110]


def test_level_up_swaps_and_other_roles_stay():
    assert plan(member(5, 105, 900), 12) == (110, [105])
    assert plan(member(5, 110, 900), 12) == (None, [])


def test_losing_levels_and_retired_roles_are_cleaned():
    assert plan(member(5, 110, 120), 6) == (105, [110, 120])
    assert plan(member(5, 105), 0) == (None, [105])


def test_role_held_by_a_temporary_grant_is_kept():
    assert plan(member(5, 105), 12, kept={(5, 105)}) == (110, [])


def test_bots_pending_members_and_portaria_visitors_are_left_alone():
    assert plan(member(5, bot=True), 12) == (None, [])
    assert plan(member(5, pending=True), 12) == (None, [])
    assert plan(member(5, 900), 12, visitor_role_id=900) == (None, [])


def sweep(server, levels, limit=60):
    forget = Mock()
    with patch.object(level_roles, "_load_members", return_value=(levels, set(), None)), \
            patch.object(level_roles, "_forget_retired", forget), patch.object(level_roles, "silence_roles") as silence:
        changed = asyncio.run(level_roles.sweep_guild(server, ROLES, limit))
    return changed, forget, silence


def test_sweep_fixes_only_who_is_wrong_and_stays_out_of_the_log():
    right, wrong = member(1, 105), member(2, 105)
    changed, forget, silence = sweep(guild(right, wrong), {1: 6, 2: 11})
    assert changed == 1
    right.add_roles.assert_not_awaited()
    assert wrong.add_roles.await_args.args[0].id == 110 and wrong.remove_roles.await_args.args[0].id == 105
    silence.assert_called_once_with(1, 2, [105, 110])
    forget.assert_called_once_with(3)


def test_retired_role_waits_until_nobody_has_it():
    server = guild(member(1, 120))
    assert sweep(server, {})[1].call_count == 0
    assert sweep(guild(chunked=False), {})[1].call_count == 0


def test_sweep_respects_the_limit_and_stops_on_a_rate_limit():
    people = [member(ident) for ident in range(1, 6)]
    assert sweep(guild(*people), {ident: 6 for ident in range(1, 6)}, limit=2)[0] == 2
    people = [member(ident) for ident in range(1, 4)]
    people[0].add_roles.side_effect = discord.RateLimited(300)
    sweep(guild(*people), {ident: 6 for ident in range(1, 4)})
    people[1].add_roles.assert_not_awaited()


def test_unavailable_role_never_removes_the_current_one():
    person = member(5, 105)
    server = guild(person)
    server.me.top_role = role(999, 0)
    assert asyncio.run(level_roles.apply_change(person, 110, [person.roles[0]], 12)) is False
    person.remove_roles.assert_not_awaited()


def test_silenced_roles_do_not_reach_the_role_log():
    def person(*ids):
        return SimpleNamespace(id=7, name="a", display_name="a", guild=SimpleNamespace(id=1), roles=[role(i) for i in ids],
                               display_avatar=SimpleNamespace(url="https://cdn.example/a.png"))
    role_change_log.silence_roles(1, 7, [105, 110])
    buffer = role_change_log.RoleChangeBuffer()
    assert buffer.record(person(105), person(110)) is False
    assert buffer.record(person(105), person(110, 900)) is True
    assert list(buffer.take(1, everything=True)[0].roles) == [900]


def test_reward_levels():
    every, once = {"trigger_type": "EVERY", "level_value": 5}, {"trigger_type": "LEVEL", "level_value": 5}
    assert [level for level in range(1, 16) if applies_to(every, level)] == [5, 10, 15]
    assert [level for level in range(1, 16) if applies_to(once, level)] == [5]


def test_prizes_are_told_in_one_line():
    prizes = [Prize(5, coins=100, role_name="Brilho", role_seconds=86400), Prize(10, coins=50, role_name="Brilho", role_seconds=86400),
              Prize(10, item_name="Caneca "), Prize(10, role_name="Hora", role_seconds=3600)]
    with patch("core.level_rewards.get_economy_settings", return_value=EconomySettings()):
        text = describe_prizes(1, prizes)
        assert describe_prizes(1, []) == ""
    assert "**150**" in text and text.endswith("cargo **Brilho** por 2 dias, cargo **Hora** por 1 hora, 1x **Caneca**")


def level_change(previous, new, *, prizes=(), warning=True, settle_error=None):
    with patch("mysql.connector.pooling.MySQLConnectionPool"):
        routine = importlib.import_module("core.routine_functions")
    channel = SimpleNamespace(id=30, send=AsyncMock())
    server = SimpleNamespace(id=1, get_channel=lambda _ident: channel, get_thread=lambda _ident: None)
    person = SimpleNamespace(id=5, guild=server, mention="<@5>", display_name="Titio")
    settle = Mock(return_value=list(prizes), side_effect=settle_error)
    with patch.object(routine, "sync_level_role", AsyncMock(side_effect=RuntimeError("discord"))) as sync, \
            patch.object(routine, "settle_level_rewards", settle), \
            patch("core.level_rewards.get_economy_settings", return_value=EconomySettings()):
        asyncio.run(routine.handle_level_change(person, 7, previous, new, {"levelupWarning": warning, "levelupWarningChannel": 30}))
    return sync, settle, channel.send


def test_level_up_pays_and_announces_even_if_the_role_fails():
    sync, settle, send = level_change(9, 10, prizes=[Prize(10, coins=500)])
    sync.assert_awaited_once()
    settle.assert_called_once_with(1, 7, 5)
    message = send.await_args.args[0]
    assert "**10**" in message and "🎁 Recompensa:" in message and "**500**" in message


def test_level_down_only_changes_the_role():
    sync, settle, send = level_change(10, 9)
    sync.assert_awaited_once()
    settle.assert_not_called()
    send.assert_not_awaited()


def test_rewards_are_paid_with_the_warning_off_and_failures_never_escape():
    _, settle, send = level_change(9, 10, warning=False)
    settle.assert_called_once()
    send.assert_not_awaited()
    _, _, send = level_change(9, 10, settle_error=RuntimeError("db"))
    assert "Recompensa" not in send.await_args.args[0]


def test_pending_rewards_give_the_normal_path_a_chance_first():
    with patch("mysql.connector.pooling.MySQLConnectionPool"):
        module = importlib.import_module("cogs.level_roles")
    cog = module.LevelRolesCog(SimpleNamespace(guilds=[SimpleNamespace(id=1)]))
    settle = Mock()
    with patch.object(module, "pending_members", side_effect=[[(1, 7, 5)], [(1, 7, 5), (1, 8, 6)]]), \
            patch.object(module, "settle_level_rewards", settle):
        asyncio.run(module.LevelRolesCog.reward_tick.coro(cog))
        settle.assert_not_called()
        asyncio.run(module.LevelRolesCog.reward_tick.coro(cog))
    settle.assert_called_once_with(1, 7, 5)
