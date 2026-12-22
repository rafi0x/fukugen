import Gio from 'gi://Gio';
import Clutter from 'gi://Clutter';
import GLib from 'gi://GLib';
import Meta from 'gi://Meta';
import Shell from 'gi://Shell';
import St from 'gi://St';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';
import * as Animation from 'resource:///org/gnome/shell/ui/animation.js';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import * as PanelMenu from 'resource:///org/gnome/shell/ui/panelMenu.js';
import * as PopupMenu from 'resource:///org/gnome/shell/ui/popupMenu.js';

const SHELL_NAME = 'local.fkg.FukugenShell';
const SHELL_PATH = '/local/fkg/FukugenShell';
const DAEMON_NAME = 'local.fkg.Fukugen';
const DAEMON_PATH = '/local/fkg/Fukugen';

const SHELL_XML = `
<node>
  <interface name="${SHELL_NAME}">
    <method name="GetWindows"><arg type="s" direction="out" name="json"/></method>
    <method name="PlaceWindow">
      <arg type="s" direction="in" name="json"/>
      <arg type="b" direction="out" name="ok"/>
    </method>
  </interface>
</node>`;

const DIM = 180;     // opacity of secondary text: works on light and dark menus
const count = n => `${n} window${n === 1 ? '' : 's'}`;

function isMaximized(w) {
    if (typeof w.is_maximized === 'function')
        return w.is_maximized();
    return !!(w.maximized_horizontally && w.maximized_vertically);
}

function realWindows() {
    return global.get_window_actors()
        .map(a => a.meta_window)
        .filter(w => w.get_window_type() === Meta.WindowType.NORMAL && !w.is_skip_taskbar());
}

export default class FukugenExtension extends Extension {
    enable() {
        // Sensor first: window reporting must survive any UI problem below.
        this._tracker = Shell.WindowTracker.get_default();
        this._exported = Gio.DBusExportedObject.wrapJSObject(SHELL_XML, this);
        this._exported.export(Gio.DBus.session, SHELL_PATH);
        this._ownerId = Gio.bus_own_name_on_connection(
            Gio.DBus.session, SHELL_NAME, Gio.BusNameOwnerFlags.NONE, null, null);

        this._cancel = new Gio.Cancellable();
        this._timeouts = new Set();
        this._noteUntil = 0;
        try {
            this._buildUi();
            this._refreshStatus();
        } catch (e) {
            console.error(`fukugen: UI setup failed: ${e}`);
        }
    }

    disable() {
        this._stopLiveRefresh();
        this._cancel?.cancel();
        this._cancel = null;
        for (const id of this._timeouts ?? [])
            GLib.source_remove(id);
        this._timeouts = null;
        this._starting = this._saving = false;     // the screen lock disables us at any moment; do not leave buttons dead
        this._noteUntil = 0;
        this._discardArmed = false;
        this._button?.destroy();
        this._button = null;
        if (this._ownerId) {
            Gio.bus_unown_name(this._ownerId);
            this._ownerId = 0;
        }
        this._exported?.unexport();
        this._exported = null;
        this._tracker = null;
    }

    // ---------------------------------------------------------------- UI
    _buildUi() {
        this._button = new PanelMenu.Button(0.5, 'Fukugen', false);

        const iconFile = this.dir.resolve_relative_path('icons/fukugen-symbolic.svg');
        const iconProps = {style_class: 'system-status-icon'};
        if (iconFile.query_exists(null))
            iconProps.gicon = new Gio.FileIcon({file: iconFile});
        else
            iconProps.icon_name = 'document-revert-symbolic';
        this._icon = new St.Icon(iconProps);
        this._button.add_child(this._icon);

        const menu = this._button.menu;

        // Header: tinted badge, title, and a one line summary.
        this._badge = new St.Bin({style_class: 'fukugen-badge', y_align: Clutter.ActorAlign.CENTER,
            child: new St.Icon({...iconProps, style_class: 'fukugen-badge-icon'})});
        const col = new St.BoxLayout({vertical: true, x_expand: true, y_align: Clutter.ActorAlign.CENTER});
        col.add_child(new St.Label({text: 'Fukugen', style_class: 'fukugen-title'}));
        this._summary = new St.Label({text: 'Checking...', style_class: 'fukugen-sub', opacity: DIM});
        col.add_child(this._summary);
        this._row(menu, 'fukugen-header', this._badge, col);

        // Main actions. Plain buttons do not close the menu, so the result is visible right here.
        this._saveBtn = this._makeButton('Save now', 'document-save-symbolic', () => this._save(), 'fukugen-primary');
        this._spinner = new Animation.Spinner(16, {animate: true, hideOnStop: true});
        this._saveBtn.child.insert_child_at_index(this._spinner, 0);
        this._currentBtn = this._makeButton('Restore latest', 'view-refresh-symbolic', () => this._restore('current'));
        this._actions = this._row(menu, 'fukugen-actions', this._saveBtn, this._currentBtn);

        // Only shown when the service is not reachable.
        this._startBtn = this._makeButton('Start service', 'media-playback-start-symbolic',
            () => this._startService(), 'fukugen-primary');
        this._startRow = this._row(menu, 'fukugen-actions', this._startBtn);
        this._startRow.visible = false;

        // Only shown while a session from before the last reboot waits to be restored.
        const card = new St.BoxLayout({vertical: true, x_expand: true, style_class: 'fukugen-card'});
        card.add_child(new St.Label({text: 'Previous session', style_class: 'fukugen-title'}));
        this._prevInfo = new St.Label({text: '', style_class: 'fukugen-sub', opacity: DIM});
        card.add_child(this._prevInfo);
        const cardButtons = new St.BoxLayout({style_class: 'fukugen-card-buttons'});
        this._prevBtn = this._makeButton('Restore', 'document-revert-symbolic',
            () => this._restore('previous'), 'fukugen-primary');
        this._discardBtn = this._makeButton('Discard', 'user-trash-symbolic', () => this._discard());
        cardButtons.add_child(this._prevBtn);
        cardButtons.add_child(this._discardBtn);
        card.add_child(cardButtons);
        this._prevRow = this._row(menu, 'fukugen-actions', card);
        this._prevRow.visible = false;
        menu.addMenuItem(new PopupMenu.PopupSeparatorMenuItem());

        // Options
        this._syncing = false;
        this._autoRestore = this._switchItem('Auto-restore at next login', 'auto_restore');
        this._backupTmp = this._switchItem('Back up /tmp files', 'backup_tmp');
        menu.addMenuItem(this._autoRestore);
        menu.addMenuItem(this._backupTmp);

        // Only shown while the service runs. It starts again at the next login.
        this._stopBtn = this._makeButton('Stop service', 'media-playback-stop-symbolic', () => this._stopService());
        this._stopRow = this._row(menu, 'fukugen-actions', this._stopBtn);
        this._stopRow.visible = false;

        menu.connect('open-state-changed', (_m, open) => {
            this._stopLiveRefresh();
            if (open) {
                this._refreshStatus();
                this._liveId = GLib.timeout_add_seconds(GLib.PRIORITY_DEFAULT, 5, () => {
                    this._refreshStatus();
                    return GLib.SOURCE_CONTINUE;
                });
            }
        });
        Main.panel.addToStatusArea('fukugen', this._button);
    }

    // A menu row that is only a container: its children do the work.
    _row(menu, styleClass, ...children) {
        const item = new PopupMenu.PopupBaseMenuItem({reactive: false, can_focus: false});
        item.remove_style_pseudo_class('insensitive');      // GNOME 42 greys out the text of non-reactive rows
        item.add_style_class_name(styleClass);
        for (const c of children)
            item.add_child(c);
        menu.addMenuItem(item);
        return item;
    }

    _makeButton(label, iconName, cb, extraClass = '') {
        const box = new St.BoxLayout({style_class: 'fukugen-button-box', x_align: Clutter.ActorAlign.CENTER});
        const btn = new St.Button({style_class: `fukugen-button ${extraClass}`, child: box,
            can_focus: true, x_expand: true, accessible_name: label});
        btn.icon = new St.Icon({icon_name: iconName, style_class: 'popup-menu-icon'});
        btn.text = new St.Label({text: label, y_align: Clutter.ActorAlign.CENTER});
        box.add_child(btn.icon);
        box.add_child(btn.text);
        btn.connect('clicked', cb);
        return btn;
    }

    _setLabel(btn, label, iconName) {
        btn.text.text = btn.accessible_name = label;
        btn.icon.icon_name = iconName;
    }

    _setEnabled(btn, on) {
        btn.reactive = btn.can_focus = on;
        btn.opacity = on ? 255 : 110;
    }

    // Show a message in the header for a few seconds; status refreshes do not overwrite it.
    _note(text) {
        this._summary.text = text;
        this._noteUntil = GLib.get_monotonic_time() + 5000000;
    }

    _save() {
        if (this._saving)
            return;
        this._saving = true;
        this._setEnabled(this._saveBtn, false);
        this._setLabel(this._saveBtn, 'Saving...', 'document-save-symbolic');
        this._saveBtn.icon.hide();
        this._spinner.play();
        this._daemon('Save', null, 20000, (msg, err) => {
            const ok = !err && msg.startsWith('saved');
            this._spinner.stop();
            this._saveBtn.icon.show();
            this._setLabel(this._saveBtn, ok ? 'Saved' : 'Not saved', ok ? 'object-select-symbolic' : 'dialog-warning-symbolic');
            if (!ok) {
                const why = err ? this._downText(err) : `Not saved: ${msg}`;
                this._note(why);
                if (!this._button.menu.isOpen)
                    this._toast(why);
            }
            this._later(2, () => {
                this._saving = false;
                this._setLabel(this._saveBtn, 'Save now', 'document-save-symbolic');
                this._refreshStatus();
            });
            this._refreshStatus();
        });
    }

    // Discarding cannot be undone, so it takes a second click.
    _discard() {
        if (!this._discardArmed) {
            this._discardArmed = true;
            this._setLabel(this._discardBtn, 'Sure?', 'user-trash-symbolic');
            this._later(3, () => this._disarmDiscard());
            return;
        }
        this._disarmDiscard();
        this._daemon('Discard', null, 4000, () => this._refreshStatus());
    }

    _disarmDiscard() {
        this._discardArmed = false;
        this._setLabel(this._discardBtn, 'Discard', 'user-trash-symbolic');
    }

    _switchItem(label, key) {
        const item = new PopupMenu.PopupSwitchMenuItem(label, false);
        item.connect('toggled', (_i, state) => {
            if (this._syncing)
                return;
            this._daemon('SetOption', new GLib.Variant('(sb)', [key, state]), 4000, (msg, err) => {
                if (err)
                    this._toast(this._downText(err));
            });
        });
        return item;
    }

    _restore(which) {
        this._button.menu.close();
        this._daemon('Restore', new GLib.Variant('(s)', [which]), 8000, (msg, err) =>
            this._toast(err ? this._downText(err) : msg));
    }

    _stopLiveRefresh() {
        if (this._liveId) {
            GLib.source_remove(this._liveId);
            this._liveId = 0;
        }
    }

    // Runs systemctl on our service. done(problem): null on success, else the reason.
    _systemctl(verb, done) {
        let proc;
        try {
            proc = Gio.Subprocess.new(['systemctl', '--user', verb, 'fukugen.service'],
                Gio.SubprocessFlags.STDERR_PIPE);
        } catch (e) {
            done(e.message);
            return;
        }
        proc.communicate_utf8_async(null, this._cancel, (p, res) => {
            let problem = null;
            try {
                const [, , stderr] = p.communicate_utf8_finish(res);
                if (!p.get_successful())
                    problem = (stderr || 'systemctl failed').trim().slice(0, 120);
            } catch (e) {
                if (e.matches?.(Gio.IOErrorEnum, Gio.IOErrorEnum.CANCELLED))
                    return;
                problem = e.message;
            }
            done(problem);
        });
    }

    // "restart" rather than "start": it also replaces a daemon that is alive but not answering.
    _startService() {
        if (this._starting)
            return;
        this._starting = true;
        this._setEnabled(this._startBtn, false);
        this._note('Starting the service...');
        this._systemctl('restart', problem => {
            if (problem)
                this._finishStart(`Could not start the service: ${problem}`);
            else
                this._pollUntilUp(8);
        });
    }

    _stopService() {
        this._setEnabled(this._stopBtn, false);
        this._note('Stopping the service...');
        this._systemctl('stop', problem => {
            this._noteUntil = 0;
            if (problem)
                this._toast(`Could not stop the service: ${problem}`);
            this._refreshStatus();
        });
    }

    // Check once a second (up to `tries` times) until the daemon answers.
    _pollUntilUp(tries) {
        this._daemon('Status', null, 2000, (json, err) => {
            if (!err && json) {
                this._finishStart(null);
                return;
            }
            if (tries <= 1) {
                this._finishStart('The service started but is not answering. Check: journalctl --user -u fukugen');
                return;
            }
            this._later(1, () => this._pollUntilUp(tries - 1));
        });
    }

    _finishStart(problem) {
        this._starting = false;
        this._noteUntil = 0;
        this._setEnabled(this._startBtn, true);
        if (problem)
            this._toast(problem);
        this._refreshStatus();
    }

    // ---------------------------------------------------------------- status and lists
    _refreshStatus() {
        this._daemon('Status', null, 3000, (json, err) => {
            if (err || !json) {
                this._applyStatus(null);
                return;
            }
            try {
                this._applyStatus(JSON.parse(json));
            } catch (e) {
                this._applyStatus(null);
            }
        });
    }

    _applyStatus(st) {
        if (!this._button)
            return;
        const show = (kind, text) => {
            this._badge.style_class = `fukugen-badge fukugen-badge-${kind}`;
            this._icon.style_class = kind === 'ok' ? 'system-status-icon' : 'system-status-icon fukugen-icon-warn';
            if (GLib.get_monotonic_time() > this._noteUntil)
                this._summary.text = text;
        };
        this._startRow.visible = !st;
        this._actions.visible = this._stopRow.visible = !!st;
        this._prevRow.visible = !!st?.previous;
        this._autoRestore.setSensitive(!!st);
        this._backupTmp.setSensitive(!!st);
        if (!st) {
            show('bad', 'Service is not running, nothing is saved');
            return;
        }
        const saved = st.last_save ? `Saved ${this._ago(st.last_save)} · ${count(st.windows)}` : 'Waiting for the first save';
        if (!st.extension_up)
            show('warn', 'Window sensor not connected (log out and back in)');
        else if (st.restoring)
            show('warn', 'Restoring your session...');
        else if (st.last_error)
            show('warn', `Last save failed: ${String(st.last_error).slice(0, 60)}`);
        else
            show(st.previous ? 'warn' : 'ok', saved);
        this._setEnabled(this._saveBtn, !st.restoring && !this._saving);
        this._setEnabled(this._currentBtn, !st.restoring && !!st.last_save);
        this._setEnabled(this._prevBtn, !st.restoring);
        this._setEnabled(this._discardBtn, !st.restoring);
        this._setEnabled(this._stopBtn, !st.restoring);
        if (st.previous)
            this._prevInfo.text = `${count(st.previous.windows)} · ${this._ago(st.previous.saved_at)}`;
        this._syncing = true;
        this._autoRestore.setToggleState(!!st.auto_restore);
        this._backupTmp.setToggleState(!!st.backup_tmp);
        this._syncing = false;
    }

    // ---------------------------------------------------------------- helpers
    _daemon(method, params, timeout, cb) {
        if (!this._cancel)
            return;
        Gio.DBus.session.call(DAEMON_NAME, DAEMON_PATH, DAEMON_NAME, method, params,
            GLib.VariantType.new('(s)'), Gio.DBusCallFlags.NONE, timeout, this._cancel, (conn, res) => {
                let out = null, error = null;
                try {
                    out = conn.call_finish(res).deepUnpack()[0];
                } catch (e) {
                    if (e.matches?.(Gio.IOErrorEnum, Gio.IOErrorEnum.CANCELLED))
                        return;
                    error = e;
                }
                try {
                    cb?.(out, error);
                } catch (e) {
                    console.error(`fukugen: callback failed: ${e}`);
                }
            });
    }

    _later(seconds, fn) {
        const id = GLib.timeout_add_seconds(GLib.PRIORITY_DEFAULT, seconds, () => {
            this._timeouts?.delete(id);
            fn();
            return GLib.SOURCE_REMOVE;
        });
        this._timeouts.add(id);
    }

    _toast(text) {
        Main.notify('Fukugen', String(text).slice(0, 220));
    }

    _downText(err) {
        const m = String(err?.message ?? err);
        if (/ServiceUnknown|NameHasNoOwner/.test(m))
            return 'The service is not running. Use "Start service".';
        if (/Timeout|timed out/i.test(m))
            return 'The service is busy or not responding. Try again in a moment.';
        return `Something went wrong: ${m.replace(/^GDBus\.Error:[^:]+:\s*/, '').slice(0, 80)}`;
    }

    _parse(iso) {
        return GLib.DateTime.new_from_iso8601(iso, GLib.TimeZone.new_local());
    }

    _ago(iso) {
        const dt = this._parse(iso);
        if (!dt)
            return iso;
        const sec = Math.max(0, Math.floor((GLib.DateTime.new_now_local().to_unix() - dt.to_unix())));
        if (sec < 45)
            return 'just now';
        if (sec < 3600)
            return `${Math.round(sec / 60)} min ago`;
        if (sec < 86400)
            return `${Math.round(sec / 3600)} h ago`;
        return dt.format('%b %e, %H:%M');
    }

    // D-Bus: report every real window plus the monitor layout.
    GetWindows() {
        const display = global.display;
        const monitors = [];
        for (let i = 0; i < display.get_n_monitors(); i++) {
            const g = display.get_monitor_geometry(i);
            monitors.push({index: i, x: g.x, y: g.y, w: g.width, h: g.height});
        }
        const windows = realWindows().map(w => {
            const r = w.get_frame_rect();
            const app = this._tracker.get_window_app(w);
            const ws = w.get_workspace();
            return {
                id: String(w.get_id()),
                app_id: app ? app.get_id().replace(/:flatpak$/, '') : null,     // Cinnamon marks Flatpak apps
                wm_class: w.get_wm_class(),
                title: w.get_title(),
                pid: w.get_pid(),
                workspace: ws ? ws.index() : 0,
                on_all_workspaces: w.is_on_all_workspaces(),
                monitor: w.get_monitor(),
                x: r.x, y: r.y, w: r.width, h: r.height,
                maximized: isMaximized(w),
                fullscreen: w.is_fullscreen(),
                minimized: w.minimized,
            };
        });
        return JSON.stringify({
            monitors,
            primary: display.get_primary_monitor(),
            n_workspaces: global.workspace_manager.n_workspaces,
            dynamic: Meta.prefs_get_dynamic_workspaces?.() ?? false,
            windows,
        });
    }

    // D-Bus: {id, workspace, monitor, x, y, w, h (absolute), maximized, fullscreen}
    PlaceWindow(json) {
        try {
            const p = JSON.parse(json);
            const win = realWindows().find(w => String(w.get_id()) === p.id);
            // A monitor unplugged a moment ago must not reach the window manager: a wrong index aborts the desktop.
            if (!win || !(p.monitor >= 0 && p.monitor < global.display.get_n_monitors()) ||
                !(p.workspace >= 0 && p.workspace < global.workspace_manager.n_workspaces))
                return false;
            if (win.is_fullscreen())
                win.unmake_fullscreen();
            if (isMaximized(win)) {
                try { win.unmaximize(); } catch (_e) { win.unmaximize(Meta.MaximizeFlags.BOTH); }
            }
            win.change_workspace_by_index(p.workspace, true);
            if (win.get_monitor() !== p.monitor)
                win.move_to_monitor(p.monitor);
            win.move_resize_frame(true, p.x, p.y, p.w, p.h);
            win.move_frame(true, p.x, p.y);     // Cinnamon only resizes in the call above
            if (p.maximized) {
                try { win.maximize(); } catch (_e) { win.maximize(Meta.MaximizeFlags.BOTH); }
            }
            if (p.fullscreen)
                win.make_fullscreen();
            return true;
        } catch (e) {
            console.error(`fukugen: PlaceWindow failed: ${e}`);
            return false;
        }
    }
}
