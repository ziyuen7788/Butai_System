import fnmatch
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

import cogs.config_viewer as config_viewer_module
import cogs.system_admin as system_admin_module
from cogs.config_viewer import ConfigResetSelect
from cogs.system_admin import RBACApprovalView, SystemAdminCog
from core.guards import _fetch_allowed_roles


class _AsyncLock:
    @asynccontextmanager
    async def acquire(self, *args, **kwargs):
        yield


class _NullTransaction:
    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False


class _FakeRedis:
    def __init__(self):
        self.store: dict[str, str] = {}
        self.deleted: list[str] = []

    async def get(self, key):
        return self.store.get(key)

    async def set(self, key, value, ex=None):
        self.store[key] = value
        return True

    async def delete(self, *keys):
        for key in keys:
            self.store.pop(key, None)
            self.deleted.append(key)
        return len(keys)

    async def keys(self, pattern):
        return [key for key in self.store if fnmatch.fnmatch(key, pattern)]


class _RbacStateDB:
    def __init__(self):
        self.rows = {(1, 77, "election_start"): "ACTIVE"}
        self.audits: list[tuple] = []

    def acquire(self):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    def transaction(self):
        return _NullTransaction()

    async def fetch(self, query, guild_id, command_name):
        if "SELECT role_id FROM rbac_permissions" not in query:
            raise AssertionError(f"unexpected fetch: {query}")
        return [
            {"role_id": role_id}
            for (gid, role_id, key), status in self.rows.items()
            if gid == guild_id
            and status == "ACTIVE"
            and (key == command_name or key.replace(" ", "_") == command_name)
        ]

    async def execute(self, query, *args):
        if "INSERT INTO rbac_permissions" in query:
            guild_id, role_id, command_name, _ = args
            self.rows[(guild_id, role_id, command_name)] = "PENDING"
            return "INSERT 0 1"
        if "INSERT INTO rbac_audit_logs" in query:
            self.audits.append(args)
            return "INSERT 0 1"
        raise AssertionError(f"unexpected execute: {query}")


def _interaction(guild_id: int, user_id: int, db, lock=None):
    interaction = MagicMock(spec=discord.Interaction)
    interaction.guild = SimpleNamespace(id=guild_id, get_channel_or_thread=MagicMock(return_value=None))
    interaction.user = MagicMock(spec=discord.Member)
    interaction.user.id = user_id
    interaction.user.mention = f"<@{user_id}>"
    interaction.user.guild_permissions = SimpleNamespace(administrator=True)
    interaction.response.defer = AsyncMock()
    interaction.response.is_done.return_value = True
    interaction.followup.send = AsyncMock()
    interaction.client = SimpleNamespace(db=db, redis=None, lock=lock or _AsyncLock())
    return interaction


@pytest.mark.asyncio
async def test_reproposing_active_grant_invalidates_cache_and_denies_immediately(monkeypatch):
    db = _RbacStateDB()
    redis = _FakeRedis()
    bot = SimpleNamespace(db=db, redis=redis, lock=_AsyncLock())
    cog = SystemAdminCog(bot)
    auth_label = AsyncMock(return_value="Core Admin")
    monkeypatch.setattr(system_admin_module, "get_execution_authority_label", auth_label)

    assert await _fetch_allowed_roles(bot, 1, "election_start") == [77]
    assert "rbac:active:1:election_start" in redis.store

    interaction = _interaction(1, 999, db)
    role = SimpleNamespace(id=77, mention="<@&77>")
    await SystemAdminCog.rbac_propose.callback(cog, interaction, role, "/election_start")

    assert db.rows[(1, 77, "election_start")] == "PENDING"
    assert "rbac:active:1:election_start" in redis.deleted
    assert "rbac:active:1:election_start" not in redis.store
    assert await _fetch_allowed_roles(bot, 1, "election_start") == []
    assert db.audits == [(1, "PROPOSE", 77, "election_start", 999, "Core Admin")]


class _AuditDB:
    def __init__(self, deleted_rows):
        self.deleted_rows = list(deleted_rows)
        self.audits: list[tuple] = []

    def acquire(self):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    def transaction(self):
        return _NullTransaction()

    async def fetch(self, query, *args):
        if query.startswith("DELETE FROM rbac_permissions") and "RETURNING" in query:
            rows, self.deleted_rows = self.deleted_rows, []
            return rows
        raise AssertionError(f"unexpected fetch: {query}")

    async def execute(self, query, *args):
        if "INSERT INTO rbac_audit_logs" in query:
            self.audits.append(args)
            return "INSERT 0 1"
        raise AssertionError(f"unexpected execute: {query}")


@pytest.mark.asyncio
async def test_reject_button_writes_audit_for_the_deleted_pending_proposal(monkeypatch):
    db = _AuditDB([{"role_id": 77, "command_name": "election_start"}])
    auth_label = AsyncMock(return_value="Core Admin")
    monkeypatch.setattr(system_admin_module, "get_execution_authority_label", auth_label)
    interaction = _interaction(1, 999, db)
    embed = MagicMock()
    embed.footer.text = "1|77|election_start"
    interaction.message = SimpleNamespace(embeds=[embed], edit=AsyncMock())
    view = RBACApprovalView()
    reject_item = next(item for item in view.children if item.custom_id == "butai:rbac:reject")

    await reject_item.callback(interaction)

    assert db.audits == [(1, "REJECT", 77, "election_start", 999, "Core Admin")]
    assert interaction.message.edit.await_count == 1


@pytest.mark.asyncio
async def test_rbac_reset_audits_every_deleted_grant_and_clears_cache(monkeypatch):
    deleted_rows = [
        {"role_id": 77, "command_name": "election_start"},
        {"role_id": 78, "command_name": "sticky_assign"},
    ]
    db = _AuditDB(deleted_rows)
    redis = _FakeRedis()
    redis.store = {
        "rbac:active:1:election_start": "[77]",
        "rbac:active:2:election_start": "[77]",
    }
    bot = SimpleNamespace(db=db, redis=redis)
    auth_label = AsyncMock(return_value="Core Admin")
    monkeypatch.setattr(config_viewer_module, "get_execution_authority_label", auth_label)
    monkeypatch.delenv("LOG_AUDIT_ID", raising=False)
    interaction = _interaction(1, 999, db)
    interaction.client = bot

    await ConfigResetSelect.callback(SimpleNamespace(values=["RBAC"]), interaction)

    assert db.audits == [
        (1, "RESET", 77, "election_start", 999, "Core Admin"),
        (1, "RESET", 78, "sticky_assign", 999, "Core Admin"),
    ]
    assert redis.store == {"rbac:active:2:election_start": "[77]"}
    assert interaction.followup.send.await_count == 1
