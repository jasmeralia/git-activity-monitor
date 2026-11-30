from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from git_activity_monitor.github_client import CodeScanningAlertsUnavailable

if TYPE_CHECKING:
    from git_activity_monitor.config import Settings
    from git_activity_monitor.discord_client import DiscordClient
    from git_activity_monitor.github_client import GitHubClient
    from git_activity_monitor.state import StateStore

logger = logging.getLogger(__name__)

_SEVERITY_COLORS: dict[str, int] = {
    "critical": 0xB30000,
    "high": 0xE74C3C,
    "medium": 0xE67E22,
    "low": 0xF1C40F,
}
_COLOR_FIXED = 0x2ECC71
_COLOR_DISMISSED = 0x95A5A6
_COLOR_DEFAULT = 0x7289DA

_TITLES = {
    "created": "🔴 New CodeQL Alert",
    "reopened": "🔁 CodeQL Alert Reopened",
    "fixed": "✅ CodeQL Alert Resolved",
    "dismissed": "⚪ CodeQL Alert Dismissed",
}


def _short(value: object, limit: int) -> str:
    text = str(value or "")
    return text if len(text) <= limit else f"{text[: limit - 1]}…"


def build_embed(action: str, alert: dict[str, Any], repo_full_name: str) -> dict[str, Any]:
    """Build a Discord embed describing a CodeQL alert and its current state."""
    rule = alert.get("rule") or {}
    instance = alert.get("most_recent_instance") or {}
    location = instance.get("location") or {}
    message = (instance.get("message") or {}).get("text") or ""
    rule_description = rule.get("description") or ""
    severity = rule.get("security_severity_level") or rule.get("severity") or "unknown"
    description_parts = [str(part) for part in (rule_description, message) if part]
    description = "\n\n".join(dict.fromkeys(description_parts)) or "CodeQL alert"
    color = (
        _COLOR_FIXED
        if action == "fixed"
        else _COLOR_DISMISSED
        if action == "dismissed"
        else _SEVERITY_COLORS.get(str(severity).lower(), _COLOR_DEFAULT)
    )

    path = location.get("path")
    start_line = location.get("start_line")
    end_line = location.get("end_line")
    if path and start_line and end_line and end_line != start_line:
        location_text = f"{path}:{start_line}-{end_line}"
    elif path and start_line:
        location_text = f"{path}:{start_line}"
    else:
        location_text = "Not available"

    fields = [
        {"name": "Repository", "value": _short(repo_full_name, 1024), "inline": True},
        {"name": "Severity", "value": _short(severity, 1024), "inline": True},
        {"name": "Rule", "value": _short(rule.get("id") or rule.get("name") or "Unknown", 1024)},
        {"name": "Location", "value": _short(location_text, 1024)},
        {"name": "State", "value": _short(alert.get("state", "unknown"), 1024), "inline": True},
    ]
    if alert.get("dismissed_reason"):
        fields.append(
            {
                "name": "Dismissed reason",
                "value": _short(alert["dismissed_reason"], 1024),
                "inline": True,
            }
        )

    return {
        "title": _TITLES.get(action, f"CodeQL Alert: {action}"),
        "description": _short(description, 4096),
        "url": alert.get("html_url"),
        "color": color,
        "fields": fields,
    }


def _action_for_transition(state: str, previous_state: str | None) -> str:
    if state == "open":
        return "reopened" if previous_state in {"fixed", "dismissed"} else "created"
    if state in {"fixed", "dismissed"}:
        return state
    return ""


def run(
    settings: Settings,
    state_store: StateStore,
    gh_client: GitHubClient,
    discord_client: DiscordClient,
    alerts_discord_client: DiscordClient | None = None,
) -> None:
    """Poll CodeQL alert state and notify on initial open alerts and later transitions."""
    target = alerts_discord_client or discord_client
    notified = 0

    for repo in settings.repositories:
        owner, name = repo.split("/")
        try:
            alerts = gh_client.get_code_scanning_alerts(owner, name)
        except CodeScanningAlertsUnavailable as exc:
            logger.info(
                "%s: skipping CodeQL alerts because code scanning is unavailable (HTTP %d)",
                repo,
                exc.status_code,
            )
            continue

        first_run = not state_store.is_code_scanning_alerts_initialized(repo)
        previous = state_store.get_code_scanning_alert_states(repo)
        current: dict[str, str] = {}

        for alert in alerts:
            number = str(alert.get("number", ""))
            state = str(alert.get("state", ""))
            if not number or state not in {"open", "fixed", "dismissed"}:
                logger.warning("%s: ignoring malformed CodeQL alert record %r", repo, alert)
                continue
            current[number] = state

            previous_state = previous.get(number)
            if first_run and state != "open":
                continue
            if not first_run and previous_state == state:
                continue

            action = _action_for_transition(state, previous_state)
            if not action:
                continue
            target.send_embed(build_embed(action, alert, repo))
            notified += 1

        if first_run:
            logger.info(
                "%s: initialized CodeQL alert state with %d alert(s); notified %d open alert(s)",
                repo,
                len(current),
                sum(1 for alert_state in current.values() if alert_state == "open"),
            )
        state_store.set_code_scanning_alert_states(repo, current)

    state_store.save()
    if notified:
        logger.info("Notified %d CodeQL alert change(s)", notified)
