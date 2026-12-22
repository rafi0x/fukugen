#!/bin/bash
# Headless end-to-end test of this checkout. Run: dbus-run-session -- tests/e2e.sh   (exit status 0 = all passed)
# Tests GNOME Shell, or Cinnamon (needs a running X server, for example Xvfb) with: tests/e2e.sh cinnamon
P="$(cd "$(dirname "$0")/.." && pwd)"
S=${E2E_DIR:-/tmp/fukugen-e2e}; UUID=fukugen@fkg.local
STATE=$S/home-e2e/.local/state/fukugen
rm -rf "$STATE"
mkdir -p "$S/cfg/glib-2.0/settings" "$S/home-e2e" "$S/data/gnome-shell/extensions" "$S/bin"
export GSETTINGS_BACKEND=keyfile XDG_CONFIG_HOME=$S/cfg XDG_DATA_HOME=$S/data
printf "[org/gnome/shell]\nenabled-extensions=['$UUID']\ndisable-user-extensions=false\nwelcome-dialog-last-shown-version='99'\n[org/gnome/mutter]\nworkspaces-only-on-primary=false\ndynamic-workspaces=true\n" > "$S/cfg/glib-2.0/settings/keyfile"

if [ "$1" = cinnamon ]; then
  cinnamon --version
  "$P/extension/build-cinnamon.sh" "$S/data/cinnamon/applets/$UUID" || exit 1
  printf "[org/cinnamon]\nenabled-applets=['panel1:right:0:$UUID:1']\nnext-applet-id=2\n" > "$S/cfg/glib-2.0/settings/keyfile"
else
GNOME=$(gnome-shell --version | sed 's/[^0-9]*\([0-9]*\).*/\1/'); echo "GNOME $GNOME"
EXT=$P/extension/$UUID
if [ "$GNOME" -lt 45 ]; then EXT=$S/legacy/$UUID; "$P/extension/build-legacy.sh" "$EXT" || exit 1; fi
ln -sfn "$EXT" "$S/data/gnome-shell/extensions/$UUID"
fi
if ! systemd-run --user --scope --quiet true 2>/dev/null; then     # containers have no systemd user session
  printf '#!/bin/sh\nwhile [ "$1" != -- ]; do shift; done; shift\nexec "$@"\n' > "$S/bin/systemd-run"
  chmod +x "$S/bin/systemd-run"; export PATH=$S/bin:$PATH
fi

unset WAYLAND_DISPLAY
if [ "$1" = cinnamon ]; then
  XDG_SESSION_TYPE=x11 cinnamon --replace > "$S/shell.log" 2>&1 &
else
  unset DISPLAY
  gnome-shell --headless --wayland --no-x11 --virtual-monitor 1280x720 --virtual-monitor 720x1280 > "$S/shell.log" 2>&1 &
fi
SP=$!; DP=
trap 'kill $DP $SP 2>/dev/null' EXIT
cat > "$S/w.py" <<'PY'
import json, sys, time
from gi.repository import Gio, GLib
N, O = "local.fkg.FukugenShell", "/local/fkg/FukugenShell"
bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
def g(m, arg=None):
    v = GLib.Variant("(s)", (arg,)) if arg is not None else None
    return bus.call_sync(N, O, N, m, v, None, Gio.DBusCallFlags.NONE, 5000, None).unpack()[0]
def windows(): return json.loads(g("GetWindows"))
def show(label):
    d = windows(); print("==", label)
    for w in d["windows"]:
        print(" ", w["id"], w["app_id"], w["wm_class"], repr(w["title"]), "ws", w["workspace"], "mon", w["monitor"],
              (w["x"], w["y"], w["w"], w["h"]), "max" if w["maximized"] else "")
def wait(n):                                  # wait until exactly n windows are open
    for _ in range(80):
        try:
            if len(windows()["windows"]) == n: return
        except GLib.Error: pass
        time.sleep(0.25)
    show("unexpected windows"); sys.exit(f"timed out waiting for {n} windows")
if sys.argv[1] == "show": show(sys.argv[2])
if sys.argv[1] == "wait": wait(int(sys.argv[2]))
if sys.argv[1] == "arrange":                  # windows in the order they were opened: usr, var, unknown app
    d = windows(); mons = d["monitors"]
    plan = [(0, 0, 50, 60, 640, 420, False), (1, 1, 20, 30, 640, 800, False), (0, 2, 0, 0, 500, 300, True)]
    for w, (mi, ws, x, y, ww, hh, mx) in zip(sorted(d["windows"], key=lambda w: int(w["id"])), plan):
        m = mons[min(mi, len(mons) - 1)]       # Xvfb has a single monitor
        print("place", g("PlaceWindow", json.dumps(dict(id=w["id"], workspace=ws, monitor=m["index"], x=m["x"]+x, y=m["y"]+y,
                                                       w=ww, h=hh, maximized=mx, fullscreen=False))))
        time.sleep(0.5)
    bad = dict(id=d["windows"][0]["id"], workspace=0, monitor=9, x=0, y=0, w=300, h=300, maximized=False, fullscreen=False)
    print("missing monitor:", g("PlaceWindow", json.dumps(bad)))
    print("missing workspace:", g("PlaceWindow", json.dumps({**bad, "monitor": 0, "workspace": 99})))
PY
w() { python3 "$S/w.py" "$@"; }
w wait 0 || { tail -40 "$S/shell.log"; exit 1; }
if [ "$1" != cinnamon ]; then
  WAYLAND_DISPLAY=$(grep -o "Wayland display name '[^']*'" "$S/shell.log" | cut -d"'" -f2)
  export WAYLAND_DISPLAY GDK_BACKEND=wayland
fi
dbus-update-activation-environment WAYLAND_DISPLAY GDK_BACKEND PATH 2>/dev/null
HOME=$S/home-e2e python3 "$P/daemon/fukugen.py" > "$S/daemon.log" 2>&1 &
DP=$!

if command -v ptyxis >/dev/null; then term() { ptyxis --new-window -d "$1"; }
else term() { gnome-terminal --window --working-directory="$1"; }; fi
term /usr >/dev/null 2>&1 & w wait 1 || exit 1
term /var >/dev/null 2>&1 & w wait 2 || exit 1
# an app without a .desktop file: cannot come back, and must not make the restore wait for its full timeout
python3 -c '
import gi; gi.require_version("Gtk", "4.0")
from gi.repository import Gtk
a = Gtk.Application(application_id="no.such.App")
a.connect("activate", lambda a: Gtk.ApplicationWindow(application=a, title="unknown").present())
a.run()' >"$S/app.log" 2>&1 & AP=$!
w wait 3 || { cat "$S/app.log"; exit 1; }
sleep 1; w arrange | tee "$S/arrange.txt"; sleep 1; w show arranged
"$P/bin/fukugen" save
cp "$STATE/current.json" "$S/before.json"
kill $AP
# close only the terminals of this session bus
python3 - <<'PY'
import os, signal
from gi.repository import Gio, GLib
b = Gio.bus_get_sync(Gio.BusType.SESSION, None)
for n in ("org.gnome.Terminal", "org.gnome.Ptyxis"):
    try:
        pid = b.call_sync("org.freedesktop.DBus", "/", "org.freedesktop.DBus", "GetConnectionUnixProcessID",
                          GLib.Variant("(s)", (n,)), None, 0, 2000, None).unpack()[0]
        os.kill(pid, signal.SIGKILL)
    except GLib.Error: pass
PY
w wait 0 || exit 1
echo "== restore"; T=$SECONDS; "$P/bin/fukugen" restore current
for _ in $(seq 1 160); do [ -e "$STATE/last-restore-report.txt" ] && break; sleep 1; done
T=$((SECONDS - T)); w show "restored after ${T}s"
cat "$STATE/last-restore-report.txt"; grep -E "launch|placed" "$S/daemon.log"

echo "== ASSERT"; RC=0
check() { local name=$1; shift; if "$@"; then echo "PASS $name"; else echo "FAIL $name"; RC=1; fi; }
check "missing monitor and workspace refused" [ "$(grep -c "^missing.*False" "$S/arrange.txt")" = 2 ]
check "maximized window saved" python3 -c 'import json,sys; sys.exit(not any(w["maximized"] and w["workspace"]==2 for w in json.load(open(sys.argv[1]))["windows"]))' "$S/before.json"
check "terminal /usr placed" grep -q "cwd=/usr -> ws0 mon0 (50,60," "$S/daemon.log"
check "terminal /var placed" grep -qE "cwd=/var -> ws1 mon$([ "$1" = cinnamon ] && echo 0 || echo 1) " "$S/daemon.log"
check "2 of 3 windows restored" grep -q "restored 2/3 windows" "$STATE/last-restore-report.txt"
check "did not wait for the unknown app" [ "$T" -lt 60 ]
check "no extension errors" bash -c '! grep -E "fukugen: |JS ERROR.*fukugen|fukugen@fkg.local.*rror" "$1"' _ "$S/shell.log"
exit $RC
