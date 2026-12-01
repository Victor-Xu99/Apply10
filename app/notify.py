"""Desktop notifications. Windows only, using the toast API that ships with Windows PowerShell."""
from __future__ import annotations

import logging
import os
import subprocess
import sys

log = logging.getLogger(__name__)

# Toasts need an app ID that Windows knows. PowerShell's own is always registered.
_APP_ID = r"{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe"

# The text arrives in environment variables, so nothing from a job posting is ever parsed as code.
_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null
[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] > $null
$e = { param($s) [System.Security.SecurityElement]::Escape($s) }
$xml = "<toast activationType='protocol' launch='$(& $e $env:APPLY10_URL)'><visual><binding template='ToastGeneric'>" +
       "<text>$(& $e $env:APPLY10_TITLE)</text><text>$(& $e $env:APPLY10_BODY)</text></binding></visual></toast>"
$doc = New-Object Windows.Data.Xml.Dom.XmlDocument
$doc.LoadXml($xml)
$toast = [Windows.UI.Notifications.ToastNotification]::new($doc)
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($env:APPLY10_APPID).Show($toast)
"""


def notify(title: str, body: str, url: str) -> bool:
    """Show a notification that opens `url` when clicked. Returns False when it couldn't be shown."""
    if sys.platform != "win32":
        log.info("Notification: %s. %s", title, body)
        return False
    env = {**os.environ, "APPLY10_TITLE": title[:120], "APPLY10_BODY": body[:400], "APPLY10_URL": url,
           "APPLY10_APPID": _APP_ID}
    try:
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", _SCRIPT],
            env=env, capture_output=True, timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        log.warning("Couldn't show a notification: %s", exc)
        return False
    if result.returncode != 0:
        log.warning("Couldn't show a notification: %s", result.stderr.decode(errors="replace").strip()[:300])
        return False
    return True


def new_jobs_message(jobs: list[tuple[str, str]], label: str = "High") -> tuple[str, str]:
    """Title and body for a list of (title, company)."""
    count = len(jobs)
    title = f"Apply10: {count} new {label}-priority job{'s' if count != 1 else ''}"
    lines = [f"{t} – {c}" for t, c in jobs[:3]]
    if count > 3:
        lines.append(f"and {count - 3} more")
    return title, "\n".join(lines)
