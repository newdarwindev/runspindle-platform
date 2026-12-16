"""Bounded queue discovery. Hints never grant a reservation or select a revision."""

import json
import subprocess
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from tools.runner_fleet.github_jobs import positive

from . import submission as pr
from .release import require

ACTIVE = ("queued", "pending", "in_progress")
INTERVAL = 50
DEEP = 300


@dataclass(frozen=True)
class Hint:
    index: int
    run: int
    attempt: int
    head: str
    status: str


def listing(path, etag=None):
    from tools import strix_pilot as pilot

    if pilot.POOL_BUDGET is not None:
        result, tag = pilot.api("GET", path, include=True, etag=etag)
        if result is None:
            require(etag is not None, "unbound queue response")
            return None, etag
        return result, tag if pilot.valid_etag(tag) else None
    argv = [
        "/usr/bin/gh",
        "api",
        "--hostname",
        "github.com",
        "--method",
        "GET",
        "--include",
        "-H",
        "X-GitHub-Api-Version: 2026-03-10",
        path,
    ]
    if etag:
        argv.extend(["-H", "If-None-Match: " + etag])
    result = subprocess.run(argv, timeout=10, capture_output=True, text=True)
    headers, sep, body = result.stdout.partition("\n\n")
    require(headers.startswith("HTTP/") and sep, "incomplete queue response")
    code = headers.splitlines()[0].split()[1]
    if code == "304" and etag:
        return None, etag
    require(code == "200" and result.returncode == 0, "queue listing unavailable")
    tag = next(
        (v.split(":", 1)[1].strip() for v in headers.splitlines() if v.lower().startswith("etag:")), None
    )
    if tag is not None and (len(tag) > 128 or not tag.isascii() or not tag.isprintable()):
        tag = None
    return json.loads(body), tag


class Inbox:
    def __init__(self, routes, package, log, *, read=listing, pulls=pr.rows, clock=time.monotonic):
        self.routes = routes
        self.package = package
        self.log = log
        self.read = read
        self.pulls = pulls
        self.clock = clock
        self.by_repo = {}
        for index, route in enumerate(routes):
            self.by_repo.setdefault(route.repository, {})[route.workflow_id] = index
        self.cache = {}
        self.next = 0
        self.deep = 0
        self.queue = []
        self.heads = []
        self.seen = {}
        self.failures = set()
        self.observed = None

    def page(self, repo, query):
        path = f"/repos/{repo}/actions/runs?{query}"
        old, previous = self.cache.get(path, (None, None))
        obj, tag = self.read(path, old)
        if obj is None:
            require(previous is not None and old and tag == old, "unbound conditional queue response")
            return previous
        rows = obj["workflow_runs"]
        require(
            type(rows) is list
            and len(rows) <= 100
            and type(obj["total_count"]) is int
            and obj["total_count"] >= len(rows),
            "incomplete workflow list",
        )
        hints = []
        for row in rows:
            index = self.by_repo[repo].get(row["workflow_id"])
            if index is None or row["status"] not in ACTIVE:
                continue
            route = self.routes[index]
            if row["event"] not in route.events or not route.accepts_source(row["event"], row["head_branch"]):
                continue
            require(
                positive(row["id"]) and positive(row["run_attempt"]) and pr.OID.fullmatch(row["head_sha"]),
                "invalid run hint",
            )
            hints.append(Hint(index, row["id"], row["run_attempt"], row["head_sha"], row["status"]))
        result = (tuple(hints), len(rows), obj["total_count"])
        if tag:
            self.cache[path] = tag, result
        else:
            self.cache.pop(path, None)
        return result

    def repository(self, repo, deep):
        # One inaccessible route or malformed payload must not discard another
        # repository's changes. Protect the payload of all transport errors.
        hints, ready, issues, observations = [], [], [], {}
        try:
            first, size, total = self.page(repo, "per_page=50")
            hints.extend(first)
            if size < min(50, total):
                self.cache.pop(f"/repos/{repo}/actions/runs?per_page=50", None)
                issues.append(("recent", "IncompletePage"))
                deep = True
            elif total > size:
                # A rerun may be older than the newest fifty pushes. Re-read
                # active pages instead of dropping a previously observed hint.
                recent = {(h.index, h.run) for h in first}
                deep = deep or any(
                    self.routes[h.index].repository == repo and (h.index, h.run) not in recent
                    for h in self.queue
                )
        except Exception as exc:
            issues.append(("recent", type(exc).__name__))
        retry = any(name == repo and source in (*ACTIVE, "recent") for name, source, _ in self.failures)
        if (deep or retry) and (not issues or issues == [("recent", "IncompletePage")]):
            for status in ACTIVE:
                try:
                    for page in range(1, 11):
                        query = f"status={status}&per_page=100&page={page}"
                        seq, size, total = self.page(repo, query)
                        hints.extend(seq)
                        if size != min(100, total - (page - 1) * 100) or total > 1000:
                            self.cache.pop(f"/repos/{repo}/actions/runs?{query}", None)
                            raise ValueError("incomplete active queue")
                        if page * 100 >= total:
                            break
                except Exception as exc:
                    issues.append((status, type(exc).__name__))
        cfg = self.package["repos"].get(repo)
        if cfg:
            route = self.routes[self.by_repo[repo][cfg["workflow_id"]]]
            try:
                base, records = self.pulls(route)
                for row in records:
                    try:
                        number = row["number"]
                        accepted = pr.eligible(route, row, base, exceptional=cfg.get("retry"))
                        observations[number] = (row["headRefOid"], row["isDraft"], accepted, base)
                        if accepted:
                            ready.append((route, row))
                    except Exception as exc:
                        issues.append(("pull", type(exc).__name__))
            except Exception as exc:
                issues.append(("inventory", type(exc).__name__))
        return hints, ready, issues, observations

    def sample(self, *, force=False):
        now = self.clock()
        if not force and self.observed is not None and now < self.next:
            return False
        deep = now >= self.deep
        changes, eligible, issues = {}, [], set()
        repos = list(self.by_repo)
        # Join all readers before forking a worker. Readers perform no mutations.
        with ThreadPoolExecutor(max_workers=3) as readers:
            tasks = [readers.submit(self.repository, repo, deep) for repo in repos]
            for repo, task in zip(repos, tasks):
                try:
                    hints, ready, errors, pulls = task.result()
                except Exception as exc:
                    issues.add((repo, "read", type(exc).__name__))
                    continue
                issues.update((repo, kind, reason) for kind, reason in errors)
                for h in hints:
                    changes.setdefault((h.index, h.run), h)
                eligible.extend(ready)
                for number, state in pulls.items():
                    key = (repo, number)
                    if key in self.seen and self.seen[key] != state:
                        self.log(
                            "pr_changed",
                            repo=repo,
                            pr=number,
                            head=state[0],
                            draft=state[1],
                            eligible=state[2],
                        )
                    self.seen[key] = state
                if not any(kind in ("pull", "inventory") for kind, _ in errors):
                    for key in tuple(self.seen):
                        if key[0] == repo and key[1] not in pulls:
                            self.seen.pop(key)
        if deep:
            self.deep = self.clock() + DEEP
        for repo, kind, reason in sorted(issues - self.failures):
            self.log("read_held", repo=repo, source=kind, reason=reason)
        for repo, kind, reason in sorted(self.failures - issues):
            self.log("read_restored", repo=repo, source=kind)
        current = sorted(changes.values(), key=lambda h: (h.index, h.run, h.attempt))
        prior = {(h.index, h.run, h.attempt, h.status) for h in self.queue}
        for hint in current:
            if (hint.index, hint.run, hint.attempt, hint.status) not in prior:
                self.log(
                    "queue_change",
                    repo=self.routes[hint.index].repository,
                    run=hint.run,
                    attempt=hint.attempt,
                    head=hint.head,
                    status=hint.status,
                )
        if (
            self.observed is None
            or self.failures != issues
            or self.queue != current
            or len(eligible) != len(self.heads)
        ):
            self.log(
                "inventory",
                repositories=len(repos),
                routes=len(self.routes),
                live=len(current),
                candidates=len(eligible),
                unavailable=len(issues),
            )
        self.observed = self.clock()
        self.next = self.observed + INTERVAL
        self.failures = issues
        self.queue = current
        self.heads = eligible
        return True

    def available(self, cursor: int, held: dict[tuple[int, int], float]) -> Iterator[Hint]:
        """Round-robin across routes, FIFO within one workflow. Refresh before every action."""
        for hint in sorted(self.queue, key=lambda h: ((h.index - cursor) % len(self.routes), h.run)):
            if held.get((hint.index, hint.run), 0) <= self.clock():
                yield hint
