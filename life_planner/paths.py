"""User-selected storage location shared by the GUI and CLI."""
import json
import os
from pathlib import Path
import tempfile


def storage_config_path():
    return Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config"))).expanduser() / "life-planner" / "storage.json"


def default_data_dir():
    override = os.environ.get("LIFE_PLANNER_DATA_DIR")
    if override:
        return Path(override).expanduser()
    config = storage_config_path()
    if config.exists():
        try:
            value = json.loads(config.read_text(encoding="utf-8"))["data_dir"]
            if not isinstance(value, str) or not Path(value).is_absolute():
                raise ValueError("Ожидался абсолютный путь")
            return Path(value)
        except (ValueError, KeyError, TypeError) as error:
            raise OSError(f"Не удалось прочитать папку данных из {config}: {error}") from error
    return Path(os.environ.get("XDG_DATA_HOME", str(Path.home() / ".local/share"))).expanduser() / "life-planner"


def save_data_directory(directory):
    directory = Path(directory).expanduser().resolve()
    config = storage_config_path()
    config.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temporary = tempfile.mkstemp(prefix=".storage-", dir=config.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump({"data_dir": str(directory)}, stream, ensure_ascii=False)
            stream.write("\n")
        os.replace(temporary, config)
    finally:
        Path(temporary).unlink(missing_ok=True)
    return directory
