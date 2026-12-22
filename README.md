# sessionplatform

The platform layer under Session Kit. Every Session Kit package depends on
it, so each one can run on macOS and Linux without carrying its own copy of
the platform code. It uses the standard library only.

## Scope

Today: **background services**, in `sessionplatform.services`.

- `current()` picks the service manager: launchd on macOS, systemd's user
  manager (`systemctl --user`) on Linux with systemd running. Set
  `SESSIONPLATFORM_SERVICE_MANAGER` (or `SESSIONKIT_SERVICE_MANAGER`) to
  `launchd` or `systemd` to choose. With neither, it raises `NoManager`.
- Each backend reads a job's state (`listed`, `printed`), reads its file on
  disk (`job`, `job_path`, `job_labels`) and restarts it (`restart`). Both
  answer in the same shapes, so a caller reads one form.
- `spec.JobSpec` describes a job in neither manager's words. `render_plist`
  and `render_unit` turn it into a launchd plist or a systemd user unit.
  Both are pure functions and write nothing.

Each manager program can be swapped for a fake in tests:
`SESSIONPLATFORM_LAUNCHCTL` / `SESSIONKIT_LAUNCHCTL`, and
`SESSIONPLATFORM_SYSTEMCTL` / `SESSIONKIT_SYSTEMCTL`.

`watch.Waiter(path).wait(seconds)` returns when a directory's listing
changes (any process) or the time runs out: kqueue on macOS, inotify on Linux,
and a scan every `POLL_INTERVAL` (0.5 s) everywhere else, Windows included.
`SESSIONPLATFORM_WATCH=poll` forces the scan on any OS.

`procs` answers what `ps` and `kill` answer: is a process alive (`probe`, `alive`),
which are running and with what arguments (`running`), end one (`end`). A Windows
venv's python.exe starts the real python as a child with the same arguments;
`without_launchers` keeps only the real one.

`localsock` is a local stream socket found by its path: `start_server(handler,
path)` and `connect(path, timeout)`. It is a Unix socket on macOS and Linux. On
Windows the path is a file naming a 127.0.0.1 port and a token the client must
send first. `SESSIONPLATFORM_LOCALSOCK=tcp` forces that kind on any OS.

Not here yet: audio devices and credential storage. Each will be its own
module beside `services` when a package needs it.

Nothing in this package installs, enables or starts a job. Each package's
own install decides that.

## Development

    make test     # pytest
    make check    # ruff, then pytest

## Licence

AGPL-3.0-or-later, as the rest of Session Kit.
