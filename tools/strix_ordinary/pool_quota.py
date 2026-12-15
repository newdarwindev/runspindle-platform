"""Share live REST budgets across the coordinator and forked runner workers."""

from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from copy import deepcopy
import math
import os
import re
import time

from tools import strix_pilot as pilot
from .release import require


@contextmanager
def fresh_reads(api, route, job):
    """Overlap independent GETs inside a single fresh check. No speculative writes.

    The run, PR, refs, current main and job list remain on the calling
    thread. Each staged read can be consumed only once. Another check
    creates a new group, including after a registration or manager wait.
    """
    prefix = "/repos/" + route.repository
    paths = (
        f"{prefix}/contents/{route.workflow_path}?ref={job['head_sha']}",
        f"{prefix}/contents/validation-partitions.json?ref={job['head_sha']}",
        prefix + "/branches/main/protection",
        prefix + "/collaborators?per_page=100",
        "/user",
    )
    with ThreadPoolExecutor(max_workers=3) as readers:
        pending = {p: readers.submit(api, "GET", p) for p in paths}

        def read(method, path):
            require(method == "GET", "worker eligibility is read-only")
            task = pending.pop(path, None)
            return task.result() if task else api(method, path)

        yield read


class Budget:
    """Keep separate reset windows. /rate_limit can describe a different bucket."""

    def __init__(self, ctx, log):
        self.log = log
        self.windows = ctx.Array("d", 34)
        self.local = OrderedDict()
        self.pid = os.getpid()

    def delay(self, reserve):
        now = time.time()
        with self.windows.get_lock():
            until = self.windows[0]
            for i in range(2, len(self.windows), 2):
                if self.windows[i + 1] <= reserve:
                    until = max(until, self.windows[i])
        return max(0, math.ceil(until - now))

    def before(self):
        # Spread the initial burst of requests from forked guests. No lock
        # is held over a GitHub call or sleep.
        while True:
            with self.windows.get_lock():
                if self.delay(0):
                    raise pilot.GitHubRateLimited("waiting for endpoint quota")
                wait = self.windows[1] - time.monotonic()
                if wait <= 0:
                    self.windows[1] = time.monotonic() + 0.135
                    return
            time.sleep(min(0.15, wait))

    def observe(self, headers, code, limited):
        now = time.time()
        reset = headers.get("x-ratelimit-reset", "")
        left = headers.get("x-ratelimit-remaining", "")
        retry = headers.get("retry-after", "")
        seen = reset.isdecimal() and left.isdecimal()
        if seen:
            reset, left = int(reset) + 5, int(left)
            seen = now < reset <= now + 3610
        with self.windows.get_lock():
            if seen:
                vacant = None
                for i in range(2, len(self.windows), 2):
                    if self.windows[i] <= now:
                        vacant = i
                    elif abs(self.windows[i] - reset) <= 3:
                        previous = self.windows[i + 1]
                        self.windows[i] = max(reset, self.windows[i])
                        self.windows[i + 1] = min(left, previous)
                        if left <= 1200 < previous:
                            self.log("quota_reserve", remaining=left, reset=reset)
                        break
                else:
                    if vacant is None:
                        self.windows[0] = max(self.windows[0], min(self.windows[2::2]))
                        raise pilot.GitHubRateLimited("too many quota windows")
                    self.windows[vacant] = reset
                    self.windows[vacant + 1] = left
                    self.log("quota_window", remaining=left, reset=reset)
            if limited:
                delay = reset - now if seen and left == 0 else 65
                if retry.isdecimal():
                    delay = max(delay, int(retry) + 2)
                self.windows[0] = max(self.windows[0], now + delay)
                self.log("quota_pause", delay=math.ceil(delay), status=code)

    def request(self, args, method, path, include, etag):
        self.before()
        # No cross-worker cache. Only a 304 from GitHub for this same GET
        # can stand in for a live body. Never retain credentials or mutations.
        if self.pid != os.getpid():
            self.local.clear()
            self.pid = os.getpid()
        args = list(args)
        if "--include" not in args:
            args.append("--include")
        conditional = (
            method == "GET"
            and not include
            and etag is None
            and (
                path == "/user"
                or re.fullmatch(
                    r"/repos/newdarwindev/[A-Za-z0-9_.-]+/(?:branches/main(?:/protection)?|collaborators\?per_page=100|contents/[^?]+\?ref=[0-9a-f]{40}|git/ref/heads/.+|actions/runs/[0-9]+(?:/attempts/[0-9]+/jobs\?.+)?)",
                    path,
                )
            )
        )
        old = self.local.get(path) if conditional else None
        if old is not None:
            args.extend(["-H", "If-None-Match: " + old[0]])
        result = pilot.api_once(args, method, include=bool(include or conditional), budget=self)
        if not conditional:
            return result
        value, tag = result
        if value is None:
            require(old is not None, "unbound GitHub 304")
            self.local.move_to_end(path)
            return deepcopy(old[1])
        self.local.pop(path, None)
        if pilot.valid_etag(tag):
            self.local[path] = (tag, deepcopy(value))
            if len(self.local) > 64:
                self.local.popitem(last=False)
        return value
