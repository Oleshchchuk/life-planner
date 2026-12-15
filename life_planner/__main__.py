"""Desktop entry point; CLI stays independent of GTK."""

import argparse
import os
import sys
from pathlib import Path

from . import __version__


def main():
    parser = argparse.ArgumentParser(description="Life Planner — планировщик для Ubuntu")
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument("--data-dir", help="Отдельная папка данных (например, для проверки)")
    parser.add_argument("--hidden", action="store_true", help="Запустить в фоне без окна")
    parser.add_argument("--quit", action="store_true", help="Завершить работающий экземпляр")
    args = parser.parse_args()
    if args.data_dir:
        os.environ["LIFE_PLANNER_DATA_DIR"] = os.path.abspath(os.path.expanduser(args.data_dir))
    # XWayland supports desktop placement in GNOME; native Wayland is a fallback.
    if os.environ.get("DISPLAY"):
        os.environ.setdefault("GDK_BACKEND", "x11,wayland")
    try:
        from .app import PlannerApplication
    except (ImportError, ValueError) as error:
        print(f"Не удалось загрузить GTK: {error}\nУстановите python3-gi и gir1.2-gtk-3.0.", file=sys.stderr)
        return 1
    try:
        application = PlannerApplication()
    except OSError as error:
        print(str(error), file=sys.stderr)
        return 1
    result = application.run([sys.argv[0]] + (["--hidden"] if args.hidden else []) + (["--quit"] if args.quit else []))
    if application.restart_requested:
        os.environ.pop("LIFE_PLANNER_DATA_DIR", None)
        os.environ["PYTHONPATH"] = str(Path(__file__).resolve().parent.parent)
        os.execv(sys.executable, [sys.executable, "-m", "life_planner"])
    return result


if __name__ == "__main__":
    raise SystemExit(main())
