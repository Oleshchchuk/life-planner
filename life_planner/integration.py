"""Small, testable operating-system integrations; no GUI imports."""

from __future__ import annotations

import os
from pathlib import Path
import tempfile

from . import APP_ID


def desktop_quote(value: str) -> str:
    """Quote one Exec argument according to the desktop-entry specification."""
    if any(c in value for c in "\n\r\x00"):
        raise ValueError("Недопустимый путь запуска")
    argument = '"' + value.replace("\\", "\\\\").replace('"', '\\"').replace("`", "\\`").replace("$", "\\$").replace("%", "%%") + '"'
    # KeyFile string decoding happens before Exec argument decoding.
    return argument.replace("\\", "\\\\").replace("\t", "\\t")


class Autostart:
    def __init__(self, command: list[str], config_dir: Path | None = None):
        self.command = command
        root = config_dir or Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
        self.path = root / "autostart" / f"{APP_ID}.desktop"

    def enabled(self) -> bool:
        if not self.path.exists():
            return False
        text = self.path.read_text(encoding="utf-8")
        return "Hidden=true" not in text and "X-GNOME-Autostart-enabled=false" not in text

    def set_enabled(self, enabled: bool) -> None:
        if not enabled:
            self.path.unlink(missing_ok=True)
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        text = (
            "[Desktop Entry]\nType=Application\nName=Life Planner\n"
            "Comment=Задачи и напоминания на рабочем столе\n"
            f"Exec={' '.join(desktop_quote(arg) for arg in self.command)}\n"
            f"Icon={APP_ID}\nTerminal=false\nX-GNOME-Autostart-enabled=true\n"
            "X-GNOME-Autostart-Delay=5\n"
        )
        fd, temporary = tempfile.mkstemp(prefix=".life-planner-", dir=self.path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                stream.write(text)
            os.replace(temporary, self.path)
        finally:
            Path(temporary).unlink(missing_ok=True)


class ReminderRunner:
    """Retry on transport failure; the store remembers delivered reminders."""

    def __init__(self, store, notify):
        self.store = store
        self.notify = notify

    def tick(self, now=None) -> int:
        count = 0
        for task in self.store.pending_reminders(now=now):
            body = task["title"]
            if task.get("project"):
                body += f"\nПроект: {task['project']}"
            if self.notify("Пора заняться делом", body):
                if self.store.mark_reminded(task["id"], task["reminder_at"]):
                    count += 1
        return count
