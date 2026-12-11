"""A fake `schtasks`: tasks kept in a JSON file, argv logged.

`FakeSchtasks(tmp)` writes an executable, `schtasks`, and a JSON state file
beside it; point SESSIONPLATFORM_SCHTASKS (or SESSIONKIT_SCHTASKS) at
`fake.program`. Switches are case-blind, as the real one's. It answers:

- `/Create /TN <name> /XML <file> [/F]`: the file must be UTF-16 with a BOM
  (what the real one reads); the task is stored with its XML text. An
  existing task without /F is an error.
- `/Run /TN <name>`, `/End /TN <name>`: the task's Status becomes Running or
  Ready. Nothing is started: the supervisor is tested on its own.
- `/Delete /TN <name> /F`: the task is gone.
- `/Query /FO CSV /NH /V [/TN <name>]`: one CSV row per task, every field
  quoted, in the column order of an English Windows 10/11 (see COLUMNS),
  plus any rows in `extra_rows` as given (other folders, localized words).

An unknown task is "ERROR: The system cannot find the file specified." and
exit 1, as the real one answers. `rc[<verb>]` (verb lower case, no slash)
makes that verb exit with that number instead.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from _fakesystemctl import _write_program

#: The columns of `schtasks /Query /FO CSV /V` on an English Windows 10/11.
COLUMNS = (
    "HostName", "TaskName", "Next Run Time", "Status", "Logon Mode", "Last Run Time",
    "Last Result", "Author", "Task To Run", "Start In", "Comment", "Scheduled Task State",
    "Idle Time", "Power Management", "Run As User", "Delete Task If Not Rescheduled",
    "Stop Task If Runs X Hours and X Mins", "Schedule", "Schedule Type", "Start Time",
    "Start Date", "End Date", "Days", "Months", "Repeat: Every", "Repeat: Until: Time",
    "Repeat: Until: Duration", "Repeat: Stop If Still Running",
)

SCRIPT = r"""#!{python}
import csv, io, json, sys
from pathlib import Path
here = Path(__file__).resolve().parent
state = json.loads((here / "state.json").read_text())
args = sys.argv[1:]
with open(here / "calls.log", "a") as f:
    f.write(json.dumps(args) + "\n")
low = [a.lower() for a in args]
verb = low[0].lstrip("/") if low else ""
def opt(name):
    name = name.lower()
    return args[low.index(name) + 1] if name in low else None
def save():
    (here / "state.json").write_text(json.dumps(state))
rc = state.get("rc", {{}}).get(verb)
if rc is not None:
    sys.stderr.write(f"ERROR: fake {{verb}} failed\n")
    sys.exit(rc)
tasks = state.setdefault("tasks", {{}})
name = opt("/TN")
def missing():
    sys.stderr.write("ERROR: The system cannot find the file specified.\n")
    sys.exit(1)
if verb == "create":
    data = Path(opt("/XML")).read_bytes()
    if not data.startswith(b"\xff\xfe"):
        sys.stderr.write("ERROR: The task XML is malformed.\n")
        sys.exit(1)
    if name in tasks and "/f" not in low:
        sys.stderr.write("ERROR: Cannot create a file when that file already exists.\n")
        sys.exit(1)
    tasks[name] = {{"xml": data.decode("utf-16"), "status": "Ready", "result": "267011"}}
    save()
    print(f'SUCCESS: The scheduled task "{{name}}" has successfully been created.')
    sys.exit(0)
if verb in ("run", "end", "delete"):
    if name not in tasks:
        missing()
    if verb == "delete":
        del tasks[name]
    else:
        tasks[name]["status"] = "Running" if verb == "run" else "Ready"
    save()
    print(f'SUCCESS: {{verb}} "{{name}}".')
    sys.exit(0)
if verb == "query":
    assert opt("/FO") == "CSV" and "/nh" in low and "/v" in low, args
    if name is not None and name not in tasks:
        missing()
    out = io.StringIO()
    w = csv.writer(out, quoting=csv.QUOTE_ALL, lineterminator="\r\n")
    for tn, t in tasks.items():
        if name is not None and tn != name:
            continue
        row = ["PC", tn, "N/A", t["status"], "Interactive only", "N/A", t["result"], "PC\\u",
               "pythonw.exe -m sessionplatform.services.supervise job"] + ["N/A"] * 19
        w.writerow(row)
    if name is None:
        for row in state.get("extra_rows", []):
            w.writerow(row)
    sys.stdout.write(out.getvalue())
    sys.exit(0)
sys.stderr.write(f"fake schtasks: no answer for {{args}}\n")
sys.exit(64)
"""


class FakeSchtasks:
    def __init__(self, tmp: Path) -> None:
        self.dir = tmp / "fakeschtasks"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.program = _write_program(self.dir, "schtasks", SCRIPT.format(python=sys.executable))
        self.state: dict = {"tasks": {}}
        self.save()

    def save(self) -> None:
        (self.dir / "state.json").write_text(json.dumps(self.state), encoding="utf-8")

    def load(self) -> dict:
        self.state = json.loads((self.dir / "state.json").read_text(encoding="utf-8"))
        return self.state

    def task(self, name: str, status: str = "Ready", result: str = "0") -> FakeSchtasks:
        self.state["tasks"][name] = {"xml": "", "status": status, "result": result}
        self.save()
        return self

    def calls(self) -> list[list[str]]:
        log = self.dir / "calls.log"
        return [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []
