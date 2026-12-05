"""
Windows desktop notification helper -- fires a real, persistent Windows
toast notification (the same kind any normal app produces, visible in the
Notification Center / Action Center list afterward) so a pipeline run's
outcome (success/failure + card count) is visible even if the user has
already stepped away from the machine, without having to open
listener.log manually.

Implemented via the WinRT Windows.UI.Notifications.ToastNotification API
(the same API BurntToast and similar tools use under the hood), invoked
through a tiny generated PowerShell script -- NOT the older
System.Windows.Forms.NotifyIcon.ShowBalloonTip() approach, which produces
a transient balloon that disappears after a few seconds and is NOT saved
to the Notification Center (confirmed by direct testing on this machine:
the NotifyIcon version never showed up in the notification list
afterward, while this WinRT version does and stays there).

The toast is shown under the "Windows PowerShell" identity (a stable,
already-registered AUMID/file-path pair every Windows install has --
see _APP_ID below), since a plain script has no app identity of its own
to publish a toast under.
"""
from __future__ import annotations

import os
import subprocess
import xml.sax.saxutils as saxutils

from .disposal import scratch_dir

# The file-path form of an AUMID that Windows accepts for a non-UWP app
# without needing any separate registration step. This is the well-known,
# widely-used identity for ad-hoc PowerShell toast notifications (also
# used internally by tools like the BurntToast module). Confirmed working
# and persisting in the Notification Center by direct testing.
_APP_ID = r"{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe"

_PS_TEMPLATE = """[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null

$xmlText = [System.IO.File]::ReadAllText("{xml_file}", [System.Text.Encoding]::UTF8)
$xmlDoc = New-Object Windows.Data.Xml.Dom.XmlDocument
$xmlDoc.LoadXml($xmlText)

$toast = New-Object Windows.UI.Notifications.ToastNotification $xmlDoc
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier("{app_id}").Show($toast)
"""

# Windows toasts truncate/behave oddly past a few hundred characters -- this
# is meant to be a glance-able status, not a full report (the full detail
# always still goes to listener.log / the per-run log).
_MAX_BODY_CHARS = 200


def send_toast(title: str, message: str, ok: bool = True, log=lambda *_: None) -> None:
    """Fire-and-forget a real, persistent Windows toast notification.
    Deliberately never raises: a notification failing to display (no
    desktop session, WinRT unavailable, etc.) must never break the
    pipeline run itself -- any problem here is logged through `log` and
    swallowed. `ok` is accepted for symmetry with the caller's pass/fail
    outcome but isn't used to change styling here (plain ToastGeneric has
    no built-in success/error color) -- that's already reflected in the
    title/message text the caller passes in."""
    if os.name != "nt":
        return
    try:
        title_xml = saxutils.escape(title)
        body_xml = saxutils.escape(message[:_MAX_BODY_CHARS])
        toast_xml = (
            "<toast><visual><binding template=\"ToastGeneric\">"
            f"<text>{title_xml}</text><text>{body_xml}</text>"
            "</binding></visual></toast>"
        )

        # the helper files live only as long as the PowerShell call that reads them: the folder is removed afterwards (it used to be
        # left behind in %TEMP% for every toast)
        with scratch_dir("notify_") as tmp_dir:
            xml_path = os.path.join(tmp_dir, "toast.xml")
            with open(xml_path, "w", encoding="utf-8") as f:
                f.write(toast_xml)

            script_path = os.path.join(tmp_dir, "notify.ps1")
            with open(script_path, "w", encoding="utf-8") as f:
                f.write(_PS_TEMPLATE.format(xml_file=xml_path, app_id=_APP_ID))

            subprocess.run(
                ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", script_path],
                creationflags=subprocess.CREATE_NO_WINDOW,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=15,
            )
    except Exception as e:  # noqa: BLE001 - a notification is a nice-to-have, never fatal
        log(f"    ⚠ Could not send desktop notification: {e}")
