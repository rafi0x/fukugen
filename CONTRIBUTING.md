# Contributing

Thanks for helping with fukugen. This is a small project, so the rules are short.

## Layout

| Path | What it is |
|---|---|
| `remote-install.sh` | Downloads a copy to `~/.local/share/fukugen` and runs `install.sh` |
| `uninstall.sh` | Removes what `install.sh` added |
| `daemon/fukugen.py` | The brain: snapshots, restore, D-Bus service `local.fkg.Fukugen` |
| `extension/fukugen@fkg.local/` | Thin GNOME Shell bridge and panel menu |
| `extension/build-legacy.sh` | Converts the extension for GNOME 42 to 44 |
| `extension/cinnamon/`, `extension/build-cinnamon.sh` | Adapter and build script that turn the extension into a Cinnamon applet |
| `bin/fkg` | CLI wrapper around the D-Bus API |
| `shell/fukugen.zsh` | zsh hook for VS Code terminal resume |
| `vscode/` | VS Code extension that reopens terminals, packed by `build-vsix.py` |
| `systemd/fukugen.service` | User unit template |
| `tests/test_daemon.py` | Quick logic checks, no desktop needed |
| `tests/e2e.sh` | Headless GNOME Shell or Cinnamon end-to-end test |

## Development setup

1. Run `./install.sh`. It symlinks the project, so edits take effect without reinstalling.
2. Daemon changes: `systemctl --user restart fukugen`, then `journalctl --user -u fukugen -f`.
3. Extension changes: Wayland cannot hot-reload extensions, so log out and back in.
   On GNOME 42 to 44 run `./install.sh` again first: the Shell loads the converted copy in `build/`.
4. Check state with `fkg status`. After a restore, read `~/.local/state/fukugen/last-restore-report.txt`.

## Testing

`python3 tests/test_daemon.py` takes a second and is safe to run anywhere. `tests/e2e.sh` starts a headless GNOME Shell on a private D-Bus:

    dbus-run-session -- tests/e2e.sh

It tests this checkout, not the installed copy, and exits non-zero on failure. It is heavy. Do not run it while you are working on the same machine. Also check
`systemctl --user list-units 'app-fukugen-*'` after any manual restore for leftover scopes.

## Code rules

- Python 3, standard library plus PyGObject only. No new dependencies without discussion.
- The daemon must never delete or modify user files outside its own state directory.
- State writes go through `atomic_write` (temp file, fsync, rename).
- Launched apps must run in their own `systemd-run --user --scope`, never inside the daemon cgroup.
- Do not use em dashes or en dashes anywhere (code, docs, commit messages). Use commas, colons or plain hyphens.
- Keep the daemon light: it runs with low CPU and IO priority and a 300M memory cap.

## Commits and pull requests

- One logical change per commit, Conventional Commits style: `feat(daemon): ...`, `fix(extension): ...`, `docs: ...`.
- Describe what you tested and on which GNOME version.
- Keep PRs focused; unrelated cleanups go in a separate PR.

## Reporting bugs

Include `fkg status`, the last 60 lines of `journalctl --user -u fukugen`, and
`last-restore-report.txt` if the bug is about restore. Remove anything private (paths, window titles) first.

## License

By contributing you agree that your work is released under the MIT license in `LICENSE`.
