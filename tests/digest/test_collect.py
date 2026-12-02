from __future__ import annotations

import datetime as dt
from unittest.mock import MagicMock, patch

from git_activity_monitor.digest import github_source
from git_activity_monitor.digest.collect import collect_digest
from git_activity_monitor.github_client import CodeScanningAlertsUnavailable

NOW = dt.datetime(2026, 7, 28, 15, 0, tzinfo=dt.UTC)
CLIENT = MagicMock(name="GitHubClient")


def _repo(name: str, private: bool = False) -> dict[str, object]:
    return {"full_name": name, "private": private, "description": ""}


def _open_pr(number: int, assignees: list[str] | None = None) -> dict:  # type: ignore[type-arg]
    return {
        "number": number,
        "title": f"PR {number}",
        "author": {"login": "alice"},
        "assignees": [{"login": a} for a in (assignees or [])],
        "url": f"https://gh/pr/{number}",
        "createdAt": "2026-07-20T10:00:00Z",
    }


def _merged_pr(number: int, merged_at: str) -> dict:  # type: ignore[type-arg]
    return {
        "number": number,
        "title": f"Merged PR {number}",
        "author": {"login": "bob"},
        "mergedBy": {"login": "carol"},
        "url": f"https://gh/pr/{number}",
        "mergedAt": merged_at,
    }


def _alert(number: int, severity: str = "high") -> dict:  # type: ignore[type-arg]
    return {
        "number": number,
        "security_advisory": {
            "severity": severity,
            "ghsa_id": f"GHSA-{number}",
            "cve_id": None,
            "summary": "Something bad",
        },
        "dependency": {"package": {"ecosystem": "npm", "name": "leftpad"}},
        "html_url": f"https://gh/alert/{number}",
        "created_at": "2026-07-21T10:00:00Z",
    }


@patch("git_activity_monitor.digest.collect.github_source.list_open_alerts")
@patch("git_activity_monitor.digest.collect.github_source.list_merged_prs_since")
@patch("git_activity_monitor.digest.collect.github_source.list_open_prs")
@patch("git_activity_monitor.digest.collect.github_source.list_repos_metadata")
def test_collect_digest_aggregates_across_repos(
    mock_list_repos, mock_open_prs, mock_merged_prs, mock_alerts
) -> None:
    mock_list_repos.return_value = [_repo("jasmeralia/a"), _repo("jasmeralia/b")]
    mock_open_prs.side_effect = lambda client, repo: [_open_pr(1)] if repo == "jasmeralia/a" else []
    mock_merged_prs.side_effect = lambda client, repo, since: (
        [_merged_pr(2, "2026-07-28T10:00:00Z")] if repo == "jasmeralia/b" else []
    )
    mock_alerts.side_effect = lambda client, repo: (
        [_alert(3, "critical")] if repo == "jasmeralia/a" else []
    )

    data = collect_digest(CLIENT, "jasmeralia", now=NOW)

    assert data.repos_checked == 2
    assert data.open_pr_count == 1
    assert data.open_prs[0].repo == "jasmeralia/a"
    assert data.open_prs[0].assignees == "unassigned"
    assert data.merged_pr_count == 1
    assert data.merged_prs[0].repo == "jasmeralia/b"
    assert data.merged_prs[0].author == "bob"
    assert data.merged_prs[0].merged_by == "carol"
    assert data.alert_count == 1
    assert data.alerts[0].severity == "critical"
    assert data.alerts[0].advisory_id == "GHSA-3"


@patch("git_activity_monitor.digest.collect.github_source.list_open_alerts")
@patch("git_activity_monitor.digest.collect.github_source.list_merged_prs_since")
@patch("git_activity_monitor.digest.collect.github_source.list_open_prs")
@patch("git_activity_monitor.digest.collect.github_source.list_repos_metadata")
def test_collect_digest_records_assignees(
    mock_list_repos, mock_open_prs, mock_merged_prs, mock_alerts
) -> None:
    mock_list_repos.return_value = [_repo("jasmeralia/a")]
    mock_open_prs.return_value = [_open_pr(1, assignees=["alice", "bob"])]
    mock_merged_prs.return_value = []
    mock_alerts.return_value = []

    data = collect_digest(CLIENT, "jasmeralia", now=NOW)

    assert data.open_prs[0].assignees == "alice, bob"


@patch("git_activity_monitor.digest.collect.github_source.list_open_alerts")
@patch("git_activity_monitor.digest.collect.github_source.list_merged_prs_since")
@patch("git_activity_monitor.digest.collect.github_source.list_open_prs")
@patch("git_activity_monitor.digest.collect.github_source.list_repos_metadata")
def test_collect_digest_tracks_disabled_alert_repos(
    mock_list_repos, mock_open_prs, mock_merged_prs, mock_alerts
) -> None:
    mock_list_repos.return_value = [_repo("jasmeralia/a")]
    mock_open_prs.return_value = []
    mock_merged_prs.return_value = []
    mock_alerts.side_effect = github_source.AlertsDisabledError("jasmeralia/a")

    data = collect_digest(CLIENT, "jasmeralia", now=NOW)

    assert data.alerts_disabled_repos == ["jasmeralia/a"]
    assert data.alert_count == 0
    assert data.is_empty()


@patch("git_activity_monitor.digest.collect.github_source.list_open_alerts")
@patch("git_activity_monitor.digest.collect.github_source.list_merged_prs_since")
@patch("git_activity_monitor.digest.collect.github_source.list_open_prs")
@patch("git_activity_monitor.digest.collect.github_source.list_repos_metadata")
def test_collect_digest_alert_skip_repos_excludes_entirely(
    mock_list_repos, mock_open_prs, mock_merged_prs, mock_alerts
) -> None:
    # A repo with alerts disabled by design: skipping it entirely should mean
    # it never shows up as "disabled" noise either, while still being
    # scanned normally for open/merged PRs.
    mock_list_repos.return_value = [_repo("jasmeralia/skipped"), _repo("jasmeralia/ok")]
    mock_open_prs.return_value = [_open_pr(1)]
    mock_merged_prs.return_value = []
    # list_open_alerts must never be called for the skipped repo at all --
    # if the skip logic didn't short-circuit, this would raise for it too.
    mock_alerts.return_value = []

    data = collect_digest(
        CLIENT, "jasmeralia", now=NOW, alert_skip_repos=frozenset({"jasmeralia/skipped"})
    )

    assert data.alerts_disabled_repos == []
    mock_alerts.assert_called_once_with(CLIENT, "jasmeralia/ok")
    # PRs are unaffected by the alert skip list.
    assert data.open_pr_count == 2


@patch("git_activity_monitor.digest.collect.github_source.list_open_alerts")
@patch("git_activity_monitor.digest.collect.github_source.list_merged_prs_since")
@patch("git_activity_monitor.digest.collect.github_source.list_open_prs")
@patch("git_activity_monitor.digest.collect.github_source.list_repos_metadata")
def test_collect_digest_one_repo_failure_does_not_abort_others(
    mock_list_repos, mock_open_prs, mock_merged_prs, mock_alerts
) -> None:
    mock_list_repos.return_value = [_repo("jasmeralia/broken"), _repo("jasmeralia/ok")]
    mock_open_prs.side_effect = lambda client, repo: (
        (_ for _ in ()).throw(RuntimeError("boom"))
        if repo == "jasmeralia/broken"
        else [_open_pr(9)]
    )
    mock_merged_prs.return_value = []
    mock_alerts.return_value = []

    data = collect_digest(CLIENT, "jasmeralia", now=NOW)

    assert data.open_pr_count == 1
    assert data.open_prs[0].repo == "jasmeralia/ok"


@patch("git_activity_monitor.digest.collect.github_source.list_open_code_scanning_alerts")
@patch("git_activity_monitor.digest.collect.github_source.list_open_alerts")
@patch("git_activity_monitor.digest.collect.github_source.list_merged_prs_since")
@patch("git_activity_monitor.digest.collect.github_source.list_open_prs")
@patch("git_activity_monitor.digest.collect.github_source.list_repos_metadata")
def test_collect_digest_includes_open_codeql_alerts(
    mock_list_repos, mock_open_prs, mock_merged_prs, mock_dependabot, mock_codeql
) -> None:
    mock_list_repos.return_value = [_repo("jasmeralia/a")]
    mock_open_prs.return_value = []
    mock_merged_prs.return_value = []
    mock_dependabot.return_value = []
    mock_codeql.return_value = [
        {
            "number": 4,
            "state": "open",
            "html_url": "https://github.com/jasmeralia/a/security/code-scanning/4",
            "rule": {
                "id": "py/weak-sensitive-data-hashing",
                "severity": "high",
                "security_severity_level": "high",
                "description": "Weak hashing algorithm",
            },
            "most_recent_instance": {
                "location": {"path": "src/app.py", "start_line": 17},
                "message": {"text": "Sensitive values are hashed with SHA-1."},
            },
        }
    ]

    data = collect_digest(CLIENT, "jasmeralia", now=NOW)

    assert data.alert_count == 1
    alert = data.code_scanning_alerts[0]
    assert alert.severity == "high"
    assert alert.rule == "py/weak-sensitive-data-hashing"
    assert alert.path == "src/app.py"
    assert alert.start_line == 17
    assert alert.summary == "Sensitive values are hashed with SHA-1."
    assert alert.url.endswith("/4")
    assert not data.is_empty()


@patch("git_activity_monitor.digest.collect.github_source.list_open_code_scanning_alerts")
@patch("git_activity_monitor.digest.collect.github_source.list_open_alerts")
@patch("git_activity_monitor.digest.collect.github_source.list_merged_prs_since")
@patch("git_activity_monitor.digest.collect.github_source.list_open_prs")
@patch("git_activity_monitor.digest.collect.github_source.list_repos_metadata")
def test_collect_digest_records_code_scanning_unavailable(
    mock_list_repos, mock_open_prs, mock_merged_prs, mock_dependabot, mock_codeql
) -> None:
    mock_list_repos.return_value = [_repo("jasmeralia/private-repo", private=True)]
    mock_open_prs.return_value = []
    mock_merged_prs.return_value = []
    mock_dependabot.return_value = []
    mock_codeql.side_effect = CodeScanningAlertsUnavailable("jasmeralia", "private-repo", 403)
    CLIENT.is_code_scanning_enabled.return_value = True

    data = collect_digest(CLIENT, "jasmeralia", now=NOW)

    assert data.code_scanning_unavailable_repos == ["jasmeralia/private-repo"]
    assert data.alert_count == 0
    assert data.is_empty()


@patch("git_activity_monitor.digest.collect.github_source.list_open_code_scanning_alerts")
@patch("git_activity_monitor.digest.collect.github_source.list_open_alerts")
@patch("git_activity_monitor.digest.collect.github_source.list_merged_prs_since")
@patch("git_activity_monitor.digest.collect.github_source.list_open_prs")
@patch("git_activity_monitor.digest.collect.github_source.list_repos_metadata")
def test_collect_digest_suppresses_private_code_scanning_unavailable_when_not_enabled(
    mock_list_repos, mock_open_prs, mock_merged_prs, mock_dependabot, mock_codeql
) -> None:
    mock_list_repos.return_value = [_repo("jasmeralia/private-repo", private=True)]
    mock_open_prs.return_value = []
    mock_merged_prs.return_value = []
    mock_dependabot.return_value = []
    mock_codeql.side_effect = CodeScanningAlertsUnavailable("jasmeralia", "private-repo", 403)
    CLIENT.is_code_scanning_enabled.reset_mock()
    CLIENT.is_code_scanning_enabled.return_value = False

    data = collect_digest(CLIENT, "jasmeralia", now=NOW)

    assert data.code_scanning_unavailable_repos == []
    CLIENT.is_code_scanning_enabled.assert_called_once_with("jasmeralia", "private-repo")


@patch("git_activity_monitor.digest.collect.github_source.list_open_code_scanning_alerts")
@patch("git_activity_monitor.digest.collect.github_source.list_open_alerts")
@patch("git_activity_monitor.digest.collect.github_source.list_merged_prs_since")
@patch("git_activity_monitor.digest.collect.github_source.list_open_prs")
@patch("git_activity_monitor.digest.collect.github_source.list_repos_metadata")
def test_collect_digest_reports_private_code_scanning_unavailable_when_override_is_disabled(
    mock_list_repos, mock_open_prs, mock_merged_prs, mock_dependabot, mock_codeql
) -> None:
    mock_list_repos.return_value = [_repo("jasmeralia/private-repo", private=True)]
    mock_open_prs.return_value = []
    mock_merged_prs.return_value = []
    mock_dependabot.return_value = []
    mock_codeql.side_effect = CodeScanningAlertsUnavailable("jasmeralia", "private-repo", 403)
    CLIENT.is_code_scanning_enabled.reset_mock()

    data = collect_digest(
        CLIENT,
        "jasmeralia",
        now=NOW,
        skip_private_codeql_unavailable=False,
    )

    assert data.code_scanning_unavailable_repos == ["jasmeralia/private-repo"]
    CLIENT.is_code_scanning_enabled.assert_not_called()


@patch("git_activity_monitor.digest.collect.github_source.list_open_code_scanning_alerts")
@patch("git_activity_monitor.digest.collect.github_source.list_open_alerts")
@patch("git_activity_monitor.digest.collect.github_source.list_merged_prs_since")
@patch("git_activity_monitor.digest.collect.github_source.list_open_prs")
@patch("git_activity_monitor.digest.collect.github_source.list_repos_metadata")
def test_collect_digest_reports_gap_when_private_code_security_check_fails(
    mock_list_repos, mock_open_prs, mock_merged_prs, mock_dependabot, mock_codeql
) -> None:
    mock_list_repos.return_value = [_repo("jasmeralia/private-repo", private=True)]
    mock_open_prs.return_value = []
    mock_merged_prs.return_value = []
    mock_dependabot.return_value = []
    mock_codeql.side_effect = CodeScanningAlertsUnavailable("jasmeralia", "private-repo", 403)
    CLIENT.is_code_scanning_enabled.reset_mock()
    CLIENT.is_code_scanning_enabled.side_effect = RuntimeError("permission denied")

    data = collect_digest(CLIENT, "jasmeralia", now=NOW)

    assert data.code_scanning_unavailable_repos == ["jasmeralia/private-repo"]


@patch("git_activity_monitor.digest.collect.github_source.list_auto_merge_shas")
@patch("git_activity_monitor.digest.collect.github_source.list_open_alerts")
@patch("git_activity_monitor.digest.collect.github_source.list_merged_prs_since")
@patch("git_activity_monitor.digest.collect.github_source.list_open_prs")
@patch("git_activity_monitor.digest.collect.github_source.list_repos_metadata")
def test_collect_digest_flags_auto_merged_prs(
    mock_list_repos, mock_open_prs, mock_merged_prs, mock_alerts, mock_auto_shas
) -> None:
    mock_list_repos.return_value = [_repo("jasmeralia/a")]
    mock_open_prs.return_value = []
    mock_alerts.return_value = []
    auto = _merged_pr(1, "2026-07-28T10:00:00Z") | {"headRefOid": "sha-auto"}
    manual = _merged_pr(2, "2026-07-28T11:00:00Z") | {"headRefOid": "sha-manual"}
    mock_merged_prs.return_value = [auto, manual]
    mock_auto_shas.return_value = {"sha-auto"}

    data = collect_digest(CLIENT, "jasmeralia", now=NOW)

    by_number = {pr.number: pr for pr in data.merged_prs}
    assert by_number[1].auto_merged is True
    assert by_number[2].auto_merged is False
    assert data.auto_merged_pr_count == 1


@patch("git_activity_monitor.digest.collect.github_source.list_auto_merge_shas")
@patch("git_activity_monitor.digest.collect.github_source.list_open_alerts")
@patch("git_activity_monitor.digest.collect.github_source.list_merged_prs_since")
@patch("git_activity_monitor.digest.collect.github_source.list_open_prs")
@patch("git_activity_monitor.digest.collect.github_source.list_repos_metadata")
def test_collect_digest_skips_auto_merge_lookup_without_merges(
    mock_list_repos, mock_open_prs, mock_merged_prs, mock_alerts, mock_auto_shas
) -> None:
    mock_list_repos.return_value = [_repo("jasmeralia/a")]
    mock_open_prs.return_value = []
    mock_merged_prs.return_value = []
    mock_alerts.return_value = []

    collect_digest(CLIENT, "jasmeralia", now=NOW)

    mock_auto_shas.assert_not_called()


@patch("git_activity_monitor.digest.collect.github_source.list_auto_merge_shas")
@patch("git_activity_monitor.digest.collect.github_source.list_open_alerts")
@patch("git_activity_monitor.digest.collect.github_source.list_merged_prs_since")
@patch("git_activity_monitor.digest.collect.github_source.list_open_prs")
@patch("git_activity_monitor.digest.collect.github_source.list_repos_metadata")
def test_collect_digest_keeps_merged_prs_when_auto_merge_lookup_fails(
    mock_list_repos, mock_open_prs, mock_merged_prs, mock_alerts, mock_auto_shas
) -> None:
    mock_list_repos.return_value = [_repo("jasmeralia/a")]
    mock_open_prs.return_value = []
    mock_alerts.return_value = []
    mock_merged_prs.return_value = [_merged_pr(1, "2026-07-28T10:00:00Z") | {"headRefOid": "sha"}]
    mock_auto_shas.side_effect = RuntimeError("gh exploded")

    data = collect_digest(CLIENT, "jasmeralia", now=NOW)

    # The PR still shows up; it just falls back to being reported as manual.
    assert len(data.merged_prs) == 1
    assert data.merged_prs[0].auto_merged is False
