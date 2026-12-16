"""Read and validate repository-scoped GitHub workflow jobs."""

import re
from dataclasses import dataclass
from urllib.parse import urlencode

PUBLIC_REPOSITORIES = frozenset(
    f"newdarwindev/runspindle{suffix}"
    for suffix in (
        "",
        "-platform",
        "-core",
        "-host",
        "-browser",
        "-tether",
        "-refinery",
        "-console",
        "-lab",
        "-demo-suite",
    )
)
CONSOLE = "newdarwindev/runspindle-console"
CONSOLE_LANES = {
    417166841: (
        "console-ci",
        "console-ci / synthetic fixtures",
        "37851a4d3d7a5a76b21e7b34b7222a160f833594",
    ),
    417166837: (
        "console-build",
        "console-build / synthetic bundle",
        "9fb3154c2fadf58b7525ccbcba0bdfe44a277871",
    ),
}
HOST = "newdarwindev/runspindle-host"
HOST_LANES = {
    417164779: (
        "host-ci",
        "scaffold-structure",
        "b6e8d66404f7f425aaf617099f7c4c104b0d933c",
    ),
    417164777: (
        "adapter-test",
        "synthetic-lifecycle",
        "14e2dc4e6c268e5803187db64f545444a8e96d9f",
    ),
}
TETHER = "newdarwindev/runspindle-tether"
TETHER_LANES = {
    417165903: (
        "tether-ci",
        "tether-ci / upstream",
        "654e7ea6354aa789b9f01d9a487ff2d038f2f8bc",
    ),
    417165902: (
        "mirror-test",
        "mirror-test / disposable",
        "fa5b5a0c1b73ef8367f78b2c614a6e58edcc79ef",
    ),
}
PLATFORM = "newdarwindev/runspindle-platform"
PLATFORM_CI_WORKFLOW = 417167694
PLATFORM_CI_BLOB = "2527359d13479c2ac1577067abe33b3e299c2e46"
PLATFORM_CI_NODE24_BLOB = "7707cba3a39649055ba1782df772b05a650dcf81"
LAB = "newdarwindev/runspindle-lab"
DEMO = "newdarwindev/runspindle-demo-suite"
NEXT = "newdarwindev/runspindle-next-experiment"
WORKBENCH = "newdarwindev/dots-local-sidecar-cloud-infrastructure"
WORKBENCH_REPOSITORY_ID = 1440769126
WORKBENCH_WORKFLOW_ID = 441474835
STATUSLINE = "newdarwindev/custom-estimated-thread-cost"
STATUSLINE_REPOSITORY_ID = 1484041371
STATUSLINE_WORKFLOW_ID = 441484722
STATUSLINE_WORKFLOW_BLOB = "1f316ae71975cf21dea1b51979ce101f7b32aa72"
VIDEO = "newdarwindev/technical-explainer-video"
VIDEO_REPOSITORY_ID = 1484815748
VIDEO_WORKFLOW_ID = 442119228
VIDEO_WORKFLOW_BLOB = "d4eb16d90c8c64a22b9c98393e877cb3349b454d"
RUNSPINDLE_CONTRACTS = ("newdarwindev/runspindle", 417170491)
CORE_RUST_CI = ("newdarwindev/runspindle-core", 417164245)
EXTRA_DIRECT_MANUAL_DISPATCH = frozenset({RUNSPINDLE_CONTRACTS, CORE_RUST_CI})
EXTRA_DIRECT_LANES = {
    ("newdarwindev/runspindle-browser", 417165283): (
        1456480210,
        417165283,
        "browser-ci",
        "c9916203eeca1fe8ab6dce6d72e9c6d48d9a89bd",
        "scaffold-structure",
    ),
    ("newdarwindev/runspindle-browser", 417165284): (
        1456480210,
        417165284,
        "gateway-test",
        "938126a35011484c886d5ef763ee82b5d6780e22",
        "acceptance-blocked",
    ),
    ("newdarwindev/runspindle-refinery", 417166395): (
        1456481329,
        417166395,
        "refinery-ci",
        "5bdf08f319d160a318e58939a2fbd90e1409e63d",
        "scaffold-structure",
    ),
    ("newdarwindev/runspindle-tether", 417805301): (
        1456480763,
        417805301,
        "fleet-qualification",
        "24c3151efbe93356b7272df6c38b25a6e8e6bbe9",
        "strix-linux-x64",
    ),
    RUNSPINDLE_CONTRACTS: (
        1456485871,
        RUNSPINDLE_CONTRACTS[1],
        "contracts",
        "95b12752120eafbe02935205d36c5ee44087685c",
        "scaffold-structure",
    ),
    CORE_RUST_CI: (
        1456479093,
        CORE_RUST_CI[1],
        "rust-ci",
        "5f2f6b29acff1bd1ece851e2fd3d72cfc9f0e974",
        "component-contracts",
    ),
}
DIRECT_REPOSITORIES = PUBLIC_REPOSITORIES | {NEXT, WORKBENCH, STATUSLINE, VIDEO}
PARTITIONS = (
    "quality",
    "component",
    "rust",
    "mutation_1",
    "mutation_2",
    "mutation_3",
    "mutation_4",
)
SOURCE_PATH = ".github/workflows/validation.yml"
SHA = re.compile(r"[0-9a-f]{40}")


class RoutingError(ValueError):
    """A rejected or uncertain GitHub job observation."""


def positive(value):
    return type(value) is int and value > 0


def inventory(api, path, field, filters=None):
    """Read a complete bounded inventory or leave its result unknown."""
    rows = []
    for page in range(1, 11):
        query = urlencode((filters or {}) | {"per_page": 100, "page": page})
        value = api("GET", f"{path}?{query}")
        batch = value.get(field)
        count = value.get("total_count")
        if type(batch) is not list or type(count) is not int or not 0 <= count <= 1000:
            raise RoutingError("GitHub inventory is unavailable or oversized")
        rows.extend(batch)
        if (
            any(not positive(row.get("id")) for row in rows)
            or len({row["id"] for row in rows}) != len(rows)
            or len(rows) > count
        ):
            raise RoutingError("GitHub inventory changed while paging")
        if len(rows) == count:
            return rows
        if len(batch) != 100:
            break
    raise RoutingError("GitHub inventory pagination was incomplete")


@dataclass(frozen=True)
class Route:
    repository: str
    repository_id: int
    workflow_id: int
    workflow_blob: str
    additional_workflow_blobs: tuple[str, ...] = ()

    def __post_init__(self):
        if (
            self.repository not in DIRECT_REPOSITORIES
            or not positive(self.repository_id)
            or not positive(self.workflow_id)
            or not SHA.fullmatch(self.workflow_blob)
            or not isinstance(self.additional_workflow_blobs, (tuple, list))
            or any(
                not isinstance(blob, str) or not SHA.fullmatch(blob)
                for blob in self.additional_workflow_blobs
            )
        ):
            raise RoutingError("invalid approved direct route")
        if self.repository == WORKBENCH and (
            self.repository_id != WORKBENCH_REPOSITORY_ID
            or self.workflow_id != WORKBENCH_WORKFLOW_ID
        ):
            raise RoutingError("unreviewed Workbench workflow")
        if self.repository == STATUSLINE and (
            self.repository_id != STATUSLINE_REPOSITORY_ID
            or self.workflow_id != STATUSLINE_WORKFLOW_ID
            or self.workflow_blob != STATUSLINE_WORKFLOW_BLOB
            or self.additional_workflow_blobs
        ):
            raise RoutingError("unreviewed status-line validation")
        if self.repository == VIDEO and (
            self.repository_id != VIDEO_REPOSITORY_ID
            or self.workflow_id != VIDEO_WORKFLOW_ID
            or self.workflow_blob != VIDEO_WORKFLOW_BLOB
            or self.additional_workflow_blobs
        ):
            raise RoutingError("unreviewed video qualification")
        if self.extra_direct_lane is not None and (
            self.repository_id != self.extra_direct_lane[0]
            or self.workflow_blob != self.extra_direct_lane[3]
            or self.additional_workflow_blobs
        ):
            raise RoutingError("unreviewed extra direct lane")
        if self.console_lane is not None and (
            self.repository_id != 1456481885
            or self.workflow_blob != self.console_lane[2]
            or self.additional_workflow_blobs
        ):
            raise RoutingError("unreviewed Console lane")
        if self.host_lane is not None and (
            self.repository_id != 1456479612
            or self.workflow_blob != self.host_lane[2]
            or self.additional_workflow_blobs
        ):
            raise RoutingError("unreviewed Host lane")
        if self.tether_lane is not None and (
            self.repository_id != 1456480763
            or self.workflow_blob != self.tether_lane[2]
            or self.additional_workflow_blobs
        ):
            raise RoutingError("unreviewed Tether lane")
        if self.platform_ci and (
            self.repository_id != 1456482803
            or self.workflow_blob not in (PLATFORM_CI_BLOB, PLATFORM_CI_NODE24_BLOB)
            or self.additional_workflow_blobs
        ):
            raise RoutingError("unreviewed Platform CI workflow")
        object.__setattr__(
            self, "additional_workflow_blobs", tuple(self.additional_workflow_blobs)
        )

    @property
    def console_lane(self):
        return (
            CONSOLE_LANES.get(self.workflow_id) if self.repository == CONSOLE else None
        )

    @property
    def extra_direct_lane(self):
        return EXTRA_DIRECT_LANES.get((self.repository, self.workflow_id))

    @property
    def host_lane(self):
        return HOST_LANES.get(self.workflow_id) if self.repository == HOST else None

    @property
    def tether_lane(self):
        return TETHER_LANES.get(self.workflow_id) if self.repository == TETHER else None

    @property
    def platform_ci(self):
        return self.repository == PLATFORM and self.workflow_id == PLATFORM_CI_WORKFLOW

    @property
    def events(self):
        if self.extra_direct_lane is not None:
            if self.repository == TETHER:
                return ("workflow_dispatch",)
            if (self.repository, self.workflow_id) in EXTRA_DIRECT_MANUAL_DISPATCH:
                return ("push", "workflow_dispatch")
            return ("push",)
        if self.repository == VIDEO:
            return ("workflow_dispatch",)
        if self.platform_ci:
            return ("workflow_run",)
        return (
            ("push", "workflow_dispatch")
            if self.host_lane or self.tether_lane
            else ("push",)
        )

    def accepts_source(self, event, branch):
        if not isinstance(branch, str) or event not in self.events:
            return False
        if self.extra_direct_lane is not None:
            return branch == "main"
        if self.repository == WORKBENCH:
            return branch == "feat/lima-remote-desktop"
        if self.repository == STATUSLINE:
            return branch == "main"
        if self.repository == VIDEO:
            return branch == "main"
        if self.platform_ci:
            return branch == "main"
        if branch == "main":
            return True
        if self.host_lane:
            return (
                event == "workflow_dispatch"
                and re.fullmatch(r"qualify/host-[A-Za-z0-9-]+", branch) is not None
            )
        if self.tether_lane:
            return re.fullmatch(r"ci/tether-lanes-[^/]+", branch) is not None
        ci_branch = r"ci/console-strix-[^/]*" if self.console_lane else r"ci/[^/]+"
        return re.fullmatch(ci_branch, branch) is not None

    @property
    def workflow_path(self):
        if self.extra_direct_lane is not None:
            return f".github/workflows/{self.extra_direct_lane[2]}.yml"
        if self.repository == VIDEO:
            return ".github/workflows/fleet-qualification.yml"
        if self.repository == WORKBENCH:
            return ".github/workflows/workbench-preview.yml"
        if self.platform_ci:
            return ".github/workflows/platform-ci.yml"
        if self.host_lane is not None:
            return f".github/workflows/{self.host_lane[0]}.yml"
        if self.console_lane is not None:
            return f".github/workflows/{self.console_lane[0]}.yml"
        if self.tether_lane is not None:
            return f".github/workflows/{self.tether_lane[0]}.yml"
        if self.repository == DEMO:
            return ".github/workflows/fixtures.yml"
        return (
            ".github/workflows/local-ci.yml" if self.repository == LAB else SOURCE_PATH
        )

    @property
    def private(self):
        return self.repository == NEXT


@dataclass(frozen=True)
class Attempt:
    route: Route
    run_id: int
    attempt: int
    sha: str
    workflow_blob: str

    @property
    def key(self):
        return f"strix-v1:{self.route.repository_id}:{self.run_id}:{self.attempt}:{self.sha}"

    @property
    def repository_path(self):
        return f"/repos/{self.route.repository}"


def observe_push(api, route, run_id, *, statuses=("in_progress",), actor_ids=None):
    """Read the approved event and pin the workflow bytes at its exact commit."""
    if not positive(run_id):
        raise RoutingError("invalid workflow run ID")
    path = f"/repos/{route.repository}"
    run = api("GET", f"{path}/actions/runs/{run_id}")
    head = run.get("head_sha", "")
    branch = run.get("head_branch", "")
    if (
        run.get("id") != run_id
        or run.get("workflow_id") != route.workflow_id
        or run.get("path") != route.workflow_path
        or run.get("status") not in statuses
        or not route.accepts_source(run.get("event"), branch)
        or not isinstance(head, str)
        or not SHA.fullmatch(head)
        or not positive(run.get("run_attempt"))
    ):
        raise RoutingError("workflow run is outside the approved route")
    if actor_ids is not None and any(
        (run.get(field) or {}).get("id") not in actor_ids
        for field in ("actor", "triggering_actor")
    ):
        raise RoutingError("workflow run actor is outside the approved route")
    for field in ("repository", "head_repository"):
        repository = run.get(field) or {}
        if (
            repository.get("id") != route.repository_id
            or repository.get("full_name") != route.repository
            or repository.get("private") is not route.private
        ):
            raise RoutingError("source repository identity did not match")
    workflow = api("GET", f"{path}/contents/{route.workflow_path}?ref={head}")
    workflow_blob = workflow.get("sha")
    if workflow.get("type") != "file" or workflow_blob not in (
        route.workflow_blob,
        *route.additional_workflow_blobs,
    ):
        raise RoutingError("workflow is outside the approved revision")
    return Attempt(route, run_id, run["run_attempt"], head, workflow_blob)
