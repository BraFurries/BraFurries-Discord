import asyncio
import importlib
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import discord

from core.log_types import LOG_TYPE_LABELS
from core.role_change_log import LOG_TYPE, RoleChangeBuffer, build_role_change_embed, pack_embeds


class Clock:
    now = 0.0

    def __call__(self):
        return self.now


def role(ident):
    return SimpleNamespace(id=ident, name=f"Cargo {ident}")


def member(roles, ident=5, guild=1):
    return SimpleNamespace(id=ident, name="patinha", display_name="Patinha", roles=[role(i) for i in roles], guild=SimpleNamespace(id=guild),
                  display_avatar=SimpleNamespace(url="https://cdn.example/a.png"))


def buffer():
    clock = Clock()
    return RoleChangeBuffer(clock), clock


def diff(*lines):
    return "```diff\n" + "\n".join(lines) + "\n```"


def fields(embed):
    return {item.name: item.value for item in embed.fields}


def test_type_is_offered_by_the_configuration_screens():
    assert LOG_TYPE_LABELS[LOG_TYPE] == "Alterações de cargos"


def test_quick_changes_leave_together_after_the_quiet_period():
    pending, clock = buffer()
    pending.record(member([1]), member([1, 2]))
    clock.now = 10
    pending.record(member([1, 2]), member([2, 3]))
    clock.now = 24
    assert pending.take(1) == []
    clock.now = 25
    [entry] = pending.take(1)
    assert build_role_change_embed(entry).description == diff("+ Cargo 2", "+ Cargo 3", "- Cargo 1")
    assert pending.next_due(1) is None


def test_constant_changes_are_not_held_forever():
    pending, clock = buffer()
    for second in range(0, 181, 10):
        clock.now = second
        pending.record(member([]), member([second + 1]))
    assert len(pending.take(1)) == 1


def test_role_given_and_taken_back_is_still_reported():
    pending, clock = buffer()
    pending.record(member([8]), member([9]))
    pending.record(member([9]), member([8]))
    [entry] = pending.take(1, everything=True)
    assert build_role_change_embed(entry).description == diff(
        "+ Cargo 9", "- Cargo 9", "- Cargo 8", "+ Cargo 8")


def test_other_member_updates_and_author_only_entries_send_nothing():
    pending, _ = buffer()
    assert pending.record(member([1]), member([1])) is False
    pending.record_author(1, 5, 77, None)
    assert pending.take(1, everything=True) == [] and pending.guild_ids() == []


def test_servers_never_mix():
    pending, _ = buffer()
    pending.record(member([], guild=1), member([1], guild=1))
    pending.record(member([], guild=2), member([2], guild=2))
    [entry] = pending.take(1, everything=True)
    assert list(entry.roles) == [1] and pending.guild_ids() == [2]


def test_embed_names_authors_and_roles():
    pending, _ = buffer()
    pending.record_author(1, 5, 77, "Compra na loja")
    pending.record(member([]), member([1, 2]))
    pending.record_author(1, 5, 77, "Compra na loja")
    [entry] = pending.take(1, everything=True)
    embed = build_role_change_embed(entry)
    assert embed.description == diff("+ Cargo 1", "+ Cargo 2")
    assert fields(embed) == {"Feito por": "<@77>: Compra na loja"}
    assert embed.author.name == "Patinha (patinha)"
    assert embed.footer.text == "ID: 5"


def test_role_name_cannot_close_the_block():
    pending, _ = buffer()
    after = member([])
    after.roles = [SimpleNamespace(id=1, name="```\n@everyone")]
    pending.record(member([]), after)
    [entry] = pending.take(1, everything=True)
    assert build_role_change_embed(entry).description == diff("+ ˋˋˋ @everyone")


def test_limits_of_discord_are_respected():
    pending, _ = buffer()
    many = [10**18 + i for i in range(120)]
    for ident in range(25):
        pending.record(member([], ident=ident + 1), member(many, ident=ident + 1))
    embeds = [build_role_change_embed(entry) for entry in pending.take(1, everything=True)]
    assert all(len(embed.description) <= 4096 and "e mais" in embed.description for embed in embeds)
    messages = pack_embeds(embeds)
    assert sum(map(len, messages)) == 25
    assert all(len(group) <= 10 and sum(map(len, group)) <= 6000 for group in messages)


def cog_module(config):
    database = SimpleNamespace(getLogConfig=Mock(return_value=config))
    with patch.dict(sys.modules, {"core.database": database}):
        sys.modules.pop("cogs.role_logs", None)
        return importlib.import_module("cogs.role_logs")


def unload_with_one_change(config):
    module = cog_module(config)
    channel = SimpleNamespace(send=AsyncMock())

    async def run():
        cog = module.RoleLogsCog(SimpleNamespace(get_guild=lambda ident: SimpleNamespace(id=ident)))
        with patch.object(module, "resolve_log_target", AsyncMock(return_value=channel)):
            await cog.on_member_update(member([]), member([4]))
            await cog.on_audit_log_entry_create(SimpleNamespace(
                action=discord.AuditLogAction.member_role_update, target=SimpleNamespace(id=5),
                guild=SimpleNamespace(id=1), user_id=77, reason=None))
            channel.send.assert_not_awaited()
            await cog.cog_unload()
        assert cog._workers == {}

    asyncio.run(run())
    return channel.send


def test_pending_changes_are_sent_on_shutdown_without_pinging():
    send = unload_with_one_change({"enabled": 1, "log_channel": 30})
    send.assert_awaited_once()
    [embed] = send.await_args.kwargs["embeds"]
    assert embed.description == diff("+ Cargo 4") and fields(embed) == {"Feito por": "<@77>"}
    assert send.await_args.kwargs["allowed_mentions"].roles is False


def test_disabled_log_sends_nothing():
    unload_with_one_change({"enabled": 0, "log_channel": 30}).assert_not_awaited()


def test_worker_sends_by_itself_and_finishes():
    module = cog_module({"enabled": 1, "log_channel": 30})
    channel = SimpleNamespace(send=AsyncMock())

    async def run():
        cog = module.RoleLogsCog(SimpleNamespace(get_guild=lambda ident: SimpleNamespace(id=ident)))
        clock = Clock()
        cog.buffer.clock = clock

        async def advance(seconds):
            clock.now += seconds

        with patch.object(module, "resolve_log_target", AsyncMock(return_value=channel)), \
                patch.object(module.asyncio, "sleep", advance):
            await cog.on_member_update(member([]), member([4]))
            await asyncio.wait_for(cog._workers[1], 2)
        assert cog._workers == {} and clock.now == 15

    asyncio.run(run())
    channel.send.assert_awaited_once()
