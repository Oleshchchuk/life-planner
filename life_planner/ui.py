"""Native GTK interface. The storage and desktop integrations are injected."""
from datetime import date, datetime, timedelta
from pathlib import Path
import json

import gi
gi.require_version('Gtk', '3.0')
gi.require_version('Gdk', '3.0')
from gi.repository import Gtk, Gdk, GLib, Pango

from . import APP_ID, __version__


def style(widget, *names):
    for name in names:
        widget.get_style_context().add_class(name)
    return widget


def label(text='', css=None, xalign=0):
    result = Gtk.Label(label=text, xalign=xalign)
    if css:
        style(result, css)
    return result


def button(text, callback=None, css=None, tooltip=None):
    result = Gtk.Button(label=text)
    if callback:
        result.connect('clicked', callback)
    if css:
        style(result, css)
    if tooltip:
        result.set_tooltip_text(tooltip)
    return result


def box(vertical=True, spacing=8, css=None):
    result = Gtk.Box(orientation=Gtk.Orientation.VERTICAL if vertical else Gtk.Orientation.HORIZONTAL,
                     spacing=spacing)
    if css:
        style(result, css)
    return result


class TaskDialog(Gtk.Dialog):
    """Editor intentionally independent of the live list refresh."""
    def __init__(self, parent, task=None):
        super().__init__(title='Изменить задачу' if task and task.get('id') else 'Новая задача',
                         transient_for=parent, modal=True)
        self.set_default_size(470, 590)
        self.add_button('Отмена', Gtk.ResponseType.CANCEL)
        save = self.add_button('Сохранить', Gtk.ResponseType.OK)
        style(save, 'accent')
        self.set_default_response(Gtk.ResponseType.OK)
        self.task = task or {}
        content = self.get_content_area()
        content.set_spacing(12)
        content.set_border_width(20)
        self.inputs = {}
        for key, caption, placeholder in [
            ('title', 'Задача', 'Что нужно сделать?'),
            ('due_date', 'Дата · необязательно', 'ГГГГ-ММ-ДД'),
            ('reminder_at', 'Напоминание · местное время', 'ГГГГ-ММ-ДД ЧЧ:ММ'),
            ('project', 'Проект · необязательно', 'Например, дом или работа')]:
            content.pack_start(label(caption, 'field-label'), False, False, 0)
            entry = Gtk.Entry()
            entry.set_placeholder_text(placeholder)
            entry.set_text(str(self.task.get(key) or '').replace('T', ' ') if key == 'reminder_at'
                           else str(self.task.get(key) or ''))
            if key == 'reminder_at' and self.task.get(key):
                try:
                    entry.set_text(datetime.fromisoformat(self.task[key]).astimezone().strftime('%Y-%m-%d %H:%M'))
                except ValueError:
                    pass
            entry.set_activates_default(key == 'title')
            content.pack_start(entry, False, False, 0)
            self.inputs[key] = entry
        row = box(False, 16)
        for key, caption, values in [
            ('priority', 'Приоритет', [('low', 'Низкий'), ('normal', 'Обычный'), ('high', 'Высокий')]),
            ('kind', 'Тип', [('task', 'Задача'), ('shopping', 'Покупка')])]:
            group = box()
            group.pack_start(label(caption, 'field-label'), False, False, 0)
            combo = Gtk.ComboBoxText()
            for value, name in values:
                combo.append(value, name)
            combo.set_active_id(self.task.get(key, 'normal' if key == 'priority' else 'task'))
            self.inputs[key] = combo
            group.pack_start(combo, False, False, 0)
            row.pack_start(group, True, True, 0)
        content.pack_start(row, False, False, 0)
        content.pack_start(label('Заметки', 'field-label'), False, False, 0)
        self.notes = Gtk.TextView()
        self.notes.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.notes.get_buffer().set_text(self.task.get('notes', ''))
        scroll = Gtk.ScrolledWindow()
        scroll.set_min_content_height(80)
        scroll.add(self.notes)
        content.pack_start(scroll, True, True, 0)
        self.error = label('', 'error')
        self.error.set_line_wrap(True)
        content.pack_start(self.error, False, False, 0)
        self.show_all()
        self.inputs['title'].grab_focus()

    def values(self):
        result = {key: field.get_text().strip() for key, field in self.inputs.items()
                  if isinstance(field, Gtk.Entry)}
        if not result['title']:
            raise ValueError('Введите название задачи.')
        if result['due_date']:
            try:
                parsed_date = date.fromisoformat(result['due_date'])
                if parsed_date.isoformat() != result['due_date']:
                    raise ValueError()
            except ValueError:
                raise ValueError('Дата должна быть в формате ГГГГ-ММ-ДД, например 2026-11-24.')
        else:
            result['due_date'] = None
        if result['reminder_at']:
            try:
                parsed = datetime.fromisoformat(result['reminder_at'])
                if ' ' not in result['reminder_at'] and 'T' not in result['reminder_at']:
                    raise ValueError()
                if parsed.tzinfo is None:
                    parsed = parsed.astimezone()
                result['reminder_at'] = parsed.isoformat()
            except ValueError:
                raise ValueError('Напоминание: укажите дату и время, например 2026-11-24 18:30.')
        else:
            result['reminder_at'] = None
        result['priority'] = self.inputs['priority'].get_active_id()
        result['kind'] = self.inputs['kind'].get_active_id()
        buf = self.notes.get_buffer()
        result['notes'] = buf.get_text(buf.get_start_iter(), buf.get_end_iter(), True).strip()
        return result


class PlannerWindow(Gtk.ApplicationWindow):
    VIEWS = [('today', 'Сегодня'), ('tomorrow', 'Завтра'), ('week', 'Неделя'),
             ('all', 'Все'), ('shopping', 'Покупки'), ('done', 'Готово')]

    def __init__(self, application, store, services):
        super().__init__(application=application, title='Life Planner')
        self.store, self.services = store, services
        self.view = 'today'
        self.mode = self.store.get_setting('window_mode', 'medium')
        if self.mode not in ('mini', 'medium', 'full'):
            self.mode = 'medium'
        self.theme = self.store.get_setting('theme', 'midnight')
        self._signature = None
        self._refreshing = False
        self._lowered = False
        self._last_position = None
        self._compact_geometry = None
        self.set_wmclass(APP_ID, APP_ID)
        self.set_icon_name('view-calendar-tasks')
        self.connect('delete-event', self._minimize)
        self.connect('configure-event', self._configured)
        self.connect('focus-in-event', self._focused)
        self.connect('window-state-event', self._window_state)
        self.connect('key-press-event', self._key)
        self.connect('destroy', self._destroyed)
        self.header = Gtk.HeaderBar()
        self.header.set_show_close_button(False)
        style(self.header, 'planner-header', 'mode-bar')
        self.minimize_button = button('−', self._minimize)
        self.header.pack_end(self.minimize_button)
        self.header.pack_end(button('⚙', self._settings, tooltip='Настройки'))
        self.set_titlebar(self.header)
        self.root = box(spacing=0, css='app-root')
        self.add(self.root)
        self.notice = Gtk.InfoBar()
        self.notice.set_show_close_button(True)
        self.notice.set_message_type(Gtk.MessageType.ERROR)
        self.notice_text = label()
        self.notice_text.set_line_wrap(True)
        self.notice.get_content_area().add(self.notice_text)
        self.notice.connect('response', lambda *_: self.notice.hide())
        self.notice.set_no_show_all(True)
        self.root.pack_start(self.notice, False, False, 0)
        self.mode_buttons = {}
        for mode, caption in [('mini', 'MINI'), ('medium', 'MEDIUM'), ('full', 'FULL')]:
            item = button(caption, lambda _, value=mode: self._set_mode(value), 'mode-button')
            self.mode_buttons[mode] = item
            self.header.pack_start(item)
        self.local_status = label('●  LOCAL', 'local-status', 1)
        self.header.set_custom_title(self.local_status)
        self.body = box(spacing=16, css='main-content')
        self.root.pack_start(self.body, True, True, 0)
        self.overview = box(spacing=4)
        self.day_label = label('', 'eyebrow')
        self.overview.pack_start(self.day_label, False, False, 0)
        headline = box(False)
        self.headline = label('Твой день', 'headline')
        headline.pack_start(self.headline, True, True, 0)
        headline.pack_end(button('+', self._new_task, 'accent', 'Добавить задачу · Ctrl+N'), False, False, 0)
        self.overview.pack_start(headline, False, False, 0)
        self.subheading = label('', 'muted')
        self.overview.pack_start(self.subheading, False, False, 0)
        self.body.pack_start(self.overview, False, False, 0)
        self.meters = box(False, 12)
        task_card = box(spacing=7, css='meter-card')
        task_card.pack_start(label('ЗАДАЧИ / СЕГОДНЯ', 'eyebrow'), False, False, 0)
        self.task_meter_label = label('0 / 0', 'metric')
        task_card.pack_start(self.task_meter_label, False, False, 0)
        self.task_progress = Gtk.ProgressBar()
        style(self.task_progress, 'tasks-progress')
        task_card.pack_start(self.task_progress, False, False, 0)
        self.meters.pack_start(task_card, True, True, 0)
        water_card = box(spacing=7, css='meter-card')
        water_card.pack_start(label('ВОДА / СЕГОДНЯ', 'eyebrow'), False, False, 0)
        self.water_meter_label = label('0 / 2000 мл', 'metric-water')
        water_card.pack_start(self.water_meter_label, False, False, 0)
        self.water_progress = Gtk.ProgressBar()
        style(self.water_progress, 'water-progress')
        water_card.pack_start(self.water_progress, False, False, 0)
        self.meters.pack_start(water_card, True, True, 0)
        self.body.pack_start(self.meters, False, False, 0)
        water_actions = box(False, 6)
        water_actions.pack_start(label('Вода', 'muted'), True, True, 0)
        for amount, caption in [(250, '+250 мл'), (500, '+500'), (-250, '−250')]:
            water_actions.pack_start(button(caption, lambda _, delta=amount: self._water(delta),
                                           'small-button', f'{"Добавить" if amount > 0 else "Убрать"} {abs(amount)} мл'), False, False, 0)
        self.body.pack_start(water_actions, False, False, 0)
        self.main = box(spacing=12)
        self.body.pack_start(self.main, True, True, 0)
        navigation = Gtk.FlowBox()
        navigation.set_selection_mode(Gtk.SelectionMode.NONE)
        navigation.set_max_children_per_line(6)
        navigation.set_min_children_per_line(3)
        navigation.set_row_spacing(4)
        navigation.set_column_spacing(4)
        navigation.set_homogeneous(True)
        self.view_buttons = {}
        for value, caption in self.VIEWS:
            item = button(caption, lambda _, selected=value: self._select_view(selected), 'view-button')
            self.view_buttons[value] = item
            navigation.add(item)
        self.main.pack_start(navigation, False, False, 0)
        filter_row = box(False)
        self.list_caption = label('СПИСОК ЗАДАЧ', 'eyebrow')
        filter_row.pack_start(self.list_caption, True, True, 0)
        self.projects = Gtk.ComboBoxText()
        self.projects.append('', 'Все проекты')
        self.projects.set_active(0)
        self.projects.connect('changed', self._project_changed)
        self.projects.set_tooltip_text('Фильтр по проекту')
        filter_row.pack_end(self.projects, False, False, 0)
        self.main.pack_start(filter_row, False, False, 0)
        self.scroll = Gtk.ScrolledWindow()
        self.scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.scroll.set_min_content_height(100)
        self.task_list = box(spacing=7)
        self.scroll.add(self.task_list)
        self.main.pack_start(self.scroll, True, True, 0)
        footer = box(False)
        self.summary = label('', 'muted-small')
        footer.pack_start(self.summary, True, True, 0)
        footer.pack_end(label(f'v{__version__}  /  YOUR PACE', 'brand-footer', 1), False, False, 0)
        self.main.pack_start(footer, False, False, 0)
        self.next_reminder = label('', 'muted-small')
        self.next_reminder.set_line_wrap(True)
        self.body.pack_start(self.next_reminder, False, False, 0)
        self._apply_theme(self.theme)
        self.show_all()
        for conditional in (self.main, self.overview):
            conditional.set_no_show_all(True)
        self._set_mode(self.mode, save=False)
        self._timer = GLib.timeout_add_seconds(1, self._poll)
        self.refresh()

    def _destroyed(self, *_):
        if getattr(self, '_timer', None):
            GLib.source_remove(self._timer)
            self._timer = None

    def _minimize(self, *_):
        if self.mode != 'mini':
            self._set_mode('mini')
        else:
            self._lowered = True
            self._apply_layer()
            if self.get_window():
                self.get_window().lower()
        return True

    def _apply_layer(self):
        # A normal, mapped window remains available in Alt+Tab.
        self.set_skip_taskbar_hint(False)
        self.set_skip_pager_hint(False)
        self.unstick()
        self.set_keep_above(False)
        self.set_keep_below(False)
        if self.mode == 'mini':
            if self._lowered:
                self.set_keep_below(True)
            else:
                self.set_keep_above(True)

    def restore_layer(self):
        self._lowered = False
        self._apply_layer()

    def _focused(self, *_):
        if self._lowered:
            self.restore_layer()
        return False

    def _configured(self, *_):
        position = tuple(self.get_position())
        # Resize/unmaximize also generates position changes. Only a user drag
        # should lift a parked widget; a delayed layout event must not do so.
        if (self._lowered and self._last_position is not None
                and position != self._last_position and self._pointer_dragging()):
            self.restore_layer()
        self._last_position = position
        return False

    def _pointer_dragging(self):
        seat = self.get_display().get_default_seat()
        pointer = seat.get_pointer() if seat else None
        if pointer and self.get_window():
            return bool(self.get_window().get_device_position(pointer).mask & Gdk.ModifierType.BUTTON1_MASK)
        return False

    def _window_state(self, _, event):
        if event.changed_mask & Gdk.WindowState.MAXIMIZED and not event.new_window_state & Gdk.WindowState.MAXIMIZED:
            self._finish_compact_geometry()
        return False

    def _finish_compact_geometry(self):
        if self._compact_geometry and self.mode != 'full':
            x, y, width, height = self._compact_geometry
            self._compact_geometry = None
            self.resize(width, height)
            self.move(x, y)

    def _key(self, _, event):
        if event.state & Gdk.ModifierType.CONTROL_MASK and Gdk.keyval_name(event.keyval).lower() == 'n':
            self._new_task()
            return True
        return False

    def _apply_theme(self, theme):
        self.theme = theme if theme in ('midnight', 'paper') else 'midnight'
        provider = Gtk.CssProvider()
        provider.load_from_path(str(Path(__file__).parent / 'themes' / f'{self.theme}.css'))
        screen = self.get_screen()
        if getattr(self, '_css', None):
            Gtk.StyleContext.remove_provider_for_screen(screen, self._css)
        Gtk.StyleContext.add_provider_for_screen(screen, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        self._css = provider

    def _set_mode(self, mode, save=True):
        sizes = {'mini': (390, 240), 'medium': (460, 680), 'full': (980, 780)}
        was_maximized = self.is_maximized()
        if mode != 'full':
            width, height = sizes[mode]
            x, y = self.get_position()
            display = self.get_display()
            if self.get_window() and 'X11' in type(display).__name__:
                area = display.get_monitor_at_window(self.get_window()).get_workarea()
                # Unmaximizing must not restore Mini onto a different monitor.
                x = max(area.x, min(x, area.x + area.width - width))
                y = max(area.y, min(y, area.y + area.height - height))
                self._compact_geometry = (x, y, width, height)
        self.mode = mode
        for value, widget in self.mode_buttons.items():
            context = widget.get_style_context()
            (context.add_class if value == mode else context.remove_class)('selected')
        mini = mode == 'mini'
        self.main.set_visible(not mini)
        self.overview.set_visible(not mini)
        self.minimize_button.set_tooltip_text('Опустить под другие окна' if mini else 'Свернуть в Mini поверх окон')
        self.restore_layer()
        if mode == 'full':
            self._compact_geometry = None
            self.maximize()
        else:
            self.unmaximize()
            self.resize(*sizes[mode])
            if not was_maximized:
                self._finish_compact_geometry()
        if save:
            self._safe(lambda: self.store.set_setting('window_mode', mode))

    def _select_view(self, selected):
        self.view = selected
        self.refresh(force=True)

    def _project_changed(self, *_):
        if not self._refreshing:
            self.refresh(force=True)

    def _error(self, message):
        self.notice_text.set_text(str(message))
        self.notice.set_no_show_all(False)
        self.notice.show_all()
        self.notice.set_no_show_all(True)

    def _safe(self, operation):
        try:
            result = operation()
            self.refresh(force=True)
            return result
        except Exception as exc:
            self._error(str(exc))
            return None

    def _water(self, amount):
        self._safe(lambda: self.store.add_water(amount))

    def _new_task(self, *_):
        initial = {}
        if self.view in ('today', 'tomorrow', 'week'):
            initial['due_date'] = (date.today() + timedelta(days=int(self.view == 'tomorrow'))).isoformat()
        initial['project'] = self.projects.get_active_id() or ''
        initial['kind'] = 'shopping' if self.view == 'shopping' else 'task'
        self._edit_task(initial, new=True)

    def _edit_task(self, task, new=False):
        dialog = TaskDialog(self, task)
        while dialog.run() == Gtk.ResponseType.OK:
            try:
                values = dialog.values()
                if new:
                    self.store.add_task(**values)
                else:
                    self.store.update_task(task['id'], expected_version=task['version'], **values)
                break
            except Exception as exc:
                dialog.error.set_text(str(exc))
        dialog.destroy()
        self.refresh(force=True)

    def _delete_task(self, task):
        dialog = Gtk.MessageDialog(transient_for=self, modal=True, message_type=Gtk.MessageType.QUESTION,
                                   buttons=Gtk.ButtonsType.CANCEL, text='Удалить задачу?')
        dialog.format_secondary_text(task['title'])
        dialog.add_button('Удалить', Gtk.ResponseType.OK)
        response = dialog.run()
        dialog.destroy()
        if response == Gtk.ResponseType.OK:
            self._safe(lambda: self.store.delete_task(task['id'], expected_version=task['version']))

    def _toggle_task(self, check, task):
        try:
            self.store.complete_task(task['id'], done=check.get_active(), expected_version=task['version'])
        except Exception as exc:
            self._error(str(exc))
        self.refresh(force=True)

    def _task_row(self, task, today):
        row = box(False, 10, 'task-row')
        if task['done']:
            style(row, 'task-done')
        check = Gtk.CheckButton()
        check.set_active(bool(task['done']))
        check.set_valign(Gtk.Align.CENTER)
        check.set_tooltip_text('Вернуть в задачи' if task['done'] else 'Отметить выполненной')
        check.connect('toggled', self._toggle_task, task)
        row.pack_start(check, False, False, 0)
        copy = box(spacing=5)
        title = label(task['title'], 'task-title')
        title.set_line_wrap(True)
        title.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
        title.set_max_width_chars(38 if self.mode != 'full' else 90)
        copy.pack_start(title, False, False, 0)
        meta = []
        due = task.get('due_date')
        if due:
            if due < today and not task['done']:
                meta.append('ПРОСРОЧЕНО · ' + due[8:10] + '.' + due[5:7])
            elif due == today:
                meta.append('Сегодня')
            elif due == (date.today() + timedelta(days=1)).isoformat():
                meta.append('Завтра')
            else:
                meta.append(due[8:10] + '.' + due[5:7])
        else:
            meta.append('Без даты')
        if task.get('project'):
            meta.append(task['project'])
        if task.get('priority') == 'high':
            meta.append('↑ Важно')
        if task.get('kind') == 'shopping':
            meta.append('Покупка')
        if task.get('reminder_at'):
            try:
                reminder = datetime.fromisoformat(task['reminder_at']).astimezone()
                meta.append('◷ ' + reminder.strftime('%d.%m %H:%M'))
            except ValueError:
                pass
        metadata = label('  ·  '.join(meta), 'overdue' if due and due < today and not task['done'] else 'task-meta')
        metadata.set_line_wrap(True)
        metadata.set_max_width_chars(38 if self.mode != 'full' else 90)
        copy.pack_start(metadata, False, False, 0)
        if task.get('notes'):
            row.set_tooltip_text(task['notes'])
        row.pack_start(copy, True, True, 0)
        actions = box(spacing=4)
        actions.set_valign(Gtk.Align.CENTER)
        actions.pack_start(button('✎', lambda _: self._edit_task(task), 'icon-button', 'Изменить задачу'), False, False, 0)
        actions.pack_start(button('×', lambda _: self._delete_task(task), 'icon-button', 'Удалить задачу'), False, False, 0)
        row.pack_end(actions, False, False, 0)
        return row

    def _poll(self):
        self.refresh()
        return True

    def refresh(self, force=False):
        """Refresh external changes without touching the task editor."""
        if self._refreshing:
            return
        try:
            tasks = self.store.list_tasks(include_done=True)
            water = self.store.water_total()
            target = int(self.store.get_setting('water_goal_ml', 2000))
            today = date.today().isoformat()
            signature = json.dumps([tasks, water, target, today, datetime.now().strftime('%H:%M'), self.view, self.mode,
                                    self.projects.get_active_id()], sort_keys=True, default=str)
            if not force and signature == self._signature:
                return
            self._signature = signature
            self._refreshing = True
            active_project = self.projects.get_active_id() or ''
            projects = sorted({task.get('project', '') for task in tasks if task.get('project')})
            self.projects.remove_all()
            self.projects.append('', 'Все проекты')
            for project in projects:
                self.projects.append(project, project)
            active_project = active_project if active_project in projects else ''
            self.projects.set_active_id(active_project)
            weekdays = ['ПОНЕДЕЛЬНИК', 'ВТОРНИК', 'СРЕДА', 'ЧЕТВЕРГ', 'ПЯТНИЦА', 'СУББОТА', 'ВОСКРЕСЕНЬЕ']
            self.day_label.set_text(weekdays[date.today().weekday()] + '  /  ' + date.today().strftime('%d.%m.%Y'))
            today_tasks = [t for t in tasks if t.get('due_date') == today or
                           (t.get('due_date') and t['due_date'] < today and not t['done'])]
            done_today = sum(bool(t['done']) for t in today_tasks)
            todo_today = len(today_tasks) - done_today
            self.subheading.set_text('Один небольшой шаг — уже движение.' if not todo_today else
                                     f'Осталось на сегодня: {todo_today}. В своём темпе.')
            self.task_meter_label.set_text(f'{done_today} / {len(today_tasks)}')
            self.task_progress.set_fraction(done_today / len(today_tasks) if today_tasks else 0)
            self.water_meter_label.set_text(f'{water} / {target} мл')
            self.water_progress.set_fraction(min(max(water / max(target, 1), 0), 1))
            upcoming = []
            now = datetime.now().astimezone()
            for task in tasks:
                if not task['done'] and task.get('reminder_at'):
                    try:
                        when = datetime.fromisoformat(task['reminder_at']).astimezone()
                        if when >= now:
                            upcoming.append((when, task['title']))
                    except ValueError:
                        pass
            if upcoming:
                when, title = min(upcoming)
                self.next_reminder.set_text('◷ ' + when.strftime('%d.%m %H:%M') + ' · ' + title)
            else:
                self.next_reminder.set_text('◷ Ближайших напоминаний нет')
            for value, widget in self.view_buttons.items():
                context = widget.get_style_context()
                (context.add_class if value == self.view else context.remove_class)('selected')
            tomorrow = (date.today() + timedelta(days=1)).isoformat()
            week = (date.today() + timedelta(days=6)).isoformat()
            visible = []
            for task in tasks:
                due = task.get('due_date')
                if self.view == 'done':
                    match = task['done']
                elif task['done']:
                    match = False
                elif self.view == 'today':
                    match = bool(due and due <= today)
                elif self.view == 'tomorrow':
                    match = due == tomorrow
                elif self.view == 'week':
                    match = bool(due and due <= week)
                elif self.view == 'shopping':
                    match = task.get('kind') == 'shopping'
                else:
                    match = True
                if match and (not active_project or task.get('project') == active_project):
                    visible.append(task)
            visible.sort(key=lambda t: (t.get('due_date') or '9999', {'high': 0, 'normal': 1, 'low': 2}.get(t.get('priority'), 1), t['title']))
            adjustment = self.scroll.get_vadjustment()
            position = adjustment.get_value()
            for child in self.task_list.get_children():
                self.task_list.remove(child)
                child.destroy()
            if not visible:
                empty = box(spacing=10, css='empty-state')
                empty.pack_start(label('◇', 'empty-symbol', 0.5), False, False, 0)
                empty.pack_start(label('Здесь пока свободно', 'empty-title', 0.5), False, False, 0)
                hint = label('Добавь задачу кнопкой «+» или через чат.\nИзменения появятся автоматически.', 'muted', 0.5)
                hint.set_justify(Gtk.Justification.CENTER)
                empty.pack_start(hint, False, False, 0)
                self.task_list.pack_start(empty, True, True, 12)
            for task in visible:
                self.task_list.pack_start(self._task_row(task, today), False, False, 0)
            self.task_list.show_all()
            GLib.idle_add(lambda: adjustment.set_value(min(position, max(adjustment.get_upper() - adjustment.get_page_size(), 0))))
            total_done = sum(bool(t['done']) for t in tasks)
            self.summary.set_text(f'В списке: {len(visible)}  ·  Выполнено всего: {total_done}')
            self.list_caption.set_text(dict(self.VIEWS)[self.view].upper() + f'  /  {len(visible):02}')
        except Exception as exc:
            self._error(str(exc))
        finally:
            self._refreshing = False

    def _settings(self, *_):
        dialog = Gtk.Dialog(title='Настройки', transient_for=self, modal=True)
        dialog.set_default_size(480, 540)
        dialog.add_button('Готово', Gtk.ResponseType.CLOSE)
        content = dialog.get_content_area()
        content.set_border_width(24)
        content.set_spacing(16)
        content.pack_start(label('Твой планировщик', 'headline'), False, False, 0)
        theme_row = box(False)
        theme_row.pack_start(label('Оформление'), True, True, 0)
        themes = Gtk.ComboBoxText()
        themes.append('midnight', 'Midnight · ретро')
        themes.append('paper', 'Paper · светлая')
        themes.set_active_id(self.theme)
        def change_theme(combo):
            theme = combo.get_active_id()
            self._apply_theme(theme)
            self._safe(lambda: self.store.set_setting('theme', theme))
        themes.connect('changed', change_theme)
        theme_row.pack_end(themes, False, False, 0)
        content.pack_start(theme_row, False, False, 0)
        water_row = box(False)
        water_row.pack_start(label('Цель воды, мл / день'), True, True, 0)
        target = Gtk.SpinButton.new_with_range(250, 10000, 250)
        target.set_value(int(self.store.get_setting('water_goal_ml', 2000)))
        target.connect('value-changed', lambda spin: self._safe(lambda: self.store.set_setting('water_goal_ml', spin.get_value_as_int())))
        water_row.pack_end(target, False, False, 0)
        content.pack_start(water_row, False, False, 0)
        start = Gtk.CheckButton(label='Запускать при входе в Ubuntu')
        try:
            start.set_active(self.services.autostart_enabled())
        except Exception:
            start.set_active(False)
        def toggle_start(check):
            try:
                self.services.set_autostart(check.get_active())
            except Exception as exc:
                settings_status.set_text(str(exc))
                check.handler_block_by_func(toggle_start)
                try:
                    check.set_active(self.services.autostart_enabled())
                finally:
                    check.handler_unblock_by_func(toggle_start)
        start.connect('toggled', toggle_start)
        content.pack_start(start, False, False, 0)
        if 'X11' not in type(self.get_display()).__name__:
            content.pack_start(label('В этой Wayland-сессии управление слоями окон недоступно.', 'muted-small'), False, False, 0)
        settings_status = label('', 'muted-small')
        def test_notification(_):
            try:
                self.services.test_notification()
                settings_status.set_text('Пробное уведомление отправлено.')
            except Exception as exc:
                settings_status.set_text('Не удалось отправить уведомление: ' + str(exc))
        content.pack_start(button('Проверить уведомление', test_notification), False, False, 0)
        settings_status.set_line_wrap(True)
        settings_status.set_max_width_chars(55)
        settings_status.set_selectable(True)
        def backup(_):
            try:
                settings_status.set_text('Резервная копия:\n' + str(self.store.backup()))
            except Exception as exc:
                settings_status.set_text(str(exc))
        content.pack_start(button('Создать резервную копию', backup), False, False, 0)
        content.pack_start(settings_status, False, False, 0)
        content.pack_start(Gtk.Separator(), False, False, 0)
        content.pack_start(label('ЛОКАЛЬНЫЕ ДАННЫЕ', 'eyebrow'), False, False, 0)
        path = str(getattr(self.store, 'data_path', getattr(self.store, 'path', 'См. life-planner-cli status')))
        path_label = label(path, 'muted-small')
        path_label.set_line_wrap(True)
        path_label.set_max_width_chars(55)
        path_label.set_selectable(True)
        content.pack_start(path_label, False, False, 0)
        def choose_data(_):
            chooser = Gtk.FileChooserDialog(title='Выбрать папку данных', transient_for=dialog,
                                            action=Gtk.FileChooserAction.SELECT_FOLDER)
            chooser.add_buttons('Отмена', Gtk.ResponseType.CANCEL, 'Выбрать', Gtk.ResponseType.OK)
            chooser.set_current_folder(str(self.store.path.parent))
            response = chooser.run()
            selected = chooser.get_filename()
            chooser.destroy()
            if response != Gtk.ResponseType.OK or not selected:
                return
            confirm = Gtk.MessageDialog(transient_for=dialog, modal=True,
                                        message_type=Gtk.MessageType.QUESTION,
                                        buttons=Gtk.ButtonsType.CANCEL,
                                        text='Открыть выбранную папку данных?')
            confirm.format_secondary_text(selected + '\n\nПриложение перезапустится. В этой папке будет открыт файл planner.sqlite3; если его нет — создана пустая база. Текущие данные останутся в прежней папке.')
            confirm.add_button('Открыть и перезапустить', Gtk.ResponseType.OK)
            accepted = confirm.run() == Gtk.ResponseType.OK
            confirm.destroy()
            if accepted:
                try:
                    if self.services.select_data_directory(selected):
                        dialog.response(Gtk.ResponseType.CLOSE)
                        self.services.quit_app()
                    else:
                        settings_status.set_text('Эта папка уже используется.')
                except Exception as exc:
                    settings_status.set_text('Не удалось открыть папку: ' + str(exc))
        content.pack_start(button('Выбрать папку данных…', choose_data), False, False, 0)
        help_text = label('«−» в Medium / Full включает Mini поверх окон.\n«−» в Mini опускает его под другие окна.\nПеремести виджет или выбери его через Alt+Tab,\nчтобы снова поднять. Напоминания продолжают работать.', 'muted-small')
        help_text.set_line_wrap(True)
        content.pack_start(help_text, False, False, 0)
        def quit_app(_):
            dialog.response(Gtk.ResponseType.CLOSE)
            self.services.quit_app()
        content.pack_start(button('Выйти из Life Planner', quit_app), False, False, 0)
        content.pack_start(label('Закрывает приложение и отключает напоминания\nдо следующего запуска. Все данные сохраняются.', 'muted-small'), False, False, 0)
        dialog.show_all()
        dialog.run()
        dialog.destroy()
