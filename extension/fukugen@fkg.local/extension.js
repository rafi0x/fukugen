import Gio from 'gi://Gio';
import Clutter from 'gi://Clutter';
import GLib from 'gi://GLib';
import Meta from 'gi://Meta';
import Shell from 'gi://Shell';
import St from 'gi://St';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';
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

        // Header: status dot, title, and a one line summary.
        const header = new PopupMenu.PopupBaseMenuItem({reactive: false, can_focus: false});
        header.add_style_class_name('fukugen-header');
        this._dot = new St.Widget({style_class: 'fukugen-dot fukugen-dot-bad', y_align: Clutter.ActorAlign.CENTER});
        const col = new St.BoxLayout({vertical: true, x_expand: true});
        col.add_child(new St.Label({text: 'Fukugen', style_class: 'fukugen-title'}));
        this._summary = new St.Label({text: 'Checking...', style_class: 'fukugen-sub'});
        col.add_child(this._summary);
        header.add_child(this._dot);
        header.add_child(col);
        menu.addMenuItem(header);
        menu.addMenuItem(new PopupMenu.PopupSeparatorMenuItem());

        // Actions
        this._saveItem = this._actionItem('Save now', 'document-save-symbolic', () => {
            this._summary.text = 'Saving...';
            this._daemon('Save', null, 12000, (msg, err) => {
                if (err && this._summary)
                    this._summary.text = this._downText(err);
                else
                    this._refreshStatus();
            });
        });
        menu.addMenuItem(this._saveItem);

        this._prevItem = this._actionItem('Restore saved session', 'document-revert-symbolic', () =>
            this._restore('previous'));
        this._prevInfo = new St.Label({text: '', style_class: 'fukugen-dim', y_align: Clutter.ActorAlign.CENTER});
        this._prevItem.add_child(this._prevInfo);
        menu.addMenuItem(this._prevItem);

        this._currentItem = this._actionItem('Restore latest snapshot', 'view-refresh-symbolic', () =>
            this._restore('current'));
        menu.addMenuItem(this._currentItem);

        this._discardItem = this._actionItem('Discard saved session', 'edit-delete-symbolic', () =>
            this._daemon('Discard', null, 4000, () => this._refreshStatus()));
        this._discardItem.visible = false;
        menu.addMenuItem(this._discardItem);
        menu.addMenuItem(new PopupMenu.PopupSeparatorMenuItem());

        // Options
        this._syncing = false;
        this._autoRestore = this._switchItem('Auto-restore at next login', 'auto_restore');
        this._backupTmp = this._switchItem('Back up /tmp files', 'backup_tmp');
        menu.addMenuItem(this._autoRestore);
        menu.addMenuItem(this._backupTmp);

        // Only shown when the service is not reachable.
        this._startItem = this._actionItem('Start service', 'media-playback-start-symbolic', () => this._startService());
        this._startItem.visible = false;
        menu.addMenuItem(this._startItem);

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

    _actionItem(label, iconName, cb) {
        const item = new PopupMenu.PopupImageMenuItem(label, iconName);
        item.connect('activate', cb);
        return item;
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

    // "restart" rather than "start": it also replaces a daemon that is alive but not answering.
    _startService() {
        if (this._starting)
            return;
        this._starting = true;
        this._startItem.setSensitive(false);
        this._summary.text = 'Starting the service...';
        let proc;
        try {
            proc = Gio.Subprocess.new(['systemctl', '--user', 'restart', 'fukugen.service'],
                Gio.SubprocessFlags.STDERR_PIPE);
        } catch (e) {
            this._finishStart(`Could not start the service: ${e.message}`);
            return;
        }
        proc.communicate_utf8_async(null, this._cancel, (p, res) => {
            try {
                const [, , stderr] = p.communicate_utf8_finish(res);
                if (!p.get_successful()) {
                    this._finishStart(`Could not start the service: ${(stderr || 'systemctl failed').trim().slice(0, 120)}`);
                    return;
                }
            } catch (e) {
                if (e.matches?.(Gio.IOErrorEnum, Gio.IOErrorEnum.CANCELLED))
                    return;
                this._finishStart(`Could not start the service: ${e.message}`);
                return;
            }
            this._pollUntilUp(8);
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
        this._startItem?.setSensitive(true);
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
        const setDot = kind => {
            this._dot.style_class = `fukugen-dot fukugen-dot-${kind}`;
            this._icon.style_class = kind === 'ok' ? 'system-status-icon' : 'system-status-icon fukugen-icon-warn';
        };
        if (!st) {
            setDot('bad');
            this._summary.text = 'Service is not running. Click "Start service".';
            this._startItem.visible = true;
            for (const i of [this._saveItem, this._prevItem, this._currentItem])
                i.setSensitive(false);
            return;
        }
        this._startItem.visible = false;
        this._saveItem.setSensitive(true);
        this._currentItem.setSensitive(true);
        if (!st.extension_up) {
            setDot('warn');
            this._summary.text = 'Window sensor not connected (log out and back in)';
        } else if (st.restoring) {
            setDot('warn');
            this._summary.text = 'Restoring your session...';
        } else if (st.last_error) {
            setDot('warn');
            this._summary.text = `Last save failed: ${String(st.last_error).slice(0, 60)}`;
        } else {
            setDot(st.previous ? 'warn' : 'ok');
            this._summary.text = st.previous
                ? `Saved session waiting · ${st.previous.windows} windows`
                : st.last_save
                ? `Saved ${this._ago(st.last_save)} · ${st.windows} windows`
                : 'Waiting for the first save';
        }
        const prev = st.previous;
        this._prevItem.setSensitive(!!prev && !st.restoring);
        this._prevInfo.text = prev ? `${prev.windows} windows · ${this._ago(prev.saved_at)}` : 'none waiting';
        this._discardItem.visible = !!prev;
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
                app_id: app ? app.get_id() : null,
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
            windows,
        });
    }

    // D-Bus: {id, workspace, monitor, x, y, w, h (absolute), maximized, fullscreen}
    PlaceWindow(json) {
        try {
            const p = JSON.parse(json);
            const win = realWindows().find(w => String(w.get_id()) === p.id);
            if (!win)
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
