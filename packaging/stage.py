#!/usr/bin/python3
"""Assemble a release from an explicit allowlist; never copy local user data."""
from __future__ import annotations

import argparse
from pathlib import Path
import shutil

ROOT = Path(__file__).resolve().parent.parent
VERSION = "0.1.2"
APP_ID = "io.github.Oleshchchuk.LifePlanner"


def write(path: Path, contents: str, mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(contents, encoding="utf-8")
    path.chmod(mode)


def copy_file(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, target)
    target.chmod(0o644)


def copy_app(destination: Path) -> None:
    source = ROOT / "life_planner"
    for name in ("__init__.py", "__main__.py", "cli.py"):
        if not (source / name).is_file():
            raise SystemExit(f"Missing application entry point: {source / name}")
    allowed_assets = {".css", ".json", ".svg", ".png", ".ttf", ".otf"}
    for path in sorted(source.rglob("*")):
        relative = path.relative_to(source)
        if path.is_symlink():
            raise SystemExit(f"Symlinks are not allowed in application payload: {path}")
        if not path.is_file() or "__pycache__" in relative.parts:
            continue
        if path.suffix == ".py" or (
            relative.parts[0] == "themes" and path.suffix in allowed_assets
        ):
            copy_file(path, destination / relative)


def stage_deb(destination: Path) -> None:
    copy_app(destination / "usr/share/life-planner/life_planner")
    for executable, module in (("life-planner", "life_planner"), ("life-planner-cli", "life_planner.cli")):
        write(destination / "usr/bin" / executable,
              '#!/bin/sh\nexport PYTHONDONTWRITEBYTECODE=1\n'
              'export PYTHONPATH=/usr/share/life-planner\n'
              f'exec /usr/bin/python3 -m {module} "$@"\n', 0o755)
    copy_file(ROOT / "packaging/life-planner.desktop", destination / f"usr/share/applications/{APP_ID}.desktop")
    copy_file(ROOT / f"packaging/{APP_ID}.svg", destination / f"usr/share/icons/hicolor/scalable/apps/{APP_ID}.svg")
    copy_file(ROOT / "README.md", destination / "usr/share/doc/life-planner/README.md")
    copy_file(ROOT / "packaging/README-INSTALL.txt", destination / "usr/share/doc/life-planner/README-INSTALL.txt")
    size = sum(path.stat().st_size for path in (destination / "usr").rglob("*") if path.is_file())
    write(destination / "DEBIAN/control", f"""Package: life-planner
Version: {VERSION}
Section: utils
Priority: optional
Architecture: all
Maintainer: Oleshchchuk <Oleshchchuk@users.noreply.github.com>
Installed-Size: {(size + 1023) // 1024}
Depends: python3 (>= 3.10), python3-gi, gir1.2-gtk-3.0, librsvg2-common
Homepage: https://github.com/Oleshchchuk/life-planner
Description: Local Ubuntu desktop planner with replaceable themes
 Tasks, projects, shopping lists, reminders and a water tracker.
 Local storage and a command-line interface support updates by an agent.
""")


def stage_portable(destination: Path) -> None:
    copy_app(destination / "life_planner")
    copy_file(ROOT / "run.py", destination / "run.py")
    for filename, module in (("run.sh", "life_planner"), ("cli.sh", "life_planner.cli")):
        write(destination / filename,
              '#!/bin/sh\nset -eu\n'
              'app_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)\n'
              'export PYTHONDONTWRITEBYTECODE=1\n'
              'export PYTHONPATH="$app_dir"\n'
              f'exec /usr/bin/python3 -m {module} "$@"\n', 0o755)
    copy_file(ROOT / "README.md", destination / "README.md")
    copy_file(ROOT / "packaging/README-INSTALL.txt", destination / "README-INSTALL.txt")
    copy_file(ROOT / f"packaging/{APP_ID}.svg", destination / f"{APP_ID}.svg")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("format", choices=("deb", "portable"))
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    (stage_deb if args.format == "deb" else stage_portable)(args.destination)
