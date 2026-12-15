#!/usr/bin/python3 -IB
"""Display Strix lanes from the local ledger, service journal and cgroups.

Read-only operator view. No network requests or access to guest files.
"""

import argparse
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import time


SERVICE = "runspindle-strix-direct.service"
SELECTOR = Path("/etc/runspindle-fleet/serial-release.json")
LEDGER = Path.home() / ".local/state/runspindle-fleet/fleet.sqlite"
GROUPS = Path("/sys/fs/cgroup/system.slice")
PROPERTIES = "ActiveState,InvocationID,ExecMainStartTimestampMonotonic,NRestarts"
SLOTS = range(4)
FRESH = 30


def service():
    raw = subprocess.check_output(
        ["/usr/bin/systemctl", "--user", "show", SERVICE, "-p", PROPERTIES],
        text=True,
        timeout=5,
        stderr=subprocess.DEVNULL,
    )
    return dict(line.split("=", 1) for line in raw.splitlines())


def events(invocation, kinds, limit):
    if not re.fullmatch("[0-9a-f]{32}", invocation):
        return []
    args = [
        "/usr/bin/journalctl",
        "--user",
        "-u",
        SERVICE,
        "--no-pager",
        "-o",
        "json",
        "--output-fields=MESSAGE",
        "-n",
        str(limit),
        "-g",
        '"event": "(' + kinds + ')"',
        "_SYSTEMD_INVOCATION_ID=" + invocation,
    ]
    data = subprocess.run(args, capture_output=True, timeout=6, text=True)
    if data.returncode == 1 and not data.stdout and not data.stderr:
        return []
    data.check_returncode()
    result = []
    for line in data.stdout.splitlines():
        try:
            row = json.loads(line)
            msg = json.loads(row["MESSAGE"])
            if isinstance(msg, dict) and msg.get("event") in kinds.split("|"):
                result.append((int(row["__MONOTONIC_TIMESTAMP"]) / 1e6, msg))
        except (KeyError, ValueError, TypeError):
            continue
    return sorted(result, key=lambda pair: pair[0])


def number(value):
    return value if type(value) is int and value >= 0 else None


def summarize(records):
    pending = {}
    waiting = None
    event = None
    for _, msg in records:
        kind = msg["event"]
        if kind in ("drained", "wave", "group", "hold", "quota_pause"):
            pending.clear()
            waiting = None
        if kind == "occupancy":
            pending = {s: number(msg["slots"][str(s)]) for s in SLOTS if str(s) in msg["slots"]}
            waiting = number(msg["waiting"])
        if kind == "pickup" and number(msg.get("slot")) in SLOTS:
            pending[msg["slot"]] = number(msg.get("job"))
        if kind in ("preflight_held", "worker_held", "released"):
            pending = {s: j for s, j in pending.items() if j != msg.get("job")}
        event = kind
    return pending, waiting, event


def measure(slot):
    path = GROUPS / f"runspindle-vm-{slot}.service"
    try:
        before = path.stat()
        live = bool((path / "cgroup.procs").read_text().strip())
        values = {
            key: int((path / ("memory." + key)).read_text()) >> 20 for key in ("current", "peak", "max")
        }
        if not before.st_ino == path.stat().st_ino:
            raise ValueError("slot changed")
        return dict(vm=live, **values)
    except (FileNotFoundError, ProcessLookupError):
        return dict(vm=False, current=None, peak=None, max=None)


def overlap(pairs, start, now):
    """Seconds at each width, counting each physical slot at most once."""
    changes = []
    for slot, begin, end in pairs:
        left, right = max(begin, start), min(end, now)
        if left < right:
            changes.extend([(left, slot, 1), (right, slot, -1)])
    durations = [0.0] * 5
    active = set()
    last = start
    for when, slot, delta in sorted(changes):
        durations[len(active)] += when - last
        if delta > 0:
            if slot in active:
                raise ValueError("overlapping records for one slot")
            active.add(slot)
        else:
            active.remove(slot)
        last = when
    durations[0] += now - last
    return dict(
        seconds=[round(v, 1) for v in durations],
        mean=round(sum(i * v for i, v in enumerate(durations)) / max(now - start, 0.001), 2),
    )


def label(value):
    return value if isinstance(value, str) and re.fullmatch("[A-Za-z0-9_.-]{1,50}", value) else None


def assignment(d, job_id, now):
    obs = d.get("job_observation") or {}
    runner = number(d.get("runner_id")) or None
    status, age = None, None
    if (
        runner
        and obs.get("id") == job_id
        and obs.get("runner_id") == runner
        and obs.get("observed_at")
        and obs["observed_at"] <= now
    ):
        age = round(now - obs["observed_at"])
        if obs.get("status") in ("in_progress", "queued", "completed"):
            status = obs["status"]
    return runner, status, age


def populate(rows, lanes, digest, boot, offset, now, start):
    guests, actions = [], []
    seen = set()
    for slot, j, repo, phase, raw in rows:
        d = json.loads(raw)
        claim = d.get("serial_claim") or {}
        if claim.get("release") != digest:
            if phase != "destroyed":
                raise ValueError("unresolved resource from another release")
            continue
        if slot not in SLOTS or not number(j) or claim.get("id") != j:
            raise ValueError("slot identity changed")
        lane = lanes[slot]
        result = d.get("pilot_result") or {}
        a = d.get("vm_start") or result.get("vm_start")
        b = result.get("vm_stop")
        if phase == "destroyed":
            if lane["job"] == j:
                lane.update(job=None, phase="idle")
        else:
            if slot in seen:
                raise ValueError("duplicate live slot")
            seen.add(slot)
            runner, status, age = assignment(d, j, now)
            lane.update(
                phase=label(phase),
                repository=label(repo),
                name=label(claim.get("name", "").removeprefix("validation / ")),
                run=number(claim.get("run_id")),
                job=j,
                runner=runner,
                status=status,
                age=age,
            )
        if not a or a.get("boot") != boot:
            continue
        if b and b.get("boot") == boot:
            end = offset + b["monotonic_us"] / 1e6
        elif phase != "destroyed" and lane["vm"]:
            end = now
        else:
            continue
        guests.append((slot, offset + a["monotonic_us"] / 1e6, end))
        # Count completed Actions intervals exactly. For a live job only count
        # through the last matching GitHub response, never extrapolate to now.
        remote = result.get("job") or {}
        if (
            remote.get("id") == j
            and remote.get("runner_id")
            and remote["runner_id"] == d.get("runner_id")
            and remote.get("run_id") == claim.get("run_id")
            and remote.get("started_at")
            and remote.get("completed_at")
        ):
            actions.append(
                (
                    slot,
                    datetime.fromisoformat(remote["started_at"]).timestamp(),
                    datetime.fromisoformat(remote["completed_at"]).timestamp(),
                )
            )
        elif phase != "destroyed" and lane.get("status") == "in_progress" and lane["vm"]:
            obs = d["job_observation"]
            if obs.get("started_at"):
                actions.append(
                    (slot, datetime.fromisoformat(obs["started_at"]).timestamp(), obs["observed_at"])
                )
    for lane in lanes:
        if lane["vm"] and lane["slot"] not in seen:
            lane["phase"] = "unmatched"
    return dict(guest=overlap(guests, start, now), actions=overlap(actions, start, now))


def snapshot(window):
    state = service()
    selected = json.loads(SELECTOR.read_bytes())
    invocation = state.get("InvocationID", "") if state["ActiveState"] == "active" else ""
    inventory = events(invocation, "inventory", 1)
    records = events(
        invocation,
        "occupancy|pickup|drained|wave|group|hold|preflight_held|worker_held|released|quota_pause",
        48,
    )
    pending, waiting, event = summarize(records)
    now = time.time()
    offset = now - time.monotonic()
    boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    start = min(now, max(now - window, offset + int(state["ExecMainStartTimestampMonotonic"]) / 1e6))
    with closing(sqlite3.connect(LEDGER.as_uri() + "?mode=ro", uri=True, timeout=3)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA query_only=ON")
        rows = db.execute(
            "SELECT slot,requested_job,repository,phase,details FROM resources WHERE phase!='destroyed' OR updated>=? ORDER BY created",
            (start,),
        ).fetchall()
    lanes = [
        dict(slot=i, job=pending.get(i), phase="preflight" if pending.get(i) else "idle", **measure(i))
        for i in SLOTS
    ]
    history = populate(rows, lanes, selected["digest"], boot, offset, now, start)
    if (
        service().get("InvocationID") != state.get("InvocationID")
        or json.loads(SELECTOR.read_bytes()) != selected
    ):
        raise ValueError("service changed")
    dispatched = sum(
        x["vm"] and x.get("status") == "in_progress" and x["age"] <= FRESH and x["phase"] == "registered"
        for x in lanes
    )
    hints = (
        {k: number(inventory[-1][1].get(k)) for k in ("live", "candidates", "unavailable")}
        if inventory
        else {}
    )
    return dict(
        utc=datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ"),
        service=label(state["ActiveState"]),
        release=label(selected["release"]),
        restarts=int(state["NRestarts"]),
        lanes=lanes,
        vms=sum(x["vm"] for x in lanes),
        observed=dispatched,
        waiting=waiting,
        event=event,
        inventory=hints,
        history=history,
        window=round(now - start, 1),
    )


def render(view):
    def show(x):
        return "-" if x is None else str(x)

    print(view["utc"], view["service"], view["release"], "restarts", view["restarts"])
    print(
        "Slot  Phase        Repository     Job                    GitHub ID     Runner  Last status   Age    MiB now/peak/max"
    )
    for lane in view["lanes"]:
        repo = show(lane.get("repository")).removeprefix("runspindle-")
        memory = "/".join(show(lane[k]) for k in ("current", "peak", "max"))
        age = "-" if lane.get("age") is None else str(lane["age"]) + "s"
        print(
            f"{lane['slot']:4}  {show(lane['phase']):12} {repo:14} {show(lane.get('name')):22} {show(lane['job']):>13} "
            f"{show(lane.get('runner')):>7}  {show(lane.get('status')):12} {age:>5}  {memory}"
        )
    print(
        f"{view['vms']}/4 VMs up, {view['observed']}/4 observed running in GitHub within {FRESH}s. "
        f"Waiting jobs {show(view['waiting'])}. Last scheduling event {show(view['event'])}."
    )
    held = [str(lane["slot"]) for lane in view["lanes"] if lane["phase"] in ("uncertain", "unmatched")]
    if held:
        print(
            "Unresolved ownership or cleanup on slot",
            ", ".join(held) + ". Admission requires reconciliation.",
        )
    hints = view["inventory"]
    if hints:
        print(
            "Last queue inventory included",
            hints["live"],
            "live runs,",
            hints["candidates"],
            "candidate PRs and",
            hints["unavailable"],
            "read errors.",
        )
    print("Seconds at 0/1/2/3/4 lanes in the last", view["window"], "seconds of this service invocation")
    for kind, info in view["history"].items():
        print(f"  {kind:8} " + " / ".join(str(n) for n in info["seconds"]) + f"    mean {info['mean']:.2f}/4")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="write a machine-readable snapshot")
    parser.add_argument(
        "--seconds", type=int, default=900, help="look back up to 86400 seconds (default 900)"
    )
    args = parser.parse_args()
    if not 1 <= args.seconds <= 86400:
        parser.error("use 1 to 86400 seconds")
    try:
        view = snapshot(args.seconds)
    except (OSError, ValueError, TypeError, KeyError, sqlite3.Error, subprocess.SubprocessError) as error:
        print("Strix snapshot unavailable (" + type(error).__name__ + ").", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(view, sort_keys=True))
    else:
        render(view)
    return 0


if __name__ == "__main__":
    sys.exit(main())
