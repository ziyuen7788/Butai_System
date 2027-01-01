import pytest

from cogs.election import _compute_voter_hash
from core.election_secret import INSECURE_PLACEHOLDER, get_election_hmac_secret
from main import ButaiBot


def test_voter_hash_requires_election_secret_even_if_discord_token_exists(monkeypatch):
    monkeypatch.delenv("ELECTION_HMAC_SECRET", raising=False)
    monkeypatch.setenv("DISCORD_TOKEN", "discord-token-must-not-be-used")

    with pytest.raises(RuntimeError, match="ELECTION_HMAC_SECRET"):
        _compute_voter_hash(1, 123456789)


def test_voter_hash_rejects_the_public_example_secret(monkeypatch):
    monkeypatch.setenv("ELECTION_HMAC_SECRET", INSECURE_PLACEHOLDER)

    with pytest.raises(RuntimeError, match="範例預設值"):
        get_election_hmac_secret()


@pytest.mark.asyncio
async def test_bot_refuses_to_start_without_election_secret(monkeypatch):
    monkeypatch.delenv("ELECTION_HMAC_SECRET", raising=False)
    bot = ButaiBot()

    with pytest.raises(RuntimeError, match="ELECTION_HMAC_SECRET"):
        await bot.setup_hook()


def test_voter_hash_is_stable_with_a_fixed_secret_and_changes_with_secret(monkeypatch):
    monkeypatch.setenv("ELECTION_HMAC_SECRET", "test-secret-a")
    first = _compute_voter_hash(7, 123456789)
    second = _compute_voter_hash(7, 123456789)
    other_election = _compute_voter_hash(8, 123456789)

    monkeypatch.setenv("ELECTION_HMAC_SECRET", "test-secret-b")
    rotated = _compute_voter_hash(7, 123456789)

    assert first == second
    assert first != other_election
    assert first != rotated
