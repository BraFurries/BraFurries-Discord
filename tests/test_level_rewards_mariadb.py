"""Level rewards against the Database-owned schema on a disposable MariaDB (CI only)."""
import os

import pytest

pytestmark = pytest.mark.skipif(os.environ.get("BRF_LEVEL_REWARDS_MARIADB") != "true",
                                reason="requires the disposable MariaDB of the CI job")
GUILD, ACCOUNT, ROLE = 880000000000000001, 900000000000000005, 555


@pytest.fixture
def world():
    from core import level_rewards
    from core.database import pooled_connection
    from core.economy_settings import invalidate_economy_settings

    with pooled_connection() as cursor:
        cursor.execute("SET FOREIGN_KEY_CHECKS = 0")
        for table in ("guild_level_reward_grants", "guild_level_rewards", "guild_level_roles", "economy_owned_roles",
                      "user_inventory", "community_store", "user_temp_roles", "user_economy", "config_economy",
                      "config_levels", "user_level", "user_discord", "community_discord", "communities", "users"):
            cursor.execute(f"DELETE FROM {table}")
        cursor.execute("SET FOREIGN_KEY_CHECKS = 1")
        cursor.execute("INSERT INTO communities (name) VALUES ('Synthetic levels')")
        community = cursor.lastrowid
        cursor.execute("INSERT INTO community_discord (community_id, guild_id, name, active) VALUES (%s, %s, 'g', 1)",
                       (community, GUILD))
        cursor.execute("INSERT INTO users (username) VALUES ('synthetic')")
        user = cursor.lastrowid
        cursor.execute("INSERT INTO user_discord (user_id, discord_user_id, username, display_name) VALUES (%s, %s, 'a', 'A')",
                       (user, ACCOUNT))
        cursor.execute("INSERT INTO user_level (user_id, server_guild_id, total_xp, current_level) VALUES (%s, %s, 0, 9)",
                       (user, GUILD))
    invalidate_economy_settings()

    class World:
        community_id = community
        user_id = user

        @staticmethod
        def run(sql, params=()):
            with pooled_connection() as cursor:
                cursor.execute(sql, params)
                return cursor.fetchall() if cursor.with_rows else cursor.lastrowid

        def level(self, value):
            self.run(f"UPDATE user_level SET {level_rewards.KEEP_REWARDS_LEVEL_SQL}, current_level = %s", (value,))
            return level_rewards.settle_level_rewards(GUILD, user, ACCOUNT)

        def reward(self, trigger, level, coins=0, role=None, item=None):
            return self.run(
                "INSERT INTO guild_level_rewards (guild_id, trigger_type, level_value, coins, role_id, role_name, role_seconds,"
                " store_item_id) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                (GUILD, trigger, level, coins, role, "Brilho" if role else None, 86400 if role else None, item))

        def item(self, multiple=0, **extra):
            columns = {"community_id": community, "owner_user_id": None, "item_name": "Caneca", "item_price": 10,
                       "allow_multiple": multiple, "is_service": 0, "quantity_total": 1, "quantity_available": 0, **extra}
            return self.run(f"INSERT INTO community_store ({', '.join(columns)}) VALUES ({', '.join(['%s'] * len(columns))})",
                            tuple(columns.values()))

        def one(self, sql):
            rows = self.run(sql)
            return next(iter(rows[0].values())) if rows else None

    return World()


def test_starts_from_the_level_the_member_had_and_pays_each_level_once(world):
    world.reward("LEVEL", 5, coins=1000)
    world.reward("LEVEL", 10, coins=500)
    world.reward("EVERY", 5, coins=100)
    assert sum(prize.coins for prize in world.level(16)) == 700  # 10 (500 + 100) and 15 (100); 5 was already passed
    assert world.one("SELECT bank_balance FROM user_economy") == 700
    assert world.level(16) == []
    world.level(8)
    assert world.level(16) == []
    assert world.one("SELECT bank_balance FROM user_economy") == 700


def test_reward_created_later_is_not_retroactive(world):
    world.level(12)
    world.reward("LEVEL", 11, coins=500)
    assert world.level(13) == []
    assert world.one("SELECT COUNT(*) FROM guild_level_reward_grants") == 0


def test_temporary_role_and_item_reach_the_member_without_using_stock(world):
    item = world.item()
    world.reward("LEVEL", 10, role=ROLE, item=item)
    world.reward("LEVEL", 11, item=item)
    [prize] = world.level(10)
    assert (prize.role_name, prize.item_name) == ("Brilho", "Caneca")
    assert world.one(f"SELECT COUNT(*) FROM user_temp_roles WHERE role_id = {ROLE} AND status = 'ACTIVE' "
                     "AND reason = 'Recompensa do nível 10' AND expiring_date > UTC_TIMESTAMP(6) + INTERVAL 23 HOUR") == 1
    assert world.one("SELECT quantity FROM user_inventory") == 1
    assert world.one("SELECT quantity_available FROM community_store") == 0
    assert world.level(11) == []  # The item allows only one unit.
    assert world.one("SELECT quantity FROM user_inventory") == 1


def test_equippable_role_is_owned_and_removed_items_are_skipped(world):
    role_item = world.item(service_type="EQUIPPABLE_ROLE", service_guild_id=GUILD, service_role_id=ROLE)
    gone = world.item(archived_at="2026-01-01 00:00:00")
    world.reward("LEVEL", 10, item=role_item)
    world.reward("LEVEL", 10, coins=5, item=gone)
    assert [(prize.coins, prize.item_name) for prize in world.level(10)] == [(0, "Caneca"), (5, None)]
    assert world.one("SELECT sync_status FROM economy_owned_roles") == "PENDING"


def test_new_curve_pays_nothing(world):
    world.reward("EVERY", 1, coins=10)
    world.run("INSERT INTO config_levels (server_guild_id, level_up_message, level_reconcile_required) VALUES (%s, '', 1)", (GUILD,))
    assert world.level(30) == []
    world.run("UPDATE config_levels SET level_reconcile_required = 0")
    assert [prize.level for prize in world.level(31)] == [31]


def test_pending_members_and_level_roles_are_read_from_the_schema(world):
    from core import level_rewards, level_roles

    world.run("UPDATE user_level SET rewards_level = 5")
    assert level_rewards.pending_members([GUILD]) == [(GUILD, world.user_id, ACCOUNT)]
    world.run("INSERT INTO guild_level_roles (guild_id, role_id, role_name, min_level) VALUES (%s, %s, 'Brilho', 5)", (GUILD, ROLE))
    [entry] = level_roles.load_level_roles([GUILD])[GUILD]
    assert (entry.role_id, entry.min_level, entry.retired) == (ROLE, 5, False)
    levels, kept, _ = level_roles._load_members(GUILD, [ROLE])
    assert levels == {ACCOUNT: 9} and kept == set()
    level_roles._forget_retired(entry.id)
    assert world.one("SELECT COUNT(*) FROM guild_level_roles") == 1
