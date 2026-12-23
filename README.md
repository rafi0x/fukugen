# fukugen

Restores your GNOME or Cinnamon desktop after a power cut, crash or reboot, with one click.
It remembers which windows were open, on which monitor and workspace, and brings them back.

Fukugen (復元) is Japanese for "restoration".

## What it does

- Snapshots your windows, monitors and workspaces every 30 seconds, and once more on logout or shutdown.
- Restores apps and places each window on its original monitor and workspace.
- Reopens terminals in their folders, also inside VS Code, and resumes Claude Code sessions with the right profile.
- Reopens Chrome, Brave, Edge and other Chromium browser windows per profile, across desktops.
- Relaunches other frequently used apps from their `.desktop` files with their profile flags and open files.
- Backs up `/tmp` files that would be wiped at boot.
- Keeps only the latest snapshot. No history.

## Requirements

- GNOME Shell 42 to 50 (Ubuntu 22.04 or newer), or Cinnamon 6 (Linux Mint, Ubuntu Cinnamon)
- Python 3 with PyGObject (`python3-gi`)
- A systemd user session

## Install

    curl -fsSL https://raw.githubusercontent.com/rafi0x/fukugen/main/remote-install.sh | sh

This downloads fukugen to `~/.local/share/fukugen` and runs its installer. Run it again to update.
Without curl, use `wget -qO-` in place of `curl -fsSL`.

From a clone, to keep the project where you want it:

    ./install.sh

The installer symlinks the extension and CLI, installs and starts the `fukugen.service` user unit, and adds the extension to
the enabled list. The service records from the start: open apps, terminal folders and Claude Code sessions. Log out and
back in once to get the panel menu and window positions, because Wayland cannot hot-load extensions. A session recorded
before that brings apps and terminals back without placing them, and each terminal tab as its own window.

GNOME 42 to 44 (Ubuntu 22.04) use an older extension format. The installer converts the extension into `build/` for them.
Install again after updating fukugen on those versions, and after upgrading Ubuntu to a new release.

On Cinnamon the installer builds a panel applet from the same code into `build/cinnamon/`, adds it to the panel, and adds
an autostart entry that starts the service at login. Install again after updating fukugen. Cinnamon has a fixed
number of workspaces: windows from a workspace that no longer exists go to the last one.

The installer also adds a small extension to VS Code (and Cursor, VSCodium, Windsurf) that reopens their terminals.
When several windows share one terminal process (GNOME Terminal, Ptyxis), the running program is only known if the
window title shows the folder.

Optional zsh hook, offers saved commands in VS Code terminals you open yourself: add this to `~/.zshrc`:

    [[ -r "$HOME/Desktop/fukugen/shell/fukugen.zsh" ]] && source "$HOME/Desktop/fukugen/shell/fukugen.zsh"

Adjust the path to where you keep the project: `$HOME/.local/share/fukugen` for the one line install.

## Usage

Panel menu: status header, Save now, Restore latest, a card to restore or discard the previous session when one is
waiting, toggles for auto-restore and /tmp backup, and Stop service (Start service when it is down).
A stopped service saves nothing; it starts again at the next login.

CLI:

    fukugen save                 # snapshot now
    fukugen restore [previous|current]
    fukugen list                 # list snapshots
    fukugen status
    fukugen resume               # commands for VS Code terminals
    fukugen discard              # drop the saved session

Hotkey: bind Super+Shift+R to `fukugen restore previous` (custom shortcut in the keyboard settings).

Shutdown: the daemon registers as a gnome-session (or cinnamon-session) client and saves before apps close. `PrepareForShutdown` covers
`sudo reboot`. A power cut relies on the 30 second snapshots.

## What is restored

| Thing | How |
|---|---|
| Windows | Matched by app and title, placed by monitor connector, workspace and geometry |
| Terminals | Konsole, GNOME Terminal, Ptyxis, GNOME Console, kitty, Alacritty, Ghostty, Tilix, Terminator, Xfce Terminal: reopened in the saved folder |
| Claude Code | `claude --resume <id>` with the saved `CLAUDE_CONFIG_DIR` profile; falls back to the folder's last session |
| Dev servers | Started again only if the command matches `auto_run_patterns`; other commands are just reported |
| VS Code terminals | Also Cursor, VSCodium, Windsurf. Every terminal is reopened in its folder. Claude Code and dev servers run again; any other command is typed on the prompt and waits for Enter |
| Browsers | Chrome, Chromium, Brave, Edge, Vivaldi: one launch per profile with `--restore-last-session`. Firefox is started; turn on "Open previous windows and tabs" in its settings |
| Code editors | VS Code and its forks, JetBrains IDEs, Sublime Text and Zed start once and reopen their own projects |
| Documents | Apps such as LibreOffice or a PDF viewer reopen the file named in the window title, if it is in the recent files list |
| Other apps | Slack, Discord, Spotify and anything else with a `.desktop` file: started again with its profile flags and file arguments |
| `/tmp` files | Copied to the state directory and put back after the reboot |

Not restorable: running process memory, sockets, lock files, unsaved buffers of apps without autosave.

## Configuration

`~/.config/fukugen/config.json` (created on first start):

| Key | Default | Meaning |
|---|---|---|
| `interval` | 30 | Seconds between snapshots |
| `auto_restore` | false | Restore the saved session automatically at login |
| `backup_tmp` | true | Back up `/tmp` files |
| `tmp_max_file_mb` | 5 | Largest single file to back up |
| `tmp_max_total_mb` | 100 | Total backup cap |
| `tmp_max_age_days` | 7 | Ignore older files |
| `resume_claude` | true | Resume Claude Code sessions |
| `auto_run_patterns` | dev servers | Regexes of commands safe to rerun |

## Files

State lives in `~/.local/state/fukugen/` (private, mode 0700):

- `current.json`: the rolling snapshot, replaced on every change
- `previous.json`: exists only while a pre-reboot session waits to be restored or discarded
- `tmp-manifest.json`, `tmpfiles/`: `/tmp` backup
- `vscode-resume.txt`: VS Code terminals to reopen, read by the VS Code extension and the zsh hook
- `last-restore-report.txt`: what the last restore did

## Troubleshooting

- `fukugen status` shows `extension_up: false`: log out and in, then check `gnome-extensions info fukugen@fkg.local`,
  or on Cinnamon the Applets settings and `~/.xsession-errors`.
- Service problems: `journalctl --user -u fukugen -n 60`.
- Restore missed a window: read `last-restore-report.txt`.
- Leftover launched apps: `systemctl --user list-units 'app-fukugen-*'`.

## Uninstall

    systemctl --user disable --now fukugen.service
    rm ~/.config/systemd/user/fukugen.service ~/.local/bin/fukugen \
       ~/.local/share/gnome-shell/extensions/fukugen@fkg.local
    rm -f ~/.config/autostart/fukugen-cinnamon.desktop ~/.local/share/cinnamon/applets/fukugen@fkg.local   # Cinnamon
    code --uninstall-extension fukugen.fukugen-terminals
    rm -rf ~/.local/share/fukugen   # one line install
    # then remove 'fukugen@fkg.local' from: gsettings get org.gnome.shell enabled-extensions
    # on Cinnamon, remove the applet in the Applets settings first

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). Licensed under the MIT license, see [LICENSE](LICENSE).
