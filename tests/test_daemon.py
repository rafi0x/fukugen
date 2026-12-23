#!/usr/bin/python3
"""Checks of the pure logic, no desktop needed. Run: python3 tests/test_daemon.py"""
import json
import os
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "daemon"))
import fukugen as f  # noqa: E402

# every terminal opens in the folder, and runs the command through the login shell
for app, args in f.TERMINALS.items():
    assert any("/some dir" in a for a in args("/some dir")), app
    assert "{cwd}" not in " ".join(args("/x")), app
    with_cmd = args("/x", "echo hi")
    assert len(with_cmd) > len(args("/x")) and "echo hi" in " ".join(with_cmd) and f.LOGIN_SHELL in " ".join(with_cmd), app

assert all(f.VSCODE_LIKE.match(a + ".desktop") for a in ("code", "code-insiders", "code_code", "com.microsoft.VSCode", "com.microsoft.VSCodeInsiders", "cursor", "codium", "windsurf"))
assert not f.VSCODE_LIKE.match("com.example.unicode.desktop")
assert f.SELF_RESTORING.match("jetbrains-idea-ce.desktop") and not f.SELF_RESTORING.match("org.gnome.Evince.desktop")

with tempfile.TemporaryDirectory() as tmp:
    # documents: the longest matching name wins, files that are gone are ignored
    docs = [os.path.join(tmp, n) for n in ("report.odt", "my report.odt", "gone.pdf")]
    for d in docs[:2]:
        open(d, "w").close()
    f.recent_files = lambda: docs
    assert f.document_for("my report.odt - LibreOffice Writer") == docs[1]
    assert f.document_for("report.odt - LibreOffice Writer") == docs[0]
    assert f.document_for("gone.pdf") is None and f.document_for(None) is None
    assert f.carry_args({"cmdline": ["soffice", docs[0]], "document": docs[1]}) == [docs[1]]
    assert f.carry_args({"cmdline": ["evince", docs[0]]}) == [docs[0]]

    # VS Code terminals: safe commands are marked, idle terminals are kept, commands with newlines are dropped
    f.STATE, f.RESUME_FILE = tmp, os.path.join(tmp, "vscode-resume.txt")
    term = lambda kind, *cmd: {"cwd": "/w", "fg": {"kind": kind, "argv": list(cmd), "cmd": list(cmd)}}
    n = f.write_vscode_offers({"code_terminals": [term("dev", "npm", "run", "dev"), {"cwd": "/w", "fg": None},
                                                  term("other", "rm", "a b"), term("dev", "x\ny")]}, f.DEFAULTS)
    assert n == 4
    assert open(f.RESUME_FILE).read() == "0\t1\t/w\tnpm run dev\n1\t0\t/w\t\n2\t0\t/w\trm 'a b'\n3\t0\t/w\t\n"

# a GNOME Shell of another user (here pid 1, root) does not identify our session
if os.getuid():
    table = {1: (0, "gnome-shell"), os.getpid(): (1, "gnome-shell")}
    assert f.Bus.session_key(None, table).endswith(f":{os.getpid()}")
    # Cinnamon: its session process identifies the session, because Cinnamon itself can restart
    kid = subprocess.Popen(["sleep", "9"])
    assert f.Bus.session_key(None, {os.getpid(): (1, "cinnamon"), kid.pid: (1, "cinnamon-sessio")}).endswith(f":{kid.pid}")
    kid.kill()
    kid.wait()


class FixedWorkspaces:
    """Cinnamon: two workspaces that never grow."""
    dynamic = False
    placed = None

    def windows(self):
        return {"monitors": [{"index": 0, "x": 0, "y": 0, "w": 1280, "h": 720}], "n_workspaces": 2, "dynamic": self.dynamic,
                "windows": [{"id": "1", "app_id": "a.desktop", "title": "t"}]}

    def connectors(self): return {}

    def place(self, spec):
        self.placed = spec["workspace"]
        return True


# a window from workspace 5 goes to the last one at once when workspaces are fixed, but waits when GNOME can add more
saved = [{"id": "9", "app_id": "a.desktop", "title": "t", "workspace": 4, "maximized": False, "fullscreen": False,
          "connector": None, "w": 300, "h": 200, "rel_x": 0, "rel_y": 0}]
bus = FixedWorkspaces()
assert f.place_pass(bus, saved, {}, set(), clamp=False)[0] == 1 and bus.placed == 1
bus.dynamic, bus.placed = True, None
assert f.place_pass(bus, saved, {}, set(), clamp=False)[0] == 0 and bus.placed is None


class FakeBus:
    def session_key(self, _table=None): return "new"


def service(tmp, current=None, previous=None, conf=None):
    """A Service on an empty state folder holding only the given files."""
    f.STATE = tempfile.mkdtemp(dir=tmp)
    f.TMPBAK, f.CURRENT, f.PREVIOUS, f.CONF = (os.path.join(f.STATE, n) for n in ("t", "current", "previous", "conf"))
    for path, text in ((f.CURRENT, current), (f.PREVIOUS, previous), (f.CONF, conf)):
        if text is not None:
            with open(path, "w") as out:
                out.write(text)
    f.Bus = FakeBus
    return f.Service()


def session(n, key="old"):
    return json.dumps({"session_key": key, "saved_at": "2026-01-01T00:00:00", "windows": [{}] * n})


with tempfile.TemporaryDirectory() as tmp:
    previous = lambda: (f.Service._meta(f.PREVIOUS) or {}).get("windows")
    for current, prev, expected in ((session(5), None, 5), (session(5, "new"), None, None), (session(1), session(7), 7),
                                    (session(5), '{"windows": [{', 5),     # damaged by a power cut
                                    ('{"windows": [{', session(7), 7), ("[]", None, None)):
        service(tmp, current, prev)
        assert previous() == expected, (current, prev, previous())

    # a wrong setting falls back to its default instead of stopping the service
    for text, interval in (('{"interval": "30"}', 30), ('{"interval": null}', 30), ('{"interval": 0}', 5), ("[]", 30),
                           ('{"interval": 60}', 60)):
        assert service(tmp, conf=text).conf["interval"] == interval, text

    # auto-restore is on unless turned off, and runs once per login
    s = service(tmp)
    assert s.conf["auto_restore"] is True
    calls = []
    s.restore = calls.append
    s.auto_restore()
    s.auto_restore()
    assert calls == ["previous"]

    # the menu switches must not wipe a config.json that has a typo
    s = service(tmp, conf='{"interval": 60,}')
    try:
        s.set_option("backup_tmp", False)
        raise AssertionError("no error")
    except ValueError:
        assert s.conf["backup_tmp"] and open(f.CONF).read() == '{"interval": 60,}'
    s = service(tmp, conf='{"interval": 60}')
    s.set_option("backup_tmp", False)
    assert json.load(open(f.CONF)) == {"interval": 60, "backup_tmp": False}

# a monitor that is gone and a window larger than the one left
t = f.target_for({"workspace": 0, "maximized": False, "fullscreen": False, "connector": "GONE", "w": 4000, "h": 3000,
                  "rel_x": 3000, "rel_y": -50}, [{"index": 0, "x": 0, "y": 0, "w": 1280, "h": 720}], {})
assert (t["x"], t["y"], t["w"], t["h"]) == (0, 0, 1280, 720)

# app names in systemd units
for unit, name in (("app-gnome-google\\x2dchrome-4790.scope", "google-chrome"), ("app-com.google.Chrome-4790.scope", "com.google.Chrome"),
                   ("app-flatpak-org.gimp.GIMP-12.scope", "org.gimp.GIMP"), ("dbus-:1.2-org.gnome.Nautilus@0.service", "org.gnome.Nautilus"),
                   ("snap.firefox.firefox-0a1b2c3d-1111-2222-3333-444455556666.scope", "firefox_firefox"),
                   ("vte-spawn-91ba342b.scope", None), ("gnome-terminal-server.service", None)):
    assert f.unit_app(unit) == name, (unit, f.unit_app(unit))

with tempfile.TemporaryDirectory() as tmp:
    # without the extension: a full snapshot of this session is kept, any other one may be replaced
    f.CURRENT = os.path.join(tmp, "current")
    assert not f.has_full_snapshot("now")
    for snap, kept in (({"session_key": "now"}, True), ({"session_key": "old"}, False),
                       ({"session_key": "now", "source": "processes"}, False)):
        with open(f.CURRENT, "w") as out:
            json.dump(snap, out)
        assert f.has_full_snapshot("now") is kept, snap

# a window saved without the extension is never moved
bus = FixedWorkspaces()
assert f.place_pass(bus, [{**saved[0], "unplaced": True}], {}, set(), clamp=True)[0] == 0 and bus.placed is None

# an app without a .desktop file must not raise: that used to abort the whole restore
assert f.desktop_id("no.such.App.desktop") is None and f.launch("no.such.App.desktop") is False
print("ok")
