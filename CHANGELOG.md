# Changelog

All notable changes to this project are documented here.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Changed
- VS Code terminals are offered whatever command they were running, not only safe-listed dev servers.

### Fixed
- `yarn` and `npm` dev servers are now recognized and resumed with the command as typed.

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
