import asyncio
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import discord
import pytest

with patch("mysql.connector.pooling.MySQLConnectionPool"):
    from core import database
    from core import store_roles


class Cursor:
    """Scripted cursor: each fetchone() pops the next row."""

    def __init__(self, rows=()):
        self.rows = list(rows)
        self.executed = []
        self.rowcount = 1
        self.lastrowid = 77

    def execute(self, query, params=None):
        self.executed.append((" ".join(query.split()), params))

    def fetchone(self):
        return self.rows.pop(0) if self.rows else None


def connection_for(cursor):
    @contextmanager
    def connection(*_args, **_kwargs):
        yield cursor
    return connection


def _queries(cursor, prefix):
    return [params for query, params in cursor.executed if query.startswith(prefix)]


@pytest.fixture
def buy(monkeypatch):
    monkeypatch.setattr(database, "includeUser", lambda *_a, **_k: 42)
    monkeypatch.setattr(database, "_ensure_user_inventory_schema", lambda _c: None)

    def run(item, rows, quantity=1):
        cursor = Cursor(rows=[{"community_id": 3}, item, *rows])
        monkeypatch.setattr(database, "pooled_connection", connection_for(cursor))
        return database.purchase_community_store_item(9, SimpleNamespace(id=700), item["id"], quantity), cursor

    return run


TEMPORARY = {"id": 5, "active": 1, "archived_at": None, "service_type": "TEMPORARY_ROLE", "service_guild_id": 9,
             "service_role_id": 55, "duration": 3600, "item_price": 100, "item_name": "Destaque",
             "owner_user_id": None, "is_service": 1, "allow_multiple": 0}
EQUIPPABLE = {"id": 6, "active": 1, "archived_at": None, "service_type": "EQUIPPABLE_ROLE", "service_guild_id": 9,
              "service_role_id": 66, "duration": None, "item_price": 300, "item_name": "Cor roxa",
              "owner_user_id": None, "is_service": 0, "allow_multiple": 0,
              "quantity_total": 10, "quantity_available": 4}


def test_temporary_role_is_applied_at_purchase_and_units_add_time(buy):
    result, cursor = buy(dict(TEMPORARY), [{"id": 1, "bank_balance": 1000}, None, {"expiring_date": "2026-12-24"}],
                         quantity=3)
    assert result["buyer_balance"] == 700
    assert result["temporary_role"] == {"id": 77, "extended": False, "expires_at": "2026-12-24"}
    insert = _queries(cursor, "INSERT INTO user_temp_roles")[0]
    assert insert[1] == 3 * 3600
    # Never stored for later use.
    assert not _queries(cursor, "INSERT INTO user_inventory")
    assert not _queries(cursor, "UPDATE user_inventory")


def test_temporary_role_bought_again_extends_the_same_grant(buy):
    result, cursor = buy(dict(TEMPORARY), [{"id": 1, "bank_balance": 1000}, {"id": 12}, {"expiring_date": "x"}])
    assert result["temporary_role"]["extended"] and result["temporary_role"]["id"] == 12
    assert any("GREATEST(expiring_date, UTC_TIMESTAMP(6))" in q for q, _ in cursor.executed)


def test_equippable_role_is_owned_once_equipped_and_uses_stock(buy):
    result, cursor = buy(dict(EQUIPPABLE), [None, {"id": 1, "bank_balance": 300}])
    assert result["buyer_balance"] == 0
    assert result["owned_role"] == {"id": 77, "role_id": 66, "equipped": True}
    assert _queries(cursor, "INSERT INTO economy_owned_roles")[0] == (3, 9, 42, 700, 66, 6)
    assert _queries(cursor, "UPDATE community_store SET quantity_available = quantity_available - 1")


@pytest.mark.parametrize("item, rows, quantity, message", [
    (EQUIPPABLE, [{"id": 9}], 1, "já tem este cargo"),
    (EQUIPPABLE, [None], 2, "uma vez só"),
    ({**EQUIPPABLE, "quantity_available": 0}, [None], 1, "esgotou"),
    (EQUIPPABLE, [None, {"id": 1, "bank_balance": 299}], 1, "Saldo insuficiente"),
    ({**TEMPORARY, "service_guild_id": 8}, [], 1, "servidor em que ele existe"),
    (TEMPORARY, [], 101, "no máximo 100"),
])
def test_role_purchases_refuse_before_charging(buy, item, rows, quantity, message):
    with pytest.raises(ValueError, match=message):
        buy(dict(item), rows, quantity)


# ------------------------------------------------------------------ reconciler


class Role:
    def __init__(self, role_id, position=1):
        self.id = role_id
        self.position = position
        self.managed = False

    def is_default(self):
        return False

    def __ge__(self, other):
        return self.position >= other.position


def _world(has_role: bool, *, member_present=True):
    role = Role(66)
    member = SimpleNamespace(roles=[role] if has_role else [], add_roles=AsyncMock(), remove_roles=AsyncMock())
    me = SimpleNamespace(guild_permissions=SimpleNamespace(manage_roles=True), top_role=Role(1, position=10))
    guild = SimpleNamespace(
        me=me,
        get_role=lambda role_id: role if role_id == 66 else None,
        get_member=lambda user_id: member if member_present else None,
        fetch_member=AsyncMock(side_effect=discord.NotFound(SimpleNamespace(status=404, reason="x"), "x")),
    )
    bot = SimpleNamespace(get_guild=lambda guild_id: guild)
    return bot, member, role


def _row(equipped, added):
    return {"id": 1, "community_id": 3, "guild_id": 9, "discord_user_id": 700, "role_id": 66,
            "equipped": equipped, "sync_status": "PENDING", "role_added_by_bot": added, "version": 4}


@pytest.fixture
def finished(monkeypatch):
    calls = []
    monkeypatch.setattr(store_roles, "_claim", lambda row: 5)
    monkeypatch.setattr(store_roles, "_finish",
                        lambda row, claimed, added, error: calls.append((claimed, added, error)) or True)
    monkeypatch.setattr(store_roles, "_held_by_temporary_grant", lambda row: False)
    monkeypatch.setattr(store_roles, "_team_role_required", lambda *a: False)
    return calls


def test_equipping_adds_the_role_and_remembers_coddy_added_it(finished):
    bot, member, role = _world(has_role=False)
    asyncio.run(store_roles.reconcile_owned_role(bot, _row(1, 0)))
    member.add_roles.assert_awaited_once()
    assert finished == [(5, True, None)]


def test_equipping_a_role_the_member_already_has_does_not_take_ownership(finished):
    bot, member, _ = _world(has_role=True)
    asyncio.run(store_roles.reconcile_owned_role(bot, _row(1, 0)))
    member.add_roles.assert_not_awaited()
    assert finished == [(5, False, None)]


def test_unequipping_removes_only_what_coddy_added(finished):
    bot, member, _ = _world(has_role=True)
    asyncio.run(store_roles.reconcile_owned_role(bot, _row(0, 1)))
    member.remove_roles.assert_awaited_once()
    assert finished[-1] == (5, False, None)

    bot, member, _ = _world(has_role=True)
    asyncio.run(store_roles.reconcile_owned_role(bot, _row(0, 0)))
    member.remove_roles.assert_not_awaited()


def test_unequipping_keeps_a_role_held_by_a_temporary_grant_or_a_team_role(finished, monkeypatch):
    monkeypatch.setattr(store_roles, "_held_by_temporary_grant", lambda row: True)
    bot, member, _ = _world(has_role=True)
    asyncio.run(store_roles.reconcile_owned_role(bot, _row(0, 1)))
    member.remove_roles.assert_not_awaited()

    monkeypatch.setattr(store_roles, "_held_by_temporary_grant", lambda row: False)
    monkeypatch.setattr(store_roles, "_team_role_required", lambda *a: True)
    bot, member, _ = _world(has_role=True)
    asyncio.run(store_roles.reconcile_owned_role(bot, _row(0, 1)))
    member.remove_roles.assert_not_awaited()


def test_member_outside_the_server_is_settled_and_waits_for_their_return(finished):
    bot, member, _ = _world(has_role=False, member_present=False)
    asyncio.run(store_roles.reconcile_owned_role(bot, _row(1, 1)))
    member.add_roles.assert_not_awaited()
    assert finished == [(5, False, None)]


def test_missing_role_or_lost_claim(finished, monkeypatch):
    bot, member, _ = _world(has_role=False)
    row = {**_row(1, 0), "role_id": 99}
    asyncio.run(store_roles.reconcile_owned_role(bot, row))
    assert finished == [(5, False, "ROLE_NOT_FOUND")]

    monkeypatch.setattr(store_roles, "_claim", lambda row: None)
    asyncio.run(store_roles.reconcile_owned_role(bot, _row(1, 0)))
    member.add_roles.assert_not_awaited()
    assert len(finished) == 1


def test_member_choice_is_scoped_to_their_own_rows(monkeypatch):
    monkeypatch.setattr(store_roles, "_owner_user_id", lambda guild_id, member: 42)
    cursor = Cursor(rows=[None])
    monkeypatch.setattr(store_roles, "_connection", connection_for(cursor))
    assert store_roles.set_equipped(9, SimpleNamespace(id=700), 1, False) is False
    update = _queries(cursor, "UPDATE economy_owned_roles")[0]
    assert update == (0, 1, 9, 42, 0)

    cursor = Cursor()
    monkeypatch.setattr(store_roles, "_connection", connection_for(cursor))
    store_roles.requeue_member(9, 700)
    assert "equipped = 1" in cursor.executed[0][0] and cursor.executed[0][1] == (9, 700)


# ------------------------------------------------------------------ active roles in the inventory

with patch("mysql.connector.pooling.MySQLConnectionPool"):
    from core import active_roles


@pytest.mark.parametrize("reason, label", [
    ("Compra na loja do Coddy: Destaque", "Loja: Destaque"),
    ("Prêmio do sorteio: Natal", "Sorteio: Natal"),
    ("Aniversário", "Aniversário"),
    ("Bump Individual Reward", "Recompensa de bump"),
    ("Bump Monthly Top 3 Reward", "Top 3 do bump no mês"),
    ("castigo por spam no geral", "Dado pela equipe"),
    (None, "Dado pela equipe"),
])
def test_origin_never_exposes_staff_reasons(reason, label):
    assert active_roles.origin_label(reason) == label


class ListCursor(Cursor):
    def __init__(self, rows):
        super().__init__()
        self.all = rows

    def fetchall(self):
        return self.all


def test_active_roles_keep_the_longest_grant_per_role(monkeypatch):
    cursor = ListCursor([
        {"role_id": 67, "reason": "Aniversário", "remaining_seconds": 259200},
        {"role_id": 66, "reason": "Compra na loja do Coddy: Destaque", "remaining_seconds": 7200},
        {"role_id": 67, "reason": "Bump Individual Reward", "remaining_seconds": 60},
    ])
    monkeypatch.setattr(active_roles, "_connection", connection_for(cursor))
    assert active_roles.list_active_temporary_roles(9, 700) == [
        {"role_id": 67, "origin": "Aniversário", "remaining_seconds": 259200},
        {"role_id": 66, "origin": "Loja: Destaque", "remaining_seconds": 7200},
    ]
    query, params = cursor.executed[0]
    assert params == (9, 700)
    # Each source is measured with the clock it expires with; Portaria access roles are left out.
    assert "TIMESTAMPDIFF(SECOND, NOW()" in query and "TIMESTAMPDIFF(SECOND, UTC_TIMESTAMP(6)" in query
    assert "visitante_role_id" in query and "acesso_provisorio_role_id" in query


def test_active_roles_fail_quietly(monkeypatch):
    @contextmanager
    def broken():
        raise RuntimeError("db down")
        yield
    monkeypatch.setattr(active_roles, "_connection", broken)
    assert active_roles.list_active_temporary_roles(9, 700) == []


def test_inventory_shows_active_and_equippable_roles_even_without_items():
    with patch("mysql.connector.pooling.MySQLConnectionPool"):
        from cogs.economy import InventoryView

    async def build():
        interaction = SimpleNamespace(user=SimpleNamespace(display_name="Ana", id=700), guild=SimpleNamespace(id=9))
        view = InventoryView(
            interaction, [],
            [{"role_id": 67, "origin": "Aniversário", "remaining_seconds": 3600}],
            [{"equipped": 1}, {"equipped": 0}],
        )
        return view.build_embed()

    embed = asyncio.run(build())
    fields = {field.name: field.value for field in embed.fields}
    assert "<@&67> — Aniversário · termina <t:" in fields["⏳ Cargos temporários ativos"]
    assert fields["🎨 Cargos equipáveis"].startswith("1 de 2 equipado.")
    assert embed.description == "Nenhum item no inventário."


# ------------------------------------------------------------------ purchase requirements

def test_requirements_list_what_is_missing():
    item = {"required_min_level": 10, "required_role_id": 66, "required_role_guild_id": 9}
    assert database.missing_purchase_requirements(item, guild_id=9, member_role_ids={66}, level=10) == []
    assert database.missing_purchase_requirements(item, guild_id=9, member_role_ids=set(), level=3) == [
        "ter o cargo <@&66>", "estar no nível 10 (você está no 3)"]
    # The role belongs to another server of the community: buy it there.
    assert database.missing_purchase_requirements(item, guild_id=8, member_role_ids={66}, level=50) == [
        "comprar no servidor onde o cargo exigido existe"]
    assert database.missing_purchase_requirements({}, guild_id=9, member_role_ids=set(), level=0) == []


def test_purchase_checks_requirements_before_charging(buy, monkeypatch):
    item = {**EQUIPPABLE, "required_min_level": 10, "required_role_id": None, "required_role_guild_id": None}
    with pytest.raises(ValueError, match="estar no nível 10 \\(você está no 4\\)"):
        _, cursor = buy(dict(item), [{"current_level": 4}])
    # Reaching the level lets the same purchase through, charged once.
    result, cursor = buy(dict(item), [{"current_level": 12}, None, {"id": 1, "bank_balance": 300}])
    assert result["owned_role"]["role_id"] == 66
    assert len(_queries(cursor, "UPDATE user_economy SET bank_balance")) == 1


def test_role_requirement_uses_the_members_roles(monkeypatch):
    monkeypatch.setattr(database, "includeUser", lambda *_a, **_k: 42)
    monkeypatch.setattr(database, "_ensure_user_inventory_schema", lambda _c: None)
    item = {**TEMPORARY, "required_role_id": 80, "required_role_guild_id": 9, "required_min_level": None}
    cursor = Cursor(rows=[{"community_id": 3}, dict(item)])
    monkeypatch.setattr(database, "pooled_connection", connection_for(cursor))
    without = SimpleNamespace(id=700, roles=[SimpleNamespace(id=1)])
    with pytest.raises(ValueError, match="ter o cargo <@&80>"):
        database.purchase_community_store_item(9, without, 5, 1)
    assert not _queries(cursor, "UPDATE user_economy")


def test_store_shows_requirements():
    with patch("mysql.connector.pooling.MySQLConnectionPool"):
        from cogs.economy import _requirements_text
    assert _requirements_text({}, 9) == ""
    assert _requirements_text({"required_min_level": 10, "required_role_id": 66, "required_role_guild_id": 9}, 9) == \
        "🔒 Requer: nível 10 · cargo <@&66>"
    assert _requirements_text({"required_role_id": 66, "required_role_guild_id": 8, "required_role_name": "Ativo"}, 9) == \
        "🔒 Requer: cargo Ativo (só no servidor desse cargo)"
