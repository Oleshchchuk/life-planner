"""Local, transactional storage shared by the widget and command-line agent."""
from __future__ import annotations

from contextlib import closing, contextmanager
from datetime import date as Date, datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
from typing import Any
import uuid

from .paths import default_data_dir


class ValidationError(ValueError):
    """Invalid data supplied by the caller."""


class ConflictError(RuntimeError):
    """Another writer changed the object since it was read."""


class NotFoundError(KeyError):
    """The requested object does not exist."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _date(value: Any, nullable: bool = True) -> str | None:
    if value is None and nullable:
        return None
    if not isinstance(value, str):
        raise ValidationError("Дата должна иметь формат ГГГГ-ММ-ДД.")
    try:
        parsed = Date.fromisoformat(value)
    except ValueError as exc:
        raise ValidationError("Дата должна иметь формат ГГГГ-ММ-ДД.") from exc
    if parsed.isoformat() != value:
        raise ValidationError("Дата должна иметь формат ГГГГ-ММ-ДД.")
    return value


def _timestamp(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValidationError("Время напоминания должно быть ISO-датой с часовым поясом.")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise ValidationError("Некорректное время напоминания.") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValidationError("Укажите часовой пояс напоминания, например +03:00.")
    return parsed.isoformat(timespec="seconds")


class Store:
    """One connection per thread/process; SQLite serializes all write transactions."""

    EDITABLE = frozenset({"title", "due_date", "reminder_at", "project", "kind", "priority", "notes", "done"})

    def __init__(self, path: str | Path | None = None):
        self.path = Path(path).expanduser() if path is not None else default_data_dir() / "planner.sqlite3"
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.connection = sqlite3.connect(str(self.path), timeout=10, isolation_level=None)
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA busy_timeout=10000")
        self.connection.execute("PRAGMA journal_mode=WAL")
        self.connection.execute("PRAGMA foreign_keys=ON")
        self.connection.execute("PRAGMA synchronous=FULL")
        self.connection.executescript("""
            CREATE TABLE IF NOT EXISTS tasks (
                id TEXT PRIMARY KEY, title TEXT NOT NULL, due_date TEXT,
                reminder_at TEXT, project TEXT NOT NULL DEFAULT '',
                kind TEXT NOT NULL DEFAULT 'task', priority TEXT NOT NULL DEFAULT 'normal',
                notes TEXT NOT NULL DEFAULT '', done INTEGER NOT NULL DEFAULT 0,
                deleted INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL, completed_at TEXT, version INTEGER NOT NULL DEFAULT 1
            );
            CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS water (
                id INTEGER PRIMARY KEY, date TEXT NOT NULL, amount_ml INTEGER NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS reminder_claims (
                task_id TEXT NOT NULL REFERENCES tasks(id), reminder_at TEXT NOT NULL,
                claimed_at TEXT NOT NULL, PRIMARY KEY(task_id, reminder_at)
            );
            CREATE TABLE IF NOT EXISTS history (
                id INTEGER PRIMARY KEY, entity TEXT NOT NULL, entity_id TEXT NOT NULL,
                action TEXT NOT NULL, payload TEXT NOT NULL, created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS tasks_due ON tasks(due_date);
            CREATE INDEX IF NOT EXISTS water_date ON water(date);
            PRAGMA user_version=1;
        """)
        os.chmod(self.path, 0o600)

    def close(self) -> None:
        self.connection.close()

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, *args) -> None:
        self.close()

    @contextmanager
    def _write(self):
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.connection.execute("COMMIT")
        except BaseException:
            self.connection.execute("ROLLBACK")
            raise

    @staticmethod
    def _task(row: sqlite3.Row) -> dict:
        result = dict(row)
        result["done"] = bool(result["done"])
        result["deleted"] = bool(result["deleted"])
        return result

    def _history(self, entity: str, entity_id: str, action: str, payload: Any) -> None:
        self.connection.execute(
            "INSERT INTO history(entity,entity_id,action,payload,created_at) VALUES (?,?,?,?,?)",
            (entity, entity_id, action, json.dumps(payload, ensure_ascii=False), _now()),
        )

    @staticmethod
    def _validate(fields: dict) -> dict:
        fields = dict(fields)
        unknown = set(fields) - Store.EDITABLE
        if unknown:
            raise ValidationError("Неизвестные поля: " + ", ".join(sorted(unknown)))
        for key in ("title", "project", "notes"):
            if key in fields:
                if not isinstance(fields[key], str):
                    raise ValidationError(f"Поле {key} должно быть текстом.")
                fields[key] = fields[key].strip()
        if "title" in fields and not fields["title"]:
            raise ValidationError("Название задачи не может быть пустым.")
        if len(fields.get("title", "")) > 500:
            raise ValidationError("Название задачи не должно превышать 500 символов.")
        if "due_date" in fields:
            fields["due_date"] = _date(fields["due_date"])
        if "reminder_at" in fields:
            fields["reminder_at"] = _timestamp(fields["reminder_at"])
        if "kind" in fields and fields["kind"] not in ("task", "shopping"):
            raise ValidationError("Тип задачи: task или shopping.")
        if "priority" in fields and fields["priority"] not in ("low", "normal", "high"):
            raise ValidationError("Приоритет: low, normal или high.")
        if "done" in fields and not isinstance(fields["done"], bool):
            raise ValidationError("Статус done должен быть true или false.")
        return fields

    def add_task(self, title: str, due_date=None, reminder_at=None, project="", kind="task", priority="normal", notes="") -> dict:
        fields = self._validate(dict(title=title, due_date=due_date, reminder_at=reminder_at,
                                     project=project, kind=kind, priority=priority, notes=notes))
        task_id = uuid.uuid4().hex[:12]
        timestamp = _now()
        with self._write():
            self.connection.execute(
                "INSERT INTO tasks(id,title,due_date,reminder_at,project,kind,priority,notes,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (task_id, *(fields[key] for key in ("title", "due_date", "reminder_at", "project", "kind", "priority", "notes")), timestamp, timestamp),
            )
            task = self.get_task(task_id)
            self._history("task", task_id, "add", task)
        return task

    def get_task(self, task_id: str) -> dict:
        row = self.connection.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        if row is None:
            raise NotFoundError(f"Задача {task_id} не найдена.")
        return self._task(row)

    def list_tasks(self, include_done=False, include_deleted=False) -> list[dict]:
        conditions = []
        if not include_done:
            conditions.append("done=0")
        if not include_deleted:
            conditions.append("deleted=0")
        where = " WHERE " + " AND ".join(conditions) if conditions else ""
        rows = self.connection.execute("SELECT * FROM tasks" + where + " ORDER BY due_date IS NULL,due_date,CASE priority WHEN 'high' THEN 0 WHEN 'normal' THEN 1 ELSE 2 END,created_at,id").fetchall()
        return [self._task(row) for row in rows]

    def _check_edit(self, task_id, expected_version) -> dict:
        task = self.get_task(task_id)
        if task["deleted"]:
            raise ValidationError("Задача удалена.")
        if expected_version is not None:
            if type(expected_version) is not int or expected_version < 1:
                raise ValidationError("Ожидаемая версия должна быть положительным целым числом.")
            if task["version"] != expected_version:
                raise ConflictError("Задача уже изменена. Прочитайте актуальную версию и повторите действие.")
        return task

    def update_task(self, task_id, expected_version=None, **fields) -> dict:
        fields = self._validate(fields)
        with self._write():
            before = self._check_edit(task_id, expected_version)
            if not fields:
                return before
            if "done" in fields:
                fields["completed_at"] = (before["completed_at"] or _now()) if fields["done"] else None
            if "reminder_at" in fields and fields["reminder_at"] != before["reminder_at"]:
                self.connection.execute("DELETE FROM reminder_claims WHERE task_id=?", (task_id,))
            fields["updated_at"] = _now()
            fields["version"] = before["version"] + 1
            self.connection.execute("UPDATE tasks SET " + ",".join(f"{key}=?" for key in fields) + " WHERE id=?", (*fields.values(), task_id))
            task = self.get_task(task_id)
            self._history("task", task_id, "update", {"before": before, "after": task})
        return task

    def complete_task(self, task_id, done=True, expected_version=None) -> dict:
        return self.update_task(task_id, expected_version=expected_version, done=done)

    def delete_task(self, task_id, expected_version=None) -> dict:
        with self._write():
            before = self._check_edit(task_id, expected_version)
            self.connection.execute("UPDATE tasks SET deleted=1,version=version+1,updated_at=? WHERE id=?", (_now(), task_id))
            task = self.get_task(task_id)
            self._history("task", task_id, "delete", {"before": before, "after": task})
        return task

    def get_setting(self, key, default=None):
        row = self.connection.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def set_setting(self, key, value) -> None:
        if not isinstance(key, str) or not key.strip():
            raise ValidationError("Имя настройки не может быть пустым.")
        try:
            serialized = json.dumps(value, ensure_ascii=False, allow_nan=False)
        except (ValueError, TypeError) as exc:
            raise ValidationError("Значение настройки должно быть корректным JSON.") from exc
        with self._write():
            self.connection.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, serialized))
            self._history("setting", key, "set", value)

    def water_total(self, date=None) -> int:
        day = _date(date if date is not None else Date.today().isoformat(), nullable=False)
        return self.connection.execute("SELECT COALESCE(SUM(amount_ml),0) FROM water WHERE date=?", (day,)).fetchone()[0]

    def add_water(self, amount_ml, date=None) -> int:
        if type(amount_ml) is not int or amount_ml == 0 or abs(amount_ml) > 10000:
            raise ValidationError("Количество воды должно быть целым ненулевым числом от −10000 до 10000 мл.")
        day = _date(date if date is not None else Date.today().isoformat(), nullable=False)
        with self._write():
            total = self.water_total(day) + amount_ml
            if total < 0:
                raise ValidationError("Нельзя вычесть больше воды, чем записано за день.")
            self.connection.execute("INSERT INTO water(date,amount_ml,created_at) VALUES(?,?,?)", (day, amount_ml, _now()))
            self._history("water", day, "add", {"amount_ml": amount_ml, "total_ml": total})
        return total

    def stats(self) -> dict:
        today = Date.today().isoformat()
        row = self.connection.execute("SELECT SUM(CASE WHEN due_date=? THEN 1 ELSE 0 END),SUM(CASE WHEN due_date=? AND done=1 THEN 1 ELSE 0 END),SUM(done) FROM tasks WHERE deleted=0", (today, today)).fetchone()
        return {"today_total": row[0] or 0, "today_done": row[1] or 0, "total_done": row[2] or 0}

    def pending_reminders(self, now=None) -> list[dict]:
        if now is None:
            instant = datetime.now(timezone.utc)
        elif isinstance(now, datetime):
            if now.tzinfo is None:
                raise ValidationError("Время проверки должно содержать часовой пояс.")
            instant = now
        else:
            instant = datetime.fromisoformat(_timestamp(now))
        rows = self.connection.execute("SELECT t.* FROM tasks t WHERE done=0 AND deleted=0 AND reminder_at IS NOT NULL AND NOT EXISTS (SELECT 1 FROM reminder_claims r WHERE r.task_id=t.id AND r.reminder_at=t.reminder_at)").fetchall()
        return sorted((self._task(row) for row in rows if datetime.fromisoformat(row["reminder_at"]) <= instant), key=lambda task: datetime.fromisoformat(task["reminder_at"]))

    def mark_reminded(self, task_id, reminder_at) -> bool:
        reminder_at = _timestamp(reminder_at)
        with self._write():
            cursor = self.connection.execute("INSERT OR IGNORE INTO reminder_claims(task_id,reminder_at,claimed_at) SELECT id,reminder_at,? FROM tasks WHERE id=? AND reminder_at=? AND done=0 AND deleted=0", (_now(), task_id, reminder_at))
            claimed = cursor.rowcount == 1
        return claimed

    def backup(self) -> Path:
        directory = self.path.parent / "backups"
        directory.mkdir(exist_ok=True, mode=0o700)
        name = "planner-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ") + "-" + uuid.uuid4().hex[:6] + ".sqlite3"
        target = directory / name
        temporary = target.with_suffix(".tmp")
        try:
            with closing(sqlite3.connect(str(temporary))) as destination:
                self.connection.backup(destination)
                result = destination.execute("PRAGMA integrity_check").fetchone()[0]
                if result != "ok":
                    raise RuntimeError("Не удалось проверить резервную копию.")
            os.chmod(temporary, 0o600)
            temporary.replace(target)
        finally:
            temporary.unlink(missing_ok=True)
        # Only prune our own timestamped backups; keep the most recent 14 snapshots.
        for old in sorted(directory.glob("planner-????????T????????????Z-??????.sqlite3"), reverse=True)[14:]:
            old.unlink(missing_ok=True)
        return target
