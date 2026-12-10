# fukugen

Restores your Ubuntu desktop after a power cut, crash or reboot, with one click.
It remembers which windows were open, on which monitor and workspace, and brings them back.

Fukugen (復元) is Japanese for "restoration".

## What it does

- Snapshots your windows, monitors and workspaces every 30 seconds, and once more on logout or shutdown.
- Restores apps and places each window on its original monitor and workspace.
- Reopens terminals in their folders and resumes Claude Code sessions with the right profile.
- Reopens Chrome windows per profile, across desktops.
- Relaunches other frequently used apps from their `.desktop` files with their profile flags and open files.
- Backs up `/tmp` files that would be wiped at boot.
- Keeps only the latest snapshot. No history.

## Requirements

- Ubuntu with GNOME Shell 50 on Wayland
- Python 3 with PyGObject (`python3-gi`)
- A systemd user session

## Install

    ./install.sh

This symlinks the extension and CLI, installs and starts the `fukugen.service` user unit, and adds the extension to
the enabled list. Log out and back in once, because Wayland cannot hot-load extensions.

Optional zsh hook (VS Code terminal resume): add this to `~/.zshrc`:

    [[ -r "$HOME/Desktop/fukugen/shell/fukugen.zsh" ]] && source "$HOME/Desktop/fukugen/shell/fukugen.zsh"

Adjust the path to where you keep the project.

## Usage

Panel menu: status header, Save now, Restore saved session, Restore latest snapshot, Discard saved session,
toggles for auto-restore and /tmp backup, and Start service when the daemon is down.

CLI:

    fukugen save                 # snapshot now
    fukugen restore [previous|current]
    fukugen list                 # list snapshots
    fukugen status
    fukugen resume               # commands for VS Code terminals
    fukugen discard              # drop the saved session

Hotkey: bind Super+Shift+R to `fukugen restore previous` (GNOME custom keybinding).

Shutdown: the daemon registers as a gnome-session client and saves before apps close. `PrepareForShutdown` covers
`sudo reboot`. A power cut relies on the 30 second snapshots.

## What is restored

| Thing | How |
|---|---|
| Windows | Matched by app and title, placed by monitor connector, workspace and geometry |
| Konsole / Ptyxis | Reopened in the saved folder |
| Claude Code | `claude --resume <id>` with the saved `CLAUDE_CONFIG_DIR` profile; falls back to the folder's last session |
| Dev servers | Started again only if the command matches `auto_run_patterns`; in Konsole and Ptyxis other commands are only reported |
| VS Code terminals | The running command, safe-listed or not, is offered on the prompt via the zsh hook; press Enter to run. Nothing runs automatically |
| Chrome | One launch per profile with `--profile-directory` and `--restore-last-session` |
| Other apps | Relaunched from `.desktop` with profile flags and existing file arguments |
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
- `vscode-resume.txt`: terminal commands offered by the zsh hook
- `last-restore-report.txt`: what the last restore did

## Troubleshooting

- `fukugen status` shows `extension_up: false`: log out and in, then check `gnome-extensions info fukugen@fkg.local`.
- Service problems: `journalctl --user -u fukugen -n 60`.
- Restore missed a window: read `last-restore-report.txt`.
- Leftover launched apps: `systemctl --user list-units 'app-fukugen-*'`.

## Uninstall

    systemctl --user disable --now fukugen.service
    rm ~/.config/systemd/user/fukugen.service ~/.local/bin/fukugen \
       ~/.local/share/gnome-shell/extensions/fukugen@fkg.local
    # then remove 'fukugen@fkg.local' from: gsettings get org.gnome.shell enabled-extensions

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). Licensed under the MIT license, see [LICENSE](LICENSE).
