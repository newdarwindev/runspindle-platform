"""Reconcile trusted PR heads to single-use direct refs. Never execute PR code here."""

from contextlib import nullcontext
import json
import re
import sqlite3
import subprocess
import time
from urllib.parse import quote

from .release import OWNER, STATE, canonical, require
from tools.runner_fleet.github_jobs import positive, inventory

CONTEXT = "validation / strix-linux-x64"
APP = 15368
OID = re.compile(r"[0-9a-f]{40}")
REF = re.compile(r"ci/strix-pr-([1-9][0-9]{0,9})-([a-f0-9]{40})")
QUERY = """query($name:String!) {
  repository(owner:"newdarwindev", name:$name) {
    databaseId nameWithOwner isArchived isDisabled isFork
    defaultBranchRef {name target {oid}}
    pullRequests(first:80, baseRefName:"main", states:OPEN) {
      totalCount nodes {
        number isDraft state isCrossRepository author {login} reviewDecision
        mergeable mergeStateStatus headRefName headRefOid baseRefName baseRefOid
        headRef {target {oid}} headRepository {nameWithOwner databaseId}
        autoMergeRequest {mergeMethod enabledBy {login}} isInMergeQueue
        reviewThreads(first:100) {totalCount nodes {isResolved}}
        commits(last:1) {nodes {commit {oid statusCheckRollup {
          contexts(first:100) {totalCount nodes {
            __typename ... on CheckRun {databaseId name status conclusion
              checkSuite {app {databaseId} workflowRun {databaseId event}}}
            ... on StatusContext {context state}
          }}
        }}}}
      }
    }
  }
}"""


def connection(obj):
    require(
        type(obj["totalCount"]) is int and obj["totalCount"] == len(obj["nodes"]),
        "incomplete GitHub connection",
    )
    return obj["nodes"]


def rows(route):
    response = subprocess.run(
        [
            "/usr/bin/gh",
            "api",
            "--hostname",
            "github.com",
            "graphql",
            "-f",
            "query=" + QUERY,
            "-f",
            "name=" + route.repository.split("/")[1],
        ],
        capture_output=True,
        timeout=25,
    )
    require(response.returncode == 0, "PR read unavailable")
    data = json.loads(response.stdout)
    require("errors" not in data, "incomplete PR read")
    repo = data["data"]["repository"]
    ref = repo["defaultBranchRef"]
    require(
        repo["databaseId"] == route.repository_id
        and repo["nameWithOwner"] == route.repository
        and repo["isArchived"] is repo["isDisabled"] is repo["isFork"] is False
        and ref["name"] == "main",
        "unexpected repository",
    )
    return ref["target"]["oid"], connection(repo["pullRequests"])


def contexts(pr):
    (node,) = pr["commits"]["nodes"]
    require(node["commit"]["oid"] == pr["headRefOid"], "PR commit changed")
    rollup = node["commit"]["statusCheckRollup"]
    return [] if rollup is None else connection(rollup["contexts"])


def prior_failure(row, pr, exceptional):
    return (
        exceptional
        and pr["number"] == exceptional["number"]
        and pr["headRefOid"] == exceptional["head"]
        and row.get("name") == CONTEXT
        and row.get("conclusion") == "FAILURE"
        and row["databaseId"] == exceptional["job"]
        and row["checkSuite"]["app"]["databaseId"] == APP
        and row["checkSuite"]["workflowRun"]["databaseId"] == exceptional["run"]
    )


def eligible(route, pr, base, *, exceptional=None, running=None):
    """Fail closed on missing, stale or conflicting approval and on existing results."""
    owner = route.repository.split("/")[0]
    head = pr["headRefOid"]
    if (
        not positive(pr["number"])
        or pr["state"] != "OPEN"
        or pr["isDraft"] is not False
        or pr["isCrossRepository"] is not False
        or (pr["author"] or {}).get("login") != owner
        or pr["headRepository"] != {"nameWithOwner": route.repository, "databaseId": route.repository_id}
        or not OID.fullmatch(head)
        or (pr["headRef"] or {}).get("target", {}).get("oid") != head
        or not pr["headRefName"]
        or pr["headRefName"] == "main"
        or pr["baseRefName"] != "main"
        or pr["baseRefOid"] != base
        or head == base
        or pr["mergeable"] != "MERGEABLE"
        or pr["mergeStateStatus"] in ("DIRTY", "BEHIND", "UNKNOWN", "DRAFT")
        or pr["reviewDecision"] == "CHANGES_REQUESTED"
        or pr["isInMergeQueue"] is not False
        or any(row["isResolved"] is not True for row in connection(pr["reviewThreads"]))
    ):
        return False
    auto = pr["autoMergeRequest"]
    if auto and ((auto["enabledBy"] or {}).get("login") != owner or auto["mergeMethod"] != "SQUASH"):
        return False
    if not running and re.fullmatch("ci/[^/]+", pr["headRefName"]):
        return False
    for c in contexts(pr):
        name = c.get("name") or c.get("context")
        if name != CONTEXT and not (name or "").startswith("validation / "):
            continue
        if running and c["__typename"] == "CheckRun":
            run = c["checkSuite"]["workflowRun"] or {}
            if run.get("databaseId") == running and c["checkSuite"]["app"]["databaseId"] == APP:
                continue
        if prior_failure(c, pr, exceptional):
            continue
        if (
            exceptional
            and pr["number"] == exceptional["number"]
            and head == exceptional["head"]
            and c.get("name") != CONTEXT
            and c.get("checkSuite", {}).get("workflowRun", {}).get("databaseId") == exceptional["run"]
        ):
            continue
        return False
    return True


def get_ref(api, route, branch):
    result = api("GET", f"/repos/{route.repository}/git/ref/heads/{quote(branch, safe='/')}")
    require(
        result["ref"] == "refs/heads/" + branch
        and result["object"]["type"] == "commit"
        and OID.fullmatch(result["object"]["sha"]),
        "invalid Git ref",
    )
    return result["object"]["sha"]


def trusted(api, route, base):
    pre = "/repos/" + route.repository
    main = api("GET", pre + "/branches/main")
    require(
        main["name"] == "main" and main["protected"] is True and main["commit"]["sha"] == base,
        "protected base moved",
    )
    checks = api("GET", pre + "/branches/main/protection")["required_status_checks"]
    require(
        checks["strict"] is True and {"context": CONTEXT, "app_id": APP} in checks["checks"],
        "mandatory Actions context or strict protection missing",
    )
    writers = api("GET", pre + "/collaborators?per_page=100")
    require(
        isinstance(writers, list)
        and len(writers) < 100
        and {u["id"] for u in writers if u["permissions"]["push"]} == {OWNER},
        "owner-only write boundary changed",
    )
    require(api("GET", "/user")["id"] == OWNER, "unapproved submitting actor")


def workflow(api, route, sha, policies):
    pre = "/repos/" + route.repository
    data = api("GET", pre + "/contents/" + route.workflow_path + "?ref=" + sha)
    require(
        data["type"] == "file"
        and data["path"] == route.workflow_path
        and data["sha"] in (route.workflow_blob, *route.additional_workflow_blobs)
        and data["sha"] in policies,
        "unsupported direct workflow revision",
    )
    pin = api("GET", pre + "/contents/validation-partitions.json?ref=" + sha)
    require(
        pin["type"] == "file"
        and pin["path"] == "validation-partitions.json"
        and pin["sha"] in policies[data["sha"]]["partitions"],
        "unsupported validation contract",
    )
    return data["sha"]


def current(api, route, number, head, config, *, running=None):
    base, prs = rows(route)
    (pr,) = [p for p in prs if p["number"] == number and p["headRefOid"] == head]
    require(eligible(route, pr, base, exceptional=config.get("retry"), running=running), "PR ineligible")
    trusted(api, route, base)
    require(get_ref(api, route, pr["headRefName"]) == head, "superseded source ref")
    return base, pr


def existing(api, route, head):
    return inventory(
        api,
        f"/repos/{route.repository}/actions/workflows/{route.workflow_id}/runs",
        "workflow_runs",
        {"head_sha": head},
    )


def branch_for(number, head):
    require(positive(number) and OID.fullmatch(head), "bad submission identity")
    return f"ci/strix-pr-{number}-{head}"


def create_ref(route, branch, head):
    require(REF.fullmatch(branch) and REF.fullmatch(branch)[2] == head, "wrong publication target")
    response = subprocess.run(
        [
            "/usr/bin/gh",
            "api",
            "--hostname",
            "github.com",
            "--method",
            "POST",
            f"/repos/{route.repository}/git/refs",
            "-f",
            "ref=refs/heads/" + branch,
            "-f",
            "sha=" + head,
        ],
        capture_output=True,
        timeout=30,
    )
    require(response.returncode == 0, "ref publication uncertain, reconcile without resending")
    result = json.loads(response.stdout)
    require(
        result["ref"] == "refs/heads/" + branch and result["object"]["sha"] == head,
        "unexpected ref publication result",
    )


def record_intent(db, route, pr, base, blob, branch):
    key = f"strix-submit:{route.repository_id}:{pr['headRefOid']}"
    value = dict(
        number=pr["number"],
        head=pr["headRefOid"],
        source=pr["headRefName"],
        base=base,
        branch=branch,
        workflow=blob,
        auto=pr["autoMergeRequest"],
    )
    db.execute("INSERT INTO control(key,value) VALUES(?,?)", (key, canonical(value).decode()))
    return value


def publish(state, api, route, number, head, config, capacity, *, stream=None):
    """A durable intent precedes the one create-only request. Never retry an uncertain write."""
    branch = branch_for(number, head)
    with state.lock() if stream is None else nullcontext():
        if stream is None:
            require(not state.active(), "capacity already in use")
            capacity()
        else:
            from .pool_stream import Stream

            require(type(stream) is Stream and stream.state is state, "unknown publisher")
            stream.authorize(route, head)
        start = time.monotonic()
        base, pr = current(api, route, number, head, config)
        blob = workflow(api, route, head, config["workflows"])
        prior = existing(api, route, head)
        retry = config.get("retry")
        require(
            not prior
            or (
                retry
                and number == retry["number"]
                and head == retry["head"]
                and len(prior) == 1
                and prior[0]["id"] == retry["run"]
                and prior[0]["conclusion"] == retry["conclusion"]
                and prior[0]["status"] == "completed"
                and prior[0]["run_attempt"] == retry["attempt"]
                and prior[0]["head_sha"] == head
                and prior[0]["actor"]["id"] == prior[0]["triggering_actor"]["id"] == OWNER
                and any(prior_failure(c, pr, retry) for c in contexts(pr))
            ),
            "run already exists for this SHA",
        )
        require(
            not api("GET", f"/repos/{route.repository}/git/matching-refs/heads/{branch}"),
            "immutable validation ref already exists",
        )
        base2, pr2 = current(api, route, number, head, config)
        require(
            base == base2
            and all(pr[k] == pr2[k] for k in ("headRefName", "headRefOid", "autoMergeRequest", "baseRefOid"))
            and time.monotonic() - start < 45,
            "stale submission observation",
        )
        with stream.lock() if stream is not None else nullcontext(), state.transaction():
            if stream is None:
                require(not state.active(), "reservation raced submission")
            else:
                stream.authorize(route, head)
                require(
                    pr["autoMergeRequest"] is None and time.monotonic() - start < 45,
                    "changed rolling publication",
                )
            intent = record_intent(state.db, route, pr, base, blob, branch)
        create_ref(route, branch, head)
        require(get_ref(api, route, branch) == head, "committed ref did not match")
        return intent


def intent_for(route, head):
    key = f"strix-submit:{route.repository_id}:{head}"
    from contextlib import closing

    with closing(sqlite3.connect((STATE / "fleet.sqlite").as_uri() + "?mode=ro", uri=True)) as db:
        row = db.execute("SELECT value FROM control WHERE key=?", (key,)).fetchone()
    return json.loads(row[0]) if row else None
