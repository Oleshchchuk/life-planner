"""Release payload privacy and portable launcher integration checks."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


REPOSITORY = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("release_stage", REPOSITORY / "packaging/stage.py")
stage = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(stage)


class PackagingTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="life planner packaging ")
        self.root = Path(self.temporary.name) / "source"
        app = self.root / "life_planner"
        app.mkdir(parents=True)
        (app / "__init__.py").write_text("")
        (app / "__main__.py").write_text("")
        (app / "cli.py").write_text("import json, sys\nprint(json.dumps(sys.argv[1:]))\n")
        (self.root / "README.md").write_text("Release fixture\n")
        (self.root / "run.py").write_text("from life_planner.__main__ import main\n")
        shutil.copytree(REPOSITORY / "packaging", self.root / "packaging")
        self.original_root = stage.ROOT
        stage.ROOT = self.root

    def tearDown(self):
        stage.ROOT = self.original_root
        self.temporary.cleanup()

    def test_payload_excludes_private_data_and_caches(self):
        app = self.root / "life_planner"
        for relative in ("data/tasks.db", "secrets.json", "__pycache__/cli.pyc", "themes/personal.db"):
            path = app / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("MUST NOT SHIP")
        (app / "themes/retro.css").write_text("window {}")
        target = Path(self.temporary.name) / "payload"
        stage.copy_app(target)
        self.assertEqual(
            {str(path.relative_to(target)) for path in target.rglob("*") if path.is_file()},
            {"__init__.py", "__main__.py", "cli.py", "themes/retro.css"},
        )

    def test_source_symlinks_are_rejected(self):
        (self.root / "life_planner/linked.py").symlink_to("/etc/passwd")
        with self.assertRaisesRegex(SystemExit, "Symlinks"):
            stage.copy_app(Path(self.temporary.name) / "payload")

    def test_portable_launcher_handles_spaces_and_literal_arguments(self):
        target = Path(self.temporary.name) / "portable folder"
        stage.stage_portable(target)
        self.assertTrue((target / "run.py").is_file())
        arguments = ["--data-dir", "/tmp/some directory", "$(do-not-execute)", "Привет"]
        result = subprocess.run(
            [str(target / "cli.sh"), *arguments],
            cwd="/tmp", capture_output=True, text=True, check=True,
        )
        self.assertEqual(json.loads(result.stdout), arguments)
        self.assertFalse(list(target.rglob("*.pyc")))

    def test_debian_installs_system_dependencies_and_public_entrypoints(self):
        target = Path(self.temporary.name) / "deb"
        stage.stage_deb(target)
        control = (target / "DEBIAN/control").read_text()
        for dependency in ("python3 (>= 3.10)", "python3-gi", "gir1.2-gtk-3.0", "librsvg2-common"):
            self.assertIn(dependency, control)
        for command in ("life-planner", "life-planner-cli"):
            launcher = target / "usr/bin" / command
            self.assertEqual(launcher.stat().st_mode & 0o777, 0o755)
            self.assertIn("exec /usr/bin/python3 -m life_planner", launcher.read_text())
        self.assertTrue((target / "usr/share/applications/io.github.Oleshchchuk.LifePlanner.desktop").is_file())


if __name__ == "__main__":
    unittest.main()
