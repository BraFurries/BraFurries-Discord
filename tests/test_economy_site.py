import asyncio
from contextlib import contextmanager
from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import mysql.connector
import pytest

with patch("mysql.connector.pooling.MySQLConnectionPool"):
    from core import database
    from core import economy_settings
    from core import service_commands
    from core.economy_settings import EconomySettings, settings_from_row


class Cursor:
    """Scripted cursor: each fetchone() pops the next row."""

    def __init__(self, rows=(), errors=None):
        self.rows = list(rows)
        self.errors = list(errors or [])
        self.executed = []
        self.rowcount = 1
        self.lastrowid = 77

    def execute(self, query, params=None):
        self.executed.append((" ".join(query.split()), params))
        if self.errors:
            error = self.errors.pop(0)
            if error is not None:
                raise error

    def fetchone(self):
        return self.rows.pop(0) if self.rows else None


def connection_for(cursor):
    @contextmanager
    def connection(*_args, **_kwargs):
        yield cursor
    return connection


@pytest.fixture(autouse=True)
def fresh_cache():
    economy_settings.invalidate_economy_settings()
    yield
    economy_settings.invalidate_economy_settings()


def test_settings_defaults_and_currency_formatting():
    assert settings_from_row(None) == EconomySettings()
    settings = settings_from_row({
        "currency_name": " Patinhas ", "currency_prefix": "🐾", "transfer_tax": 2.5,
        "message_points": 3, "daily_max_points": 30, "economy_enabled": 1, "message_cooldown_seconds": None,
    })
    assert settings.amount(10) == "🐾 **10** Patinhas"
    assert settings.amount(10, bold=False) == "🐾 10 Patinhas"
    assert settings.message_cooldown_seconds == 60
    assert settings.message_rewards_enabled
    assert settings.transfer_tax(100) == 2
    assert settings.transfer_tax(39) == 0
    assert EconomySettings(currency_symbol="").amount(1) == "**1** moedas"
    assert not settings_from_row({"economy_enabled": 0, "message_points": 5, "daily_max_points": 5}).message_rewards_enabled
    assert settings_from_row({"transfer_tax": 99}).transfer_tax_percent == 50


def test_settings_survive_pending_migration_and_are_cached(monkeypatch):
    missing_column = mysql.connector.Error(errno=1054)
    cursor = Cursor(rows=[{"currency_name": "Ossos", "currency_prefix": "🦴", "transfer_tax": 10,
                           "message_points": 5, "daily_max_points": 50}],
                    errors=[missing_column, None])
    monkeypatch.setattr(database, "pooled_connection", connection_for(cursor))

    settings = economy_settings.get_economy_settings(1)
    # Before the migration only the currency is honoured; legacy behaviour otherwise.
    assert settings == EconomySettings(currency_name="Ossos", currency_symbol="🦴")
    assert economy_settings.get_economy_settings(1) is settings
    assert len(cursor.executed) == 2


def test_disabled_economy_stops_bump_and_birthday_coins(monkeypatch):
    monkeypatch.setattr(economy_settings, "_load", lambda _guild: EconomySettings(enabled=False))
    reader = Mock()
    monkeypatch.setattr(database, "get_bump_reward_economy_config", reader)
    assert database.get_bump_reward_points(1) == 0
    assert database.get_birthday_reward_points(1) == 0
    reader.assert_not_called()


def _reward(monkeypatch, day_row, *, coins=5, cap=20, cooldown=60):
    cursor = Cursor(rows=[day_row])
    monkeypatch.setattr(database, "pooled_connection", connection_for(cursor))
    monkeypatch.setattr(database, "includeUser", lambda *_a, **_k: 42)
    adjust = Mock(return_value=100)
    monkeypatch.setattr(database, "_adjust_user_balance_by_user_id", adjust)
    credited = database.reward_message_activity(
        9, SimpleNamespace(id=700), coins=coins, daily_cap=cap, cooldown_seconds=cooldown,
        reward_date=date(2026, 12, 22))
    return credited, adjust, cursor


def test_message_reward_credits_up_to_the_daily_cap(monkeypatch):
    credited, adjust, cursor = _reward(monkeypatch, {"points_earned": 0, "messages_rewarded": 0, "cooling_down": 0})
    assert credited == 5
    adjust.assert_called_once_with(cursor, 9, 42, 5)
    assert any("FOR UPDATE" in query for query, _ in cursor.executed)

    credited, adjust, _ = _reward(monkeypatch, {"points_earned": 18, "messages_rewarded": 4, "cooling_down": 0})
    assert credited == 2
    adjust.assert_called_once()

    credited, adjust, _ = _reward(monkeypatch, {"points_earned": 20, "messages_rewarded": 4, "cooling_down": 0})
    assert credited == 0
    adjust.assert_not_called()


def test_message_reward_respects_the_cooldown(monkeypatch):
    credited, adjust, cursor = _reward(monkeypatch, {"points_earned": 5, "messages_rewarded": 1, "cooling_down": 1})
    assert credited == 0
    adjust.assert_not_called()
    assert not any(query.startswith("UPDATE") for query, _ in cursor.executed)


def test_temporary_role_services_are_supported_without_code_handlers():
    assert database.is_store_service_supported({"id": 1, "service_type": "TEMPORARY_ROLE",
                                                "service_role_id": 5, "service_guild_id": 9})
    assert not database.is_store_service_supported({"id": 987654, "service_type": None})


def test_purchase_refuses_paused_and_archived_items(monkeypatch):
    monkeypatch.setattr(database, "includeUser", lambda *_a, **_k: 42)
    monkeypatch.setattr(database, "_ensure_user_inventory_schema", lambda _c: None)
    for item, message in [
        ({"id": 1, "active": 0, "archived_at": None}, "não está à venda"),
        ({"id": 1, "active": 1, "archived_at": "2026-12-22"}, "não encontrado"),
    ]:
        cursor = Cursor(rows=[{"community_id": 3}, item])
        monkeypatch.setattr(database, "pooled_connection", connection_for(cursor))
        with pytest.raises(ValueError, match=message):
            database.purchase_community_store_item(9, SimpleNamespace(id=700), 1)


def test_store_role_grant_creates_or_extends_a_manual_grant(monkeypatch):
    monkeypatch.setattr(database, "includeUser", lambda *_a, **_k: 42)
    cursor = Cursor(rows=[{"community_id": 3}, None, {"expiring_date": "2026-12-23"}])
    monkeypatch.setattr(database, "pooled_connection", connection_for(cursor))
    result = database.grant_store_temporary_role(
        guild_id=9, buyer=SimpleNamespace(id=700), role_id=55, duration_seconds=3600, item_name="Destaque")
    assert result == {"id": 77, "extended": False, "expires_at": "2026-12-23"}
    insert = next(params for query, params in cursor.executed if query.startswith("INSERT INTO user_temp_roles"))
    assert insert[:3] == (55, 3600, "Compra na loja do Coddy: Destaque")
    assert insert[5] == 700 and insert[6] == 42

    cursor = Cursor(rows=[{"community_id": 3}, {"id": 12}, {"expiring_date": "2026-12-30"}])
    monkeypatch.setattr(database, "pooled_connection", connection_for(cursor))
    result = database.grant_store_temporary_role(
        guild_id=9, buyer=SimpleNamespace(id=700), role_id=55, duration_seconds=3600, item_name="Destaque")
    assert result["extended"] and result["id"] == 12
    assert any("GREATEST(expiring_date, UTC_TIMESTAMP(6))" in query for query, _ in cursor.executed)


def test_role_service_only_runs_in_its_guild_and_reconciles_now(monkeypatch):
    role = object()
    guild = SimpleNamespace(id=9, get_role=lambda role_id: role if role_id == 55 else None)
    interaction = SimpleNamespace(guild=guild, user=SimpleNamespace(id=700), client=object())
    item = {"service_type": "TEMPORARY_ROLE", "service_guild_id": 9, "service_role_id": 55,
            "duration": 3600, "item_name": "Destaque"}
    grant = Mock(return_value={"id": 1})
    reconcile = AsyncMock()
    monkeypatch.setattr(database, "grant_store_temporary_role", grant)
    import core.temporary_role_reconciler as reconciler
    monkeypatch.setattr(reconciler, "reconcile_temporary_roles", reconcile)

    asyncio.run(service_commands.execute_service_command(
        123456, interaction=interaction, item=item, used_at=None, valid_until=None))
    grant.assert_called_once_with(guild_id=9, buyer=interaction.user, role_id=55,
                                  duration_seconds=3600, item_name="Destaque")
    reconcile.assert_awaited_once()

    with pytest.raises(service_commands.ServiceCommandError, match="servidor em que ele existe"):
        asyncio.run(service_commands.execute_service_command(
            1, interaction=interaction, item={**item, "service_guild_id": 8}, used_at=None, valid_until=None))
    with pytest.raises(service_commands.ServiceCommandError, match="não existe mais"):
        asyncio.run(service_commands.execute_service_command(
            1, interaction=interaction, item={**item, "service_role_id": 56}, used_at=None, valid_until=None))


def test_transfer_tax_is_withheld_from_the_destination(monkeypatch):
    users = {"a": 1, "b": 2}
    monkeypatch.setattr(database, "includeUser", lambda user, *_a, **_k: users[user])
    cursor = Cursor(rows=[{"id": 10, "bank_balance": 100}, {"id": 20, "bank_balance": 5}])
    monkeypatch.setattr(database, "pooled_connection", connection_for(cursor))
    assert database.transfer_user_economy_balance(9, "a", "b", 50, 5) == (50, 50)
    with pytest.raises(ValueError):
        database.transfer_user_economy_balance(9, "a", "b", 50, 51)


def _cog():
    with patch("mysql.connector.pooling.MySQLConnectionPool"):
        from cogs.economy import EconomyCog
    return EconomyCog(Mock())


def test_commands_stop_while_the_economy_is_disabled(monkeypatch):
    import cogs.economy as economy

    monkeypatch.setattr(economy, "get_economy_settings", lambda _g: EconomySettings(enabled=False))
    response = SimpleNamespace(is_done=lambda: False, send_message=AsyncMock())
    interaction = SimpleNamespace(guild=SimpleNamespace(id=9), response=response)
    assert asyncio.run(_cog().interaction_check(interaction)) is False
    response.send_message.assert_awaited_once_with(economy.ECONOMY_DISABLED_MESSAGE, ephemeral=True)

    monkeypatch.setattr(economy, "get_economy_settings", lambda _g: EconomySettings())
    assert asyncio.run(_cog().interaction_check(interaction)) is True


def test_chat_rewards_skip_bots_and_cooldown_in_memory(monkeypatch):
    import cogs.economy as economy

    monkeypatch.setattr(economy, "get_economy_settings", lambda _g: EconomySettings(
        coins_per_message=2, daily_message_cap=10, message_cooldown_seconds=60))
    reward = Mock(return_value=2)
    monkeypatch.setattr(economy, "reward_message_activity", reward)
    monkeypatch.setattr(economy, "prune_message_reward_days", Mock(return_value=0))
    cog = _cog()
    human = SimpleNamespace(id=700, bot=False)
    message = SimpleNamespace(guild=SimpleNamespace(id=9), author=human, webhook_id=None)
    bot_message = SimpleNamespace(guild=SimpleNamespace(id=9), author=SimpleNamespace(id=1, bot=True), webhook_id=None)

    async def run():
        await cog.on_message(message)
        await cog.on_message(message)
        await cog.on_message(bot_message)

    asyncio.run(run())
    reward.assert_called_once()
    assert reward.call_args.kwargs["coins"] == 2
    assert reward.call_args.kwargs["daily_cap"] == 10
