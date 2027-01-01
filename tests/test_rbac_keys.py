import importlib
import inspect
import pathlib
from types import SimpleNamespace
from unittest.mock import MagicMock

import discord
import pytest
from discord import app_commands

from core.guards import (
    GovernanceAccessError,
    get_command_rbac_key,
    require_rbac,
)
from core.rbac_migrations import (
    LEGACY_RBAC_GROUP_MAP,
    LEGACY_RBAC_KEY_MAP,
    migrate_legacy_rbac_keys,
)


def _load_command_map() -> dict[str, app_commands.Command]:
    commands: dict[str, app_commands.Command] = {}

    def walk(item):
        if isinstance(item, app_commands.Group):
            for child in item.commands:
                walk(child)
        elif isinstance(item, app_commands.Command):
            commands[item.qualified_name] = item

    for path in sorted(pathlib.Path("cogs").glob("*.py")):
        if path.name.startswith("_"):
            continue
        module = importlib.import_module(f"cogs.{path.stem}")
        for value in vars(module).values():
            if inspect.isclass(value) and value.__module__ == module.__name__:
                for member in vars(value).values():
                    walk(member)
    return commands


COMMANDS = _load_command_map()


def test_every_rbac_command_uses_its_exact_leaf_name_as_key():
    protected = {
        name: get_command_rbac_key(command)
        for name, command in COMMANDS.items()
        if get_command_rbac_key(command) is not None
    }

    assert protected
    assert {name for name, key in protected.items() if name != key} == set()
    for required in (
        "election",
        "election_start",
        "election_file",
        "sticky_assign",
        "sticky_remove",
        "sticky_sync_all",
        "onboarding_retry",
    ):
        assert protected[required] == required


class FakeRedislessDB:
    """以核心查詢的等價條件模擬 rbac_permissions，不連接真實資料庫。"""

    def __init__(self, grants: dict[str, int]):
        self.grants = grants
        self.queries: list[tuple] = []

    async def fetch(self, query, guild_id, command_name):
        self.queries.append((guild_id, command_name))
        return [
            {"role_id": role_id}
            for key, role_id in self.grants.items()
            if key == command_name or key.replace(" ", "_") == command_name
        ]


def _member_with_role(role_id: int) -> MagicMock:
    member = MagicMock(spec=discord.Member)
    member.id = 1001
    member.roles = [SimpleNamespace(id=role_id, name="mod")]
    member.guild_permissions = SimpleNamespace(administrator=False)
    return member


def _interaction_for(member, db) -> MagicMock:
    interaction = MagicMock(spec=discord.Interaction)
    interaction.user = member
    interaction.guild = SimpleNamespace(id=2002)
    interaction.client = SimpleNamespace(db=db, redis=None)
    return interaction


@pytest.mark.asyncio
async def test_leaf_grant_chosen_by_autocomplete_passes_the_real_guard():
    command = COMMANDS["election_start"]
    leaf_key = command.qualified_name
    db = FakeRedislessDB({leaf_key: 77})
    interaction = _interaction_for(_member_with_role(77), db)

    checks = getattr(command.callback, "__discord_app_commands_checks__", [])
    assert checks
    assert await checks[0](interaction) is True
    assert db.queries == [(2002, leaf_key)]


@pytest.mark.asyncio
async def test_role_without_the_leaf_grant_is_denied():
    handler = require_rbac("sticky_assign")(lambda interaction: None)
    predicate = handler.__discord_app_commands_checks__[0]
    db = FakeRedislessDB({"sticky_roles": 77})
    interaction = _interaction_for(_member_with_role(77), db)

    with pytest.raises(GovernanceAccessError, match="sticky_assign"):
        await predicate(interaction)


@pytest.mark.asyncio
async def test_autocomplete_lists_the_same_leaf_key_that_the_guard_checks():
    from cogs.system_admin import SystemAdminCog

    class Tree:
        def get_commands(self):
            return [
                COMMANDS["election"],
                COMMANDS["election_start"],
                COMMANDS["sticky_assign"],
                COMMANDS["onboarding_retry"],
            ]

    cog = SystemAdminCog(SimpleNamespace(tree=Tree()))
    choices = await cog.all_commands_autocomplete(None, "sticky")
    assert [choice.value for choice in choices] == ["sticky_assign"]
    assert get_command_rbac_key(COMMANDS["sticky_assign"]) == choices[0].value


class _NullTransaction:
    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False


class FakePool:
    def __init__(self, permissions=None):
        self.applied: set[str] = set()
        self.executed: list[tuple[str, tuple]] = []
        self.permissions = {
            (row["guild_id"], row["role_id"], row["command_name"]): dict(row)
            for row in (permissions or [])
        }

    async def execute(self, query, *args):
        self.executed.append((query, args))

    def acquire(self):
        return _Acquire(self)


class _Acquire:
    def __init__(self, pool: FakePool):
        self.pool = pool

    async def __aenter__(self):
        return _FakeConnection(self.pool)

    async def __aexit__(self, exc_type, exc, tb):
        return False


class _FakeConnection:
    def __init__(self, pool: FakePool):
        self.pool = pool

    async def execute(self, query, *args):
        self.pool.executed.append((query, args))

    async def fetchval(self, query, *args):
        if "rbac_key_migrations" not in query:
            raise AssertionError(f"unexpected fetchval: {query}")
        key = args[0]
        if key in self.pool.applied:
            return None
        self.pool.applied.add(key)
        return key

    async def fetch(self, query, *args):
        if "INSERT INTO rbac_permissions" in query:
            old_key, new_key = args
            inserted = []
            for (guild_id, role_id, command_name), row in list(self.pool.permissions.items()):
                if command_name != old_key:
                    continue
                target = (guild_id, role_id, new_key)
                if target in self.pool.permissions:
                    continue
                new_row = {**row, "command_name": new_key}
                self.pool.permissions[target] = new_row
                inserted.append(dict(new_row))
            return inserted

        if query.startswith("DELETE FROM rbac_permissions") and "RETURNING" in query:
            old_key = args[0]
            deleted = []
            for key, row in list(self.pool.permissions.items()):
                if key[2] != old_key:
                    continue
                del self.pool.permissions[key]
                deleted.append(dict(row))
            return deleted

        raise AssertionError(f"unexpected fetch: {query}")

    def transaction(self):
        return _NullTransaction()


@pytest.mark.asyncio
async def test_migration_expands_keys_once_and_audits_every_change():
    source_keys = (
        "ticket",
        "batch_convert_roles",
        "featured_manage",
        "onboarding_setup",
        "election",
        "sticky_roles",
    )
    pool = FakePool([
        {
            "guild_id": 1,
            "role_id": 77,
            "command_name": key,
            "status": "ACTIVE",
            "proposed_by": 99,
            "approved_by": 100,
        }
        for key in source_keys
    ])
    await migrate_legacy_rbac_keys(pool)

    commands = {key[2] for key in pool.permissions}
    for expected in (
        "ticket channel",
        "batch convert_roles",
        "featured exclude",
        "featured include",
        "onboarding_file",
        "election_start",
        "election_file",
        "sticky_assign",
        "sticky_remove",
        "sticky_sync_all",
    ):
        assert expected in commands
    assert not {"ticket", "batch_convert_roles", "featured_manage"} & commands
    assert {"onboarding_setup", "election", "sticky_roles"} <= commands
    assert set(LEGACY_RBAC_GROUP_MAP) == {
        "onboarding_setup",
        "election",
        "sticky_roles",
    }
    assert "onboarding_setup" not in LEGACY_RBAC_KEY_MAP
    assert pool.applied == {
        "legacy_leaf_expansion:onboarding_setup",
        "legacy_leaf_expansion:election",
        "legacy_leaf_expansion:sticky_roles",
    }

    audit_calls = [
        args for query, args in pool.executed
        if "INSERT INTO rbac_audit_logs" in query
        and "MIGRATE" in query
    ]
    assert len(audit_calls) == 17
    assert all(args[0:2] == (1, 77) for args in audit_calls)
    assert all(args[3].startswith("SYSTEM_MIGRATION") for args in audit_calls)
    assert any(
        args[2] == "ticket" and "CLEANUP ticket" in args[3]
        for args in audit_calls
    )

    before = set(pool.permissions)
    pool.executed.clear()
    await migrate_legacy_rbac_keys(pool)
    assert pool.executed == []
    assert set(pool.permissions) == before
    
EXEMPT_CHANNEL_OR_PUBLIC_COMMANDS: set[str] = {
    # 頻道進階權限判定指令（依 Discord Channel Overwrites 放行）
    "channel_delete_msg",
    "channel_select_delete",
    # 公開／唯讀查詢指令（內建高危元件已於互動層獨立驗證 Core Admin）
    "config_status",
    "help",
    "ping",
    "points",
    "back_to_top",
    "election_list",
    "sticky_inspect",
    "poll_status",
}


def test_all_non_exempt_commands_have_explicit_auth_guard():
    """確保除明文豁免清單外，全系統所有指令皆必須掛載 @require_rbac 或 @require_core_admin"""
    missing_guards: list[str] = []

    for qname, item in COMMANDS.items():
        if qname in EXEMPT_CHANNEL_OR_PUBLIC_COMMANDS:
            continue
        cb = item.callback
        has_rbac = bool(get_command_rbac_key(item))
        has_core = bool(getattr(cb, "__butai_core_admin__", False))
        if not (has_rbac or has_core):
            missing_guards.append(qname)

    assert not missing_guards, f"以下指令既未列入豁免清單，也未掛載 @require_rbac 或 @require_core_admin: {missing_guards}"
