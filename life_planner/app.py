"""Application lifecycle, desktop placement and background reminders."""

from __future__ import annotations

from datetime import date
import hashlib
import logging
import os
from pathlib import Path
import sys

import gi
gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, Gio, GLib, Gtk

from . import APP_ID
from .integration import Autostart, ReminderRunner
from .store import Store, default_data_dir
from .paths import save_data_directory

LOG = logging.getLogger(__name__)


class PlannerApplication(Gtk.Application):
    def __init__(self):
        data_dir = str(default_data_dir().expanduser().resolve())
        app_id = APP_ID + ".data" + hashlib.sha256(data_dir.encode()).hexdigest()[:12]
        super().__init__(application_id=app_id, flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
        self.add_main_option("hidden", 0, GLib.OptionFlags.NONE, GLib.OptionArg.NONE, "Запустить без окна", None)
        self.add_main_option("quit", 0, GLib.OptionFlags.NONE, GLib.OptionArg.NONE, "Завершить приложение", None)
        self.window = None
        self.store = None
        self.reminders = None
        self.notification_proxy = None
        self.last_notification_error = None
        self._position = None
        self._last_backup_day = None
        self._timer = None
        self.restart_requested = False

    def do_startup(self):
        Gtk.Application.do_startup(self)
        self.hold()  # Closing the window must not stop reminders.
        self.store = Store()
        self.reminders = ReminderRunner(self.store, self.notify)
        self._timer = GLib.timeout_add_seconds(5, self._background_tick)
        for name, callback in (("show", self.show_window), ("quit", self.quit_app), ("minimize", self.minimize_window)):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", lambda _a, _p, cb=callback: cb())
            self.add_action(action)
        self.set_accels_for_action("app.minimize", ["<Primary>h"])
        self.set_accels_for_action("app.quit", ["<Primary>q"])
        self._background_tick()

    def do_command_line(self, command_line):
        options = command_line.get_options_dict()
        if options.contains("quit"):
            self.quit_app()
            return 0
        if not options.contains("hidden"):
            self.activate()
        return 0

    def do_activate(self):
        self.show_window()

    def _make_window(self):
        if self.window is not None:
            return
        from .ui import PlannerWindow
        self.window = PlannerWindow(self, self.store, self)
        self.window.set_icon_name(APP_ID)
        self.window.connect("configure-event", self._on_configure)
        self._position = self.store.get_setting("window_position", None)
        if self.desktop_mode_supported() and isinstance(self._position, list) and len(self._position) == 2:
            screen = self.window.get_screen()
            width, height = screen.get_width(), screen.get_height()
            x, y = self._position
            if isinstance(x, int) and isinstance(y, int):
                self.window.move(max(0, min(x, width - 320)), max(0, min(y, height - 160)))

    def show_window(self):
        self._make_window()
        self.window.show_all()
        self.window.restore_layer()
        self.window.present()

    def minimize_window(self):
        if self.window:
            self._save_position()
            self.window._minimize()

    def _on_configure(self, window, _event):
        if self.desktop_mode_supported() and not window.is_maximized():
            self._position = list(window.get_position())
        return False

    def _save_position(self):
        if self.store and self._position and self.desktop_mode_supported():
            self.store.set_setting("window_position", self._position)

    def quit_app(self):
        self._save_position()
        self.quit()

    def do_shutdown(self):
        if self._timer:
            GLib.source_remove(self._timer)
            self._timer = None
        self._save_position()
        if self.store:
            self.store.close()
        Gtk.Application.do_shutdown(self)

    def desktop_mode_supported(self):
        display = Gdk.Display.get_default()
        return display is not None and "X11" in type(display).__name__

    def _autostart(self):
        installed = Path("/usr/bin/life-planner")
        if installed.exists() and str(Path(__file__).resolve()).startswith("/usr/share/life-planner/"):
            command = [str(installed)]
        else:
            # A file entry point preserves the module search path without a shell.
            command = ["/usr/bin/python3", str(Path(__file__).resolve().parent.parent / "run.py")]
        data_dir = os.environ.get("LIFE_PLANNER_DATA_DIR")
        if data_dir:
            command += ["--data-dir", data_dir]
        # Show the selected widget on login, as requested; hidden remains optional CLI mode.
        return Autostart(command)

    def select_data_directory(self, directory):
        directory = Path(directory).expanduser().resolve()
        if directory == self.store.path.parent.resolve():
            return False
        # Opening through Store validates access and the existing database before
        # changing the persistent preference. Existing tasks are never overwritten.
        with Store(directory / "planner.sqlite3") as candidate:
            candidate.list_tasks(include_done=True)
            candidate.backup()
        self.store.backup()
        # Normalize an existing autostart entry to follow the shared preference.
        autostart = self._autostart()
        if autostart.enabled():
            if "--data-dir" in autostart.command:
                autostart.command = autostart.command[:autostart.command.index("--data-dir")]
            autostart.set_enabled(True)
        save_data_directory(directory)
        self.restart_requested = True
        return True

    def set_autostart(self, enabled):
        self._autostart().set_enabled(enabled)

    def autostart_enabled(self):
        return self._autostart().enabled()

    def _get_notification_proxy(self):
        if self.notification_proxy is None:
            self.notification_proxy = Gio.DBusProxy.new_for_bus_sync(
                Gio.BusType.SESSION, Gio.DBusProxyFlags.DO_NOT_AUTO_START, None,
                "org.freedesktop.Notifications", "/org/freedesktop/Notifications",
                "org.freedesktop.Notifications", None,
            )
            if not self.notification_proxy.get_name_owner():
                self.notification_proxy = None
                raise RuntimeError("Сервис уведомлений рабочего стола недоступен")
            self.notification_proxy.connect("g-signal", self._notification_action)
        return self.notification_proxy

    def _notification_action(self, _proxy, _sender, signal, parameters):
        if signal == "ActionInvoked":
            _notification_id, action = parameters.unpack()
            if action in ("default", "show"):
                self.show_window()

    def notify(self, title, body):
        try:
            proxy = self._get_notification_proxy()
            proxy.call_sync("Notify", GLib.Variant("(susssasa{sv}i)", (
                "Life Planner", 0, APP_ID, title, GLib.markup_escape_text(body),
                ["default", "Открыть"], {"desktop-entry": GLib.Variant("s", APP_ID)}, -1,
            )), Gio.DBusCallFlags.NONE, 2000, None)
            self.last_notification_error = None
            return True
        except Exception as error:
            self.last_notification_error = str(error)
            self.notification_proxy = None
            LOG.warning("Уведомление не отправлено: %s", error)
            return False

    def test_notification(self):
        if not self.notify("Life Planner на связи", "Напоминания работают и при скрытом окне."):
            raise RuntimeError(self.last_notification_error or "Не удалось отправить уведомление")

    def _background_tick(self):
        try:
            self.reminders.tick()
            today = date.today().isoformat()
            if self._last_backup_day != today:
                if self.store.get_setting("last_backup_day") != today:
                    self.store.backup()
                    self.store.set_setting("last_backup_day", today)
                self._last_backup_day = today
        except Exception:
            LOG.exception("Ошибка фонового обслуживания")
        return True
