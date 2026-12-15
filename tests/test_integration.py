"""Desktop integration contracts without a display server or user config writes."""

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from life_planner import APP_ID
from life_planner.integration import Autostart, ReminderRunner, desktop_quote
from life_planner.store import Store


class AutostartTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)

    def tearDown(self):
        self.directory.cleanup()

    def test_exec_roundtrip_with_freedesktop_string_and_shell_decoders(self):
        # GLib's KeyFile decodes desktop-entry string escapes before the Exec parser
        # removes quoting. No command is launched and no desktop session is required.
        probe = subprocess.run(["/usr/bin/python3", "-c", "from gi.repository import GLib"], capture_output=True)
        if probe.returncode:
            self.skipTest("GLib introspection is not installed")
        command = ["/usr/bin/python3", '/tmp/Задачи и "дела"/run.py', "--data-dir", '\\двойной\\\\слеш\\"цитата" $HOME `literal` 100%\tданные']
        autostart = Autostart(command, self.root)
        autostart.set_enabled(True)
        decoded = subprocess.run([
            "/usr/bin/python3", "-c",
            "from gi.repository import GLib; import json,sys; "
            "k=GLib.KeyFile(); k.load_from_file(sys.argv[1],GLib.KeyFileFlags.NONE); "
            "raw=k.get_string('Desktop Entry','Exec'); "
            "ok,args=GLib.shell_parse_argv(raw); "
            "print(json.dumps([arg.replace('%%','%') for arg in args]))",
            str(autostart.path),
        ], capture_output=True, text=True)
        self.assertEqual(decoded.returncode, 0, decoded.stderr)
        self.assertEqual(json.loads(decoded.stdout), command)

    def test_enable_disable_only_touches_own_file(self):
        autostart = Autostart(["/usr/bin/life-planner"], self.root)
        self.assertFalse(autostart.enabled())
        autostart.set_enabled(False)
        self.assertEqual(list(self.root.iterdir()), [])
        autostart.path.parent.mkdir()
        unrelated = autostart.path.parent / "other.desktop"
        unrelated.write_text("untouched", encoding="utf-8")
        autostart.set_enabled(True)
        self.assertTrue(autostart.enabled())
        self.assertEqual(autostart.path.name, f"{APP_ID}.desktop")
        self.assertEqual({p.name for p in autostart.path.parent.iterdir()}, {autostart.path.name, unrelated.name})
        autostart.set_enabled(False)
        self.assertFalse(autostart.enabled())
        self.assertEqual(unrelated.read_text(), "untouched")
        self.assertEqual(list(autostart.path.parent.iterdir()), [unrelated])

    def test_atomic_update_keeps_previous_file_if_replace_fails(self):
        autostart = Autostart(["/usr/bin/life-planner"], self.root)
        autostart.set_enabled(True)
        before = autostart.path.read_bytes()
        autostart.command = ["/usr/bin/life-planner", "--hidden"]
        with patch("life_planner.integration.os.replace", side_effect=OSError("simulated failure")):
            with self.assertRaises(OSError):
                autostart.set_enabled(True)
        self.assertEqual(autostart.path.read_bytes(), before)
        self.assertEqual(list(autostart.path.parent.iterdir()), [autostart.path])
        autostart.set_enabled(True)
        self.assertIn("--hidden", autostart.path.read_text())

    def test_hidden_disabled_entries_and_invalid_arguments(self):
        autostart = Autostart(["/usr/bin/life-planner"], self.root)
        autostart.set_enabled(True)
        text = autostart.path.read_text()
        autostart.path.write_text(text + "Hidden=true\n")
        self.assertFalse(autostart.enabled())
        autostart.path.write_text(text.replace("X-GNOME-Autostart-enabled=true", "X-GNOME-Autostart-enabled=false"))
        self.assertFalse(autostart.enabled())
        for value in ("x\ny", "x\ry", "x\0y"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                desktop_quote(value)


class ApplicationIdentityTests(unittest.TestCase):
    def test_headless_identity_matches_canonical_data_directory(self):
        probe = subprocess.run([
            "/usr/bin/python3", "-c", "import gi; gi.require_version('Gtk', '3.0')"
        ], capture_output=True)
        if probe.returncode:
            self.skipTest("GTK 3 introspection is not installed")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            data_root = root / "xdg-data"
            default = data_root / "life-planner"
            default.mkdir(parents=True)
            alias = root / "data-alias"
            alias.symlink_to(default, target_is_directory=True)
            environment = dict(os.environ, XDG_DATA_HOME=str(data_root), XDG_CONFIG_HOME=str(root / "config"), DISPLAY="", WAYLAND_DISPLAY="", DBUS_SESSION_BUS_ADDRESS="")
            environment.pop("LIFE_PLANNER_DATA_DIR", None)

            def identity(override=None):
                current = environment.copy()
                if override is not None:
                    current["LIFE_PLANNER_DATA_DIR"] = str(override)
                process = subprocess.run([
                    "/usr/bin/python3", "-c",
                    "from life_planner.app import PlannerApplication; "
                    "print(PlannerApplication().get_application_id())",
                ], capture_output=True, text=True, env=current, timeout=15)
                self.assertEqual(process.returncode, 0, process.stderr)
                self.assertTrue(process.stdout.strip().startswith(APP_ID + "."))
                return process.stdout.strip()

            implicit = identity()
            self.assertEqual(identity(default), implicit)
            self.assertEqual(identity(alias), implicit)
            self.assertNotEqual(identity(root / "separate-data"), implicit)
            # Construction must not start the app, create personal data or touch DBus.
            self.assertEqual(list(default.iterdir()), [])
            self.assertFalse((root / "separate-data").exists())


class ReminderRunnerTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.path = Path(self.directory.name) / "planner.sqlite3"
        self.store = Store(self.path)
        self.now = datetime(2026, 11, 24, 12, 0, tzinfo=timezone.utc)

    def tearDown(self):
        self.store.close()
        self.directory.cleanup()

    def test_failed_transport_retries_then_delivers_exactly_once(self):
        task = self.store.add_task("Позвонить", project="Дом", reminder_at=(self.now - timedelta(minutes=1)).isoformat())
        notify = Mock(side_effect=[False, True])
        runner = ReminderRunner(self.store, notify)
        self.assertEqual(runner.tick(self.now), 0)
        self.assertEqual([row["id"] for row in self.store.pending_reminders(self.now)], [task["id"]])
        self.assertEqual(runner.tick(self.now), 1)
        self.assertEqual(runner.tick(self.now), 0)
        self.assertEqual(notify.call_count, 2)
        self.assertEqual(notify.call_args.args, ("Пора заняться делом", "Позвонить\nПроект: Дом"))
        self.assertEqual(self.store.pending_reminders(self.now), [])

    def test_restart_finds_overdue_tasks_excludes_done_deleted_and_delivered(self):
        before = self.now - timedelta(days=1)
        overdue = self.store.add_task("После выключенного компьютера", reminder_at=before.isoformat())
        done = self.store.add_task("Уже выполнено", reminder_at=before.isoformat())
        deleted = self.store.add_task("Удалено", reminder_at=before.isoformat())
        delivered = self.store.add_task("Уже доставлено", reminder_at=before.isoformat())
        self.store.add_task("Позже", reminder_at=(self.now + timedelta(hours=1)).isoformat())
        self.store.complete_task(done["id"])
        self.store.delete_task(deleted["id"])
        self.store.mark_reminded(delivered["id"], delivered["reminder_at"])
        self.store.close()
        self.store = Store(self.path)
        notify = Mock(return_value=True)
        runner = ReminderRunner(self.store, notify)
        self.assertEqual(runner.tick(self.now), 1)
        self.assertEqual(notify.call_count, 1)
        self.assertEqual(notify.call_args.args[1], overdue["title"])
        self.assertEqual(runner.tick(self.now), 0)
        self.store.close()
        self.store = Store(self.path)
        self.assertEqual(ReminderRunner(self.store, notify).tick(self.now), 0)
        self.assertEqual(notify.call_count, 1)


if __name__ == "__main__":
    unittest.main()
