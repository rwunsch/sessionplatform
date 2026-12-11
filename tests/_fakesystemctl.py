"""A fake `systemctl --user`: scripted units, argv logged.

`FakeSystemctl(tmp)` writes an executable, `systemctl`, and a JSON state file
beside it; point SESSIONPLATFORM_SYSTEMCTL (or SESSIONKIT_SYSTEMCTL) at
`fake.program`. It answers `list-units` (loaded units), `show -p ... -- UNIT...`
(one block per unit; an unknown unit is LoadState=not-found, rc 0, as real
systemd 249 answers), and `restart`, `daemon-reload`, `enable`, `disable`,
`start`, `stop` (rc `<verb>_rc`, `-` as `_`, default 0). With
`nobus` set, every call fails as a shell with no user bus does.
"""

from __future__ import annotations

import json
import os
import stat
import sys
from pathlib import Path

SCRIPT = r"""#!{python}
import json, sys
from pathlib import Path
here = Path(__file__).resolve().parent
state = json.loads((here / "state.json").read_text())
args = sys.argv[1:]
with open(here / "calls.log", "a") as f:
    f.write(json.dumps(args) + "\n")
if state.get("nobus"):
    sys.stderr.write("Failed to connect to bus: No medium found\n")
    sys.exit(1)
assert args[0] == "--user", args
verb = args[1]
units = state.get("units", {{}})
if verb == "list-units":
    for unit, props in units.items():
        if props.get("LoadState") == "loaded":
            print(f"{{unit}} loaded {{props.get('ActiveState')}} {{props.get('SubState')}} x")
    sys.exit(0)
if verb == "show":
    names = args[args.index("--") + 1:]
    blocks = []
    for unit in names:
        props = units.get(unit, {{"LoadState": "not-found", "ActiveState": "inactive",
                                 "SubState": "dead", "MainPID": "0"}})
        blocks.append("\n".join(f"{{k}}={{v}}" for k, v in {{"Id": unit, **props}}.items()))
    print("\n\n".join(blocks))
    sys.exit(0)
if verb in ("restart", "daemon-reload", "enable", "disable", "start", "stop"):
    sys.exit(state.get(verb.replace("-", "_") + "_rc", 0))
sys.stderr.write(f"fake systemctl: no answer for {{args}}\n")
sys.exit(64)
"""


def _write_program(where: Path, name: str, script: str) -> Path:
    """Write the fake as a program the code under test can exec.

    POSIX: the script itself, with its #! line, made executable. Windows
    cannot exec a script, so the script goes beside a `.cmd` that runs it with
    this interpreter.
    """
    if os.name != "nt":
        program = where / name
        program.write_text(script, encoding="utf-8")
        program.chmod(program.stat().st_mode | stat.S_IXUSR)
        return program
    (where / f"{name}.py").write_text(script, encoding="utf-8")
    program = where / f"{name}.cmd"
    program.write_text(f'@"{sys.executable}" "%~dp0{name}.py" %*\r\n', encoding="utf-8")
    return program


class FakeSystemctl:
    def __init__(self, tmp: Path) -> None:
        self.dir = tmp / "fakesystemctl"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.program = _write_program(self.dir, "systemctl", SCRIPT.format(python=sys.executable))
        self.state: dict = {"units": {}}
        self.save()

    def save(self) -> None:
        (self.dir / "state.json").write_text(json.dumps(self.state), encoding="utf-8")

    def unit(self, label: str, **props: str) -> FakeSystemctl:
        base = {"LoadState": "loaded", "ActiveState": "inactive", "SubState": "dead",
                "MainPID": "0", "ExecMainCode": "0", "ExecMainStatus": "0",
                "UnitFileState": "enabled", "Restart": "no"}
        self.state["units"][f"{label}.service"] = {**base, **props}
        self.save()
        return self

    def calls(self) -> list[list[str]]:
        log = self.dir / "calls.log"
        return [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []
