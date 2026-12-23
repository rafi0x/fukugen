# Changelog

All notable changes to this project are documented here.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Fixed
- VS Code installed as `com.microsoft.VSCode` is recognised: its terminals are saved and it starts once.

### Added
- One line remote install and update: `remote-install.sh`.
- `fkg uninstall`.
- Apps and terminals are recorded right after install, before the first log out.
- Cinnamon 6 support (Linux Mint, Ubuntu Cinnamon): panel applet, service start at login, installer.
- Support for GNOME 42 to 49, including Ubuntu 22.04.
- VS Code extension that reopens the terminals of VS Code, Cursor, VSCodium and Windsurf and resumes what they ran.
- More terminals: GNOME Terminal, GNOME Console, kitty, Alacritty, Ghostty, Tilix, Terminator, Xfce Terminal.
- More browsers with per-profile restore: Chromium, Brave, Edge, Vivaldi.
- JetBrains IDEs, Sublime Text and Zed start once and reopen their own projects.
- Document apps reopen the file they were showing.
- "Stop service" in the panel menu.

### Changed
- Auto-restore is on by default and runs once per login.
- The CLI is now `fkg`, replacing `fukugen`. Update hotkeys that run the old name.
- New panel menu with buttons, live save feedback and a card for the previous session, and a new icon.
- VS Code terminals are offered whatever command they were running, not only safe-listed dev servers.
- Restored terminals use your login shell instead of always zsh.
- Snapshots are cheaper: one `/proc` scan instead of two, and unused fields are no longer collected.
- Restore finishes early when the only windows left are ones that cannot be reopened.

### Fixed
- A monitor unplugged while windows are being placed can no longer crash the desktop.
- With a fixed number of workspaces, restore no longer waits two minutes for a workspace that does not exist.
- A previous session file damaged by a power cut no longer keeps every later session from being offered.
- Restarting the service while the login screen or another user's session is open is no longer taken for a new login.
- A wrong value in `config.json` falls back to its default instead of stopping the service, and the menu switches no
  longer overwrite a `config.json` that has a typo.
- `fukugen` commands say when the service is not running and exit with an error; `fkg resume` quotes folders.
- One window of an app without a `.desktop` file no longer aborts the whole restore.
- "Save now" failures are shown with the reason. Before, they were silent, and one failed save kept showing as an
  error after later saves worked.
- The `/tmp` backup no longer blocks saving.
- Terminal windows started from VS Code, and helper shells of other programs, are no longer saved as VS Code terminals.
- `yarn` and `npm` dev servers are now recognized and resumed with the command as typed.
- Running the installer again now restarts the service, so an update takes effect.
- The installer no longer fails when no GNOME extension was enabled before.
- "Start service" no longer stays disabled if the screen locks while the service is starting.

## [0.1.0] - 2026-12-09

### Added
- Python systemd user daemon that snapshots windows, monitors and workspaces every 30 s with crash-safe writes.
- Restore: relaunch apps, match saved windows to live ones, place them on the right monitor and workspace.
- GNOME Shell extension (GNOME 50, Wayland) with a panel menu: Save now, Restore, Discard, toggles.
- Konsole and Ptyxis support, including Claude Code resume with the original profile and session.
- Chrome multi-profile restore, generic relaunch for other apps from their .desktop files.
- VS Code terminal resume offers through a zsh hook.
- `/tmp` file backup and restore.
- Final save on logout and shutdown, optional auto-restore at login.
- `fukugen` CLI, installer, headless end-to-end test.
