import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from life_planner.paths import default_data_dir, save_data_directory, storage_config_path
from life_planner.store import Store


class StorageLocationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.environment = patch.dict(os.environ, {
            "XDG_CONFIG_HOME": str(self.root / "config"),
            "XDG_DATA_HOME": str(self.root / "default"),
            "LIFE_PLANNER_DATA_DIR": "",
        })
        self.environment.start()

    def tearDown(self):
        self.environment.stop()
        self.temp.cleanup()

    def test_selected_location_is_shared_by_store_and_cli_and_override_wins(self):
        self.assertEqual(default_data_dir(), self.root / "default/life-planner")
        selected = self.root / "Мои дела с пробелами"
        save_data_directory(selected)
        with Store() as store:
            task = store.add_task("Общая база")
            self.assertEqual(store.path.parent, selected)
        result = subprocess.run([sys.executable, "-m", "life_planner.cli", "list"],
                                capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(result.stdout)[0]["id"], task["id"])
        with patch.dict(os.environ, {"LIFE_PLANNER_DATA_DIR": str(self.root / "override")}):
            self.assertEqual(default_data_dir(), self.root / "override")

    def test_failed_atomic_save_preserves_previous_preference(self):
        save_data_directory(self.root / "first")
        before = storage_config_path().read_bytes()
        with patch("life_planner.paths.os.replace", side_effect=OSError("no access")):
            with self.assertRaises(OSError):
                save_data_directory(self.root / "second")
        self.assertEqual(storage_config_path().read_bytes(), before)
        self.assertEqual(list(storage_config_path().parent.iterdir()), [storage_config_path()])

    def test_invalid_preference_reports_error_instead_of_opening_empty_database(self):
        save_data_directory(self.root / "chosen")
        storage_config_path().write_text('{"data_dir": "relative/path"}')
        with self.assertRaises(OSError):
            Store()
        self.assertFalse((self.root / "default").exists())

    def test_application_switch_preserves_both_databases(self):
        try:
            from life_planner.app import PlannerApplication
        except ImportError:
            self.skipTest("GTK introspection unavailable")
        old = self.root / "old/planner.sqlite3"
        new = self.root / "new/planner.sqlite3"
        with Store(new) as candidate:
            new_task = candidate.add_task("Новая папка")
        app = PlannerApplication()
        with Store(old) as current:
            old_task = current.add_task("Старая папка")
            app.store = current
            self.assertFalse(app.select_data_directory(old.parent))
            self.assertTrue(app.select_data_directory(new.parent))
            self.assertTrue(app.restart_requested)
            self.assertEqual(current.get_task(old_task["id"])["title"], "Старая папка")
        with Store() as selected:
            self.assertEqual(selected.get_task(new_task["id"])["title"], "Новая папка")
        self.assertEqual(default_data_dir(), new.parent)
        # A destination that cannot be used must leave the current preference intact.
        invalid = self.root / "not-a-directory"
        invalid.write_text("occupied")
        with self.assertRaises(OSError):
            app.select_data_directory(invalid)
        self.assertEqual(default_data_dir(), new.parent)
