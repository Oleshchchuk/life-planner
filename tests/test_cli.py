import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


class CliTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.directory.cleanup()

    def run_cli(self, *arguments, expected_code=0):
        process = subprocess.run([sys.executable, "-m", "life_planner.cli", "--data-dir", self.directory.name, *arguments], capture_output=True, text=True, timeout=15)
        self.assertEqual(process.returncode, expected_code, process.stderr)
        if expected_code == 0:
            self.assertEqual(process.stderr, "")
            return json.loads(process.stdout)
        self.assertIn("Ошибка:", process.stderr)
        self.assertEqual(process.stdout, "")
        return process.stderr

    def test_agent_workflow_and_conflict(self):
        task = self.run_cli("add", "Купить хлеб", "--kind", "shopping", "--project", "Дом", "--due", "2026-11-24")
        listed = self.run_cli("list", "--kind", "shopping")
        self.assertEqual(listed[0]["id"], task["id"])
        updated = self.run_cli("update", task["id"], "--expected-version", "1", "--notes", "Цельнозерновой")
        self.assertEqual(updated["version"], 2)
        self.run_cli("done", task["id"], "--expected-version", "1", expected_code=3)
        self.run_cli("done", task["id"], "--expected-version", "2")
        self.assertEqual(self.run_cli("list"), [])
        self.assertTrue(self.run_cli("list", "--all")[0]["done"])
        self.run_cli("reopen", task["id"])
        self.run_cli("delete", task["id"])
        exported = self.run_cli("export")
        self.assertTrue(exported["tasks"][0]["deleted"])

    def test_water_settings_backup(self):
        self.assertEqual(self.run_cli("water", "add", "250")["total_ml"], 250)
        self.assertEqual(self.run_cli("water", "add", "-100")["total_ml"], 150)
        self.assertEqual(self.run_cli("water", "total")["total_ml"], 150)
        self.run_cli("water", "add", "-200", expected_code=1)
        self.run_cli("settings", "set", "water_goal_ml", "2000")
        self.assertEqual(self.run_cli("settings", "get", "water_goal_ml")["value"], 2000)
        self.run_cli("settings", "set", "broken", "{", expected_code=1)
        backup = self.run_cli("backup")
        self.assertTrue(Path(backup["path"]).exists())
        self.assertEqual(self.run_cli("export")["water"][0]["total_ml"], 150)

    def test_clearing_date_and_invalid_fields(self):
        task = self.run_cli("add", "Задача", "--due", "2026-11-24", "--reminder", "2026-11-24T12:00:00+03:00")
        cleared = self.run_cli("update", task["id"], "--due", "", "--reminder", "")
        self.assertIsNone(cleared["due_date"])
        self.assertIsNone(cleared["reminder_at"])
        self.run_cli("update", task["id"], expected_code=1)
        self.run_cli("add", " ", expected_code=1)
        self.run_cli("add", "Неверная дата", "--due", "2026-02-30", expected_code=1)
        self.run_cli("done", "does-not-exist", expected_code=1)


if __name__ == "__main__":
    unittest.main()
