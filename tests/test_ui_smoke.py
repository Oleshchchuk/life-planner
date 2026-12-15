"""Real GTK widget smoke checks, skipped when a display is unavailable.

Run on Ubuntu: /usr/bin/python3 -m unittest discover -s tests -p test_ui_smoke.py -v
For headless CI use xvfb-run -a before the same command. Test data is temporary.
"""
from datetime import date, datetime, timedelta
from pathlib import Path
import subprocess
import shutil
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

try:
    import gi
    gi.require_version('Gtk', '3.0')
    gi.require_version('Gdk', '3.0')
    from gi.repository import Gdk, GLib, Gtk
    DISPLAY_AVAILABLE = Gtk.init_check()[0]
except (ImportError, ValueError):
    DISPLAY_AVAILABLE = False

from life_planner.store import Store


class Services:
    def autostart_enabled(self):
        return False


@unittest.skipUnless(DISPLAY_AVAILABLE, 'GTK display unavailable; run on Ubuntu or via xvfb-run')
class UISmokeTests(unittest.TestCase):
    def setUp(self):
        from life_planner.ui import PlannerWindow
        self.directory = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.directory.name) / 'planner.sqlite3')
        self.services = Services()
        self.window = PlannerWindow(None, self.store, self.services)

    def tearDown(self):
        self.window.destroy()
        while Gtk.events_pending():
            Gtk.main_iteration_do(False)
        self.store.close()
        self.directory.cleanup()

    def add_with_editor(self, title):
        def fill_editor():
            from life_planner.ui import TaskDialog
            editor = next(w for w in Gtk.Window.list_toplevels() if isinstance(w, TaskDialog))
            editor.inputs['title'].set_text(title)
            editor.response(Gtk.ResponseType.OK)
            return GLib.SOURCE_REMOVE
        GLib.idle_add(fill_editor)
        self.window._new_task()

    def test_add_checkbox_edit_and_filters(self):
        self.add_with_editor('Проверить первую версию')
        task = self.store.list_tasks()[0]
        self.assertEqual(task['due_date'], date.today().isoformat())
        row = self.window.task_list.get_children()[0]
        check = next(child for child in row.get_children() if isinstance(child, Gtk.CheckButton))
        check.set_active(True)
        self.assertTrue(self.store.get_task(task['id'])['done'])
        self.window._select_view('done')
        self.assertIn('01', self.window.list_caption.get_text())
        self.window._select_view('week')
        self.add_with_editor('Задача недели')
        self.assertIn('01', self.window.list_caption.get_text())
        pending = self.store.list_tasks()[0]
        def fill_editor():
            from life_planner.ui import TaskDialog
            editor = next(w for w in Gtk.Window.list_toplevels() if isinstance(w, TaskDialog))
            editor.inputs['title'].set_text('Изменённая задача')
            editor.response(Gtk.ResponseType.OK)
            return GLib.SOURCE_REMOVE
        GLib.idle_add(fill_editor)
        self.window._edit_task(pending)
        self.assertEqual(self.store.get_task(pending['id'])['title'], 'Изменённая задача')

    def test_external_cli_refresh_preserves_dialog(self):
        from life_planner.ui import TaskDialog
        editor = TaskDialog(self.window)
        editor.inputs['title'].set_text('Черновик редактора')
        subprocess.run([sys.executable, '-m', 'life_planner.cli', '--data-dir', self.directory.name,
                        'add', 'Из внешнего агента', '--due', date.today().isoformat()],
                       check=True, capture_output=True, text=True)
        self.wait_for(lambda: '01' in self.window.list_caption.get_text())
        self.assertIn('01', self.window.list_caption.get_text())
        self.assertEqual(editor.inputs['title'].get_text(), 'Черновик редактора')
        editor.destroy()

    def test_modes_theme_water_and_reminder(self):
        reminder = (datetime.now().astimezone() + timedelta(hours=1)).isoformat()
        self.store.add_task('Ближайшее событие', reminder_at=reminder)
        self.window.refresh()
        self.window._set_mode('mini')
        self.window.show_all()
        self.assertFalse(self.window.main.get_visible())
        self.assertFalse(self.window.overview.get_visible())
        self.assertIn('Ближайшее событие', self.window.next_reminder.get_text())
        self.window._set_mode('full')
        self.assertTrue(self.window.main.get_visible())
        self.assertTrue(self.window.overview.get_visible())
        self.window._set_mode('medium')
        self.window._apply_theme('paper')
        self.window._water(250)
        self.assertEqual(self.store.water_total(), 250)
        self.assertIn('250', self.window.water_meter_label.get_text())
        self.window._water(-250)
        self.assertEqual(self.store.water_total(), 0)

    def wait_for(self, predicate, timeout=3):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            while Gtk.events_pending():
                Gtk.main_iteration_do(False)
            if predicate():
                return
            time.sleep(0.01)
        self.assertTrue(predicate(), 'Window manager did not reach the expected state')

    def assert_layer(self, above=False, below=False):
        if not shutil.which('xprop'):
            self.skipTest('xprop is required to verify window manager stacking')
        gi.require_version('GdkX11', '3.0')
        from gi.repository import GdkX11
        xid = str(GdkX11.X11Window.get_xid(self.window.get_window()))
        def matches():
            state = self.window.get_window().get_state()
            # GNOME publishes the real layer in EWMH, but this GTK build does
            # not reflect ABOVE/BELOW in Gdk.Window.get_state().
            actual = subprocess.run(['xprop', '-id', xid, '_NET_WM_STATE'],
                                    capture_output=True, text=True, check=True).stdout
            return (('_NET_WM_STATE_ABOVE' in actual) == above
                    and ('_NET_WM_STATE_BELOW' in actual) == below
                    and not state & (Gdk.WindowState.ICONIFIED | Gdk.WindowState.WITHDRAWN))
        try:
            self.wait_for(matches)
        except AssertionError:
            self.fail(f'Expected above={above}, below={below}; actual={self.window.get_window().get_state()}, mode={self.window.mode}, lowered={self.window._lowered}')
        self.assertTrue(self.window.get_mapped())
        self.assertFalse(self.window.get_skip_taskbar_hint())
        self.assertFalse(self.window.get_skip_pager_hint())

    def test_minimize_lower_restore_and_move(self):
        if 'X11' not in type(self.window.get_display()).__name__:
            self.skipTest('Stacking requires X11 / XWayland')
        self.window.present()
        self.wait_for(lambda: self.window.is_active())
        for mode in ('medium', 'full'):
            self.window._set_mode(mode)
            if mode == 'full':
                self.wait_for(self.window.is_maximized)
            self.assert_layer()
            self.window.minimize_button.clicked()
            self.wait_for(lambda: not self.window.is_maximized())
            self.assertEqual(self.window.mode, 'mini')
            self.assert_layer(above=True)
            self.window.minimize_button.clicked()
            self.assert_layer(below=True)
            # A data refresh must not accidentally raise the parked widget.
            self.window.refresh(force=True)
            self.assert_layer(below=True)
            self.window.mode_buttons['mini'].clicked()
            self.assert_layer(above=True)
        self.window.minimize_button.clicked()
        self.assert_layer(below=True)
        x, y = self.window.get_position()
        with patch.object(self.window, '_pointer_dragging', return_value=True):
            self.window.move(x + 30, y + 30)
            self.assert_layer(above=True)
        other = Gtk.Window(title='Life Planner focus test')
        try:
            other.show_all()
            other.present()
            self.wait_for(lambda: not self.window.is_active())
            self.window.minimize_button.clicked()
            self.assert_layer(below=True)
            self.window.present()  # Same focus transition as selection in Alt+Tab.
            self.wait_for(lambda: self.window.is_active())
            self.assert_layer(above=True)
        finally:
            other.destroy()

    def test_window_close_collapses_instead_of_destroying(self):
        self.window._set_mode('medium')
        event = Gdk.Event.new(Gdk.EventType.DELETE)
        self.assertTrue(self.window.emit('delete-event', event))
        self.assertEqual(self.window.mode, 'mini')
        self.assertTrue(self.window.get_visible())
        self.assertTrue(self.window.emit('delete-event', event))
        self.assertTrue(self.window._lowered)
        self.assertTrue(self.window.get_visible())

    def test_full_to_mini_stays_on_each_monitor(self):
        display = self.window.get_display()
        if 'X11' not in type(display).__name__:
            self.skipTest('Placement requires X11 / XWayland')
        for index in range(display.get_n_monitors()):
            monitor = display.get_monitor(index)
            area = monitor.get_workarea()
            self.window._set_mode('medium')
            self.wait_for(lambda: not self.window.is_maximized())
            self.window.move(area.x + 60, area.y + 60)
            self.wait_for(lambda: display.get_monitor_at_window(self.window.get_window()) == monitor)
            self.window._set_mode('full')
            self.wait_for(self.window.is_maximized)
            self.window.minimize_button.clicked()
            self.wait_for(lambda: not self.window.is_maximized() and self.window.get_size().width < 700)
            self.assertEqual(display.get_monitor_at_window(self.window.get_window()), monitor)
            self.assert_layer(above=True)

    def test_editor_validates_date_and_local_reminder(self):
        from life_planner.ui import TaskDialog
        editor = TaskDialog(self.window, {'due_date': date.today().isoformat()})
        self.assertEqual(editor.get_title(), 'Новая задача')
        editor.inputs['title'].set_text('Событие')
        editor.inputs['due_date'].set_text('2026-02-31')
        with self.assertRaises(ValueError):
            editor.values()
        editor.inputs['due_date'].set_text('2026-02-28')
        editor.inputs['reminder_at'].set_text('2026-02-28 18:30')
        self.assertIsNotNone(datetime.fromisoformat(editor.values()['reminder_at']).tzinfo)
        editor.destroy()
