#!/usr/bin/python3
"""fukugen: remembers the desktop (windows, workspaces, monitors, app state) and restores it.

The GNOME extension or Cinnamon applet (fukugen@fkg.local) is only a sensor/actuator on the compositor.
All logic lives here. Bus name: local.fkg.Fukugen on the session bus.
"""
import difflib
import glob
import hashlib
import json
import os
import pwd
import re
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time
from collections import Counter
from datetime import datetime

import gi
gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib  # noqa: E402
try:
    gi.require_version("GioUnix", "2.0")
    from gi.repository import GioUnix  # noqa: E402
    DesktopAppInfo = GioUnix.DesktopAppInfo
except (ValueError, ImportError):
    DesktopAppInfo = Gio.DesktopAppInfo

HOME = os.path.expanduser("~")
STATE = os.path.join(HOME, ".local/state/fukugen")
TMPBAK = os.path.join(STATE, "tmpfiles")
CONF = os.path.join(HOME, ".config/fukugen/config.json")
CURRENT = os.path.join(STATE, "current.json")
PREVIOUS = os.path.join(STATE, "previous.json")
RESUME_FILE = os.path.join(STATE, "vscode-resume.txt")

DEFAULTS = {
    "interval": 30,              # seconds between snapshots
    "auto_restore": True,        # restore previous session automatically at login
    "backup_tmp": True,          # copy /tmp files so they survive the boot wipe
    "tmp_max_file_mb": 5,
    "tmp_max_total_mb": 100,
    "tmp_max_age_days": 7,
    "resume_claude": True,       # reopen Claude Code in its folder + profile with its last session
    # Foreground commands that are safe to start again automatically. Everything else is only reported.
    "auto_run_patterns": [
        r"^(yarn|npm|pnpm|bun)( run)? (dev|start|serve|watch)\b",
        r"\b(vite|next dev|nuxt dev|webpack serve|nodemon|ts-node-dev)\b",
        r"manage\.py runserver", r"\buvicorn\b", r"\bflask run\b", r"docker compose up",
        r"^tail -f ",
    ],
}

SHELL_NAME, SHELL_PATH = "local.fkg.FukugenShell", "/local/fkg/FukugenShell"
OWN_NAME, OWN_PATH = "local.fkg.Fukugen", "/local/fkg/Fukugen"

# VS Code and its forks: their built-in terminals are saved too, and reopened by the companion extension in vscode/.
VSCODE_LIKE = re.compile(r"^(code|code-insiders|code_code|code-insiders_code-insiders|codium|vscodium|cursor|windsurf"
                         r"|com\.visualstudio\.code|com\.microsoft\.vscode(insiders)?|com\.vscodium\.codium)\.desktop$", re.I)
# Apps that are single-instance and restore their own windows: launch ONCE.
SELF_RESTORING = re.compile(r"^(jetbrains-.*|com\.jetbrains\..*|.*_(intellij-idea|pycharm|webstorm|phpstorm|goland|clion|rider).*"
                            r"|sublime_text|dev\.zed\.Zed)\.desktop$", re.I)
# Chromium based browsers: desktop id -> (profile folder below HOME, name at the end of window titles).
_CHROME, _CHROMIUM = (".config/google-chrome", "Google Chrome"), (".config/chromium", "Chromium")
_BRAVE, _EDGE = (".config/BraveSoftware/Brave-Browser", "Brave"), (".config/microsoft-edge", "Microsoft\u200b? Edge")
CHROMIUM = {
    "google-chrome.desktop": _CHROME, "google-chrome-stable.desktop": _CHROME, "com.google.Chrome.desktop": _CHROME,
    "chromium.desktop": _CHROMIUM, "chromium-browser.desktop": _CHROMIUM,
    "chromium_chromium.desktop": ("snap/chromium/common/chromium", "Chromium"),
    "brave-browser.desktop": _BRAVE, "com.brave.Browser.desktop": _BRAVE,
    "microsoft-edge.desktop": _EDGE, "com.microsoft.Edge.desktop": _EDGE,
    "vivaldi-stable.desktop": (".config/vivaldi", "Vivaldi"),
}

LOGIN_SHELL = pwd.getpwuid(os.getuid()).pw_shell or "/bin/sh"


def _shell_argv(script):
    """Run script in the user's own interactive shell and leave that shell open afterwards."""
    return [LOGIN_SHELL, "-ic", f"{script}; exec {shlex.quote(LOGIN_SHELL)}"]


def _terminal(*new_window, run=("-e",), quote=False):
    """Builds args(cwd, script): new_window opens a window in {cwd}, run comes before the command.
    quote: this terminal takes the whole command as one string."""
    def args(cwd, script=None):
        out = [a.replace("{cwd}", cwd) for a in new_window]
        if script:
            argv = _shell_argv(script)
            out += [*run, shlex.join(argv)] if quote else [*run, *argv]
        return out
    return args


# Terminal apps: desktop id -> arguments that open a NEW window in a given directory.
TERMINALS = {
    "org.gnome.Ptyxis.desktop": _terminal("--new-window", "-d", "{cwd}", run=("-x",), quote=True),
    "org.gnome.Terminal.desktop": _terminal("--window", "--working-directory={cwd}", run=("--",)),
    "org.gnome.Console.desktop": _terminal("--working-directory={cwd}", run=("--",)),
    "org.kde.konsole.desktop": _terminal("--separate", "--workdir", "{cwd}"),
    "kitty.desktop": _terminal("--directory", "{cwd}", run=()),
    "Alacritty.desktop": _terminal("--working-directory", "{cwd}"),
    "com.mitchellh.ghostty.desktop": _terminal("--gtk-single-instance=false", "--working-directory={cwd}"),
    "com.gexperts.Tilix.desktop": _terminal("--working-directory={cwd}", quote=True),
    "terminator.desktop": _terminal("--working-directory={cwd}", run=("-x",)),
    "xfce4-terminal.desktop": _terminal("--working-directory={cwd}", run=("-x",)),
}
SHELLS = ("zsh", "bash", "fish")

IFACE_XML = """
<node><interface name="local.fkg.Fukugen">
 <method name="Save"><arg type="s" direction="out"/></method>
 <method name="Restore"><arg type="s" direction="in" name="which"/><arg type="s" direction="out"/></method>
 <method name="List"><arg type="s" direction="out"/></method>
 <method name="Status"><arg type="s" direction="out"/></method>
 <method name="Discard"><arg type="s" direction="out"/></method>
 <method name="SetOption"><arg type="s" direction="in" name="key"/><arg type="b" direction="in" name="value"/><arg type="s" direction="out"/></method>
</interface></node>
"""


def log(*a):
    print(datetime.now().strftime("%H:%M:%S"), *a, flush=True)


def load_conf():
    c = dict(DEFAULTS)
    try:
        with open(CONF) as f:
            user = json.load(f)
        for k, v in user.items():       # a value of the wrong type would crash the service at every start
            if k in DEFAULTS and type(v) is not type(DEFAULTS[k]):
                log(f"config: ignoring {k}={v!r}, expected {type(DEFAULTS[k]).__name__}")
            else:
                c[k] = v
        c["interval"] = max(5, c["interval"])
    except FileNotFoundError:
        os.makedirs(os.path.dirname(CONF), exist_ok=True)
        with open(CONF, "w") as f:
            json.dump(DEFAULTS, f, indent=2)
    except Exception as e:
        log("config error, using defaults:", e)
    return c


def atomic_write(path, data):
    """Crash-safe write: temp file, fsync, rename, fsync directory."""
    d = os.path.dirname(path)
    os.makedirs(d, mode=0o700, exist_ok=True)
    tmp = path + ".tmp"
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    fd = os.open(d, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


# ---------------------------------------------------------------- process helpers
def proc_read(pid, name):
    try:
        with open(f"/proc/{pid}/{name}", "rb") as f:
            return f.read()
    except OSError:
        return b""


def proc_cmdline(pid):
    return [x for x in proc_read(pid, "cmdline").decode(errors="replace").split("\0") if x]


def proc_table():
    """One cheap pass over /proc: {pid: (ppid, comm)}."""
    table = {}
    for n in os.listdir("/proc"):
        if not n.isdigit():
            continue
        try:
            with open(f"/proc/{n}/stat", "rb") as f:
                raw = f.read()
        except OSError:
            continue
        left, _, right = raw.rpartition(b")")
        try:
            table[int(n)] = (int(right.split()[1]), left.split(b"(", 1)[1].decode(errors="replace"))
        except (IndexError, ValueError):
            continue
    return table


def own_process(pid):
    try:
        return os.stat(f"/proc/{pid}").st_uid == os.getuid()
    except OSError:
        return False


def descendants(roots, table):
    """roots plus every process below them."""
    kids = {}
    for pid, (ppid, _c) in table.items():
        kids.setdefault(ppid, []).append(pid)
    out, stack = set(), [r for r in roots if r]
    while stack:
        p = stack.pop()
        if p not in out:
            out.add(p)
            stack.extend(kids.get(p, ()))
    return out


# ---------------------------------------------------------------- bus helpers
class Bus:
    def __init__(self):
        self.conn = Gio.bus_get_sync(Gio.BusType.SESSION, None)

    def call(self, name, path, iface, method, params=None, timeout=5000):
        return self.conn.call_sync(name, path, iface, method, params, None,
                                   Gio.DBusCallFlags.NONE, timeout, None)

    def session_key(self, table=None):
        """boot id + desktop pid: changes on reboot and on logout/login, stable across daemon restarts."""
        boot = open("/proc/sys/kernel/random/boot_id").read().strip()
        table = table or proc_table()
        # Cinnamon can restart itself with all windows open, so its session process counts first (names end at 15 chars)
        for name in ("gnome-shell", "cinnamon-sessio", "cinnamon"):
            pids = [p for p, (_pp, c) in table.items()
                    if c == name and own_process(p)]        # not the login screen's or another user's
            if pids:
                return f"{boot}:{min(pids)}"
        return boot

    def shell_up(self):
        """Is the window-bridge extension currently loaded?"""
        try:
            return self.call("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                             "NameHasOwner", GLib.Variant("(s)", (SHELL_NAME,))).unpack()[0]
        except GLib.Error:
            return False

    def windows(self):
        return json.loads(self.call(SHELL_NAME, SHELL_PATH, SHELL_NAME, "GetWindows").unpack()[0])

    def place(self, spec):
        return self.call(SHELL_NAME, SHELL_PATH, SHELL_NAME, "PlaceWindow",
                         GLib.Variant("(s)", (json.dumps(spec),))).unpack()[0]

    def connectors(self):
        """{connector: (x, y)} for the logical monitors currently active."""
        for name in ("org.gnome.Mutter.DisplayConfig", "org.cinnamon.Muffin.DisplayConfig"):
            try:
                r = self.call(name, "/" + name.replace(".", "/"), name, "GetCurrentState")
            except GLib.Error as e:
                error = e.message
                continue
            _serial, _mons, logical, _props = r.unpack()
            return {m[0]: (lm[0], lm[1]) for lm in logical for m in lm[5]}
        log("DisplayConfig unavailable:", error)
        return {}


# ---------------------------------------------------------------- snapshot
def cwd_from_title(w):
    """Shell titles look like 'user@host:~/dir'; recover the directory from that."""
    m = re.match(r"^[^@\s]+@[^:\s]+:(.+)$", w.get("title") or "")
    if not m:
        return None
    path = os.path.expanduser(m.group(1).strip())
    return path if os.path.isdir(path) else None


def stat_fields(pid):
    try:
        with open(f"/proc/{pid}/stat", "rb") as f:
            r = f.read().rpartition(b")")[2].split()
        return {"ppid": int(r[1]), "pgrp": int(r[2]), "session": int(r[3]), "tpgid": int(r[5]), "start": int(r[19])}
    except (OSError, IndexError, ValueError):
        return None


def start_epoch(ticks):
    btime = next((int(l.split()[1]) for l in open("/proc/stat") if l.startswith("btime")), 0)
    return btime + ticks / os.sysconf("SC_CLK_TCK")


def proc_env(pid, key):
    for item in proc_read(pid, "environ").split(b"\0"):
        if item.startswith(key.encode() + b"="):
            return item.split(b"=", 1)[1].decode(errors="replace")
    return None


def strip_resume(args):
    """Drop any resume/continue flags (and a following session id) from claude's arguments."""
    out, skip = [], False
    for i, a in enumerate(args):
        if skip:
            skip = False
            continue
        if a in ("-r", "--resume"):
            skip = i + 1 < len(args) and not args[i + 1].startswith("-")
            continue
        if a in ("-c", "--continue") or a.startswith("--resume="):
            continue
        out.append(a)
    return out


def typed_command(argv):
    """The command as it was typed, which is what can be matched and run again."""
    if len(argv) == 1 and re.match(r"^(npm|pnpm|yarn|bun) ", argv[0]):     # npm rewrites its title to one string
        return argv[0].split()
    if len(argv) > 1 and os.path.basename(argv[0]) in ("node", "nodejs"):  # package managers run through node
        tool = re.sub(r"\.[cm]?js$", "", os.path.basename(argv[1]))
        tool = {"npm-cli": "npm", "npx-cli": "npx"}.get(tool, tool)
        if tool in ("npm", "npx", "pnpm", "yarn"):
            return [tool] + argv[2:]
    return argv


def foreground(shell_pid, conf):
    """What is the shell running right now? None when it sits at an empty prompt."""
    st = stat_fields(shell_pid)
    if not st or st["tpgid"] <= 0 or st["tpgid"] == st["pgrp"]:
        return None
    argv = proc_cmdline(st["tpgid"])
    if not argv:
        return None
    base = os.path.basename(argv[0])
    cmd = typed_command(argv)
    joined = " ".join(cmd)
    fg = {"pid": st["tpgid"], "argv": argv, "cmd": cmd, "cwd": None}
    try:
        fg["cwd"] = os.readlink(f"/proc/{st['tpgid']}/cwd")
    except OSError:
        pass
    node_claude = base == "node" and len(argv) > 1 and os.path.basename(argv[1]) in ("claude", "cli.js") and "claude" in argv[1]
    if base == "claude" or node_claude:
        fg["kind"] = "claude"
        fg["config_dir"] = proc_env(st["tpgid"], "CLAUDE_CONFIG_DIR") or os.path.join(HOME, ".claude")
        fg["started"] = start_epoch((stat_fields(st["tpgid"]) or st)["start"])
    elif any(re.search(pt, joined) for pt in conf.get("auto_run_patterns", [])):
        fg["kind"] = "dev"
    else:
        fg["kind"] = "other"
    return fg


def assign_claude_sessions(entries):
    """Find the Claude session of each running claude process.
    Claude records <profile>/sessions/<pid>.json with the exact session id. If that session never got a
    message (no transcript yet), fall back to the last session saved in that folder and profile."""
    def transcript(cfg, sid):
        try:
            for d in os.listdir(os.path.join(cfg, "projects")):
                if os.path.exists(os.path.join(cfg, "projects", d, sid + ".jsonl")):
                    return True
        except OSError:
            pass
        return False

    live = {}                                   # session ids owned by any running claude, per profile
    for fg in entries:
        try:
            with open(os.path.join(fg["config_dir"], "sessions", f"{fg['pid']}.json")) as f:
                fg["session_id"] = json.load(f).get("sessionId")
        except (OSError, ValueError):
            fg["session_id"] = None
        live.setdefault(fg["config_dir"], set()).add(fg["session_id"])
    for cfg in list(live):                      # also count claude processes we did not enumerate (e.g. other terminals)
        try:
            for name in os.listdir(os.path.join(cfg, "sessions")):
                if name.endswith(".json") and name[:-5].isdigit() and os.path.exists(f"/proc/{name[:-5]}"):
                    with open(os.path.join(cfg, "sessions", name)) as f:
                        live[cfg].add(json.load(f).get("sessionId"))
        except (OSError, ValueError):
            pass
    taken = set()
    for fg in entries:                          # exact sessions first
        if fg["session_id"] and transcript(fg["config_dir"], fg["session_id"]):
            taken.add((fg["config_dir"], fg["session_id"]))
        else:
            fg["session_id"] = None
    for fg in sorted((e for e in entries if not e["session_id"]), key=lambda e: e["started"]):
        cfg, cwd = fg["config_dir"], fg.get("cwd") or ""
        d = os.path.join(cfg, "projects", re.sub(r"[^A-Za-z0-9]", "-", cwd))
        try:
            files = sorted((f for f in os.listdir(d) if f.endswith(".jsonl")),
                           key=lambda f: os.path.getmtime(os.path.join(d, f)), reverse=True)
        except OSError:
            files = []
        for f in files:
            sid = f[:-6]
            if sid not in live.get(cfg, set()) and (cfg, sid) not in taken:
                fg["session_id"] = sid
                taken.add((cfg, sid))
                break


def build_resume_script(fg, conf, offer=False):
    """Shell command that brings the saved foreground program back, or None (only reported).
    offer=True: the user has to press Enter before it runs, so any command qualifies, not just safe ones."""
    if fg["kind"] == "claude" and conf.get("resume_claude"):
        args = strip_resume(fg["argv"][1:] if os.path.basename(fg["argv"][0]) == "claude" else [])
        if fg.get("session_id"):
            args += ["--resume", fg["session_id"]]
        cmd = "claude " + " ".join(shlex.quote(a) for a in args)
        return f"env CLAUDE_CONFIG_DIR={shlex.quote(fg['config_dir'])} {cmd}".strip()
    if fg["kind"] == "dev" or (offer and fg["kind"] == "other"):
        return " ".join(shlex.quote(a) for a in fg.get("cmd") or typed_command(fg["argv"]))
    return None


def shell_candidates(roots, table):
    """[(pid, cwd)] of the shells a person sees in a terminal below roots, oldest first. Helper shells that programs
    start for themselves have no terminal, are not session leaders, or run a single `-c` command."""
    out = []
    for q in sorted(descendants(roots, table)):
        if table.get(q, (0, ""))[1] not in SHELLS:
            continue
        st = stat_fields(q)
        if not st or st["session"] != q or st["tpgid"] <= 0 or "-c" in proc_cmdline(q):
            continue
        try:
            out.append((q, os.readlink(f"/proc/{q}/cwd")))
        except OSError:
            pass
    return out


def terminal_details(wins, table, conf):
    """Fill in cwd and fg (foreground program) of terminal windows. A process that owns a single window is read
    directly. When one server owns several windows, only the title tells which shell belongs to which window."""
    groups = {}
    for w in wins:
        if w.get("app_id") in TERMINALS and w.get("pid"):
            groups.setdefault(w["pid"], []).append(w)
    for pid, ws in groups.items():
        # Ptyxis runs its shells under a separate agent process
        shells = shell_candidates([pid], table) or (
            shell_candidates([p for p, (_pp, c) in table.items() if c == "ptyxis-agent"], table)
            if ws[0]["app_id"] == "org.gnome.Ptyxis.desktop" else [])
        if len(ws) == 1 and shells:
            title = ws[0].get("title") or ""
            path, m = cwd_from_title(ws[0]), re.match(r"^(.*?)\s:\s", title)     # Konsole: 'dir : program'
            pick = next((s for s in shells if s[1] == path), None) or next(
                (s for s in shells if m and os.path.basename(s[1].rstrip("/")) == m.group(1)), shells[0])
            ws[0].update(cwd=pick[1], fg=foreground(pick[0], conf))
            continue
        for w in ws:
            w["cwd"] = cwd_from_title(w)
            same = [s for s in shells if s[1] == w["cwd"]]
            if same:
                shells.remove(same[0])
                if len(same) == 1:
                    w["fg"] = foreground(same[0][0], conf)
        rest = [w for w in ws if not w["cwd"]]          # a program changed the title: use the shells left over
        for w, s in zip(rest, shells):
            w["cwd"] = s[1]
            if len(rest) == len(shells) == 1:
                w["fg"] = foreground(s[0], conf)


def recent_files():
    """Existing files from the desktop's recent documents list, which most document apps feed."""
    path = os.path.join(HOME, ".local/share/recently-used.xbel")
    try:
        mtime = os.path.getmtime(path)
        if _recent.get("mtime") != mtime:
            bm = GLib.BookmarkFile.new()
            bm.load_from_file(path)
            uris = bm.get_uris()
            uris = uris[0] if uris and isinstance(uris[0], list) else uris
            _recent.update(mtime=mtime, files=[f for f in (Gio.File.new_for_uri(u).get_path() for u in uris) if f])
        return _recent["files"]
    except (OSError, GLib.Error):
        return []


def document_for(title):
    """The recent file whose name is shown in a window title, or None."""
    hits = [f for f in recent_files() if len(os.path.basename(f)) > 4 and os.path.basename(f) in (title or "")]
    # the longest name wins ('my report.odt' over 'report.odt'), then the newest entry
    return next((f for f in sorted(reversed(hits), key=lambda f: -len(os.path.basename(f))) if os.path.isfile(f)), None)


INTERPRETERS = ("python", "python3", "node", "java", "sh", "bash", "zsh", "perl", "ruby")
_blob_cache = {}
_recent = {}


def chrome_profiles(base):
    """(profiles with open windows, all profiles) from the browser's Local State."""
    try:
        with open(os.path.join(base, "Local State")) as f:
            prof = json.load(f)["profile"]
        return list(prof.get("last_active_profiles") or []), list(prof.get("info_cache", {}))
    except (OSError, ValueError, KeyError):
        return [], []


def _session_blob(base, profile):
    """Tail of the newest session files of one profile (cached until the file changes)."""
    files = glob.glob(os.path.join(base, profile, "Sessions", "*"))
    files = sorted(files, key=lambda f: os.path.getmtime(f))[-2:]
    out = []
    for f in files:
        try:
            key = (f, os.path.getmtime(f))
            if key not in _blob_cache:
                with open(f, "rb") as fh:
                    fh.seek(0, os.SEEK_END)
                    fh.seek(max(0, fh.tell() - 2_000_000))
                    _blob_cache[key] = fh.read()
                if len(_blob_cache) > 8:
                    _blob_cache.pop(next(iter(_blob_cache)))
            out.append(_blob_cache[key])
        except OSError:
            continue
    return b"".join(out)


def chrome_profile_for(app_id, title):
    """Which browser profile owns a window? Chromium stores every tab title in its profile's session files."""
    t = re.sub(r"^\(\d+\)\s*", "", title or "")
    folder, name = CHROMIUM[app_id]
    base = os.path.join(HOME, folder)
    t = re.sub(rf"\s+-\s+{name}.*$", "", t).strip()[:40]
    if len(t) < 4:
        return None
    active, all_profiles = chrome_profiles(base)
    cands = active or all_profiles
    hits = [pr for pr in cands if (lambda b: t.encode("utf-16le") in b or t.encode() in b)(_session_blob(base, pr))]
    if len(hits) == 1:
        return hits[0]
    if not hits and len(cands) == 1:
        return cands[0]
    return None


def carry_args(w):
    """Arguments worth passing when relaunching an app: profile flags and files/folders that still exist."""
    cl = w.get("cmdline") or [""]
    out, i = [], 1
    skip_paths = os.path.basename(cl[0]) in INTERPRETERS
    while i < len(cl):
        a = cl[i]
        if re.match(r"^(--profile-directory=|--user-data-dir=|--profile=)", a):
            out.append(a)
        elif a == "-P" and i + 1 < len(cl):
            out += [a, cl[i + 1]]
            i += 1
        elif not w.get("document") and not skip_paths and not a.startswith("-") and os.path.isabs(a) and os.path.exists(a):
            out.append(a)
        i += 1
    return out + ([w["document"]] if w.get("document") and os.path.isfile(w["document"]) else [])


# Terminal process names (the kernel cuts them at 15 characters) -> desktop id.
TERMINAL_PROCS = {
    "gnome-terminal-": "org.gnome.Terminal.desktop", "ptyxis-agent": "org.gnome.Ptyxis.desktop",
    "kgx": "org.gnome.Console.desktop", "konsole": "org.kde.konsole.desktop", "kitty": "kitty.desktop",
    "alacritty": "Alacritty.desktop", "ghostty": "com.mitchellh.ghostty.desktop",
    "tilix": "com.gexperts.Tilix.desktop", "terminator": "terminator.desktop", "xfce4-terminal": "xfce4-terminal.desktop",
}
# Apps that move themselves into a unit named differently from the desktop entry their windows use.
UNIT_ALIASES = {"com.google.Chrome": "google-chrome"}


def unit_app(unit):
    """The app name in a systemd unit that a desktop started an app in, or None."""
    m = (re.match(r"^app-(?:gnome-|cinnamon-|flatpak-)?(.+)-\d+\.scope$", unit)
         or re.match(r"^snap\.([^.]+\.[^.]+?)[-.][0-9a-f]{8}-[0-9a-f-]+\.scope$", unit)
         or re.match(r"^dbus-:[\d.]+-(.+)@\d+\.service$", unit))
    if not m:
        return None
    name = re.sub(r"\\x([0-9a-f]{2})", lambda x: chr(int(x.group(1), 16)), m.group(1))
    return name.replace(".", "_", 1) if unit.startswith("snap.") else name


def running_apps(table):
    """{desktop id: [pids]} of the apps a person started, read from the systemd units of our processes."""
    units = {}
    for pid in table:
        if not own_process(pid):
            continue
        name = unit_app((proc_read(pid, "cgroup") or b"").decode(errors="replace").strip().rsplit("/", 1)[-1])
        if name:
            units.setdefault(name, []).append(pid)
    apps = {}
    for name, pids in units.items():
        did = desktop_id(UNIT_ALIASES.get(name, name)) or desktop_id(name)
        info = app_info(did) if did else None
        if info and info.should_show():     # hidden entries are background helpers
            apps.setdefault(did, []).extend(pids)
    return apps


def collect_processes(bus, conf, table):
    """A snapshot without the extension: running apps and terminals, with no monitor, workspace or position."""
    wins, code_pids = [], set()

    def add(app, pid, **more):
        wins.append({"id": str(len(wins) + 1), "app_id": app, "title": "", "pid": pid, "cmdline": proc_cmdline(pid),
                     "workspace": 0, "connector": None, "unplaced": True, "cwd": None, "fg": None, **more})

    for did, pids in sorted(running_apps(table).items()):
        if did in TERMINALS:
            continue
        if VSCODE_LIKE.match(did):
            code_pids.update(pids)
        add(did, min(pids))
    seen = set()
    for pid, (_pp, comm) in sorted(table.items()):
        did = TERMINAL_PROCS.get(comm)
        if not did or not own_process(pid):
            continue
        for shell, cwd in shell_candidates([pid], table):     # each tab comes back as its own window
            if shell not in seen:
                seen.add(shell)
                add(did, pid, cwd=cwd, fg=foreground(shell, conf))
    code_terms = [{"cwd": cwd, "fg": foreground(q, conf)} for q, cwd in shell_candidates(code_pids, table)
                  if q not in seen]
    claudes = [t["fg"] for t in code_terms + wins if t.get("fg") and t["fg"]["kind"] == "claude"]
    assign_claude_sessions(claudes)
    return {
        "version": 1,
        "source": "processes",
        "saved_at": datetime.now().isoformat(timespec="seconds"),
        "boot_id": open("/proc/sys/kernel/random/boot_id").read().strip(),
        "session_key": bus.session_key(table),
        "windows": wins,
        "code_terminals": code_terms,
    }


def has_full_snapshot(session_key):
    """Did the extension already save this session? GNOME unloads it on the lock screen: keep what it saw."""
    try:
        with open(CURRENT) as f:
            cur = json.load(f)
        return cur.get("source") != "processes" and cur.get("session_key") == session_key
    except (OSError, ValueError, AttributeError):
        return False


def collect(bus, conf, table, chrome_cache):
    data = bus.windows()
    mons = {m["index"]: m for m in data["monitors"]}
    conns = bus.connectors()
    xy_to_conn = {v: k for k, v in conns.items()}
    wins = []
    for w in sorted(data["windows"], key=lambda w: int(w["id"])):   # the Shell reports stacking order, which changes on focus
        m = mons.get(w["monitor"], data["monitors"][0])
        w = dict(w)
        w["connector"] = xy_to_conn.get((m["x"], m["y"]))
        w["rel_x"], w["rel_y"] = w["x"] - m["x"], w["y"] - m["y"]
        w["cmdline"] = proc_cmdline(w["pid"]) if w.get("pid") else []
        app = w.get("app_id") or ""
        if app in CHROMIUM:
            prof, tries = chrome_cache.get(w["id"], (None, 0))
            if prof is None and tries < 5:          # a window never changes profile, so look once it has a usable title
                prof = chrome_profile_for(app, w.get("title"))
                chrome_cache[w["id"]] = (prof, tries + 1 if prof is None else tries)
            w["chrome_profile"] = prof
        w["cwd"], w["fg"] = None, None
        if not (app in CHROMIUM or app in TERMINALS or VSCODE_LIKE.match(app)):
            w["document"] = document_for(w.get("title"))
        wins.append(w)
    terminal_details(wins, table, conf)
    # Terminals inside VS Code: one process tree per app instance, so keep them as a flat list.
    code_pids = {w["pid"] for w in wins if VSCODE_LIKE.match(w.get("app_id") or "") and w.get("pid")}
    # A terminal app started from VS Code is below it in the process tree, but it has its own window.
    own_window = descendants([w["pid"] for w in wins if w.get("app_id") in TERMINALS], table)
    code_terms = [{"cwd": cwd, "fg": foreground(q, conf)} for q, cwd in shell_candidates(code_pids, table)
                  if q not in own_window]
    claudes = [t["fg"] for t in code_terms if t["fg"] and t["fg"]["kind"] == "claude"]
    claudes += [w["fg"] for w in wins if w.get("fg") and w["fg"]["kind"] == "claude"]
    assign_claude_sessions(claudes)
    return {
        "version": 1,
        "saved_at": datetime.now().isoformat(timespec="seconds"),
        "boot_id": open("/proc/sys/kernel/random/boot_id").read().strip(),
        "session_key": bus.session_key(table),
        "monitors": data["monitors"],
        "connectors": {k: list(v) for k, v in conns.items()},
        "n_workspaces": data["n_workspaces"],
        "windows": wins,
        "code_terminals": code_terms,
    }


def backup_tmp(snap, conf, table):
    """Copy /tmp files that tracked apps hold open (plus fresh top-level user files)."""
    if not conf["backup_tmp"]:
        return
    max_file = conf["tmp_max_file_mb"] * 1024 * 1024
    max_total = conf["tmp_max_total_mb"] * 1024 * 1024
    skip = re.compile(r"(\.lock$|\.sock$|\.pid$|\.X11|\.ICE|\.font-unix|snap-private-tmp|systemd-private|/claude-)")
    cand = set()
    pids = descendants([w["pid"] for w in snap["windows"] if w.get("pid")], table)
    for p in pids:
        try:
            for fd in os.listdir(f"/proc/{p}/fd"):
                try:
                    t = os.readlink(f"/proc/{p}/fd/{fd}")
                except OSError:
                    continue
                if t.startswith("/tmp/") and not t.endswith(" (deleted)"):
                    cand.add(t)
        except OSError:
            continue
    cutoff = time.time() - conf["tmp_max_age_days"] * 86400
    try:
        for n in os.listdir("/tmp"):
            fp = os.path.join("/tmp", n)
            try:
                st = os.lstat(fp)
            except OSError:
                continue
            if os.path.isfile(fp) and not os.path.islink(fp) and st.st_uid == os.getuid() and st.st_mtime > cutoff:
                cand.add(fp)
    except OSError:
        pass
    total, manifest = 0, {}
    for fp in sorted(cand):
        try:
            st = os.stat(fp)
            if skip.search(fp) or not os.path.isfile(fp) or st.st_size > max_file or st.st_uid != os.getuid():
                continue
            if total + st.st_size > max_total:
                break
            dest = os.path.join(TMPBAK, fp.lstrip("/"))
            if not (os.path.exists(dest) and os.stat(dest).st_mtime == st.st_mtime
                    and os.stat(dest).st_size == st.st_size):
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                shutil.copy2(fp, dest)
            total += st.st_size
            manifest[fp] = dest
        except OSError:
            continue
    # drop backups of files that are gone AND older than the retention window (a closed temp file is
    # exactly what you want back after a crash, so don't prune on the first scan that misses it)
    for root, _d, files in os.walk(TMPBAK):
        for f in files:
            bak = os.path.join(root, f)
            orig = "/" + os.path.relpath(bak, TMPBAK)
            try:
                if orig not in manifest and os.stat(bak).st_mtime < cutoff:
                    os.unlink(bak)
            except OSError:
                pass
            else:
                if orig not in manifest and os.path.exists(bak):
                    manifest[orig] = bak
    atomic_write(os.path.join(STATE, "tmp-manifest.json"), json.dumps(manifest, indent=1))


def restore_tmp():
    n = 0
    try:
        with open(os.path.join(STATE, "tmp-manifest.json")) as f:
            manifest = json.load(f)
    except Exception:
        return 0
    for orig in manifest:
        bak = os.path.join(TMPBAK, orig.lstrip("/"))      # derived, so moving the state folder cannot break it
        if not os.path.exists(orig) and os.path.exists(bak):
            try:
                os.makedirs(os.path.dirname(orig), exist_ok=True)
                shutil.copy2(bak, orig)
                n += 1
            except OSError:
                pass
    return n


# ---------------------------------------------------------------- matching / restore
def key_of(w):
    a = w.get("app_id")
    if a and not a.startswith("window:"):
        return a
    return w.get("wm_class")


def app_info(app_id):
    """The installed .desktop entry, or None (PyGObject raises TypeError for an unknown id)."""
    try:
        return DesktopAppInfo.new(app_id)
    except TypeError:
        return None


def desktop_id(key):
    """Resolve an app key (desktop id or wm_class) to an installed .desktop id, or None."""
    if not key:
        return None
    for cand in (key, key + ".desktop"):
        if cand.endswith(".desktop") and app_info(cand):
            return cand
    for info in Gio.AppInfo.get_all():
        try:
            if info.get_startup_wm_class() == key:
                return info.get_id()
        except Exception:
            pass
    return None


def match(saved, live):
    """Pair saved windows to live windows. Returns {saved_index: live_window}."""
    pairs = []
    for i, s in enumerate(saved):
        for l in live:
            if key_of(s) != key_of(l):
                continue
            score = difflib.SequenceMatcher(None, s.get("title") or "", l.get("title") or "").ratio()
            pairs.append((score, -abs(int(s["id"]) - int(l["id"])), i, l["id"], l))
    pairs.sort(key=lambda t: (t[0], t[1]), reverse=True)
    out, used = {}, set()
    for _sc, _o, i, lid, l in pairs:
        if i in out or lid in used:
            continue
        out[i] = l
        used.add(lid)
    return out


def resolve(saved, live, bound):
    """Windows we launched ourselves are bound by id; the rest are matched by app + title."""
    live_by = {l["id"]: l for l in live}
    out = {i: live_by[lid] for i, lid in bound.items() if lid in live_by}
    rest_s = [i for i in range(len(saved)) if i not in out]
    used = {l["id"] for l in out.values()}
    rest_l = [l for l in live if l["id"] not in used]
    for k, l in match([saved[i] for i in rest_s], rest_l).items():
        out[rest_s[k]] = l
    return out


_launch_seq = [0]


def launch(app_id, extra=None, cwd=None):
    info = app_info(app_id)
    if not info:
        log("no desktop file for", app_id)
        return False
    cmd = [t for t in shlex.split(info.get_commandline()) if not re.fullmatch(r"%[a-zA-Z]", t)]
    cmd += extra or []
    _launch_seq[0] += 1
    unit = f"app-fukugen-{re.sub(r'[^A-Za-z0-9]', '', app_id)[:30]}-{os.getpid()}-{_launch_seq[0]}.scope"
    # Own transient scope so apps never live in (or die with) fukugen.service.
    full = ["systemd-run", "--user", "--scope", "--slice=app.slice", "--collect", "--quiet",
            f"--unit={unit}", "--"] + cmd
    log("launch:", " ".join(cmd))
    subprocess.Popen(full, cwd=cwd or HOME, start_new_session=True,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return True


def target_for(s, bus_mons, conn_now):
    """Absolute geometry + monitor index for a saved window on the *current* monitor layout."""
    mon = None
    xy = conn_now.get(s.get("connector"))
    if xy:
        mon = next((m for m in bus_mons if (m["x"], m["y"]) == tuple(xy)), None)
    if mon is None:
        mon = bus_mons[0]
    w = min(s["w"], mon["w"])
    h = min(s["h"], mon["h"])
    x = mon["x"] + min(max(s["rel_x"], 0), mon["w"] - w)
    y = mon["y"] + min(max(s["rel_y"], 0), mon["h"] - h)
    return {"workspace": s["workspace"], "monitor": mon["index"], "x": x, "y": y, "w": w, "h": h,
            "maximized": s["maximized"], "fullscreen": s["fullscreen"]}


def place_pass(bus, saved, bound, placed_ids, clamp):
    """Place every resolvable window whose target workspace exists (or clamp it). Returns #placed now."""
    data = bus.windows()
    conn_now = bus.connectors()
    n_ws = data["n_workspaces"]
    dynamic = data.get("dynamic", True)     # with a fixed number of workspaces a missing one never appears
    res = resolve(saved, data["windows"], bound)
    count = 0
    for i in sorted(res, key=lambda k: saved[k]["workspace"]):
        l = res[i]
        if saved[i].get("unplaced") or l["id"] in placed_ids:
            continue
        t = target_for(saved[i], data["monitors"], conn_now)
        if t["workspace"] >= n_ws:
            if dynamic and not clamp:
                continue            # target workspace doesn't exist yet; an earlier window will create it
            t["workspace"] = n_ws - 1
        t["id"] = l["id"]
        if bus.place(t):
            log(f"placed {key_of(saved[i])} cwd={saved[i].get('cwd')} -> ws{t['workspace']} mon{t['monitor']} "
                f"({t['x']},{t['y']},{t['w']},{t['h']})")
            placed_ids.add(l["id"])
            count += 1
            if dynamic and t["workspace"] == n_ws - 1:
                n_ws += 1           # filling the last (empty) workspace makes GNOME append a new one
    return count, data["windows"]


def write_vscode_offers(snap, conf):
    """Terminals for the VS Code extension to reopen, and commands for the zsh hook to offer. One line each:
    number, 1 if the command is safe to run without asking, folder, command (may be empty), separated by tabs.
    Written FIRST, before any app starts, so VS Code already finds them. Returns the number of terminals."""
    lines = []
    for t in snap.get("code_terminals", []):
        safe = build_resume_script(t["fg"], conf) if t.get("fg") else None
        script = safe or (build_resume_script(t["fg"], conf, offer=True) if t.get("fg") else None) or ""
        if re.search(r"[\t\n]", script):
            safe, script = None, ""
        if not re.search(r"[\t\n]", t["cwd"]):
            lines.append(f"{len(lines)}\t{int(bool(safe))}\t{t['cwd']}\t{script}")
    shutil.rmtree(os.path.join(STATE, "vscode-resume.claimed"), ignore_errors=True)
    if lines:
        atomic_write(RESUME_FILE, "\n".join(lines) + "\n")
    elif os.path.exists(RESUME_FILE):
        os.unlink(RESUME_FILE)
    return len(lines)


def restore_chrome(bus, did, saved, idxs, report):
    """One launch per browser profile that has pending windows, one after another (Chrome's singleton
    handles one request at a time). Every launch names its profile so the profile picker never appears."""
    def mine():         # windows of this browser: one install can use several desktop ids
        return [l for l in bus.windows()["windows"] if CHROMIUM.get(key_of(l)) == CHROMIUM[did]]
    live = mine()
    live_profiles = {chrome_profile_for(key_of(l), l.get("title")) for l in live}
    todo = []
    for i in idxs:
        pr = saved[i].get("chrome_profile")
        if pr not in todo and pr not in live_profiles and (pr or not live):
            todo.append(pr)
    for pr in todo:
        args = ([f"--profile-directory={pr}"] if pr else []) + ["--restore-last-session"]
        before = len(mine())
        launch(did, args)
        for _ in range(50):
            time.sleep(0.5)
            if len(mine()) > before:
                break
        else:
            report.append(f"{CHROMIUM[did][1]} profile {pr or '(default)'}: no new window appeared within 25 s")
        time.sleep(1.5)


def do_restore(bus, snap, report, conf):
    """Restore a snapshot. Returns the number of windows that could not be brought back."""
    n_offers = write_vscode_offers(snap, conf)
    saved = [w for w in snap["windows"] if key_of(w)]
    saved.sort(key=lambda w: (w["workspace"], w["connector"] or "", int(w["id"])))
    n = restore_tmp()
    if n:
        report.append(f"restored {n} /tmp file(s)")
    for _ in range(120):
        if bus.shell_up():
            break
        time.sleep(1)
    else:
        report.append("extension not reachable; nothing restored")
        return len(saved)

    live = bus.windows()["windows"]
    bound = {}
    matched = resolve(saved, live, bound)           # already-open windows count as restored
    pending = [i for i in range(len(saved)) if i not in matched]

    by_app = {}
    for i in pending:
        by_app.setdefault(key_of(saved[i]), []).append(i)
    live_keys = {key_of(l) for l in live}
    gstate = {}                                     # generic apps: launched from the loop below
    chrome_jobs = []
    lost = 0                                        # windows known to be unrestorable: do not wait for them
    for app, idxs in by_app.items():
        did = desktop_id(app)
        if not did:
            report.append(f"{app}: no .desktop file found, cannot relaunch")
            lost += len(idxs)
            continue
        if did in TERMINALS:
            for i in idxs:
                known = {l["id"] for l in bus.windows()["windows"]}
                cwd = saved[i].get("cwd") or HOME
                if not os.path.isdir(cwd):
                    cwd = HOME
                fg = saved[i].get("fg")
                script = build_resume_script(fg, conf) if fg else None
                if script:
                    report.append(f"{os.path.basename(cwd)}: resuming {fg['kind']}")
                elif fg and fg["kind"] == "other":
                    report.append(f"{os.path.basename(cwd)}: was running `{' '.join(fg['argv'])[:60]}` (not restarted)")
                launch(did, TERMINALS[did](cwd, script), cwd)
                for _ in range(40):                 # bind the first new window to this saved entry
                    new = [l for l in bus.windows()["windows"] if key_of(l) == app and l["id"] not in known
                           and l["id"] not in bound.values()]
                    if new:
                        bound[i] = new[0]["id"]
                        break
                    time.sleep(0.25)
        elif did in CHROMIUM:
            chrome_jobs.append((did, idxs))
        elif VSCODE_LIKE.match(did) or SELF_RESTORING.match(did):
            if app not in live_keys:
                launch(did)
        else:
            gstate[app] = {"did": did, "idxs": idxs, "base": sum(1 for l in live if key_of(l) == app),
                           "launches": 0, "t": 0.0, "last_cur": 0, "gave_up": False}
    chrome_thread = None
    if chrome_jobs:
        def browsers():
            for did, idxs in chrome_jobs:
                restore_chrome(bus, did, saved, idxs, report)
        chrome_thread = threading.Thread(target=browsers, daemon=True)
        chrome_thread.start()

    # Place phase: place windows as they appear; open extra windows of apps that need several.
    deadline = time.time() + 120
    done_at = None
    placed_ids = set()
    while time.time() < deadline:
        _n, wins = place_pass(bus, saved, bound, placed_ids, clamp=False)
        cnt = Counter(key_of(l) for l in wins)
        now = time.time()
        for app, g in gstate.items():
            if g["gave_up"]:
                continue
            cur, target = cnt[app], g["base"] + len(g["idxs"])
            if cur >= target:
                continue
            if g["launches"] == 1 and cur == g["base"]:        # first launch has not produced a window yet
                if now - g["t"] > 40:
                    g["gave_up"] = True
                    lost += target - cur
                    report.append(f"{app}: no window appeared after launch")
                continue
            if g["launches"] >= 1:
                if now - g["t"] < 15:
                    continue
                if cur <= g["last_cur"]:
                    g["gave_up"] = True
                    lost += target - cur
                    report.append(f"{app}: {target - cur} window(s) not opened (app opens one window only)")
                    continue
            idx = g["idxs"][min(g["launches"], len(g["idxs"]) - 1)]
            launch(g["did"], carry_args(saved[idx]))
            g.update(launches=g["launches"] + 1, t=now, last_cur=cur)
        waiting = any(not g["gave_up"] and cnt[a] < g["base"] + len(g["idxs"]) for a, g in gstate.items())
        waiting = waiting or (chrome_thread is not None and chrome_thread.is_alive())
        unplaced = sum(1 for w in saved if w.get("unplaced"))
        if len(placed_ids) >= len(saved) - lost - unplaced and not waiting:
            done_at = done_at or time.time()
            if time.time() - done_at > 4:   # apps sometimes re-position themselves right after mapping
                break
        time.sleep(0.5)
    if chrome_thread is not None:
        chrome_thread.join(timeout=30)
    place_pass(bus, saved, bound, placed_ids, clamp=True)   # stragglers: clamp to the last workspace

    # Second pass: re-assert placement once the apps settled.
    time.sleep(1.5)
    place_pass(bus, saved, bound, set(), clamp=True)
    final = resolve(saved, bus.windows()["windows"], bound)
    report.insert(0, f"restored {len(final)}/{len(saved)} windows")
    for i, w in enumerate(saved):
        if i not in final:
            report.append(f"  missing: {key_of(w)} \"{(w.get('title') or '')[:50]}\" (ws {w['workspace']}, {w['connector']})")
    if n_offers:
        report.append(f"{n_offers} VS Code terminal(s) handed to the editor")
    return len(saved) - len(final)


# ---------------------------------------------------------------- service
class Service:
    def __init__(self):
        self.conf = load_conf()
        self.bus = Bus()
        self.restoring = False
        self.shutting_down = False
        self.client_path = None
        self.save_lock = threading.Lock()
        self.tmp_lock = threading.Lock()
        self.last_fp = None
        self.chrome_cache = {}
        self.last_tmp = 0
        self.last_save = None
        self.last_count = 0
        self.last_error = None
        for d in (STATE, TMPBAK):
            os.makedirs(d, mode=0o700, exist_ok=True)
        os.chmod(STATE, 0o700)          # snapshots contain window titles (documents, URLs): keep private
        self._promote_previous()

    def _promote_previous(self):
        """A new session (reboot, login, Shell restart) turns the old rolling snapshot into 'previous'.
        A near-empty old session never overwrites a richer 'previous' (two power cuts in a row)."""
        try:
            with open(CURRENT) as f:
                cur = json.load(f)
            n_cur = len(cur.get("windows", []))
            new_session = cur.get("session_key", cur.get("boot_id")) != self.bus.session_key()
            n_prev = (self._meta(PREVIOUS) or {}).get("windows", -1)     # missing or damaged: replace it
            if not n_cur or not new_session:    # same session: this snapshot is not a "previous" one
                return
            if n_cur <= 2 and n_prev > n_cur:
                log(f"keeping richer previous.json ({n_prev} windows) over sparse last session ({n_cur})")
                return
            atomic_write(PREVIOUS, json.dumps(cur, indent=1))
            log(f"promoted last session ({n_cur} windows) to previous.json")
        except FileNotFoundError:
            pass
        except Exception as e:
            log("promote failed:", e)

    def save(self, force_hist=False, wait=0, backup=True):
        """Take a snapshot. The message starts with "saved" only on success. wait: seconds to wait for a running save."""
        if self.restoring:
            return "a restore is running, try again when it finishes"
        if self.shutting_down:
            return "the session is ending"
        if not self.save_lock.acquire(timeout=wait):
            return "another save is still running, try again in a moment"
        try:
            msg, snap, table = self._save(force_hist)
        finally:
            self.save_lock.release()
        if snap and backup:             # after the lock is free: copying files must never block a save
            self._backup_tmp(snap, table)
        return msg

    def _backup_tmp(self, snap, table):
        if time.time() - self.last_tmp < 300 or not self.tmp_lock.acquire(blocking=False):
            return
        try:
            backup_tmp(snap, self.conf, table)
        except Exception as e:
            log("tmp backup failed:", e)
        finally:
            self.last_tmp = time.time()
            self.tmp_lock.release()

    def _save(self, force_hist):
        """(message, snapshot, process table); the snapshot is None when nothing was saved."""
        try:
            table = proc_table()
            if self.bus.shell_up():
                snap = collect(self.bus, self.conf, table, self.chrome_cache)
            elif has_full_snapshot(self.bus.session_key(table)):
                return "extension not running; keeping the previous snapshot", None, None
            else:
                snap = collect_processes(self.bus, self.conf, table)
            if not snap["windows"]:
                self.last_error = None
                return "no windows open; keeping the previous snapshot", None, None
            fp = hashlib.sha1(json.dumps({k: v for k, v in snap.items() if k != "saved_at"},
                                         sort_keys=True).encode()).hexdigest()
            changed = fp != self.last_fp
            if changed or force_hist:           # one rolling file: the new snapshot replaces the old one
                atomic_write(CURRENT, json.dumps(snap, indent=1))
                self.last_fp = fp
        except Exception as e:
            log("save failed:", e)
            self.last_error = str(e)
            return f"save failed: {e}", None, None
        self.last_error = None
        self.last_save = snap["saved_at"]
        self.last_count = len(snap["windows"])
        return (f"saved {self.last_count} windows at {snap['saved_at']}" + ("" if changed else " (no changes)"),
                snap, table)

    def tick(self):
        # never block the D-Bus main loop on /proc scans or a busy Shell
        threading.Thread(target=self._tick_work, daemon=True).start()
        return True

    def _tick_work(self):
        try:
            self.save()
        except Exception as e:
            log("tick error:", e)

    def auto_restore(self):
        """Restore at login, once: the service also restarts on updates, in a session that is already restored."""
        marker, key = os.path.join(STATE, "auto-restored"), self.bus.session_key()
        try:
            with open(marker) as f:
                if f.read() == key:
                    return False
        except OSError:
            pass
        atomic_write(marker, key)
        self.restore("previous")
        return False

    def restore(self, which):
        if self.restoring:
            return "restore already running"
        path = {"previous": PREVIOUS, "current": CURRENT}.get(which)
        if path is None:
            return "unknown snapshot (use 'previous' or 'current')"
        try:
            with open(path) as f:
                snap = json.load(f)
        except Exception as e:
            return f"cannot read snapshot '{which}': {e}"
        self.restoring = True

        def work():
            report = []
            try:
                missing = do_restore(self.bus, snap, report, self.conf)
                if which == "previous":
                    if missing == 0 and os.path.exists(PREVIOUS):
                        os.unlink(PREVIOUS)         # fully restored: nothing left to keep
                        report.append("saved session fully restored and removed")
                    else:
                        report.append("saved session kept so you can retry or discard it")
            except Exception as e:
                report.append(f"restore error: {e}")
            finally:
                self.restoring = False
            log("restore report:\n  " + "\n  ".join(report))
            atomic_write(os.path.join(STATE, "last-restore-report.txt"), "\n".join(report) + "\n")
            self._notify("\n".join(report[:4]))
        threading.Thread(target=work, daemon=True).start()
        return f"restoring {len(snap['windows'])} windows from {snap['saved_at']}..."

    def _notify(self, text):
        try:
            subprocess.Popen(["notify-send", "-a", "fukugen", "Session restore", text],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            pass

    @staticmethod
    def _meta(path):
        try:
            with open(path) as f:
                d = json.load(f)
            return {"saved_at": d.get("saved_at"), "windows": len(d.get("windows", []))}
        except Exception:
            return None

    def listing(self):
        return json.dumps({"previous": self._meta(PREVIOUS), "current": self._meta(CURRENT)})

    def discard(self):
        if os.path.exists(PREVIOUS):
            os.unlink(PREVIOUS)
            return "saved session discarded"
        return "no saved session to discard"

    def status(self):
        return json.dumps({"last_save": self.last_save, "windows": self.last_count,
                           "restoring": self.restoring, "extension_up": self.bus.shell_up(),
                           "last_error": self.last_error, "interval": self.conf["interval"],
                           "previous": self._meta(PREVIOUS),
                           "auto_restore": bool(self.conf["auto_restore"]),
                           "backup_tmp": bool(self.conf["backup_tmp"])})

    OPTIONS = ("auto_restore", "backup_tmp")      # the only settings the menu may change

    def set_option(self, key, value):
        if key not in self.OPTIONS:
            return f"unknown option: {key}"
        try:
            with open(CONF) as f:
                saved = json.load(f)
        except FileNotFoundError:
            saved = {}
        except ValueError as e:         # never overwrite settings the user is editing by hand
            raise ValueError(f"config.json has a typo, fix it first ({e})") from None
        self.conf[key] = bool(value)
        saved[key] = bool(value)
        atomic_write(CONF, json.dumps(saved, indent=2))
        return f"{key} is now {'on' if value else 'off'}"

    # D-Bus plumbing
    def on_call(self, _c, _s, _p, _i, method, params, inv):
        try:
            if method == "Save":
                def work():
                    m = self.save(force_hist=True, wait=10, backup=False)   # the next tick does the backup
                    GLib.idle_add(lambda: inv.return_value(GLib.Variant("(s)", (m,))) or False)
                threading.Thread(target=work, daemon=True).start()
                return
            elif method == "Restore":
                msg = self.restore(params.unpack()[0])
            elif method == "List":
                msg = self.listing()
            elif method == "Status":
                msg = self.status()
            elif method == "Discard":
                msg = self.discard()
            elif method == "SetOption":
                key, value = params.unpack()
                msg = self.set_option(key, value)
            else:
                msg = "unknown method"
            inv.return_value(GLib.Variant("(s)", (msg,)))
        except Exception as e:
            inv.return_dbus_error("local.fkg.Fukugen.Error", str(e))

    def on_prepare_shutdown(self, _c, _s, _p, _i, _sig, params):
        if params.unpack()[0]:
            if not self.shutting_down:  # e.g. `sudo reboot`: desktop still intact
                log("PrepareForShutdown: final save")
                self.save(force_hist=True, wait=3)
            self.shutting_down = True   # whatever the desktop looks like while closing is not worth saving
        else:
            self.shutting_down = False  # shutdown was cancelled

    # gnome-session end-of-session protocol: fires BEFORE apps are told to close (GUI shutdown/restart/logout)
    def register_session_client(self):
        try:
            r = self.bus.call("org.gnome.SessionManager", "/org/gnome/SessionManager",
                              "org.gnome.SessionManager", "RegisterClient",
                              GLib.Variant("(ss)", ("fukugen", os.environ.get("DESKTOP_AUTOSTART_ID", ""))))
            self.client_path = r.unpack()[0]
        except GLib.Error as e:
            log("session client registration failed:", e.message)
            return
        iface = "org.gnome.SessionManager.ClientPrivate"
        for sig, cb in (("QueryEndSession", self.on_end_session), ("EndSession", self.on_end_session),
                        ("CancelEndSession", self.on_cancel_end), ("Stop", None)):
            if cb:
                self.bus.conn.signal_subscribe("org.gnome.SessionManager", iface, sig, self.client_path,
                                               None, Gio.DBusSignalFlags.NONE, cb)
        log("registered as session client", self.client_path)

    def on_end_session(self, _c, _s, _p, _i, sig, _params):
        if not self.shutting_down:
            log(f"{sig}: saving before apps close")
            self.save(force_hist=True, wait=3)
            self.shutting_down = True
        try:   # always answer, or the shutdown is delayed
            self.bus.call("org.gnome.SessionManager", self.client_path,
                          "org.gnome.SessionManager.ClientPrivate", "EndSessionResponse",
                          GLib.Variant("(bs)", (True, "")))
        except GLib.Error as e:
            log("EndSessionResponse failed:", e.message)

    def on_cancel_end(self, *_a):
        log("end-session cancelled; saving resumes")
        self.shutting_down = False

    def run(self):
        self.register_session_client()
        node = Gio.DBusNodeInfo.new_for_xml(IFACE_XML)
        self.bus.conn.register_object(OWN_PATH, node.interfaces[0], self.on_call, None, None)
        Gio.bus_own_name_on_connection(self.bus.conn, OWN_NAME, Gio.BusNameOwnerFlags.NONE, None, None)
        try:
            sysbus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
            sysbus.signal_subscribe("org.freedesktop.login1", "org.freedesktop.login1.Manager",
                                    "PrepareForShutdown", "/org/freedesktop/login1", None,
                                    Gio.DBusSignalFlags.NONE, self.on_prepare_shutdown)
        except GLib.Error as e:
            log("logind subscription failed:", e.message)
        loop = GLib.MainLoop()
        for s in (signal.SIGTERM, signal.SIGINT):
            GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, s, lambda: loop.quit() or False)
        GLib.timeout_add_seconds(self.conf["interval"], self.tick)
        GLib.timeout_add_seconds(2, lambda: (self.tick(), False)[1])      # do not wait a whole interval
        if self.conf["auto_restore"]:
            log("auto_restore enabled")
            GLib.timeout_add_seconds(5, self.auto_restore)
        log("fukugen running")
        loop.run()


if __name__ == "__main__":
    Service().run()
