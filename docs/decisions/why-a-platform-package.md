# Decision: one small platform package under the whole family

Status: decided 2026-12-07 (Robert Wunsch), built as far as services. Proposed for upstream,
not yet discussed with the maintainer. A change to a rule here changes this note in the same
commit, as `sessionview/docs/decisions/state-and-log-home.md` does.

The things that differ per operating system (how a background job is started and watched,
how a folder is watched for new files, how audio devices are found, where credentials live)
get one home: `sessionplatform`, a package with no dependencies that every family package
may depend on. It starts with services; the rest moves in when it is ported.

## Why

Session Kit 0.4.0 runs on macOS only. Reading the seven repos found about 30 modules that
call `launchctl` or write and read LaunchAgent plists, in every package: `sessionkit`
(`launchd.py`, `services.py`), `sessionmail` (`_launchd.py`, `_pull_agent.py`), `sessiontools`
(`pane_state_agent.py`, `default_model_agent.py`, `sound/service.py`), `sessionvoice`
(`ears/services.py`), `sessionphone` (`service.py`, `migrate.py`), `settled` (`cli.py`). Each
has its own copy of the same few steps. Porting to Linux by adding a systemd branch to each
copy would make about 30 branches to keep in step, and a Windows port would add 30 more.

One seam, three backends:

| | macOS | Linux | Windows (later) |
|---|---|---|---|
| job file | `~/Library/LaunchAgents/<label>.plist` | `~/.config/systemd/user/<label>.service` | Task Scheduler task `\sessionkit\<label>` |
| keep alive | `KeepAlive` | `Restart=always` | restart-on-failure settings |
| state | `launchctl list` / `print` | `systemctl --user show` | `schtasks /Query` |
| restart | `launchctl kickstart -k` | `systemctl --user restart` | `/End` + `/Run` |

The per-package JSON service files (`~/.sessionkit/<pkg>/services/*.json`) were already
platform-neutral, and stay the contract. `label` stays the one id across backends.

## Why a new package, and not one of the existing ones

Three homes were weighed:

1. **The umbrella `sessionkit`.** It depends on every package, so no package can import from
   it, and each package can be installed without it. Ruled out.
2. **Inside `sessiontools`**, the package mail and settled already depend on. That would make
   voice and phone depend on all of sessiontools (about 44k lines: account switching, sounds,
   statusline, a web server) to get a few hundred lines of service code, and sessiontools is
   already the package with the most unrelated jobs. Rejected.
3. **A copy of one file in each package.** Copies drift; drift is how the 30 call sites came
   about. Rejected.

So: a new package, standard library only, small enough to review in one sitting, with one job.
It is also the shape most likely to be accepted upstream as a single change, so that the port
does not have to live on as a fork.

## What it does not do (yet)

- Packages other than `sessionkit` still have their own launchd code; moving each one is the
  next step (the list of functions per package is in the port notes).
- The backends cannot yet bootstrap, boot out, wait for a job to stop, or read a job's pid,
  which those packages need.
- `watch` (kqueue / inotify / poll), `audio`, `credentials` are named here, not built: the
  inotify watch currently lives in `sessionmail/_detect.py` and moves here later.
- `sessionkit --version` does not list it, as it does not list click: it is a library, not a
  member of the family a user installs. Decided 2026-12-07 for now, and **to be raised with
  upstream** together with this package: listing it would change the macOS `--version` output,
  and that is upstream's call. The argument for listing it is that it is the layer most likely to
  differ by OS, so its version is useful in a bug report.

## Python floor

`>=3.11,<3.15`. `sessionvoice` was raised from 3.10 to 3.11 to match (2026-12-07). The kit
itself installs on 3.14.
