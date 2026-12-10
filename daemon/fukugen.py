#!/usr/bin/python3
"""fukugen: remembers the desktop (windows, workspaces, monitors, app state) and restores it.

The GNOME extension (fukugen@fkg.local) is only a sensor/actuator on the compositor.
All logic lives here. Bus name: local.fkg.Fukugen on the session bus.
"""
import difflib
import glob
import hashlib
import json
import os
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
CHROME_DIR = os.path.join(HOME, ".config/google-chrome")

DEFAULTS = {
    "interval": 30,              # seconds between snapshots
    "auto_restore": False,       # restore previous session automatically at login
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

SHELL_TARGETS = [("local.fkg.FukugenShell", "/local/fkg/FukugenShell")]
OWN_NAME, OWN_PATH = "local.fkg.Fukugen", "/local/fkg/Fukugen"

# Apps that are single-instance and restore their own windows: launch ONCE.
SELF_RESTORING = {
    "code.desktop": [],
    "code-insiders.desktop": [],
}
# Terminal apps: desktop id -> arguments that open a NEW window in a given directory.
def _wrap(script):
    return f"{script}; exec zsh"

TERMINALS = {
    "org.gnome.Ptyxis.desktop": lambda cwd, script=None: ["--new-window", "-d", cwd] + (
        ["-x", f"zsh -ic {shlex.quote(_wrap(script))}"] if script else []),
    "org.kde.konsole.desktop": lambda cwd, script=None: ["--separate", "--workdir", cwd] + (
        ["-e", "zsh", "-ic", _wrap(script)] if script else []),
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
            c.update(json.load(f))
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


def terminal_shells(table):
    """Interactive shells living under the Ptyxis agent, oldest first."""
    agents = [p for p, (_pp, c) in table.items() if c == "ptyxis-agent"]
    shells = []
    for p in descendants(agents, table):
        if table[p][1] in SHELLS:
            try:
                shells.append({"pid": p, "cwd": os.readlink(f"/proc/{p}/cwd")})
            except OSError:
                pass
    return sorted(shells, key=lambda s_: s_["pid"])


def vscode_folders(app_id):
    d = "Code - Insiders" if "insiders" in app_id else "Code"
    path = os.path.join(HOME, ".config", d, "User/globalStorage/storage.json")
    out = []
    try:
        with open(path) as f:
            st = json.load(f).get("windowsState", {})
        wins = ([st["lastActiveWindow"]] if st.get("lastActiveWindow") else []) + st.get("openedWindows", [])
        for w in wins:
            f_ = w.get("folder") or (w.get("workspaceIdentifier") or {}).get("configURIPath")
            if f_:
                out.append(f_)
    except Exception:
        pass
    return out


# ---------------------------------------------------------------- bus helpers
class Bus:
    def __init__(self):
        self.conn = Gio.bus_get_sync(Gio.BusType.SESSION, None)

    def call(self, name, path, iface, method, params=None, timeout=5000):
        return self.conn.call_sync(name, path, iface, method, params, None,
                                   Gio.DBusCallFlags.NONE, timeout, None)

    def session_key(self):
        """boot id + gnome-shell pid: changes on reboot and on logout/login, stable across daemon restarts."""
        boot = open("/proc/sys/kernel/random/boot_id").read().strip()
        shells = [p for p, (_pp, c) in proc_table().items() if c == "gnome-shell"]
        return f"{boot}:{min(shells)}" if shells else boot

    def _target(self):
        """(bus name, object path) of whichever window-bridge extension is currently loaded."""
        for name, path in SHELL_TARGETS:
            try:
                r = self.call("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                              "NameHasOwner", GLib.Variant("(s)", (name,)))
                if r.unpack()[0]:
                    return name, path
            except GLib.Error:
                pass
        return None

    def shell_up(self):
        return self._target() is not None

    def windows(self):
        name, path = self._target() or SHELL_TARGETS[0]
        r = self.call(name, path, name, "GetWindows")
        return json.loads(r.unpack()[0])

    def place(self, spec):
        name, path = self._target() or SHELL_TARGETS[0]
        r = self.call(name, path, name, "PlaceWindow", GLib.Variant("(s)", (json.dumps(spec),)))
        return r.unpack()[0]

    def connectors(self):
        """{connector: (x, y)} for the logical monitors currently active."""
        try:
            r = self.call("org.gnome.Mutter.DisplayConfig", "/org/gnome/Mutter/DisplayConfig",
                          "org.gnome.Mutter.DisplayConfig", "GetCurrentState")
            _serial, _mons, logical, _props = r.unpack()
            out = {}
            for lm in logical:
                x, y = lm[0], lm[1]
                for m in lm[5]:
                    out[m[0]] = (x, y)
            return out
        except GLib.Error as e:
            log("DisplayConfig unavailable:", e.message)
            return {}


# ---------------------------------------------------------------- snapshot
def cwd_from_title(w):
    """Ptyxis titles look like 'user@host:~/dir'; recover the directory from that."""
    m = re.match(r"^[^@\s]+@[^:\s]+:(.+)$", w.get("title") or "")
    if not m:
        return None
    path = os.path.expanduser(m.group(1).strip())
    return path if os.path.isdir(path) else None


def stat_fields(pid):
    try:
        with open(f"/proc/{pid}/stat", "rb") as f:
            r = f.read().rpartition(b")")[2].split()
        return {"ppid": int(r[1]), "pgrp": int(r[2]), "tpgid": int(r[5]), "start": int(r[19])}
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


def shell_candidates(pid, table):
    out = []
    for q in sorted(descendants([pid], table)):
        if table.get(q, (0, ""))[1] in SHELLS:
            try:
                out.append((q, os.readlink(f"/proc/{q}/cwd")))
            except OSError:
                pass
    return out


def terminal_info(w, table, conf):
    """cwd plus foreground program of a terminal window. Konsole has one process per window, so read its
    shells directly; Ptyxis shares one server, so only the directory (from the title) is known."""
    info = {"cwd": None, "tab_cwds": [], "fg": None}
    if w.get("app_id") == "org.kde.konsole.desktop" and w.get("pid"):
        shells = shell_candidates(w["pid"], table)
        if shells:
            m = re.match(r"^(.*?)\s:\s", w.get("title") or "")
            name = m.group(1) if m else None
            pick = next((sh for sh in shells if name and os.path.basename(sh[1].rstrip("/")) == name), shells[0])
            info.update(cwd=pick[1], tab_cwds=[c for _p, c in shells], fg=foreground(pick[0], conf))
            return info
    info["cwd"] = cwd_from_title(w)
    return info


CHROME_IDS = {"google-chrome.desktop", "com.google.Chrome.desktop", "google-chrome-stable.desktop"}
INTERPRETERS = ("python", "python3", "node", "java", "sh", "bash", "zsh", "perl", "ruby")
_blob_cache = {}


def chrome_profiles():
    """(profiles with open windows, all profiles) from Chrome's Local State."""
    try:
        with open(os.path.join(CHROME_DIR, "Local State")) as f:
            prof = json.load(f)["profile"]
        return list(prof.get("last_active_profiles") or []), list(prof.get("info_cache", {}))
    except (OSError, ValueError, KeyError):
        return [], []


def _session_blob(profile):
    """Tail of the newest session files of one profile (cached until the file changes)."""
    files = glob.glob(os.path.join(CHROME_DIR, profile, "Sessions", "*"))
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


def chrome_profile_for(title):
    """Which Chrome profile owns a window? Chrome stores every tab title in its profile's session files."""
    t = re.sub(r"^\(\d+\)\s*", "", title or "")
    t = re.sub(r"\s+-\s+Google Chrome.*$", "", t).strip()[:40]
    if len(t) < 4:
        return None
    active, all_profiles = chrome_profiles()
    cands = active or all_profiles
    hits = [pr for pr in cands if (lambda b: t.encode("utf-16le") in b or t.encode() in b)(_session_blob(pr))]
    if len(hits) == 1:
        return hits[0]
    if not hits and len(cands) == 1:
        return cands[0]
    return None


def carry_args(w):
    """Arguments worth passing when relaunching an app: profile flags and files/folders that still exist."""
    cl = w.get("cmdline") or []
    if not cl:
        return []
    out, i = [], 1
    skip_paths = os.path.basename(cl[0]) in INTERPRETERS
    while i < len(cl):
        a = cl[i]
        if re.match(r"^(--profile-directory=|--user-data-dir=|--profile=)", a):
            out.append(a)
        elif a == "-P" and i + 1 < len(cl):
            out += [a, cl[i + 1]]
            i += 1
        elif not skip_paths and not a.startswith("-") and os.path.isabs(a) and os.path.exists(a):
            out.append(a)
        i += 1
    return out


def collect(bus, conf, table, chrome_cache):
    data = bus.windows()
    mons = {m["index"]: m for m in data["monitors"]}
    conns = bus.connectors()
    xy_to_conn = {v: k for k, v in conns.items()}
    wins = []
    for w in data["windows"]:
        m = mons.get(w["monitor"], data["monitors"][0])
        w = dict(w)
        w["connector"] = xy_to_conn.get((m["x"], m["y"]))
        w["rel_x"], w["rel_y"] = w["x"] - m["x"], w["y"] - m["y"]
        w["cmdline"] = proc_cmdline(w["pid"]) if w.get("pid") else []
        if w.get("app_id") in CHROME_IDS:
            prof, tries = chrome_cache.get(w["id"], (None, 0))
            if prof is None and tries < 5:          # a window never changes profile, so look once it has a usable title
                prof = chrome_profile_for(w.get("title"))
                chrome_cache[w["id"]] = (prof, tries + 1 if prof is None else tries)
            w["chrome_profile"] = prof
        w["cwd"], w["tab_cwds"], w["fg"] = None, [], None
        if w.get("app_id") in TERMINALS:
            ti = terminal_info(w, table, conf)
            w["cwd"], w["tab_cwds"], w["fg"] = ti["cwd"], ti["tab_cwds"], ti["fg"]
        try:
            w["exe"] = os.readlink(f"/proc/{w['pid']}/exe")
        except OSError:
            w["exe"] = None
        wins.append(w)
    # Terminals inside VS Code: one process tree per app instance, so keep them as a flat list.
    code_terms = []
    for pid in {w["pid"] for w in wins if w.get("app_id") and "code" in w["app_id"] and w.get("pid")}:
        for shpid, cwd in shell_candidates(pid, table):
            code_terms.append({"cwd": cwd, "fg": foreground(shpid, conf)})
    claudes = [t["fg"] for t in code_terms if t["fg"] and t["fg"]["kind"] == "claude"]
    claudes += [w["fg"] for w in wins if w.get("fg") and w["fg"]["kind"] == "claude"]
    assign_claude_sessions(claudes)
    return {
        "version": 1,
        "saved_at": datetime.now().isoformat(timespec="seconds"),
        "boot_id": open("/proc/sys/kernel/random/boot_id").read().strip(),
        "session_key": bus.session_key(),
        "monitors": data["monitors"],
        "connectors": {k: list(v) for k, v in conns.items()},
        "n_workspaces": data["n_workspaces"],
        "windows": wins,
        "code_terminals": code_terms,
        "terminal_shells": terminal_shells(table) if any(w.get("cwd") is not None or w.get("app_id") in TERMINALS for w in wins) else [],
        "vscode": {a: vscode_folders(a) for a in {w["app_id"] for w in wins if w["app_id"] and "code" in w["app_id"]}},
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


def desktop_id(key):
    """Resolve an app key (desktop id or wm_class) to an installed .desktop id, or None."""
    if not key:
        return None
    for cand in (key, key + ".desktop"):
        if cand.endswith(".desktop") and DesktopAppInfo.new(cand):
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
    info = DesktopAppInfo.new(app_id)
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
    res = resolve(saved, data["windows"], bound)
    count = 0
    for i in sorted(res, key=lambda k: saved[k]["workspace"]):
        l = res[i]
        if l["id"] in placed_ids:
            continue
        t = target_for(saved[i], data["monitors"], conn_now)
        if t["workspace"] >= n_ws:
            if not clamp:
                continue            # target workspace doesn't exist yet; an earlier window will create it
            t["workspace"] = n_ws - 1
        t["id"] = l["id"]
        if bus.place(t):
            log(f"placed {key_of(saved[i])} cwd={saved[i].get('cwd')} -> ws{t['workspace']} mon{t['monitor']} "
                f"({t['x']},{t['y']},{t['w']},{t['h']})")
            placed_ids.add(l["id"])
            count += 1
            if t["workspace"] == n_ws - 1:
                n_ws += 1           # filling the last (empty) workspace makes GNOME append a new one
    return count, data["windows"]


def write_vscode_offers(snap, conf):
    """Commands the zsh hook offers inside VS Code terminals. Written FIRST, before any app starts,
    so terminals that VS Code opens a few seconds later already find them."""
    lines = []
    for t in snap.get("code_terminals", []):
        script = build_resume_script(t["fg"], conf, offer=True) if t.get("fg") else None
        if script and not re.search(r"[\t\n]", script):    # the offer file is one tab-separated line each
            lines.append(f"{t['cwd']}\t{script}")
    shutil.rmtree(os.path.join(STATE, "vscode-resume.claimed"), ignore_errors=True)
    if lines:
        atomic_write(RESUME_FILE, "\n".join(lines) + "\n")
    elif os.path.exists(RESUME_FILE):
        os.unlink(RESUME_FILE)
    return len(lines)


def restore_chrome(bus, did, saved, idxs, report):
    """One launch per Chrome profile that has pending windows, one after another (Chrome's singleton
    handles one request at a time). Every launch names its profile so the profile picker never appears."""
    live = [l for l in bus.windows()["windows"] if key_of(l) in CHROME_IDS]
    live_profiles = {chrome_profile_for(l.get("title")) for l in live}
    todo = []
    for i in idxs:
        pr = saved[i].get("chrome_profile")
        if pr not in todo and pr not in live_profiles and (pr or not live):
            todo.append(pr)
    for pr in todo:
        args = ([f"--profile-directory={pr}"] if pr else []) + ["--restore-last-session"]
        before = sum(1 for l in bus.windows()["windows"] if key_of(l) in CHROME_IDS)
        launch(did, args)
        for _ in range(50):
            time.sleep(0.5)
            if sum(1 for l in bus.windows()["windows"] if key_of(l) in CHROME_IDS) > before:
                break
        else:
            report.append(f"chrome profile {pr or '(default)'}: no new window appeared within 25 s")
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
    shells = list(snap.get("terminal_shells", []))
    live_keys = {key_of(l) for l in live}
    gstate = {}                                     # generic apps: launched from the loop below
    chrome_job = None
    for app, idxs in by_app.items():
        did = desktop_id(app)
        if not did:
            report.append(f"{app}: no .desktop file found, cannot relaunch")
            continue
        if did in TERMINALS:
            for k, i in enumerate(idxs):
                known = {l["id"] for l in bus.windows()["windows"]}
                cwd = saved[i].get("cwd") or (shells[k]["cwd"] if k < len(shells) else HOME)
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
        elif did in CHROME_IDS:
            chrome_job = (did, idxs)
        elif did in SELF_RESTORING:
            if app not in live_keys:
                launch(did, SELF_RESTORING[did])
        else:
            gstate[app] = {"did": did, "idxs": idxs, "base": sum(1 for l in live if key_of(l) == app),
                           "launches": 0, "t": 0.0, "last_cur": 0, "fails": 0, "gave_up": False}
    chrome_thread = None
    if chrome_job:
        chrome_thread = threading.Thread(target=restore_chrome, args=(bus, chrome_job[0], saved, chrome_job[1], report),
                                         daemon=True)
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
                    report.append(f"{app}: no window appeared after launch")
                continue
            if g["launches"] >= 1:
                if now - g["t"] < 15:
                    continue
                if cur <= g["last_cur"]:
                    g["fails"] += 1
                    if g["fails"] >= 1:
                        g["gave_up"] = True
                        report.append(f"{app}: {target - cur} window(s) not opened (app opens one window only)")
                        continue
                else:
                    g["fails"] = 0
            idx = g["idxs"][min(g["launches"], len(g["idxs"]) - 1)]
            launch(g["did"], carry_args(saved[idx]))
            g.update(launches=g["launches"] + 1, t=now, last_cur=cur)
        waiting = any(not g["gave_up"] and cnt[a] < g["base"] + len(g["idxs"]) for a, g in gstate.items())
        waiting = waiting or (chrome_thread is not None and chrome_thread.is_alive())
        if len(placed_ids) >= len(saved) and not waiting:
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
        report.append(f"{n_offers} VS Code terminal command(s) are offered at the prompt (or run: dresume)")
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
            n_prev = -1
            if os.path.exists(PREVIOUS):
                with open(PREVIOUS) as f:
                    n_prev = len(json.load(f).get("windows", []))
            if not n_cur or not new_session:    # same session: this snapshot is not a "previous" one
                return
            if n_cur <= 2 and n_prev > n_cur:
                log(f"keeping richer previous.json ({n_prev} windows) over sparse last session ({n_cur})")
                return
            shutil.copy2(CURRENT, PREVIOUS)
            log(f"promoted last session ({n_cur} windows) to previous.json")
        except FileNotFoundError:
            pass
        except Exception as e:
            log("promote failed:", e)

    def save(self, force_hist=False, wait=False):
        if self.restoring or self.shutting_down:
            return "skipped (busy)"
        if not self.save_lock.acquire(timeout=3 if wait else 0):
            return "save already running"
        try:
            return self._save(force_hist)
        finally:
            self.save_lock.release()

    def _save(self, force_hist):
        if not self.bus.shell_up():
            return "extension not running; nothing saved"
        try:
            table = proc_table()
            snap = collect(self.bus, self.conf, table, self.chrome_cache)
        except Exception as e:
            self.last_error = str(e)
            return f"save failed: {e}"
        if not snap["windows"]:
            return "no windows; keeping previous snapshot"
        now = time.time()
        fp = hashlib.sha1(json.dumps({k: v for k, v in snap.items() if k != "saved_at"},
                                     sort_keys=True).encode()).hexdigest()
        changed = fp != self.last_fp
        if changed or force_hist:               # one rolling file: the new snapshot replaces the old one
            atomic_write(CURRENT, json.dumps(snap, indent=1))
            self.last_fp = fp
        if now - self.last_tmp >= 300:
            try:
                backup_tmp(snap, self.conf, table)
            except Exception as e:
                log("tmp backup failed:", e)
            self.last_tmp = now
        self.last_save = snap["saved_at"]
        self.last_count = len(snap["windows"])
        return f"saved {len(snap['windows'])} windows at {snap['saved_at']}" + ("" if changed else " (no changes)")

    def tick(self):
        # never block the D-Bus main loop on /proc scans or a busy Shell
        threading.Thread(target=self._tick_work, daemon=True).start()
        return True

    def _tick_work(self):
        try:
            self.save()
        except Exception as e:
            log("tick error:", e)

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
        self.conf[key] = bool(value)
        saved = {}
        try:
            with open(CONF) as f:
                saved = json.load(f)
        except Exception:
            pass
        saved[key] = bool(value)
        atomic_write(CONF, json.dumps(saved, indent=2))
        return f"{key} is now {'on' if value else 'off'}"

    # D-Bus plumbing
    def on_call(self, _c, _s, _p, _i, method, params, inv):
        try:
            if method == "Save":
                def work():
                    m = self.save(force_hist=True, wait=True)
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
                self.save(force_hist=True, wait=True)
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
            self.save(force_hist=True, wait=True)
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
        if self.conf["auto_restore"]:
            log("auto_restore enabled")
            GLib.timeout_add_seconds(5, lambda: (self.restore("previous"), False)[1])
        log("fukugen running")
        loop.run()


if __name__ == "__main__":
    Service().run()
