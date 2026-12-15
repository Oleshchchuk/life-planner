import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest

from life_planner.store import ConflictError, NotFoundError, Store, ValidationError


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.path = Path(self.directory.name) / "planner.sqlite3"
        self.store = Store(self.path)

    def tearDown(self):
        self.store.close()
        self.directory.cleanup()

    def test_task_lifecycle_and_audit(self):
        task = self.store.add_task("  Проверить MVP  ", due_date=date.today().isoformat(), project="Проект", notes="Заметка")
        self.assertEqual(task["title"], "Проверить MVP")
        self.assertEqual(task["version"], 1)
        done = self.store.complete_task(task["id"], expected_version=1)
        self.assertTrue(done["done"])
        self.assertIsNotNone(done["completed_at"])
        self.assertEqual(self.store.list_tasks(), [])
        self.assertEqual(self.store.stats(), {"today_total": 1, "today_done": 1, "total_done": 1})
        reopened = self.store.complete_task(task["id"], done=False, expected_version=2)
        self.assertIsNone(reopened["completed_at"])
        deleted = self.store.delete_task(task["id"], expected_version=3)
        self.assertTrue(deleted["deleted"])
        self.assertEqual(self.store.list_tasks(), [])
        self.assertEqual(len(self.store.list_tasks(include_deleted=True)), 1)
        self.assertEqual(self.store.connection.execute("SELECT COUNT(*) FROM history").fetchone()[0], 4)
        with self.assertRaises(ValidationError):
            self.store.update_task(task["id"], title="Нельзя")

    def test_two_writers_stale_version_cannot_overwrite(self):
        task = self.store.add_task("Исходная")
        with Store(self.path) as other:
            stale = other.get_task(task["id"])
            self.store.update_task(task["id"], title="Из виджета", expected_version=1)
            with self.assertRaises(ConflictError):
                other.update_task(task["id"], title="Из чата", expected_version=stale["version"])
            self.assertEqual(other.get_task(task["id"])["title"], "Из виджета")
            fresh = other.get_task(task["id"])
            other.update_task(task["id"], notes="Свежие заметки", expected_version=fresh["version"])
        self.assertEqual(self.store.get_task(task["id"])["notes"], "Свежие заметки")

    def test_concurrent_water_additions_do_not_lose_changes(self):
        barrier = threading.Barrier(2)
        failures = []
        def write():
            try:
                with Store(self.path) as connection:
                    barrier.wait(timeout=5)
                    for _ in range(25):
                        connection.add_water(10)
            except Exception as exc:
                failures.append(exc)
        workers = [threading.Thread(target=write) for _ in range(2)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(timeout=20)
        self.assertFalse(failures)
        self.assertFalse(any(worker.is_alive() for worker in workers))
        self.assertEqual(self.store.water_total(), 500)
        self.assertEqual(self.store.add_water(-500), 0)
        with self.assertRaises(ValidationError):
            self.store.add_water(-1)
        self.assertEqual(self.store.water_total(), 0)

    def test_reminders_due_and_atomically_claimed(self):
        now = datetime.now(timezone.utc)
        overdue = (now - timedelta(hours=1)).isoformat()
        task = self.store.add_task("Напомнить", reminder_at=overdue)
        future = self.store.add_task("Потом", reminder_at=(now + timedelta(hours=1)).isoformat())
        self.assertEqual([t["id"] for t in self.store.pending_reminders(now)], [task["id"]])
        with Store(self.path) as other:
            self.assertTrue(self.store.mark_reminded(task["id"], task["reminder_at"]))
            self.assertFalse(other.mark_reminded(task["id"], task["reminder_at"]))
        self.assertEqual(self.store.pending_reminders(now), [])
        changed = self.store.update_task(task["id"], reminder_at=(now - timedelta(minutes=30)).isoformat())
        self.assertFalse(self.store.mark_reminded(task["id"], task["reminder_at"]))
        self.assertEqual(len(self.store.pending_reminders(now)), 1)
        self.assertTrue(self.store.mark_reminded(task["id"], changed["reminder_at"]))
        self.store.update_task(task["id"], reminder_at=overdue)
        self.assertEqual(len(self.store.pending_reminders(now)), 1)
        self.store.complete_task(task["id"])
        self.assertEqual(self.store.pending_reminders(now), [])
        self.store.delete_task(future["id"])
        self.assertEqual(self.store.pending_reminders(now + timedelta(days=1)), [])

    def test_reminder_timezone_comparison(self):
        task = self.store.add_task("Москва", reminder_at="2026-11-24T12:00:00+03:00")
        self.assertEqual(self.store.pending_reminders("2026-11-24T08:59:59+00:00"), [])
        self.assertEqual(self.store.pending_reminders("2026-11-24T09:00:00+00:00")[0]["id"], task["id"])

    def test_invalid_data_is_rejected_before_write(self):
        cases = [dict(title=" "), dict(title="x", due_date="2026-02-30"), dict(title="x", due_date="20261124"),
                 dict(title="x", reminder_at="2026-11-24T12:00:00"), dict(title="x", priority="urgent"), dict(title="x", kind="event")]
        for fields in cases:
            with self.subTest(fields=fields), self.assertRaises(ValidationError):
                self.store.add_task(**fields)
        self.assertEqual(self.store.list_tasks(), [])
        for value in (0, True, 1.1, "250", 10001):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                self.store.add_water(value)
        with self.assertRaises(ValidationError):
            self.store.water_total("yesterday")
        task = self.store.add_task("x")
        with self.assertRaises(ValidationError):
            self.store.update_task(task["id"], id="escape")
        with self.assertRaises(NotFoundError):
            self.store.get_task("missing")

    def test_settings_json_roundtrip(self):
        self.assertEqual(self.store.get_setting("missing", 42), 42)
        self.store.set_setting("theme", {"name": "Ретро", "enabled": True})
        with Store(self.path) as other:
            self.assertEqual(other.get_setting("theme"), {"name": "Ретро", "enabled": True})
        with self.assertRaises(ValidationError):
            self.store.set_setting("water_goal_ml", float("nan"))

    def test_backup_contains_wal_data_and_retention(self):
        task = self.store.add_task("В резервной копии")
        for _ in range(16):
            backup = self.store.backup()
        self.assertEqual(len(list(backup.parent.glob("*.sqlite3"))), 14)
        self.assertEqual(backup.stat().st_mode & 0o777, 0o600)
        with sqlite3.connect(backup) as restored:
            self.assertEqual(restored.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(restored.execute("SELECT title FROM tasks WHERE id=?", (task["id"],)).fetchone()[0], "В резервной копии")
        self.assertFalse(list(backup.parent.glob("*.tmp")))


if __name__ == "__main__":
    unittest.main()
