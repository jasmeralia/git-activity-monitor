from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from git_activity_monitor.config import Settings
from git_activity_monitor.discord_client import DiscordClient
from git_activity_monitor.github_client import CodeScanningAlertsUnavailable
from git_activity_monitor.monitors.code_scanning_alerts import build_embed, run
from git_activity_monitor.state import StateStore


def _alert(number: int = 7, state: str = "open", **overrides: object) -> dict[str, object]:
    alert: dict[str, object] = {
        "number": number,
        "state": state,
        "html_url": f"https://github.com/owner/repo/security/code-scanning/{number}",
        "rule": {
            "id": "py/weak-sensitive-data-hashing",
            "name": "Weak sensitive data hashing",
            "description": "Sensitive data is hashed with SHA-1.",
            "severity": "error",
            "security_severity_level": "high",
        },
        "most_recent_instance": {
            "message": {"text": "A sensitive identifier reaches SHA-1."},
            "location": {"path": "src/hash.py", "start_line": 17, "end_line": 18},
        },
    }
    alert.update(overrides)
    return alert


def test_build_embed_includes_rule_location_severity_and_link() -> None:
    embed = build_embed("created", _alert(), "owner/repo")

    assert embed["title"] == "🔴 New CodeQL Alert"
    assert embed["description"] == (
        "Sensitive data is hashed with SHA-1.\n\nA sensitive identifier reaches SHA-1."
    )
    assert embed["url"] == "https://github.com/owner/repo/security/code-scanning/7"
    assert embed["color"] == 0xE74C3C
    fields = {field["name"]: field["value"] for field in embed["fields"]}
    assert fields["Rule"] == "py/weak-sensitive-data-hashing"
    assert fields["Location"] == "src/hash.py:17-18"
    assert fields["Severity"] == "high"


def test_build_embed_fixed_is_green_and_dismissed_is_gray() -> None:
    assert build_embed("fixed", _alert(), "owner/repo")["color"] == 0x2ECC71
    dismissed = build_embed(
        "dismissed", _alert(state="dismissed", dismissed_reason="false positive"), "owner/repo"
    )
    assert dismissed["color"] == 0x95A5A6
    assert any(field["name"] == "Dismissed reason" for field in dismissed["fields"])


def test_first_run_notifies_open_alerts_and_seeds_closed_alerts(
    sample_settings: Settings,
    state_store: StateStore,
    mock_gh: MagicMock,
    mock_discord: MagicMock,
) -> None:
    mock_gh.get_code_scanning_alerts.return_value = [
        _alert(1),
        _alert(2, state="fixed"),
        _alert(3, state="dismissed"),
    ]

    run(sample_settings, state_store, mock_gh, mock_discord)

    mock_gh.get_code_scanning_alerts.assert_called_once_with("owner", "repo")
    mock_discord.send_embed.assert_called_once()
    assert mock_discord.send_embed.call_args.args[0]["title"] == "🔴 New CodeQL Alert"
    assert state_store.get_code_scanning_alert_states("owner/repo") == {
        "1": "open",
        "2": "fixed",
        "3": "dismissed",
    }


@pytest.mark.parametrize(
    ("previous", "state", "expected_title"),
    [
        ({}, "open", "🔴 New CodeQL Alert"),
        ({"7": "open"}, "fixed", "✅ CodeQL Alert Resolved"),
        ({"7": "open"}, "dismissed", "⚪ CodeQL Alert Dismissed"),
        ({"7": "fixed"}, "open", "🔁 CodeQL Alert Reopened"),
        ({"7": "dismissed"}, "open", "🔁 CodeQL Alert Reopened"),
    ],
)
def test_state_transitions_notify(
    sample_settings: Settings,
    state_store: StateStore,
    mock_gh: MagicMock,
    mock_discord: MagicMock,
    previous: dict[str, str],
    state: str,
    expected_title: str,
) -> None:
    state_store.set_code_scanning_alert_states("owner/repo", previous)
    mock_gh.get_code_scanning_alerts.return_value = [_alert(state=state)]

    run(sample_settings, state_store, mock_gh, mock_discord)

    mock_discord.send_embed.assert_called_once()
    assert mock_discord.send_embed.call_args.args[0]["title"] == expected_title
    assert state_store.get_code_scanning_alert_states("owner/repo")["7"] == state


def test_unchanged_state_does_not_notify(
    sample_settings: Settings,
    state_store: StateStore,
    mock_gh: MagicMock,
    mock_discord: MagicMock,
) -> None:
    state_store.set_code_scanning_alert_states("owner/repo", {"7": "open"})
    mock_gh.get_code_scanning_alerts.return_value = [_alert()]

    run(sample_settings, state_store, mock_gh, mock_discord)

    mock_discord.send_embed.assert_not_called()


def test_unavailable_repo_is_skipped_without_marking_initialized(
    sample_settings: Settings,
    state_store: StateStore,
    mock_gh: MagicMock,
    mock_discord: MagicMock,
) -> None:
    mock_gh.get_code_scanning_alerts.side_effect = CodeScanningAlertsUnavailable(
        "owner", "repo", 403
    )

    run(sample_settings, state_store, mock_gh, mock_discord)

    mock_discord.send_embed.assert_not_called()
    assert not state_store.is_code_scanning_alerts_initialized("owner/repo")


def test_routes_to_security_webhook(
    sample_settings: Settings,
    state_store: StateStore,
    mock_gh: MagicMock,
    mock_discord: MagicMock,
) -> None:
    state_store.set_code_scanning_alert_states("owner/repo", {})
    mock_gh.get_code_scanning_alerts.return_value = [_alert()]
    alerts_client = MagicMock(spec=DiscordClient)

    run(sample_settings, state_store, mock_gh, mock_discord, alerts_discord_client=alerts_client)

    alerts_client.send_embed.assert_called_once()
    mock_discord.send_embed.assert_not_called()
