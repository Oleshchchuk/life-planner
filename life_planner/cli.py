"""Agent-friendly command line. All successful commands emit JSON to stdout."""
from __future__ import annotations

import argparse
from datetime import date, timedelta
import json
from pathlib import Path
import sqlite3
import sys

from .store import ConflictError, NotFoundError, Store, ValidationError


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(
        prog="life-planner-cli",
        description="Локальные дела Life Planner. Результат команд — JSON.",
        epilog='Примеры: add "Купить хлеб" --kind shopping; list --period today; done ID --expected-version 1; water add 250; settings set water_goal_ml 2000',
    )
    result.add_argument("--data-dir", type=Path, help="Каталог данных (по умолчанию XDG_DATA_HOME/life-planner)")
    commands = result.add_subparsers(dest="command", required=True)
    add = commands.add_parser("add", help="Добавить задачу")
    add.add_argument("title")
    add.add_argument("--due", dest="due_date", help="Дата ГГГГ-ММ-ДД")
    add.add_argument("--reminder", dest="reminder_at", help="ISO-время с часовым поясом, например 2026-11-24T18:00:00+03:00")
    add.add_argument("--project", default="")
    add.add_argument("--kind", choices=("task", "shopping"), default="task")
    add.add_argument("--priority", choices=("low", "normal", "high"), default="normal")
    add.add_argument("--notes", default="")
    listing = commands.add_parser("list", help="Прочитать актуальные задачи и их версии")
    listing.add_argument("--all", action="store_true", help="Включить выполненные задачи")
    listing.add_argument("--deleted", action="store_true", help="Включить удалённые задачи")
    listing.add_argument("--period", choices=("all", "today", "tomorrow", "week"), default="all")
    listing.add_argument("--project")
    listing.add_argument("--kind", choices=("task", "shopping"))
    update = commands.add_parser("update", help="Изменить поля задачи")
    update.add_argument("id")
    update.add_argument("--expected-version", type=int, help="Версия из list; защита от перезаписи чужих изменений")
    for flag, field, help_text in (
        ("title", "title", "Название"), ("due", "due_date", "Дата; пустая строка удаляет дату"),
        ("reminder", "reminder_at", "ISO-время; пустая строка удаляет напоминание"),
        ("project", "project", "Проект"), ("notes", "notes", "Заметки"),
    ):
        update.add_argument("--" + flag, dest=field, default=argparse.SUPPRESS, help=help_text)
    update.add_argument("--kind", choices=("task", "shopping"), default=argparse.SUPPRESS)
    update.add_argument("--priority", choices=("low", "normal", "high"), default=argparse.SUPPRESS)
    for name, description in (("done", "Отметить выполненной"), ("reopen", "Вернуть в работу"), ("delete", "Мягко удалить задачу")):
        action = commands.add_parser(name, help=description)
        action.add_argument("id")
        action.add_argument("--expected-version", type=int)
    water = commands.add_parser("water", help="Счётчик воды в миллилитрах")
    water_commands = water.add_subparsers(dest="action", required=True)
    for name in ("add", "total"):
        action = water_commands.add_parser(name)
        if name == "add":
            action.add_argument("amount_ml", type=int, help="Для отмены используйте отрицательное число")
        action.add_argument("--date", help="Дата ГГГГ-ММ-ДД, по умолчанию сегодня")
    settings = commands.add_parser("settings", help="Прочитать или изменить настройку")
    settings_commands = settings.add_subparsers(dest="action", required=True)
    for name in ("get", "set"):
        action = settings_commands.add_parser(name)
        action.add_argument("key")
        if name == "set":
            action.add_argument("value", help='JSON-значение, например 2000, true или \'"retro"\'')
    commands.add_parser("stats", help="Счётчики выполнения")
    commands.add_parser("export", help="Экспорт задач, воды и настроек в JSON (включает удалённые)")
    commands.add_parser("backup", help="Создать согласованную резервную копию SQLite")
    return result


def execute(store: Store, arguments: argparse.Namespace):
    values = vars(arguments).copy()
    command = values.pop("command")
    values.pop("data_dir")
    if command == "add":
        return store.add_task(**values)
    if command == "list":
        tasks = store.list_tasks(include_done=arguments.all, include_deleted=arguments.deleted)
        today = date.today()
        for field in ("project", "kind"):
            if values[field] is not None:
                tasks = [task for task in tasks if task[field] == values[field]]
        if arguments.period != "all":
            start = today + timedelta(days=1) if arguments.period == "tomorrow" else today
            end = today + timedelta(days=6) if arguments.period == "week" else start
            tasks = [task for task in tasks if task["due_date"] and start.isoformat() <= task["due_date"] <= end.isoformat()]
        return tasks
    if command == "update":
        task_id = values.pop("id")
        for field in ("due_date", "reminder_at"):
            if values.get(field) == "":
                values[field] = None
        if set(values) == {"expected_version"}:
            raise ValidationError("Укажите хотя бы одно поле для изменения.")
        return store.update_task(task_id, **values)
    if command in ("done", "reopen"):
        return store.complete_task(values["id"], done=command == "done", expected_version=values["expected_version"])
    if command == "delete":
        return store.delete_task(values["id"], expected_version=values["expected_version"])
    if command == "water":
        total = store.add_water(arguments.amount_ml, arguments.date) if arguments.action == "add" else store.water_total(arguments.date)
        return {"date": arguments.date or date.today().isoformat(), "total_ml": total}
    if command == "settings":
        if arguments.action == "set":
            try:
                value = json.loads(arguments.value)
            except json.JSONDecodeError as exc:
                raise ValidationError("Значение настройки должно быть корректным JSON.") from exc
            store.set_setting(arguments.key, value)
        return {"key": arguments.key, "value": store.get_setting(arguments.key)}
    if command == "stats":
        return store.stats()
    if command == "backup":
        return {"path": str(store.backup())}
    if command == "export":
        # Read a consistent snapshot even while another process is editing tasks.
        store.connection.execute("BEGIN")
        try:
            result = {
                "schema_version": 1,
                "tasks": store.list_tasks(include_done=True, include_deleted=True),
                "water": [dict(row) for row in store.connection.execute("SELECT date,SUM(amount_ml) AS total_ml FROM water GROUP BY date ORDER BY date")],
                "settings": {row["key"]: json.loads(row["value"]) for row in store.connection.execute("SELECT * FROM settings ORDER BY key")},
            }
        finally:
            store.connection.execute("ROLLBACK")
        return result
    raise ValidationError("Неизвестная команда.")


def main(argv=None) -> int:
    arguments = parser().parse_args(argv)
    try:
        path = arguments.data_dir / "planner.sqlite3" if arguments.data_dir is not None else None
        with Store(path) as store:
            result = execute(store, arguments)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (ValidationError, ConflictError, NotFoundError, sqlite3.Error, OSError) as exc:
        message = exc.args[0] if isinstance(exc, NotFoundError) else str(exc)
        print(f"Ошибка: {message}", file=sys.stderr)
        return 3 if isinstance(exc, ConflictError) else 1


if __name__ == "__main__":
    sys.exit(main())
