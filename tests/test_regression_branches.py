import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

import cogs.election as election_module
import cogs.onboarding as onboarding_module
import cogs.poll as poll_module
from cogs.election import ElectionCog
from cogs.onboarding import OnboardingCog
from cogs.poll import PollCog
from cogs.welcome import WelcomeCog
from core.response import SafeResponse


class _AsyncLock:
    @asynccontextmanager
    async def acquire(self, *args, **kwargs):
        yield


def _http_error(status: int = 500):
    return discord.HTTPException(SimpleNamespace(status=status, reason="error"), "boom")


class _DMUser:
    id = 42

    def __init__(self, error=None):
        self.error = error

    async def send(self, **kwargs):
        if self.error:
            raise self.error
        return SimpleNamespace(id=1)


@pytest.mark.asyncio
async def test_safe_dm_separates_sent_forbidden_and_transient():
    forbidden = discord.Forbidden(SimpleNamespace(status=403, reason="Forbidden"), "closed")
    sent = await SafeResponse.safe_dm(_DMUser(), "hi", return_status=True)
    blocked = await SafeResponse.safe_dm(_DMUser(forbidden), "hi", return_status=True)
    transient = await SafeResponse.safe_dm(_DMUser(_http_error(503)), "hi", return_status=True)

    assert (sent, blocked, transient) == ("SENT", "FORBIDDEN", "TRANSIENT")


class _PollDB:
    def __init__(self):
        self.deleted: list[int] = []

    async def fetch(self, query, *args):
        return [
            {"id": i, "guild_id": 1, "user_id": i, "thread_title": f"t{i}", "jump_url": "https://example.test"}
            for i in (1, 2, 3, 4)
        ]

    async def execute(self, query, *args):
        assert query.startswith("DELETE FROM poll_dm_queue")
        self.deleted.append(args[0])


@pytest.mark.asyncio
async def test_poll_dm_queue_keeps_only_transient_failures_for_retry(monkeypatch):
    db = _PollDB()
    bot = SimpleNamespace(db=db, get_guild=lambda guild_id: SimpleNamespace(id=guild_id))
    statuses = {1: "SENT", 2: "FORBIDDEN", 3: "TRANSIENT"}

    async def fake_get_member(guild, user_id):
        if user_id == 4:
            return None
        return SimpleNamespace(id=user_id, bot=False)

    async def fake_safe_dm(user, content=None, *, embed=None, return_status=False):
        return statuses[user.id] if return_status else statuses[user.id] == "SENT"

    monkeypatch.setattr(poll_module, "get_or_fetch_member", fake_get_member)
    monkeypatch.setattr(poll_module.SafeResponse, "safe_dm", fake_safe_dm)

    await PollCog.dm_rate_limited_worker.coro(SimpleNamespace(bot=bot))

    assert db.deleted == [1, 2, 4]


class _ElectionDB:
    def __init__(self, election_row):
        self.election_row = election_row
        self.states: list[str] = []

    async def fetchrow(self, query, *args):
        if "FROM elections" in query:
            return self.election_row
        return None

    async def fetch(self, query, *args):
        if "FROM election_candidates" in query:
            return [
                {"user_id": 101, "candidate_number": 1, "manifesto": None},
                {"user_id": 102, "candidate_number": 2, "manifesto": None},
            ]
        if "FROM election_ballots" in query:
            return [{"candidate_id": 101}, {"candidate_id": 101}, {"candidate_id": 102}]
        return []

    async def execute(self, query, *args):
        if query.startswith("UPDATE elections SET status"):
            self.states.append((query, args))


class _WinnerMember:
    def __init__(self, user_id):
        self.id = user_id
        self.roles = []
        self.display_name = f"member-{user_id}"
        self.name = self.display_name

    async def add_roles(self, *roles, **kwargs):
        raise _http_error(500)


@pytest.mark.asyncio
async def test_election_result_card_lists_winners_whose_role_grant_failed(monkeypatch):
    election_row = {
        "id": 9,
        "guild_id": 1,
        "status": "ACTIVE",
        "elector_number": 1,
        "max_votes": 1,
        "winner_role_id": 501,
        "remove_role_id": None,
        "voter_role_ids": "[]",
        "voter_role_id": None,
        "ends_at": None,
        "channel_id": 100,
        "panel_message_id": 200,
        "title": "Test Election",
    }
    db = _ElectionDB(election_row)
    guild = MagicMock(spec=discord.Guild)
    guild.id = 1
    winning_role = MagicMock()
    guild.get_role.side_effect = lambda role_id: winning_role if role_id == 501 else None
    channel = MagicMock(spec=discord.TextChannel)
    panel_message = MagicMock()
    panel_message.edit = AsyncMock()
    panel_message.jump_url = "https://example.test/panel"
    channel.fetch_message = AsyncMock(return_value=panel_message)
    channel.name = "election"
    guild.get_channel_or_thread.return_value = channel

    async def fake_get_member(gulf, user_id):
        return _WinnerMember(user_id)

    monkeypatch.setattr(election_module, "get_or_fetch_member", fake_get_member)
    cog = ElectionCog(SimpleNamespace(lock=_AsyncLock(), db=db))
    cog._log_election_event = AsyncMock()

    assert await cog._finalize_election(guild, 9) is True

    embed = panel_message.edit.call_args.kwargs["embed"]
    fields = {field.name: field.value for field in embed.fields}
    assert "❌ 身分組授與失敗明細" in fields
    assert "<@101>" in fields["❌ 身分組授與失敗明細"]
    assert any("部分成員身分組授與失敗" in name for name in fields)
    assert len(db.states) == 1
    archive_query, archive_args = db.states[0]
    assert "ARCHIVED" in archive_query
    assert archive_args == (9,)


class _OnboardingDB:
    def __init__(self, app, cfg):
        self.app = app
        self.cfg = cfg
        self.status_updates: list[str] = []

    async def fetchrow(self, query, *args):
        if "FROM onboarding_forum_apps" in query:
            return self.app
        if "FROM onboarding_forum_configs" in query:
            return self.cfg
        return None

    async def execute(self, query, *args):
        if query.startswith("UPDATE onboarding_forum_apps SET status"):
            self.app["status"] = args[0]
            self.status_updates.append(args[0])


@pytest.mark.asyncio
async def test_onboarding_role_failure_is_retryable_and_retry_approves(monkeypatch):
    app = {
        "id": 5,
        "guild_id": 1,
        "status": "PENDING",
        "level": 1,
        "yes_voters": json.dumps([1, 2, 3]),
        "no_voters": "[]",
        "applicant_id": 1001,
        "thread_id": 300,
        "original_title": "Application",
        "panel_message_id": None,
    }
    cfg = {
        "l1_target_votes": 1,
        "l2_target_votes": 1,
        "l1_role_id": 501,
        "l2_role_id": 502,
        "l1_remove_role_id": None,
        "l2_remove_role_id": None,
    }
    db = _OnboardingDB(app, cfg)
    guild = MagicMock(spec=discord.Guild)
    guild.id = 1
    target_role = MagicMock()
    target_role.mention = "<@&501>"
    guild.get_role.side_effect = lambda role_id: target_role if role_id == 501 else None
    thread = MagicMock(spec=discord.Thread)
    thread.edit = AsyncMock()
    thread.send = AsyncMock()
    guild.get_thread.return_value = thread
    applicant = SimpleNamespace(id=1001, roles=[], edit=AsyncMock(side_effect=[_http_error(500), None]))

    async def fake_get_member(gulf, user_id):
        return applicant

    monkeypatch.setattr(onboarding_module, "get_or_fetch_member", fake_get_member)
    cog = OnboardingCog(SimpleNamespace(lock=_AsyncLock(), db=db))
    cog._log_event = AsyncMock()

    ok, passed, summary = await cog._finalize_app(guild, 5)
    assert (ok, passed) == (True, False)
    assert "頒發失敗" in summary
    assert db.status_updates == ["ROLE_FAILED"]
    failure_message = thread.send.call_args.args[0]
    assert "/onboarding_retry app_id:5" in failure_message

    ok, passed, summary = await cog._finalize_app(guild, 5, trigger_source="管理員補發重試")
    assert (ok, passed) == (True, True)
    assert "通過" in summary
    assert db.status_updates == ["ROLE_FAILED", "APPROVED"]
    assert applicant.edit.await_count == 2


class _WelcomeDB:
    def __init__(self):
        self.updates: list[tuple] = []

    async def fetch(self, query, *args):
        return [{"message_id": 11, "channel_id": 22}]

    async def execute(self, query, *args):
        self.updates.append(args)


class _WelcomeChannel:
    def __init__(self, message):
        self.message = message

    async def fetch_message(self, message_id):
        return self.message


@pytest.mark.asyncio
async def test_welcome_cleanup_does_not_mark_button_removed_after_transient_edit_failure():
    db = _WelcomeDB()
    message = SimpleNamespace(edit=AsyncMock(side_effect=_http_error(503)))
    channel = _WelcomeChannel(message)
    bot = SimpleNamespace(db=db, get_channel=lambda channel_id: channel)

    await WelcomeCog.cleanup_expired_buttons.coro(SimpleNamespace(bot=bot))

    assert db.updates == []


@pytest.mark.asyncio
async def test_welcome_cleanup_marks_button_removed_only_after_successful_edit():
    db = _WelcomeDB()
    message = SimpleNamespace(edit=AsyncMock())
    channel = _WelcomeChannel(message)
    bot = SimpleNamespace(db=db, get_channel=lambda channel_id: channel)

    await WelcomeCog.cleanup_expired_buttons.coro(SimpleNamespace(bot=bot))

    assert message.edit.await_count == 1
    assert db.updates == [(11,)]
