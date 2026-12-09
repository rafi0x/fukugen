# Contributing

Thanks for helping with fukugen. This is a small project, so the rules are short.

## Layout

| Path | What it is |
|---|---|
| `daemon/fukugen.py` | The brain: snapshots, restore, D-Bus service `local.fkg.Fukugen` |
| `extension/fukugen@fkg.local/` | Thin GNOME Shell bridge and panel menu |
| `bin/fukugen` | CLI wrapper around the D-Bus API |
| `shell/fukugen.zsh` | zsh hook for VS Code terminal resume |
| `systemd/fukugen.service` | User unit template |
| `tests/e2e.sh` | Headless GNOME Shell end-to-end test |

## Development setup

1. Run `./install.sh`. It symlinks the project, so edits take effect without reinstalling.
2. Daemon changes: `systemctl --user restart fukugen`, then `journalctl --user -u fukugen -f`.
3. Extension changes: Wayland cannot hot-reload extensions, so log out and back in.
4. Check state with `fukugen status`. After a restore, read `~/.local/state/fukugen/last-restore-report.txt`.

## Testing

`tests/e2e.sh` starts a headless GNOME Shell on a private D-Bus:

    dbus-run-session -- tests/e2e.sh

It is heavy. Do not run it while you are working on the same machine. Also check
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

Include `fukugen status`, the last 60 lines of `journalctl --user -u fukugen`, and
`last-restore-report.txt` if the bug is about restore. Remove anything private (paths, window titles) first.

## License

By contributing you agree that your work is released under the MIT license in `LICENSE`.
