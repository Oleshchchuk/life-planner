#!/usr/bin/env python3
"""Add clearly marked examples through the public CLI, preserving existing tasks."""
import argparse
from datetime import date, timedelta
import json
from pathlib import Path
import subprocess
import sys


def main():
    parser = argparse.ArgumentParser(description="Добавить тестовые задачи Life Planner")
    parser.add_argument("--data-dir", type=Path)
    args = parser.parse_args()
    root = Path(__file__).resolve().parent.parent
    command = [sys.executable, "-m", "life_planner.cli"]
    if args.data_dir:
        command += ["--data-dir", str(args.data_dir.expanduser().resolve())]

    def cli(*arguments):
        result = subprocess.run(command + list(arguments), cwd=root, capture_output=True, text=True)
        if result.returncode:
            raise RuntimeError(result.stderr.strip())
        return json.loads(result.stdout)

    marker = "life-planner-demo-v1:"
    existing = cli("list", "--all", "--deleted")
    known = {task["notes"] for task in existing}
    today = date.today()
    examples = [
        ("modes", "Попробовать Mini, Medium и Full", 0, "Тест · Планировщик", "task", "high", False),
        ("theme", "Переключить тему оформления", 0, "Тест · Планировщик", "task", "normal", False),
        ("walk", "Прогуляться 20 минут", 0, "Тест · Личное", "task", "normal", False),
        ("coffee", "Купить кофе", 0, "Тест · Дом", "shopping", "normal", False),
        ("fruit", "Купить яблоки и бананы", 1, "Тест · Дом", "shopping", "normal", False),
        ("desk", "Разобрать рабочий стол", 1, "Тест · Дом", "task", "low", False),
        ("plan", "Наметить три главных дела", 1, "Тест · Личное", "task", "high", False),
        ("feedback", "Записать впечатления от планировщика", 3, "Тест · Планировщик", "task", "normal", False),
        ("ideas", "Собрать идеи для новой темы", None, "Тест · Планировщик", "task", "low", False),
        ("complete", "Проверить раздел выполненных", 0, "Тест · Планировщик", "task", "normal", True),
    ]
    pending = [entry for entry in examples if marker + entry[0] not in known]
    if pending:
        cli("backup")
    for key, title, offset, project, kind, priority, done in pending:
        flags = ["add", "[Тест] " + title, "--project", project, "--kind", kind,
                 "--priority", priority, "--notes", marker + key]
        if offset is not None:
            flags += ["--due", (today + timedelta(days=offset)).isoformat()]
        task = cli(*flags)
        if done:
            cli("done", task["id"], "--expected-version", str(task["version"]))
    print(f"Добавлено тестовых задач: {len(pending)}. Открой «Сегодня», «Завтра», «Покупки» и «Готово».")


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, OSError) as error:
        print(str(error), file=sys.stderr)
        raise SystemExit(1)
