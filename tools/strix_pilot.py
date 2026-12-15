"""Dispatch exact GitHub jobs to disposable Strix guests under the fleet lock."""

import argparse
import base64
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing, contextmanager, nullcontext
import fcntl
from functools import lru_cache
import hashlib
from itertools import islice
import json
from multiprocessing import get_context
import os
from pathlib import Path
import re
import signal
import shutil
import socket
import sqlite3
import stat
import shlex
import subprocess
import sys
from threading import Event, Lock
import time
from uuid import uuid4

from tools.runner_fleet import backend as fleet_backend
from tools.runner_fleet.exact_smoke import (Smoke, IMAGE_PATH as SMOKE_IMAGE_PATH,
    IMAGE_SHA as SMOKE_IMAGE_SHA, MANIFEST as SMOKE_MANIFEST)
from tools.runner_fleet.direct_routing import CORE_SHARD_NAMES, enroll_job, queued_jobs
from tools.runner_fleet.ephemeral_registration import LABEL, configure, start_listener
from tools.runner_fleet.preparation_hold import PreparationDeferral, PreparationHold
from tools.runner_fleet.github_jobs import DEMO, DIRECT_REPOSITORIES, LAB, NEXT, Route, RoutingError, inventory
from tools.runner_fleet.job_image_pin import (
    verify_platform_job_image,
    verify_root_job_image,
)

SUPPORT = Path("/home/standard/Projects/runspindle-platform-image-custody-shared-20261209")
SUPPORT_SHA = "ca221100fa41117f9d8e1b98b05acef885b0e7ff"
LIGHT_SUPPORT = Path("/home/standard/Projects/runspindle-platform-strix-three-slot-support-20261120")
LIGHT_SUPPORT_SHA = "51a31d553af6ae0b88aac4a2e393d4daf5396f07"
MIXED_SLOT_FLAG = Path("/etc/runspindle-fleet/enable-four-mixed-slots")
MIXED_SLOT_HELPER_SHA = "29cdfc1a8f10372af78ceb77f34070aa405b0dcc5ffd2f106cf85752aebf3943"
LIGHT_SLOT_FLAG = Path("/etc/runspindle-fleet/enable-light-slot")
THIRD_SLOT_FLAG = Path("/etc/runspindle-fleet/enable-third-ordinary-slot")
THIRD_SLOT_HELPER_SHA = "703d272c802926b97ddc8f7064ce0f09202c2998deed445236b439fa4e201cef"
LIGHT_WORKFLOWS = {
    NEXT: "43ee0025394d8d2d4cd3d69f4822381d541b1fe4",
    LAB: "fb048fa31ecec128f2518f847eb67d04307e3705",
}
LIGHT_AGGREGATE_WORKFLOWS = {
    "newdarwindev/runspindle": "bba7664a55dc961f339579c84bdcbde86af720c9",
    "newdarwindev/runspindle-browser": "ef7080f2f8d334f5e9353e06fe187afd8e1065b1",
    "newdarwindev/runspindle-console": "dcd890f5ade00e4c9a77cf511d6cedac38303597",
    "newdarwindev/runspindle-core": "df2d28230a3388c4b7e8e007f080551bfbfcd9cb",
    "newdarwindev/runspindle-host": "1224fd80383058a9c4eafad9bfdab8410cd56933",
    "newdarwindev/runspindle-tether": "b95cf4d906807224abb27891691a3e561c0338c2",
}
# Additional Tether workflows with the same reviewed aggregate step.
LIGHT_TETHER_AGGREGATE_HEADS = {
    "d86b2440139eea7bc522eb4dfc3920cd759bec7e": "60e758b5b8ac682d7fb2c0763aac889cd8080edd",
    "ad80e49b7eb14a02eb57bfc1e554b92f58c0203a": "cb4d52bf0714cd065b439d515591a2a568b76544",
}
FLEET_STATE = Path("/home/standard/.local/state/runspindle-fleet")
ROOT = Path("/var/lib/runspindle-fleet")
GIB = 1024**3
ROOT_FREE_RESERVE = 30 * GIB
# Stopped direct overlays are renamed on their own mount. Budget each guest's
# full disk, QCOW2 overhead, seed and serial output once. The shared allowance
# covers one 4 GiB archive, 2 GiB for other writes, and 15.75 GiB remaining free.
ORDINARY_GUEST_DISK_ALLOWANCE = 25 * GIB
SHARED_DISK_ALLOWANCE = (4 + 2) * GIB + 15 * GIB + 3 * GIB // 4
SINGLE_DISK_RESERVE = SHARED_DISK_ALLOWANCE + ORDINARY_GUEST_DISK_ALLOWANCE
PARALLEL_DISK_RESERVE = SHARED_DISK_ALLOWANCE + 2 * ORDINARY_GUEST_DISK_ALLOWANCE
SINGLE_MEMORY_RESERVE = 13 * GIB
# Reserve three fully allocated 24 GiB guest disks, 1 GiB per guest for
# overhead, and another full disk's worth of shared thin-pool headroom.
THREE_SLOT_DISK_RESERVE = (3 * (24 + 1) + 24) * GIB
LIGHT_MEMORY_LIMIT = 2560 * 1024**2
GUEST_MEMORY_LIMIT = 6656 * 1024**2
STANDARD_GUEST_MEMORY_LIMIT = 7 * 1024**3
COMPACT_MEMORY_LIMIT = 4608 * 1024**2
COMPACT_PROFILE_FLAG = Path("/etc/runspindle-fleet/enable-compact-profile")
PARALLEL_HOST_MEMORY_RESERVE = 2 * GIB
# Keep SDP guests online while admitting measured CI guests. The full guest
# cgroup limit and unused peer headroom remain charged below on every attempt.
THREE_ORDINARY_HOST_MEMORY_RESERVE = 2 * GIB
MIXED_SLIM_LIMIT = 2304 * 1024**2
SLIM_FILL_SECONDS = 120
SLIM_FILL_COOLDOWN_SECONDS = 300
MIXED_MEMORY_LIMIT = 3 * GIB
MIXED_MEDIUM_LIMIT = 4608 * 1024**2
MIXED_FLEET_MEMORY_LIMIT = 21 * GIB
# Only exact repository/workflow/job combinations with measured headroom
# qualify for a smaller VM. Workflows can name identical jobs in other repos.
MIXED_JOB_PROFILES = {
    ("runspindle", "eb5a41165220044dd63431d506e528c564fb6133"): {
        MIXED_SLIM_LIMIT: (
            "validation / component", "validation / quality", "validation / strix-linux-x64",
            *(f"validation / mutation_{index}" for index in range(1, 5)),
        ),
        MIXED_MEMORY_LIMIT: ("validation / rust",),
    },
    ("runspindle", "bba7664a55dc961f339579c84bdcbde86af720c9"): {
        MIXED_SLIM_LIMIT: (
            "validation / component",
            "validation / quality",
            "validation / strix-linux-x64",
            *(f"validation / mutation_{index}" for index in range(1, 5)),
        ),
        MIXED_MEMORY_LIMIT: ("validation / rust",),
    },
    ("runspindle", "c98c66b84136c2d270406eb9a7ee3efc9bfb3725"): {
        MIXED_SLIM_LIMIT: (
            "validation / component",
            "validation / quality",
            "validation / strix-linux-x64",
            "validation / mutation_1",
        ),
        MIXED_MEMORY_LIMIT: ("validation / rust",),
    },
    ("runspindle-platform", "1224fd80383058a9c4eafad9bfdab8410cd56933"): {
        MIXED_SLIM_LIMIT: (
            "validation / quality", "validation / rust", "validation / strix-linux-x64",
            *(f"validation / mutation_{index}" for index in range(1, 5)),
        ),
        MIXED_MEDIUM_LIMIT: ("validation / component",),
    },
    ("runspindle-platform", "8172c1ec7f9c028c8f1281d7756541a17982f911"): {
        MIXED_SLIM_LIMIT: (
            "validation / quality", "validation / strix-linux-x64",
            "validation / mutation_1", "validation / mutation_2", "validation / mutation_4",
        ),
        MIXED_MEDIUM_LIMIT: ("validation / component",),
    },
    ("runspindle-core", "df2d28230a3388c4b7e8e007f080551bfbfcd9cb"): {
        MIXED_SLIM_LIMIT: (
            "validation / component", "validation / quality", "validation / strix-linux-x64",
        ),
    },
    ("runspindle-core", "744358f5cf2653f7bb39d38323b9331271967e7d"): {
        MIXED_SLIM_LIMIT: (
            "validation / component",
            "validation / quality",
            "validation / strix-linux-x64",
        ),
    },
    ("runspindle-browser", "ef7080f2f8d334f5e9353e06fe187afd8e1065b1"): {
        MIXED_SLIM_LIMIT: (
            "validation / component", "validation / quality", "validation / rust",
            "validation / strix-linux-x64",
        ),
    },
    ("runspindle-console", "dcd890f5ade00e4c9a77cf511d6cedac38303597"): {
        MIXED_SLIM_LIMIT: (
            "validation / component", "validation / mutation_1", "validation / strix-linux-x64",
        ),
        MIXED_MEMORY_LIMIT: ("validation / quality",),
    },
    ("runspindle-refinery", "afd9d52e77f3e858609e26e42d64ba3b3a27a8ca"): {
        MIXED_SLIM_LIMIT: (
            "validation / component", "validation / quality", "validation / mutation_1",
            "validation / mutation_2", "validation / strix-linux-x64",
        ),
    },
    ("runspindle-host", "b6e8d66404f7f425aaf617099f7c4c104b0d933c"): {
        MIXED_SLIM_LIMIT: ("scaffold-structure",),
    },
    ("runspindle-host", "1224fd80383058a9c4eafad9bfdab8410cd56933"): {
        MIXED_SLIM_LIMIT: (
            "validation / component",
            "validation / quality",
            "validation / strix-linux-x64",
        ),
        MIXED_MEDIUM_LIMIT: (
            "validation / rust",
            *(f"validation / mutation_{index}" for index in range(1, 5)),
        ),
    },
    ("runspindle-host", "244fc947a89a5fe03e04bc1a761842647da24148"): {
        MIXED_SLIM_LIMIT: (
            "validation / component",
            "validation / quality",
            "validation / strix-linux-x64",
        ),
        MIXED_MEDIUM_LIMIT: (
            "validation / rust",
            "validation / mutation_1",
            "validation / mutation_3",
        ),
    },
    # The node24 checkout revisions retain the measured job graphs and
    # validation partitions. Keep separate, exact workflow keys for sizing.
    ("runspindle", "3fdb98031ac67eb195cf51673fde2cc4a1d177bf"): {
        MIXED_SLIM_LIMIT: (
            "validation / component", "validation / quality",
            "validation / strix-linux-x64", "validation / mutation_1",
        ),
        MIXED_MEMORY_LIMIT: ("validation / rust",),
    },
    ("runspindle-platform", "a51298381a2e33978053017b4124b808c8921f7b"): {
        MIXED_SLIM_LIMIT: (
            "validation / quality", "validation / strix-linux-x64",
            "validation / mutation_1", "validation / mutation_2", "validation / mutation_4",
        ),
        MIXED_MEDIUM_LIMIT: ("validation / component",),
    },
    ("runspindle-tether", "ad80e49b7eb14a02eb57bfc1e554b92f58c0203a"): {
        MIXED_MEDIUM_LIMIT: ("validation / quality", "validation / component"),
        MIXED_MEMORY_LIMIT: ("validation / strix-linux-x64",),
    },
    ("runspindle-platform", "2527359d13479c2ac1577067abe33b3e299c2e46"): {
        MIXED_SLIM_LIMIT: ("scaffold-structure",),
    },
}
VACANT_SLOT_POLL_SECONDS = 60
CAPACITY_DEFERRED = 4
CAPACITY_RECHECK = 5
MEMORY_DEFERRED = 6
PEER_STARTING = 7
PEER_STARTING_RECHECK_SECONDS = 5
CAPACITY_RECHECK_SECONDS = 15
RAM_RECHECK_SHORTFALL = 768 * 1024**2
CANARY = "newdarwindev/runspindle-strix-ci-canary"
HOST = "newdarwindev/runspindle-host"
REPOS = {CANARY: 1463722751, HOST: 1456479612}
HOST_WORKFLOW = 417698603
HOST_OTEL_LOCK_BLOB = "888f92eb0a3ed872d4f56ac50568339b7939c92e"
HOST_OTEL_VENDOR = Path("/srv/builds/cargo/host-otel-locked-888f92e/host-otel-vendor.tar.gz")
HOST_OTEL_VENDOR_SHA256 = "36fb36c76a4d3ed482c41fc0c3222df25aa68c2cbcfef23dc81c88b9debacc10"
BUILDS_UUID = "9ed2ab68-7a7c-4cf4-8c28-594742bcae0d"
DEMO_INPUTS = Path("/srv/builds/runspindle-quality/demo-guest-20261120")
DEMO_VERIFY_DIGESTS = {
    "noble-demo-media.tar": "f44877a21d3ae640c9b2acb8953e90b3e8c279f3688a36fd5cbec7e2d56e3fdb",
    "npm-playwright-1.56.1.tar.gz": "ea36ca31468469077ffd123b8da410a622eace55fedf60e5f594b843f65b6f8f",
    "playwright-chromium-1194.tar.gz": "969e2b67e4ef830f7cc5af47e16d2a77a026cfea339da9b27a861b68874cd6e0",
}
DEMO_GH_SHA256 = "540cffbf2146101a713284bc06427efbf370a40756c0356e3a0f8d1e038e7122"
TETHER = "newdarwindev/runspindle-tether"
TETHER_DIRECT_QUALIFICATION_WORKFLOW = "24c3151efbe93356b7272df6c38b25a6e8e6bbe9"
TETHER_VISUAL_WORKFLOWS = {
    "d2c9ff0ed291789922d2627ed43a9b03e68bc812",
    "b95cf4d906807224abb27891691a3e561c0338c2",
}
TETHER_UPSTREAM_WORKFLOWS = {
    "836c1fad6aae67eed3fd61298d9ec723cfb892da",
    "d86b2440139eea7bc522eb4dfc3920cd759bec7e",
    "ad80e49b7eb14a02eb57bfc1e554b92f58c0203a",
}
TETHER_UPSTREAM_COMPONENT_WORKFLOWS = TETHER_UPSTREAM_WORKFLOWS - {
    "836c1fad6aae67eed3fd61298d9ec723cfb892da",
}
TETHER_NODE_QUALITY_WORKFLOW = "ad80e49b7eb14a02eb57bfc1e554b92f58c0203a"
TETHER_NODE_QUALITY_ARCHIVE_SHA = "ec040b616152ddaecc4d8324639e2097b320078aafbe3ed08bb90f92d09dda23"
TETHER_UPSTREAM_WHEELHOUSE = Path("/srv/builds/runspindle-quality/tether-upstream-wheels")
TETHER_UPSTREAM_SUMS = "9a290a4b53d612536795e7167fe9ee5988f641159982d57a1e25c9445dc04396"
TETHER_VISUAL_WHEELHOUSE = "tether-visual-cp312-linux-x64-v1"
TETHER_VISUAL_SUMS = "11ec4d2ecfa4c17ef0ab504940b45756916b9a8c1f6d279a1e6af35c229cf3a4"
BROWSER = "newdarwindev/runspindle-browser"
BROWSER_PROFILE_WHEELHOUSE = "browser-profile-wheels.rHUFxUbY"
BROWSER_PROFILE_SUMS = "157cd92e4b14e91e7fc36fb16ed97a93598f385f7df06e2bbc850e95de2d7cac"
CONSOLE = "newdarwindev/runspindle-console"
CONSOLE_UI_WORKFLOWS = {
    "08bd9447641817f4675fca665ab16818e6bf8a97",
    "dcd890f5ade00e4c9a77cf511d6cedac38303597",
}
CONSOLE_UI_CACHE = "console-ui-cache-d208a9d3.tar.gz"
CONSOLE_UI_SHA256 = "d208a9d34bebc3460dd9d18a2405d3a7a1b2e7dac4cadb5eb093db8c958e3494"
OWNER = 329000935
IMAGE = Path("/var/lib/runspindle-fleet/images/candidate-f18238907480.qcow2")
IMAGE_SHA = "294e6d4252e41e01e95067c7eaf920fe6fb67ac59aceb3d7ad094b9af4bc4fd8"
MANIFEST = "candidate-f18238907480ae37564ec6d0be7d62aba590c055.json"
VALIDATION_IMAGE = Path("/var/lib/runspindle-fleet/images/candidate-45811b5b28f5.qcow2")
VALIDATION_IMAGE_SHA = "a5db32338fd6721c53e5b5078d82220c4186181a25da28b6aee726787f632cd0"
VALIDATION_MANIFEST = "candidate-45811b5b28f5-direct-validation.json"
ROOT_REPOSITORY = "newdarwindev/runspindle"
ROOT_VALIDATION_WORKFLOW = 417698597
ORDINARY_IMAGE_WORKFLOWS = {
    "newdarwindev/runspindle": 417698597,
    "newdarwindev/runspindle-core": 417698608,
    "newdarwindev/runspindle-host": 417698603,
    "newdarwindev/runspindle-console": 417698593,
    "newdarwindev/runspindle-platform": 417676339,
    "newdarwindev/runspindle-browser": 417698606,
    "newdarwindev/runspindle-tether": 417698599,
    "newdarwindev/runspindle-refinery": 417698596,
}
ORDINARY_IMAGE_JOB_NAMES = frozenset(
    {
        *(f"validation / {name}" for name in (
            "quality", "component", "rust", "mutation_1", "mutation_2",
            "mutation_3", "mutation_4", "strix-linux-x64",
        )),
    }
)
ORDINARY_GENERATION_NAMESPACE = "ordinary-generation-v1"
ROOT_VALIDATION_IMAGE = (
    ROOT / "images" / ORDINARY_GENERATION_NAMESPACE / f"sha256-{VALIDATION_IMAGE_SHA}"
    / f"sha256-{VALIDATION_IMAGE_SHA}.qcow2"
)
ROOT_VALIDATION_MANIFEST = ROOT_VALIDATION_IMAGE.with_suffix(".manifest.json")
ROOT_ORDINARY_INSTALL_ROOT = Path("/opt/runspindle-fleet")
ROOT_REVIEWED_ORDINARY_TRIO_SHA256 = {
    "tools/fleet.py": "6e98b3717fcf4954e15cc90224252aa2bee21ae0ab47a8c38221929096ee68b9",
    "tools/runner_fleet/manager.py": "5abb4585c17b49d0bf4d1f8c4abf5785d4dd7f8fcda8f2d0e5f8ede8f1cf7986",
    "tools/runner_fleet/host_helper.py": "54009f292560c11e518df5be3de90c8b654b918afd8a7f68979ea2bd15d93fdf",
}
# Policy expectations only; every closure must also be present in the selected
# sealed manifest before Root can reserve a guest. Producer receipts are not a
# substitute for that independent installed-image binding.
ROOT_VALIDATION_IMAGE_PINS = {
    "sha256": VALIDATION_IMAGE_SHA,
    "controller_sha256": "0fef20a99b8a7c21c9f0cf6d3ebfcd87bfe76d481d167db83c23ef3322ac89d0",
    "recipe_sha256": "0fa21327ff73e2aade11eceea18dfc5bd54d9a14f78a5d4a50c74316081555d4",
    "tool_closure_sha256": "809d24f076692a9ae1309dcae2386689fdaa83b1bf495bf996c9077f438783ea",
    "quality_closure_sha256": "3b919750776dc130a3ae18d1026583c206a7166bc7c3877674e4ff3b69016a89",
    "rust_closure_sha256": "d2ddeab3255cd69d082502259083d0a3fa9cf72b53601af90046e4d40cd90eff",
    "builder_archive_sha256": "9e872bae015df2787ef50be0a1fcd5d96b0f3f2a2f5b11414ef388f1dd61527c",
    "source_sha": "45811b5b28f5e2777d3caec22f3af2a423520dba",
}
STATUSLINE_IMAGE = Path("/var/lib/runspindle-fleet/images/candidate-a8e34d47c637.qcow2")
STATUSLINE_IMAGE_SHA = "7aee2fa14bb8c5546dc42a80197858fa787f585c8920ec76404ca245b0be66a9"
STATUSLINE_MANIFEST = "candidate-a8e34d47c637.json"
PLATFORM_VALIDATION_IMAGE = Path("/var/lib/runspindle-fleet/images/candidate-910aa7fd7bc1.qcow2")
PLATFORM_VALIDATION_IMAGE_SHA = "233435fbd09b1ea3eb47a7caa373a623af984e7b12fa76504f5db6de5ccbfd67"
PLATFORM_VALIDATION_MANIFEST = "candidate-910aa7fd7bc1c62ce4334df46a1aae75481210c2.json"
PLATFORM_REPOSITORY = "newdarwindev/runspindle-platform"
PLATFORM_VALIDATION_WORKFLOW = 417676339
STATUSLINE_REPOSITORY = "newdarwindev/custom-estimated-thread-cost"
VALIDATION_WORKFLOWS = {
    **ORDINARY_IMAGE_WORKFLOWS,
    PLATFORM_REPOSITORY: PLATFORM_VALIDATION_WORKFLOW,
    "newdarwindev/runspindle-browser": 417698606,
    "newdarwindev/runspindle-refinery": 417698596,
    "newdarwindev/runspindle-tether": 417698599,
    STATUSLINE_REPOSITORY: 441484722,
}


def is_shared_validation_route(route):
    return (
        route is not None
        and ORDINARY_IMAGE_WORKFLOWS.get(route.repository) == route.workflow_id
    )


def reviewed_auxiliary(route):
    """Only the explicit, single-blob workflow tuples in Route are auxiliary."""
    return type(route) is Route and not route.additional_workflow_blobs and (
        route.platform_ci or any(lane is not None for lane in (
            route.console_lane, route.host_lane, route.tether_lane, route.extra_direct_lane,
        ))
    )


def shared_validation_image(pins):
    if not isinstance(pins, dict) or set(pins) != set(ROOT_VALIDATION_IMAGE_PINS):
        raise RoutingError("ordinary validation image policy is incomplete")
    image_sha = pins.get("sha256")
    if not isinstance(image_sha, str) or not re.fullmatch(r"[a-f0-9]{64}", image_sha):
        raise RoutingError("ordinary validation image digest is invalid")
    directory = ROOT / "images" / ORDINARY_GENERATION_NAMESPACE / f"sha256-{image_sha}"
    image = directory / f"sha256-{image_sha}.qcow2"
    manifest = directory / f"sha256-{image_sha}.manifest.json"
    if image.name != f"sha256-{image_sha}.qcow2":
        raise RoutingError("ordinary validation image identifier is invalid")
    return image, image_sha, manifest


def pinned_job_image(route, pins=None):
    if reviewed_auxiliary(route):
        if pins is not None:
            raise RoutingError("auxiliary workflow cannot select a validation image")
        return IMAGE, IMAGE_SHA, MANIFEST
    if route is not None and route.repository in ORDINARY_IMAGE_WORKFLOWS:
        if route.workflow_id != ORDINARY_IMAGE_WORKFLOWS[route.repository]:
            raise RoutingError("unsupported ordinary validation workflow route")
        if pins is None:
            raise RoutingError("exact job-head image policy is required before selection")
        return shared_validation_image(pins)
    if route is not None and route.workflow_id == VALIDATION_WORKFLOWS.get(route.repository):
        if route.repository == STATUSLINE_REPOSITORY:
            return STATUSLINE_IMAGE, STATUSLINE_IMAGE_SHA, STATUSLINE_MANIFEST
        if route.repository == PLATFORM_REPOSITORY:
            return (
                PLATFORM_VALIDATION_IMAGE,
                PLATFORM_VALIDATION_IMAGE_SHA,
                PLATFORM_VALIDATION_MANIFEST,
            )
        return VALIDATION_IMAGE, VALIDATION_IMAGE_SHA, VALIDATION_MANIFEST
    return IMAGE, IMAGE_SHA, MANIFEST


def _verify_root_ordinary_trio_hashes(observed):
    if (
        not isinstance(observed, dict)
        or set(observed) != set(ROOT_REVIEWED_ORDINARY_TRIO_SHA256)
        or observed != ROOT_REVIEWED_ORDINARY_TRIO_SHA256
    ):
        raise RoutingError("reviewed ordinary Root support trio differs")


def _root_ordinary_file_sha256(path):
    image_receipt = fleet_backend.VerifiedImageReceipt
    try:
        image_receipt._check_path_security(path)
        descriptor = os.open(
            path,
            os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK,
        )
    except (OSError, ValueError) as error:
        raise RoutingError("reviewed ordinary Root support file unavailable") from error
    try:
        before = os.fstat(descriptor)
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_uid != 0
            or before.st_mode & 0o022
            or before.st_nlink != 1
        ):
            raise RoutingError("reviewed ordinary Root support file is untrusted")
        digest = hashlib.sha256()
        while chunk := os.read(descriptor, 1024 * 1024):
            digest.update(chunk)
        after = os.fstat(descriptor)
        named = path.lstat()
        if (
            image_receipt._stamp(before) != image_receipt._stamp(after)
            or image_receipt._stamp(after) != image_receipt._stamp(named)
        ):
            raise RoutingError("reviewed ordinary Root support file changed")
        return digest.hexdigest()
    finally:
        os.close(descriptor)


def verify_root_ordinary_trio():
    observed = {
        relative: _root_ordinary_file_sha256(ROOT_ORDINARY_INSTALL_ROOT / relative)
        for relative in ROOT_REVIEWED_ORDINARY_TRIO_SHA256
    }
    _verify_root_ordinary_trio_hashes(observed)


def is_root_validation_route(route):
    return (
        route is not None
        and route.repository == ROOT_REPOSITORY
        and route.workflow_id == ROOT_VALIDATION_WORKFLOW
    )


def require_root_ordinary_profile(route, *, lane, smoke, batch, expanded, prepared, compact):
    if reviewed_auxiliary(route):
        if lane != "direct" or smoke is not None or batch is not None or expanded or prepared or compact:
            raise RoutingError("reviewed auxiliary workflow needs an isolated serial guest")
        return
    if route is not None and route.repository in ORDINARY_IMAGE_WORKFLOWS and not is_shared_validation_route(route):
        raise RoutingError("unsupported ordinary validation workflow route")
    # Platform's one-use offline smoke remains its separate 24 GiB route.
    if smoke is not None:
        if (
            route is not None
            and route.repository == PLATFORM_REPOSITORY
            and route.workflow_id == PLATFORM_VALIDATION_WORKFLOW
        ):
            return
        if is_shared_validation_route(route):
            raise RoutingError("shared image requires the exact ordinary direct profile")
        return
    if not is_shared_validation_route(route):
        return
    if (
        lane != "direct"
        or smoke is not None
        or batch is not None
        or expanded
        or prepared
        or compact
    ):
        raise RoutingError("shared image requires the exact ordinary direct profile")


def read_trusted_validation_manifest(path):
    """Read a root-owned, immutable manifest beside a full-digest image."""
    path = Path(path)
    match = re.fullmatch(r"sha256-([a-f0-9]{64})\.manifest\.json", path.name)
    if match is None or path.parent != (
        ROOT / "images" / ORDINARY_GENERATION_NAMESPACE / f"sha256-{match[1]}"
    ):
        raise RoutingError("validation manifest is outside the exact ordinary generation")
    try:
        fleet_backend.VerifiedImageReceipt._check_path_security(path)
        descriptor = os.open(
            path,
            os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK,
        )
    except (OSError, ValueError) as error:
        raise RoutingError("trusted validation manifest unavailable") from error
    try:
        before = os.fstat(descriptor)
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_uid != 0
            or before.st_mode & 0o222
            or before.st_nlink != 1
            or before.st_size <= 0
            or before.st_size > 1024 * 1024
        ):
            raise RoutingError("trusted validation manifest is not sealed")
        chunks = []
        remaining = before.st_size
        while remaining:
            chunk = os.read(descriptor, min(64 * 1024, remaining))
            if not chunk:
                raise RoutingError("trusted validation manifest changed while reading")
            chunks.append(chunk)
            remaining -= len(chunk)
        after = os.fstat(descriptor)
        named = path.lstat()
        stamp = fleet_backend.VerifiedImageReceipt._stamp
        if stamp(before) != stamp(after) or stamp(after) != stamp(named):
            raise RoutingError("trusted validation manifest changed while reading")
        return b"".join(chunks)
    finally:
        os.close(descriptor)


def read_root_trusted_manifest(path):
    if Path(path) != ROOT_VALIDATION_MANIFEST:
        raise RoutingError("Root trusted manifest path differs")
    return read_trusted_validation_manifest(path)


def require_root_image_maintenance_coordination(state, image, image_sha):
    """Require the exact write-once qualification before ordinary reservation."""
    try:
        from runner_fleet.image_maintenance import ImageMaintenance
        from runner_fleet.ordinary_generation import verify_admission

        maintenance = ImageMaintenance.production()
        with maintenance.locked(
            exclusive=False,
            participant="dispatcher",
            participant_path=Path(__file__),
        ):
            verify_admission(maintenance, state.all_resources(), image, image_sha)
    except (ImportError, OSError, ValueError, RuntimeError) as error:
        raise RoutingError("shared image maintenance coordination is unverified") from error


def guest_disk_plan(route, *, exact_smoke=False):
    """The 48 GiB sealed Platform image needs a 48 GiB disposable overlay."""
    if exact_smoke:
        return fleet_backend.GUEST_DISK_GIB, 0
    if route is not None and (route.repository, route.workflow_id) == (
        PLATFORM_REPOSITORY, PLATFORM_VALIDATION_WORKFLOW,
    ):
        return 48, 24 * GIB
    return fleet_backend.GUEST_DISK_GIB, 0


def occupied_disk_extra(active):
    extra = 0
    for peer in active:
        size = peer["details"].get("guest_disk_gib", fleet_backend.GUEST_DISK_GIB)
        if type(size) is not int or size not in (fleet_backend.GUEST_DISK_GIB, 26, 48):
            raise CapacityUnavailable("peer guest disk reservation is unverified")
        extra += max(0, size - fleet_backend.GUEST_DISK_GIB) * GIB
    return extra


DEMO_LAYER_FLAG = Path("/etc/runspindle-fleet/enable-demo-layer")
DEMO_LAYER = IMAGE.with_name("demo-prepared-e7782d0f0083.qcow2")
DEMO_LAYER_SHA = "e7782d0f00834394fd7ce16b003657c7b5193a66049bb2a6b2d9fc104fe28b1a"
DEMO_LAYER_MANIFEST = "demo-prepared-e7782d0f0083.json"
DEMO_LAYER_WORKFLOW = "79ae3781482199d4920f4783bb41eba90bbcc453"
DEMO_CHECKOUT_WORKFLOW = "35689e2c7344950af7edc8df25e461693fe298ed"
DEMO_CHECKOUT_HEAD = "9f22e84b1cd7be8f87ef7719d4350df8ff176a23"
DEMO_CHECKOUT_INTEGRATION_HEAD = "20e32dd68d3bb134ca4069bbdce8be264af93444"
DEMO_CHECKOUT_MAIN_HEAD = "ddca0fb5df634b3b7ed23e88e1d8049e02f5d922"
DEMO_CHECKOUT_ARCHIVE = Path(
    "/srv/builds/strix-core-seed-20261120.5kqeoZ/demo-checkout.mnlkkxr8/demo-checkout.tar.gz"
)
DEMO_CHECKOUT_ARCHIVE_SHA = "fd6ef8914ea864400e1c0ae6f73727022b030d30f681f7e1f6f3d3fbcd7cc4be"

LAB_CHECKOUT_WORKFLOW = "f9bafffac7be986218db5809832067e71140c6cf"
LAB_CHECKOUT_HEAD = "1c670c9cca46132abc060bcd4620be6f0f9add3b"
LAB_CHECKOUT_ARCHIVE = Path(
    "/srv/builds/strix-lab-light-qualification-20261120.AJFQLr/lab-checkout.tar.gz"
)
LAB_CHECKOUT_ARCHIVE_SHA = "153c00bdf85be6ef9de8f3a5bb03ec784ab699ca83d11e2f75b92ded94d20669"

LAB_MAIN_CHECKOUT_ARCHIVE = Path(
    "/srv/builds/strix-lab-light-qualification-20261120.AJFQLr/main-checkout.miq9_0vj"
    "/lab-checkout-main.tar.gz"
)
LAB_MAIN_CHECKOUT_ARCHIVE_SHA = "78f3bf85e83bf3b3df2c7cc6b3c5843eaaccdaf1f562f4dfcf5caa64b35e4acb"

CORE_SEED_DISK_GIB = 26
CORE_SEED_DISK_EXTRA = 2 * GIB
CORE_SEED_HEADS = {
    "f74a36fa1d31ce5c1206bf96b2ac0eea79ce9a2b",
    "57d2391012adad214ce2fb4a518a73b693731e6d",
}
CORE_SEED_ARCHIVE = Path(
    "/srv/builds/strix-core-seed-20261120.5kqeoZ/native-seed-build.HbqZjkc7/"
    "native-seed-d256634009b89f22a5306cb641dc98a11d6dd9644e3834c433fcc779e6eb1000.tar.zst"
)
CORE_SEED_ARCHIVE_SHA = "9cb7f555b10c2ddb5779eb887e1c178746ca5027c7cbc0afdfa28971e62df414"

LAYER_SUPPORT = Path("/home/standard/Projects/runspindle-platform-strix-layer-retention-20261120")
LAYER_SUPPORT_SHA = "d19c429abf78605be5aed1c07cf8877befdbf126"
COMPACT_SUPPORT = Path("/home/standard/Projects/runspindle-platform-strix-retention-digest-reuse-20261120")
COMPACT_SUPPORT_SHA = "55c70f12821db0c6fe061e6fbcc976d98a2fe104"
CANARY_HEAD = "722739a047f320d029180b0322a3f2429e14924a"
CANARY_BRANCH = "ci/strix-canary-exclusive-label-20261119"
CANARY_WORKFLOW = 423463385


class CapacityUnavailable(RuntimeError):
    """The host lacks the current reserve for another guest."""


class PreparationAdmissionHeld(CapacityUnavailable):
    def __init__(self, hold: PreparationHold):
        super().__init__("image preparation reservation requires reconciliation by its owner")
        self.hold = hold


def report_preparation_hold(hold: PreparationHold):
    print(
        json.dumps({
            "type": "runner_capacity_outcome",
            "schema_version": 1,
            "decision": "deferred",
            "reason": "image_preparation_reserved",
            "slot": hold.slot,
            "phase": hold.phase,
        }),
        flush=True,
    )


class PeerStarting(CapacityUnavailable):
    """An owned guest in this batch is still preparing for admission."""


class InsufficientMemory(CapacityUnavailable):
    pass


class NearMemoryLimit(CapacityUnavailable):
    """A small memory shortfall may clear while the current jobs run."""


class GitHubUnavailable(RuntimeError):
    """A transient GitHub API failure."""


class GitHubRateLimited(RuntimeError):
    """GitHub requested a pause before further API calls."""


class GitHubRejected(RuntimeError):
    """An API response with an explicit failure status."""

    def __init__(self, method, status):
        super().__init__(f"GitHub {method} rejected (HTTP {status})")
        self.status = status


class RunnerCleanupPending(RuntimeError):
    """GitHub has yet to release a stopped guest's runner."""


POOL_BUDGET = None


def api(method, path, expected=200, *, include=False, etag=None):
    args = ["gh", "api", "--hostname", "github.com", "--method", method,
            "-H", "X-GitHub-Api-Version: 2026-03-10", path]
    if include:
        args.append("--include")
    if etag is not None:
        args.extend(["-H", f"If-None-Match: {etag}"])
    retries = (0, 2, 5) if method == "GET" else (0,)
    for delay in retries:
        if delay:
            time.sleep(delay)
        try:
            if POOL_BUDGET is not None:
                return POOL_BUDGET.request(args, method, path, include, etag)
            return api_once(args, method, include=include) if include else api_once(args, method)
        except GitHubUnavailable as error:
            last_error = error
    raise last_error


def api_once(args, method, *, include=False, budget=None):
    try:
        result = subprocess.run(args, capture_output=True, timeout=18, check=False, text=True)
    except (OSError, subprocess.TimeoutExpired):
        raise GitHubUnavailable(f"GitHub {method} transport unavailable") from None
    body = result.stdout
    headers = {}
    if (include or budget is not None) and body.startswith("HTTP/"):
        raw_headers, separator, body = body.partition("\n\n")
        lines = raw_headers.splitlines()
        status = re.match(r"HTTP/\S+ (\d{3})\b", lines[0])
        headers = {
            key.lower(): value.strip()
            for line in lines[1:] if ":" in line
            for key, value in [line.split(":", 1)]
        }
        if budget is not None and status:
            code = int(status[1])
            limited = code == 429 or (code == 403 and (
                headers.get("x-ratelimit-remaining") == "0" or "retry-after" in headers
                or "rate limit" in result.stderr.lower() or "rate limit" in body.lower()
            ))
            budget.observe(headers, code, limited)
            if limited:
                raise GitHubRateLimited(f"GitHub {method} rate-limited (HTTP {code})")
        if include and status and status[1] == "304":
            return None, None
        if include and not result.returncode and (not separator or not status or status[1] != "200"):
            raise GitHubUnavailable("GitHub returned an invalid queue HTTP response")
    elif budget is not None and not result.returncode:
        raise GitHubUnavailable("Missing GitHub quota response")
    if result.returncode:
        match = re.search(r"\(HTTP ([0-9]{3})\)", result.stderr)
        status = int(match[1]) if match else None
        throttled = status == 429 or (
            status == 403 and "rate limit" in result.stderr.lower()
        )
        if throttled:
            raise GitHubRateLimited(f"GitHub {method} rate-limited (HTTP {status})")
        if status is None or status == 408 or 500 <= status <= 599:
            raise GitHubUnavailable(f"GitHub {method} temporarily unavailable (HTTP {status})")
        raise GitHubRejected(method, status)
    try:
        value = json.loads(body) if body.strip() else None
        if include and not isinstance(value, dict) and not (budget is not None and isinstance(value, list)):
            raise GitHubUnavailable("GitHub returned an invalid queue HTTP body")
        return (value, headers.get("etag")) if include else value
    except ValueError:
        raise GitHubUnavailable(f"GitHub {method} returned invalid JSON") from None


def canary_job(run_id, job_id, name):
    path = f"/repos/{CANARY}/actions/runs/{run_id}"
    run = api("GET", path)
    if (
        run.get("id") != run_id
        or run.get("workflow_id") != CANARY_WORKFLOW
        or run.get("path") != ".github/workflows/strix-canary.yml"
        or run.get("event") != "workflow_dispatch"
        or run.get("head_branch") != CANARY_BRANCH
        or run.get("head_sha") != CANARY_HEAD
        or run.get("run_attempt") != 1
        or run.get("status") not in ("queued", "in_progress")
        or any((run.get(key) or {}).get("id") != OWNER for key in ("actor", "triggering_actor"))
        or any(
            (run.get(key) or {}).get("id") != REPOS[CANARY]
            or (run.get(key) or {}).get("private") is not True
            for key in ("repository", "head_repository")
        )
    ):
        raise RuntimeError("private canary run identity differs")
    jobs = inventory(api, path + "/attempts/1/jobs", "jobs")
    purpose = "proof" if name == "proof" else "failure"
    label = f"runspindle-strix-canary-{purpose}-{run_id}-1"
    matches = [job for job in jobs if (
        job.get("id") == job_id and job.get("name") == name
        and job.get("run_id") == run_id and job.get("head_sha") == CANARY_HEAD
        and job.get("run_attempt") == 1 and job.get("status") == "queued"
        and job.get("labels") == [label]
        and job.get("runner_id") in (0, None) and not job.get("runner_name")
    )]
    if len(matches) != 1:
        raise RuntimeError("private canary job is outside its queue state")
    return matches[0]


def valid_etag(value):
    return isinstance(value, str) and re.fullmatch(r'(?:W/)?"[0-9a-zA-Z._-]{1,128}"', value)


def observe_result(
    repo, run_id, job, runner, name, seconds, *, report_status=None, quota_deadline=None,
):
    path = f"/repos/{repo}/actions/jobs/{job['id']}"
    started = time.monotonic()
    deadline = normal_deadline = started + seconds
    etag = None
    verified = None
    while time.monotonic() < deadline:
        try:
            row, received_etag = api("GET", path, include=True, etag=etag)
            if row is None and etag is None:
                raise GitHubUnavailable("GitHub returned no initial job status")
        except GitHubRateLimited as error:
            if quota_deadline is not None:
                deadline = max(normal_deadline, quota_deadline)
            print(f"{error}. Keeping the registered guest until the next observation.", flush=True)
            time.sleep(min(60, max(0, deadline - time.monotonic())))
            continue
        except GitHubUnavailable as error:
            print(str(error), flush=True)
            time.sleep(5)
            continue
        deadline = normal_deadline
        if row is None:
            if verified is not None and report_status is not None:
                report_status(verified)
            interval = 5 if time.monotonic() - started < 90 else 15
            time.sleep(min(interval, max(0, deadline - time.monotonic())))
            continue
        etag = received_etag if valid_etag(received_etag) else None
        if any(row.get(key) != value for key, value in {
            "id": job["id"], "run_id": run_id, "run_attempt": job["run_attempt"],
            "head_sha": job["head_sha"], "labels": job["labels"], "name": job["name"],
        }.items()):
            raise RuntimeError("GitHub job identity changed")
        status = row.get("status")
        observation = {key: row.get(key) for key in (
            "id", "run_id", "run_attempt", "workflow_name", "name", "head_branch",
            "runner_name", "runner_id", "status", "conclusion", "created_at", "started_at",
        )}
        step = next((item for item in (row.get("steps") or []) if isinstance(item, dict)
                     and item.get("status") == "in_progress"), {})
        observation["step"] = {key: step.get(key) for key in ("number", "name", "started_at")} if step else None
        if status == "completed":
            if row.get("runner_id") != runner or row.get("runner_name") != name:
                raise RuntimeError("terminal job was assigned to a different runner")
            if report_status is not None:
                report_status(observation)
            return {key: row.get(key) for key in (
                "id", "run_id", "head_sha", "runner_id", "runner_name",
                "conclusion", "started_at", "completed_at", "html_url",
            )}
        if row.get("runner_id") not in (None, 0, runner):
            raise RuntimeError("job was assigned to a different runner")
        verified = None
        if (status == "queued" and row.get("runner_id") in (None, 0) and not row.get("runner_name")) or (
            status == "in_progress" and row.get("runner_id") == runner and row.get("runner_name") == name
        ):
            verified = observation
            if report_status is not None:
                report_status(verified)
        # Check short jobs more often when GitHub supports conditional reads.
        interval = 5 if etag and time.monotonic() - started < 90 else 15
        time.sleep(min(interval, max(0, deadline - time.monotonic())))
    raise TimeoutError("GitHub job observation timed out")


def network_read(*args):
    allowed = (
        args == ("nft", "-s", "-nn", "list", "table", "inet", "runspindle_fleet")
        or args in (
            ("ip", "-j", "-n", "runspindle-canary", "route", "show"),
            ("ip", "-j", "-n", "runspindle-canary", "-d", "addr", "show", "dev", "rscan1"),
        )
        or args in {("ip", "-j", "-d", "addr", "show", "dev", n) for n in ("rsvm0", "rsvm1", "rsvm2", "rscan0")}
        or args in {("systemctl", "is-active", f"runspindle-{n}.service")
                    for n in ("proxy-0", "proxy-1", "proxy-2", "host-canary", "lan-canary")}
    )
    if not allowed:
        raise RuntimeError("unsupported network observation")
    return subprocess.run(("sudo", "-n", *args), capture_output=True, text=True, check=True, timeout=8)


def dispose_stopped_payload(state, resource, slot_path, backend):
    """Remove the owned stopped disk and seed, leaving only serial evidence."""
    archive = backend.ROOT / "retained" / resource["id"]
    if not archive.is_dir() or archive.is_symlink():
        raise RuntimeError("Host helper did not prepare the private retention archive")
    info = archive.lstat()
    if (
        not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
        or stat.S_IMODE(info.st_mode) != 0o700
        or archive.resolve() != archive
    ):
        raise RuntimeError("unsafe stopped guest log directory")

    def file_identity(path):
        item = path.lstat()
        if (
            not stat.S_ISREG(item.st_mode) or item.st_uid != os.getuid()
            or item.st_nlink != 1 or item.st_dev != info.st_dev
        ):
            raise RuntimeError("unsafe stopped guest file")
        return [item.st_dev, item.st_ino, item.st_size]

    files = {item.name for item in slot_path.iterdir()}
    allowed = {"disk.qcow2", "seed.iso", "serial.log"}
    if not files <= allowed:
        raise RuntimeError("unknown input remains in the stopped slot")
    intent = resource.get("details", {}).get("guest_payload_disposal")
    if intent is None:
        if any(archive.iterdir()):
            raise RuntimeError("unexpected stopped guest log directory contents")
        intent = {"files": {name: file_identity(slot_path / name) for name in sorted(files)}}
        if "serial.log" in files:
            intent["serial_sha256"] = backend.digest(slot_path / "serial.log")
        state.update(resource, "cleaning", guest_payload_disposal=intent)
    expected = intent["files"]
    if not files <= expected.keys() or not expected.keys() <= allowed:
        raise RuntimeError("stopped guest files changed after disposal intent")
    archived_names = {item.name for item in archive.iterdir()}
    if archived_names - ({"serial.log"} if "serial.log" in expected else set()):
        raise RuntimeError("unexpected stopped guest log directory contents")

    if "serial.log" in expected:
        source, target = slot_path / "serial.log", archive / "serial.log"
        if "serial.log" in files:
            if archived_names or file_identity(source) != expected["serial.log"]:
                raise RuntimeError("serial log changed after disposal intent")
            source.rename(target)
        if file_identity(target) != expected["serial.log"] or backend.digest(target) != intent["serial_sha256"]:
            raise RuntimeError("retained serial log differs from disposal intent")
        backend.sync_directory(archive)
    for name in files - {"serial.log"}:
        source = slot_path / name
        if file_identity(source) != expected[name]:
            raise RuntimeError("guest payload changed after disposal intent")
        source.unlink()
    if any(slot_path.iterdir()):
        raise RuntimeError("guest files remain after disposal")
    backend.sync_directory(slot_path)
    state.update(
        resource,
        "cleaning",
        guest_payload_disposal_complete=True,
        retention_custody_verified=True,
        image_retained_dependencies_v1=[],
    )


def seal_retained_archive(helper, backend, resource, expected_serial_sha=None):
    """Root-seal retained direct-run artifacts before releasing image custody."""
    helper("seal-retained", None, resource["id"])
    archive = backend.ROOT / "retained" / resource["id"]
    from runner_fleet.image_maintenance import ImageMaintenance

    seen_serial = False
    for path in archive.iterdir():
        if not ImageMaintenance.immutable_file(path, 0):
            raise RuntimeError("Retained artifact is not root immutable")
        if path.name == "serial.log":
            seen_serial = True
            if expected_serial_sha is None or backend.digest(path) != expected_serial_sha:
                raise RuntimeError("Retained serial log differs from disposal receipt")
    if expected_serial_sha is not None and not seen_serial:
        raise RuntimeError("Retained serial log disappeared before sealing")


def remove_owned_runner(repo, name, label, runner_id):
    path = f"/repos/{repo}/actions/runners"

    def owned():
        return [
            row for row in inventory(api, path, "runners")
            if row["name"] == name or row["id"] == runner_id
        ]

    matches = owned()
    if not matches:
        return
    if len(matches) != 1:
        raise RuntimeError("ambiguous runner identity during cleanup")
    row, = matches
    if (
        row["name"] != name or (runner_id is not None and row["id"] != runner_id)
        or [(item.get("name"), item.get("type")) for item in row.get("labels", [])]
        != [(label, "custom")]
    ):
        raise RuntimeError("runner identity changed during cleanup")
    if row.get("status") != "offline" or row.get("busy") is not False:
        raise RunnerCleanupPending(f"GitHub runner {row['id']} is still online or busy")
    try:
        api("DELETE", f"{path}/{row['id']}", 204)
    except (GitHubUnavailable, GitHubRejected) as error:
        if isinstance(error, GitHubRejected) and error.status not in (404, 422):
            raise
        if owned():
            raise
        return
    if owned():
        raise RunnerCleanupPending(f"GitHub runner {row['id']} remains registered")


def reconcile_stopped_direct(state, backend, helper, *, allow_pending=False):
    pending = set()
    for resource in state.active():
        try:
            reconcile_stopped_resource(state, backend, helper, resource)
        except RunnerCleanupPending as error:
            if not allow_pending:
                raise
            pending.add(f"newdarwindev/{resource['repository']}")
            print(str(error), flush=True)
    return pending


def stopped_image_shas(repo, workflow_id, *, exact_smoke=False):
    """Retain historical image identities needed for owned uncertain cleanup."""
    if repo == DEMO:
        return (IMAGE_SHA, DEMO_LAYER_SHA)
    if workflow_id != VALIDATION_WORKFLOWS.get(repo):
        return (IMAGE_SHA,)
    if repo == PLATFORM_REPOSITORY:
        return (IMAGE_SHA, VALIDATION_IMAGE_SHA, PLATFORM_VALIDATION_IMAGE_SHA,
                *([SMOKE_IMAGE_SHA] if exact_smoke else []))
    if repo == STATUSLINE_REPOSITORY:
        return (IMAGE_SHA, STATUSLINE_IMAGE_SHA)
    return (IMAGE_SHA, VALIDATION_IMAGE_SHA)


def verified_stopped_resource(state, backend, helper, resource):
    details = resource["details"]
    identity, slot = resource["id"], resource["slot"]
    repo = f"newdarwindev/{resource['repository']}"
    smoke_claim = None
    if "exact_smoke" in details:
        try:
            smoke_claim = Smoke(**details["exact_smoke"])
        except (RoutingError, TypeError):
            raise RuntimeError("exact smoke cleanup identity is unresolved") from None
        if (smoke_claim.repository != repo
                or smoke_claim.workflow_id != details.get("workflow_id")
                or smoke_claim.run_id != details.get("run_id")
                or smoke_claim.job_id != resource.get("requested_job")):
            raise RuntimeError("exact smoke cleanup identity is unresolved")
    guest = helper("observe", slot)
    disposition_started = details.get("guest_payload_disposal") is not None
    previously_retained = details.get("original_retention_complete") is True
    if (
        resource["phase"] not in ({"uncertain", "cleaning"} if disposition_started else {"uncertain"})
        or details.get("isolated_direct_pilot") is not True
        or details.get("image_sha256") not in (
            (SMOKE_IMAGE_SHA,) if smoke_claim else stopped_image_shas(
                repo, details.get("workflow_id"),
            )
        )
        or not (disposition_started or previously_retained)
        or resource["runner_name"] != f"runspindle-fleet-{identity}"
        or repo not in DIRECT_REPOSITORIES | {CANARY}
        or guest.get("resource_id") != identity or guest.get("ActiveState") != "inactive"
        or int(guest.get("MainPID", 0))
        or Path(f"/sys/fs/cgroup/system.slice/runspindle-vm-{slot}.service").exists()
        or (not disposition_started and any((backend.ROOT / "slots" / str(slot)).iterdir()))
    ):
        raise RuntimeError("fleet slot is occupied or unresolved")
    event, = state.db.execute(
        "SELECT details FROM events WHERE resource=? AND kind='reserved'", (identity,),
    ).fetchall()
    reserved = json.loads(event[0])["job"]
    label, = reserved["labels"]
    if (
        not LABEL.fullmatch(label) or reserved["id"] != resource["requested_job"]
        or reserved["run_id"] != details["run_id"]
        or (smoke_claim is not None and (
            label != smoke_claim.label or reserved.get("head_sha") != smoke_claim.sha
            or reserved.get("run_attempt") != smoke_claim.attempt
            or reserved.get("name") != "validation / quality"
        ))
    ):
        raise RuntimeError("durable job identity changed during cleanup")
    return repo, reserved, label


def reconcile_stopped_resource(state, backend, helper, resource):
    repo, reserved, label = verified_stopped_resource(state, backend, helper, resource)
    identity = resource["id"]
    details = resource["details"]
    disposition_started = details.get("guest_payload_disposal") is not None
    if disposition_started:
        dispose_stopped_payload(state, resource, backend.ROOT / "slots" / str(resource["slot"]), backend)
        intent = details.get("guest_payload_disposal", {})
        seal_retained_archive(
            helper, backend, resource, intent.get("serial_sha256")
        )
    try:
        remove_owned_runner(repo, resource["runner_name"], label, details.get("runner_id"))
    except RunnerCleanupPending:
        state.update(resource, "uncertain")
        raise
    custody = (
        {"retention_custody_verified": True, "image_retained_dependencies_v1": []}
        if disposition_started else {}
    )
    state.update(resource, "destroyed", direct_recovery={
        "runner_id": details.get("runner_id"), "job_id": reserved["id"],
        "runner_absent": True, "vm_cgroup_absent": True,
        "originals_retained": not disposition_started, "guest_payload_disposed": disposition_started,
    }, **custody)
    print(f"Recovered cleanup for direct runner resource {identity}", flush=True)


def stage_wheelhouse(machine, resource, wheelhouse, manifest_sha256, destination):
    """Send the pinned wheelhouse over the verified guest connection."""
    manifest = wheelhouse / "SHA256SUMS"
    if wheelhouse.is_symlink() or manifest.is_symlink() or not manifest.is_file():
        raise RuntimeError("offline wheel manifest missing")
    data = manifest.read_bytes()
    if hashlib.sha256(data).hexdigest() != manifest_sha256:
        raise RuntimeError("offline wheel manifest changed")
    wheels = []
    for line in data.decode("ascii").splitlines():
        digest, filename = line.split("  ", 1)
        if not re.fullmatch(r"[a-z0-9_.-]+\.whl", filename):
            raise RuntimeError("invalid offline wheel name")
        path = wheelhouse / filename
        if path.is_symlink() or not path.is_file():
            raise RuntimeError("offline wheel missing")
        with path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
                raise RuntimeError("offline wheel changed")
        wheels.append(path)
    for wheel in wheels:
        machine.copy_prepared(resource, wheel, f"{destination}/wheels/{wheel.name}")
    print(f"Verified offline wheels staged for {destination}", flush=True)


def stage_console_ui(machine, resource, state_directory):
    """Send the locked npm cache over the verified guest connection."""
    archive = state_directory / CONSOLE_UI_CACHE
    if archive.is_symlink() or not archive.is_file():
        raise RuntimeError("offline Console UI cache missing")
    with archive.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != CONSOLE_UI_SHA256:
            raise RuntimeError("offline Console UI cache changed")
    machine.copy_prepared(resource, archive, "console-ui-cache.tar.gz")
    print("Verified offline Console UI cache staged", flush=True)


def stage_host_cargo(machine, resource, job):
    """Install the pinned source replacement for the exact Host OTel lockfile."""
    lock = api("GET", f"/repos/{HOST}/contents/Cargo.lock?ref={job['head_sha']}")
    if lock.get("type") != "file" or lock.get("sha") != HOST_OTEL_LOCK_BLOB:
        return
    mounted = subprocess.check_output(
        ["findmnt", "-rn", "-M", "/srv/builds", "-o", "UUID"], text=True,
    )
    if mounted.strip() != BUILDS_UUID:
        raise RuntimeError("Host offline Cargo bundle requires the build volume")
    with HOST_OTEL_VENDOR.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != HOST_OTEL_VENDOR_SHA256:
            raise RuntimeError("Host offline Cargo bundle changed")
    machine.copy_prepared(resource, HOST_OTEL_VENDOR, "host-otel/vendor.tar.gz")
    machine.ssh(resource, f"""set -eu
cd /home/runner/preparation/host-otel
printf '%s  %s\\n' '{HOST_OTEL_VENDOR_SHA256}' vendor.tar.gz | sha256sum --check --status
tar --extract --gzip --file vendor.tar.gz --no-same-owner --no-same-permissions
mkdir -p /home/runner/.cargo
test ! -e /home/runner/.cargo/config
(
    set -C
    cat > /home/runner/.cargo/config.toml <<'EOF'
[source.crates-io]
replace-with = "host-otel-vendor"

[source.host-otel-vendor]
directory = "/home/runner/preparation/host-otel/vendor"
EOF
)
""", timeout=90)
    print("Verified offline Host Cargo inputs staged", flush=True)


def stage_demo(machine, resource, job):
    """Provision only the verified inputs for an admitted Demo Suite job."""
    if job["name"] == "publish-presentation":
        source = Path("/usr/bin/gh")
        with source.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != DEMO_GH_SHA256:
                raise RuntimeError("Demo Suite release CLI changed")
        machine.copy_prepared(resource, source, "demo/gh")
        machine.ssh(resource, f"""set -eu
cd /home/runner/preparation/demo
printf '%s  gh\\n' '{DEMO_GH_SHA256}' | sha256sum -c --status
sudo -n install -m 0755 gh /usr/local/bin/gh
""")
        return

    mounted = subprocess.check_output(
        ["findmnt", "-rn", "-M", "/srv/builds", "-o", "UUID"], text=True,
    )
    if mounted.strip() != BUILDS_UUID:
        raise RuntimeError("Demo Suite inputs require the build volume")
    for filename, expected in DEMO_VERIFY_DIGESTS.items():
        source = DEMO_INPUTS / filename
        with source.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
                raise RuntimeError("Demo Suite preparation input changed")
        machine.copy_prepared(resource, source, f"demo/{filename}")
    checksums = "\n".join(f"{digest}  {name}" for name, digest in DEMO_VERIFY_DIGESTS.items())
    machine.ssh(resource, f"""set -eu
cd /home/runner/preparation/demo
sha256sum -c --status <<'SHA256SUMS'
{checksums}
SHA256SUMS
mkdir debs browsers npm
tar -xf noble-demo-media.tar -C debs
tar -xzf playwright-chromium-1194.tar.gz -C browsers
tar -xzf npm-playwright-1.56.1.tar.gz -C npm
sudo -n env DEBIAN_FRONTEND=noninteractive dpkg --skip-same-version --force-confold --unpack debs/*.deb
sudo -n env DEBIAN_FRONTEND=noninteractive dpkg --configure -a
# AppArmor matches the executable's resolved path. Keep its installation
# outside the runner's writable directories and retain the workflow's cache path.
sudo -n install -d -o root -g root -m 0755 /opt/runspindle-demo
sudo -n mv browsers /opt/runspindle-demo/browsers
sudo -n chown -R root:root /opt/runspindle-demo/browsers
ln -s /opt/runspindle-demo/browsers browsers
sudo -n tee /etc/apparmor.d/runspindle-demo-chromium >/dev/null <<'APPARMOR'
abi <abi/4.0>,
profile runspindle-demo-chromium /opt/runspindle-demo/browsers/chromium_headless_shell-1194/chrome-linux/headless_shell flags=(unconfined) {{
  userns,
}}
APPARMOR
sudo -n apparmor_parser --replace /etc/apparmor.d/runspindle-demo-chromium
ffmpeg -version >/dev/null
ffprobe -version >/dev/null
""", timeout=180)
    print("Verified offline Demo Suite inputs staged", flush=True)


def enabled_flag(path):
    try:
        flag = path.lstat()
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(flag.st_mode) or flag.st_uid != 0 or flag.st_mode & 0o022:
        raise RoutingError(f"unsafe enablement file: {path.name}")
    return True


def light_slot_enabled():
    return enabled_flag(LIGHT_SLOT_FLAG)


def third_ordinary_slot_enabled():
    enabled = enabled_flag(THIRD_SLOT_FLAG)
    if enabled and light_slot_enabled():
        raise RoutingError("the third slot must use one memory profile")
    return enabled


def mixed_slots_enabled():
    enabled = enabled_flag(MIXED_SLOT_FLAG)
    if enabled and (third_ordinary_slot_enabled() or light_slot_enabled()):
        raise RoutingError("mixed slots require a single host profile")
    return enabled


def mixed_job_memory(route, job, workflow_blob):
    if route and route.repository.startswith("newdarwindev/"):
        key = (route.repository.removeprefix("newdarwindev/"), workflow_blob)
        for memory_limit, jobs in MIXED_JOB_PROFILES.get(key, {}).items():
            if job.get("name") in jobs:
                return memory_limit
    return STANDARD_GUEST_MEMORY_LIMIT


def mixed_slim_job(route, job, workflow_blob):
    return mixed_job_memory(route, job, workflow_blob) == MIXED_SLIM_LIMIT


def mixed_slot(occupied, memory_limit):
    """Place the guest within the fleet limit and the helper’s slot constraints."""
    reserved = sum(
        row["details"].get("memory_limit_bytes", STANDARD_GUEST_MEMORY_LIMIT) for row in occupied
    )
    if reserved + memory_limit > MIXED_FLEET_MEMORY_LIMIT:
        return None
    used = {row["slot"] for row in occupied}
    eligible = (3, 2, 0, 1) if memory_limit in (MIXED_SLIM_LIMIT, MIXED_MEMORY_LIMIT) else (0, 1, 2)
    return next((slot for slot in eligible if slot not in used), None)


def prepared_demo_job(enabled, repository, job, workflow_blob):
    return (
        enabled and repository == DEMO and job.get("name") == "verify"
        and (
            workflow_blob == DEMO_LAYER_WORKFLOW
            or (
                workflow_blob == DEMO_CHECKOUT_WORKFLOW
                and job.get("head_sha") in {
                    DEMO_CHECKOUT_HEAD, DEMO_CHECKOUT_INTEGRATION_HEAD, DEMO_CHECKOUT_MAIN_HEAD,
                }
            )
        )
    )


def stage_checkout(machine, resource, name, archive, expected_digest):
    mounted = subprocess.check_output(
        ["findmnt", "-rn", "-M", "/srv/builds", "-o", "UUID"], text=True,
    )
    if mounted.strip() != BUILDS_UUID:
        raise RuntimeError("checkout cache requires the build volume")
    with archive.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != expected_digest:
            raise RuntimeError("checkout cache archive changed")
    target = shlex.quote(name)
    archive_name = shlex.quote(name + ".tar.gz")
    machine.copy_prepared(resource, archive, name + ".tar.gz")
    machine.ssh(resource, f"""set -eu
cd /home/runner/preparation
printf '%s  %s\n' '{expected_digest}' {archive_name} | sha256sum --check --status
mkdir -m 0700 {target}
tar -xzf {archive_name} --no-same-owner --no-same-permissions -C {target}
test -f {target}/pins.tsv
""", timeout=20)
    print(f"Verified pinned {name} archive staged", flush=True)


def stage_core_seed(machine, resource):
    mounted = subprocess.check_output(
        ["findmnt", "-rn", "-M", "/srv/builds", "-o", "UUID"], text=True,
    )
    if mounted.strip() != BUILDS_UUID:
        raise RuntimeError("Core seed requires the build volume")
    with CORE_SEED_ARCHIVE.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != CORE_SEED_ARCHIVE_SHA:
            raise RuntimeError("Core seed archive changed")
    ready = machine.ssh(resource, """
command -v zstd >/dev/null &&
    test "$(df -B1 --output=avail /home/runner | tail -1)" -ge 10468982784
""", timeout=15, check=False)
    if ready.returncode:
        print("Core seed skipped because guest extraction prerequisites are unavailable", flush=True)
        return
    machine.copy_prepared(resource, CORE_SEED_ARCHIVE, "core-seed.tar.zst")
    machine.ssh(resource, f"""set -eu
cd /home/runner/preparation
printf '%s  %s\n' '{CORE_SEED_ARCHIVE_SHA}' core-seed.tar.zst | sha256sum --check --status
test "$(df -B1 --output=avail . | tail -1)" -ge 9932111872
mkdir -m 0700 core-compiler-cache
tar --zstd -xf core-seed.tar.zst --no-same-owner -C core-compiler-cache
rm -- core-seed.tar.zst
""", timeout=60)
    print("Verified Core compiler seed staged", flush=True)


def verify_prepared_demo(machine, resource):
    checksums = "\n".join(f"{digest}  {name}" for name, digest in DEMO_VERIFY_DIGESTS.items())
    machine.ssh(resource, f"""set -eu
cd /home/runner/preparation/demo
sha256sum -c --status <<'SHA256SUMS'
{checksums}
SHA256SUMS
test -d npm
test "$(realpath browsers)" = /opt/runspindle-demo/browsers
test -x /opt/runspindle-demo/browsers/chromium_headless_shell-1194/chrome-linux/headless_shell
sudo -n apparmor_parser --replace /etc/apparmor.d/runspindle-demo-chromium
ffmpeg -version >/dev/null
ffprobe -version >/dev/null
""", timeout=30)
    print("Verified prepared Demo Suite input closure", flush=True)


def light_workflow(route):
    return (
        route is not None and route.repository in LIGHT_WORKFLOWS
        and route.workflow_blob == LIGHT_WORKFLOWS[route.repository]
    )


def light_aggregate_workflow(route, workflow_blob):
    return (
        route is not None
        and route.repository in LIGHT_AGGREGATE_WORKFLOWS
        and workflow_blob == LIGHT_AGGREGATE_WORKFLOWS[route.repository]
    )


def light_profile_job(route, job, workflow_blob):
    name = job.get("name")
    if light_workflow(route) and name == "verify":
        return True
    if (
        route is not None and route.repository == TETHER
        and workflow_blob in LIGHT_TETHER_AGGREGATE_HEADS
        and job.get("head_sha") == LIGHT_TETHER_AGGREGATE_HEADS[workflow_blob]
        and name == "validation / strix-linux-x64"
    ):
        return True
    if not light_aggregate_workflow(route, workflow_blob):
        return False
    if name == "validation / strix-linux-x64":
        return True
    return (
        route.repository == "newdarwindev/runspindle"
        and (
            job.get("head_sha") == "2bbd19cf3adcfb6382c594f96ac2637c402eaee8"
            and name in {"validation / mutation_2", "validation / mutation_3"}
            or job.get("head_sha") == "1880adfa713a6eeacbc4887722a5f11d9bea263b"
            and name == "validation / mutation_3"
        )
    )


def slot_memory_limit(slot):
    if third_ordinary_slot_enabled():
        return STANDARD_GUEST_MEMORY_LIMIT
    if slot == 2:
        return LIGHT_MEMORY_LIMIT
    return GUEST_MEMORY_LIMIT if light_slot_enabled() else STANDARD_GUEST_MEMORY_LIMIT


def compact_profile_job(repository, job, workflow_blob):
    name = job.get("name")
    if repository == HOST and workflow_blob == "1224fd80383058a9c4eafad9bfdab8410cd56933":
        head = job.get("head_sha")
        # These exact Rust builds peaked at 3.06 GiB or less in the standard guest.
        if name == "validation / rust":
            return head in {
                "0b5bf5b74a017b2016bb2f6ab8d7d0fa07fcf40a",
                "1dbd4f9263cf81a234d5c3362d8de903dccd1818",
                "559270de822e89e5ee7306e222a9aa9a317086c4",
                "c21bc3d4b10216414d12eba4c5821b2b83bee34b",
            }
        if head == "4557b2862df680d17610ae972fe97b9ef580c1e5":
            return name == "validation / component"
        if head == "0b5bf5b74a017b2016bb2f6ab8d7d0fa07fcf40a":
            return name == "validation / mutation_3"
        if head == "c21bc3d4b10216414d12eba4c5821b2b83bee34b":
            return name in {
                "validation / component", "validation / mutation_1",
                "validation / mutation_2", "validation / mutation_3",
            }
        if head == "559270de822e89e5ee7306e222a9aa9a317086c4":
            return name in {
                "validation / quality", "validation / mutation_2",
                "validation / mutation_3", "validation / mutation_4",
            }
        return (
            name in {
                "validation / mutation_1", "validation / mutation_2",
                "validation / mutation_3", "validation / mutation_4",
            }
            and head == "1dbd4f9263cf81a234d5c3362d8de903dccd1818"
        )
    if repository == BROWSER and workflow_blob == "ef7080f2f8d334f5e9353e06fe187afd8e1065b1":
        if name == "validation / rust":
            return job.get("head_sha") in {
                "1c50b37de05d7c653ab1dfd83c9a2ae951e8867c",
                "f27cbd8a6639d700cfde5126a047beb3e7b24a5f",
                "d4eae1f4aa0fd51f6a1003a2c854c2495f2b2b45",
                "82d1f00d4fa39c10f4a56c2ebca9b4bc2dfebd59",
            }
        return name == "validation / quality" or (
            name == "validation / component"
            and job.get("head_sha") in {
                "e47fb7b7ab7e2efe9bc563fd127467bc588d8acc",
                "1c50b37de05d7c653ab1dfd83c9a2ae951e8867c",
                "122a02fa948eed8c98332c38eb62ffc021afeeca",
                "f27cbd8a6639d700cfde5126a047beb3e7b24a5f",
            }
        )
    if repository == TETHER:
        if workflow_blob == "836c1fad6aae67eed3fd61298d9ec723cfb892da":
            return name == "validation / quality"
        return (
            workflow_blob == "ad80e49b7eb14a02eb57bfc1e554b92f58c0203a"
            and job.get("head_sha") == "cb4d52bf0714cd065b439d515591a2a568b76544"
            and name in {"validation / quality", "validation / component"}
        )
    if repository == "newdarwindev/runspindle" and workflow_blob == "bba7664a55dc961f339579c84bdcbde86af720c9":
        # These exact jobs passed with peaks below 1.8 GiB.
        if job.get("head_sha") == "f05cffd2f0ea5d607a983d7d36d238a890b0310e":
            return name in {
                "validation / component", "validation / mutation_1", "validation / mutation_2",
                "validation / rust",
            }
        if job.get("head_sha") == "93009f2709518a893a3894e908441fc84fab6a9f":
            # These partitions passed with peaks between 1.59 and 1.82 GiB.
            return name in {
                "validation / component", "validation / quality", "validation / rust",
                "validation / mutation_1", "validation / mutation_2", "validation / mutation_4",
            }
        if job.get("head_sha") == "1880adfa713a6eeacbc4887722a5f11d9bea263b":
            return name in {
                "validation / component", "validation / mutation_1", "validation / mutation_2",
                "validation / quality", "validation / rust",
            }
        if job.get("head_sha") == "2bbd19cf3adcfb6382c594f96ac2637c402eaee8":
            return name in {
                "validation / component", "validation / quality", "validation / mutation_1",
                "validation / mutation_2", "validation / mutation_3",
            }
        return (
            name in {
                "validation / component", "validation / quality", "validation / rust",
                "validation / mutation_2", "validation / mutation_3", "validation / mutation_4",
            }
            and job.get("head_sha") == "b7122b89905ebf33a4cd674cc4cf67feba033025"
        )
    if repository == "newdarwindev/runspindle-refinery" and workflow_blob == "afd9d52e77f3e858609e26e42d64ba3b3a27a8ca":
        if job.get("head_sha") == "fbe4f94159603de85df91216cc7adc590d36cf98":
            return name == "validation / component"
        # These partitions passed at 1520–1787 MiB on this revision.
        if job.get("head_sha") == "b107233878e8fdfb4fe7ef350a9656b35a0e40ab":
            return name in {"validation / component", "validation / quality", "validation / mutation_2"}
        if job.get("head_sha") == "b2a97ffda86040987c45db29f359b5173a512b5e":
            return name in {
                "validation / component", "validation / quality",
                "validation / mutation_1", "validation / mutation_2", "validation / strix-linux-x64",
            }
        return (
            name == "validation / mutation_2"
            and job.get("head_sha") == "c4647a243ae07f0e9fa664c4e226e1f06607aa67"
        )
    if repository == CONSOLE and workflow_blob == "dcd890f5ade00e4c9a77cf511d6cedac38303597":
        head = job.get("head_sha")
        if head == "ffca7cf4e9109f6f6b9f9f40f451ec5105058b15":
            return name in {"validation / component", "validation / mutation_1"}
        # Both commits share a Git tree. Component, quality, and mutation_1
        # passed on the first commit with peaks of at most 2013 MiB.
        if head in {
            "f64720f147b3e494349bf6962755218b461fa801",
            "57e3ef3ee4c72e4e6f543d40f906df6f167e05e2",
        }:
            return name in {"validation / component", "validation / quality", "validation / mutation_1"}
        if head == "fd2a24dd38fd7d01646b710ae263ddc9e3ef42a1":
            return name in {"validation / component", "validation / quality"}
        if head in {"d076276e632b0d76aedb21717bc4d02899a410f4", "487a16b2e1bf4d5305bcee551a0aec995d1b3159"}:
            return name in {"validation / component", "validation / quality", "validation / mutation_1"}
        return (
            name in {"validation / quality", "validation / mutation_1"}
            and head == "ca89e2b3c1394c3d2c0941a5d27ec1f64c4876ce"
        )
    return False


def peer_ready_for_admission(peer, batch, repository, overlap_preparation, *, overlap_boot=False):
    if peer["details"].get("direct_batch") != batch:
        return False
    phase = peer["phase"]
    boot_ready = overlap_boot and phase in ("starting", "isolated") and peer["details"].get("boot_admitted") is True
    return phase == "registered" or boot_ready or (
        overlap_preparation and phase == "isolated" and peer["repository"] != repository
    )


def verify_owned_runners(active, repository, runners_path):
    short = repository.removeprefix("newdarwindev/")
    owned = {
        row["runner_name"]: row["details"].get("runner_id") for row in active
        if row["repository"] == short
    }
    if any(owned.get(row["name"]) != row["id"] for row in inventory(api, runners_path, "runners")):
        raise RoutingError("another runner is already registered")


@contextmanager
def repository_registration(state, directory, route, runners_path):
    """Serialize registration through the durable runner-ID write, not guest boot."""
    with (directory / f"registration-{route.repository_id}.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        verify_owned_runners(state.active(), route.repository, runners_path)
        yield


def peer_has_stopped(peer, guest):
    return (
        guest.get("resource_id") == peer["id"]
        and guest.get("ActiveState") in {"inactive", "failed"}
        and str(guest.get("MainPID")) == "0"
        and not Path(f"/sys/fs/cgroup/system.slice/runspindle-vm-{peer['slot']}.service").exists()
    )


def parallel_memory_group(slot, expected_limit=None):
    unit = f"runspindle-vm-{slot}.service"
    group = Path(f"/sys/fs/cgroup/system.slice/{unit}")
    if expected_limit is None:
        expected_limit = slot_memory_limit(slot)
    allowed_limits = {slot_memory_limit(slot)}
    if slot in (0, 1):
        allowed_limits.add(COMPACT_MEMORY_LIMIT)
    if mixed_slots_enabled():
        allowed_limits = {MIXED_SLIM_LIMIT, MIXED_MEMORY_LIMIT}
        if slot in (0, 1, 2):
            allowed_limits.update((MIXED_MEDIUM_LIMIT, STANDARD_GUEST_MEMORY_LIMIT))
    try:
        if (expected_limit not in allowed_limits
                or int((group / "memory.max").read_text()) != expected_limit):
            raise ValueError("unexpected guest limit")
    except (OSError, ValueError) as error:
        raise CapacityUnavailable(f"slot {slot} memory limit is unverified") from error
    return group


def reserve_guest_disk(used_slots, disk_free, extra_disk):
    """Budget a guest by occupied slot count, including a running light guest."""
    reserve = (SINGLE_DISK_RESERVE, PARALLEL_DISK_RESERVE, THREE_SLOT_DISK_RESERVE)[
        min(len(used_slots), 2)
    ]
    if len(used_slots) == 3:
        reserve += ORDINARY_GUEST_DISK_ALLOWANCE
    if disk_free < reserve + extra_disk:
        raise CapacityUnavailable(
            f"fleet and pool lack the disk reserve for {len(used_slots) + 1} slots "
            f"(available_bytes={disk_free} required_bytes={reserve + extra_disk})"
        )
    return reserve


def available_memory():
    return next(
        int(line.split()[1]) * 1024 for line in Path("/proc/meminfo").read_text().splitlines()
        if line.startswith("MemAvailable:")
    )


def slim_fill_has_headroom(available):
    """Prefer four slim guests only when substituting a heavy guest would not fit."""
    reserve = THREE_ORDINARY_HOST_MEMORY_RESERVE
    return (
        reserve + 4 * MIXED_SLIM_LIMIT
        <= available
        < reserve + 3 * MIXED_SLIM_LIMIT + STANDARD_GUEST_MEMORY_LIMIT
    )


def observe_capacity(directory, storage_identity):
    disks = storage_identity(directory)
    table = subprocess.check_output(
        ["sudo", "-n", "dmsetup", "table", "pve-data-tpool"], text=True, timeout=20,
    ).split()
    status = subprocess.check_output(
        ["sudo", "-n", "dmsetup", "status", "--noflush", "pve-data-tpool"],
        text=True, timeout=20,
    ).split()
    if table[:3] != status[:3] or table[0] != "0" or table[2] != "thin-pool" or status[7] != "rw":
        raise ValueError("unexpected thin-pool identity or mode")
    data_used, data_total = map(int, status[5].split("/"))
    meta_used, meta_total = map(int, status[4].split("/"))
    chunk_sectors = int(table[5])
    if (chunk_sectors <= 0 or not 0 <= data_used <= data_total or data_total <= 0
            or chunk_sectors * data_total != int(table[1])
            or not 0 <= meta_used * 5 < meta_total * 4):
        raise ValueError("shared thin pool usage exceeds the admission limits")
    filesystem_free = min(disks.values())
    memory = available_memory()
    if memory <= 0 or filesystem_free < 0:
        raise ValueError("unusable memory or filesystem reading")
    return {
        "available_memory": memory,
        "root_free": shutil.disk_usage("/").free,
        "filesystem_free": filesystem_free,
        "filesystem_paths_free": disks,
        "pool_free": (data_total - data_used) * chunk_sectors * 512,
        "pool_metadata_percent": 100 * meta_used / meta_total,
    }


def admission_budget(directory, occupied_slots, extra_disk, storage_identity, *, minimum_memory=SINGLE_MEMORY_RESERVE):
    """Measure headroom for the next guest under the admission lock."""
    try:
        budget = observe_capacity(directory, storage_identity)
    except (OSError, ValueError, KeyError, IndexError, TypeError, StopIteration,
            subprocess.SubprocessError) as error:
        raise CapacityUnavailable("runner capacity is temporarily unavailable") from error
    if not occupied_slots and budget["available_memory"] < minimum_memory:
        raise InsufficientMemory(
            "first guest exceeds the RAM budget "
            f"(available_bytes={budget['available_memory']} required_bytes={minimum_memory})"
        )
    if budget["root_free"] < ROOT_FREE_RESERVE:
        raise CapacityUnavailable(
            "root filesystem is below the 30 GiB runner reserve "
            f"(available_bytes={budget['root_free']} required_bytes={ROOT_FREE_RESERVE})"
        )
    disk_free = min(budget["pool_free"], budget["filesystem_free"])
    return budget, reserve_guest_disk(occupied_slots, disk_free, extra_disk)


def require_platform_boot_binding(read_api, route, job, manifest, image_sha):
    if (route is None or route.repository != PLATFORM_REPOSITORY
            or route.workflow_id != PLATFORM_VALIDATION_WORKFLOW):
        return
    head = job.get("head_sha")
    if not isinstance(head, str) or not re.fullmatch(r"[a-f0-9]{40}", head):
        raise RoutingError("Platform job is missing an exact head SHA")
    row = read_api("GET", f"/repos/{PLATFORM_REPOSITORY}/contents/validation-partitions.json?ref={head}")
    try:
        if row.get("type") != "file" or row.get("encoding") != "base64" or row.get("path") != "validation-partitions.json":
            raise ValueError("expected exact Platform validation policy")
        content = base64.b64decode("".join(row["content"].split()), validate=True)
        if not 0 < len(content) <= 65536 or row.get("size") != len(content):
            raise ValueError("invalid Platform validation policy length")
        blob = hashlib.sha1(f"blob {len(content)}\0".encode() + content, usedforsecurity=False).hexdigest()
        if blob != row.get("sha"):
            raise ValueError("Platform validation policy blob does not match")
        verify_platform_job_image(json.loads(content), job.get("name"), manifest, image_sha)
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        # Preserve field-only mismatches; never print response bodies or pins.
        why = str(exc) if str(exc).startswith(("Platform pre-boot image binding differs:",
                                                "invalid Platform image pin:")) else "unverified Platform image contract"
        raise RoutingError(why) from None


def ordinary_image_contract_job(route, job_name):
    if isinstance(job_name, str):
        if job_name in ORDINARY_IMAGE_JOB_NAMES:
            return job_name
        if (
            route.repository == "newdarwindev/runspindle-core"
            and is_shared_validation_route(route)
            and job_name in CORE_SHARD_NAMES
        ):
            # Core's approved auth jobs feed mutation_2. Reuse only its
            # sealed image contract; leave job routing and labels untouched.
            return "validation / mutation_2"
    raise RoutingError("unsupported shared image validation job")


def read_ordinary_validation_policy(read_api, route, job):
    if not is_shared_validation_route(route):
        return None
    job_name = job.get("name")
    contract_job = ordinary_image_contract_job(route, job_name)
    head = job.get("head_sha")
    if not isinstance(head, str) or not re.fullmatch(r"[a-f0-9]{40}", head):
        raise RoutingError("validation job is missing an exact head SHA")
    row = read_api(
        "GET",
        f"/repos/{route.repository}/contents/validation-partitions.json?ref={head}",
    )
    try:
        if (
            row.get("type") != "file"
            or row.get("encoding") != "base64"
            or row.get("path") != "validation-partitions.json"
        ):
            raise ValueError("expected exact validation policy")
        content = base64.b64decode("".join(row["content"].split()), validate=True)
        if not 0 < len(content) <= 65536 or row.get("size") != len(content):
            raise ValueError("invalid validation policy length")
        blob = hashlib.sha1(
            f"blob {len(content)}\0".encode() + content,
            usedforsecurity=False,
        ).hexdigest()
        if blob != row.get("sha"):
            raise ValueError("validation policy blob does not match")
        policy = json.loads(content)
        if contract_job != job_name and (
            not isinstance(policy, dict)
            or type(policy.get("schema_version")) is not int
            or policy["schema_version"] != 1
            or not isinstance(policy.get("partitions"), dict)
            or not policy["partitions"].get("mutation_2")
        ):
            raise ValueError("Core auth shards require the shared mutation_2 image policy")
        from tools.runner_fleet.job_image_pin import normalize_validation_image_pins
        pins = normalize_validation_image_pins(policy, contract_job)
        return policy, pins
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        raise RoutingError("unverified exact-head shared image contract") from exc


def verify_ordinary_manifest_binding(route, job, policy, manifest, image_sha):
    """Check the exact-head contract without changing the routed job identity."""
    from tools.runner_fleet.job_image_pin import verify_shared_validation_image

    verify_shared_validation_image(
        policy, ordinary_image_contract_job(route, job.get("name")), manifest, image_sha,
    )


def require_ordinary_validation_binding(read_api, route, job, manifest, image_sha):
    selected = read_ordinary_validation_policy(read_api, route, job)
    if selected is None:
        return None
    policy, pins = selected
    try:
        verify_ordinary_manifest_binding(route, job, policy, manifest, image_sha)
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        raise RoutingError("exact-head validation image does not match its eight pins") from exc
    return pins


def require_root_boot_binding(read_api, route, job, manifest, image_sha):
    if not is_root_validation_route(route):
        return None
    return require_ordinary_validation_binding(read_api, route, job, manifest, image_sha)


def preflight_shared_validation_image(read_api, route, job, manifest, image, image_sha, pins):
    """Verify exact-head eight-pin policy and sealed bytes before reservation."""
    if not is_shared_validation_route(route):
        return None
    expected_sha = pins.get("sha256") if isinstance(pins, dict) else None
    expected_image, _, expected_manifest = shared_validation_image(pins)
    if (
        image != expected_image
        or image.name != f"sha256-{expected_sha}.qcow2"
        or image_sha != expected_sha
    ):
        raise RoutingError("shared full-digest image selection differs")
    if (
        expected_manifest.name != f"sha256-{expected_sha}.manifest.json"
        or manifest.get("candidate_path") != str(expected_image)
    ):
        raise RoutingError("trusted manifest image identifier differs")
    observed_pins = require_ordinary_validation_binding(read_api, route, job, manifest, image_sha)
    if observed_pins != pins:
        raise RoutingError("validation policy changed during image selection")
    try:
        return fleet_backend.VerifiedImageReceipt.verify(image, image_sha)
    except (OSError, ValueError) as error:
        raise RoutingError(f"shared sealed image preflight failed: {error}") from error


def preflight_root_image(read_api, route, job, manifest, image, image_sha):
    if not is_root_validation_route(route):
        return None
    pins = require_ordinary_validation_binding(read_api, route, job, manifest, image_sha)
    return preflight_shared_validation_image(read_api, route, job, manifest, image, image_sha, pins)


def reserve_direct_job(state, job, details, reservation, image_receipt=None):
    """Recheck a Root image path identity immediately before consuming capacity."""
    if image_receipt is not None:
        image_receipt.check_identity()
    return state.reserve(job, details=details, **reservation)


def create_direct_guest(machine, resource, *, image_receipt=None, verified_image=None):
    """Carry the pre-reservation Root image receipt into the boot backend."""
    if image_receipt is not None:
        image_receipt.check_identity()
        return machine.create(
            resource,
            network_mode="verify",
            image_receipt=image_receipt,
        )
    if verified_image is not None:
        return machine.create(
            resource,
            network_mode="verify",
            verified_image=verified_image,
        )
    return machine.create(resource, network_mode="verify")


def require_checkout_smoke_lane(route, branch, smoke):
    """Reserve checkout-smoke refs exclusively for the exact one-use lane."""
    platform = (route is not None and route.repository == PLATFORM_REPOSITORY
                and route.workflow_id == PLATFORM_VALIDATION_WORKFLOW)
    if not platform:
        if smoke:
            raise RoutingError("exact smoke route changed")
        return
    if type(branch) is not str:
        raise RoutingError("Platform run branch is unavailable")
    if branch.startswith("ci/checkout-smoke-") and smoke is None:
        raise RoutingError("checkout smoke requires exact admission")
    if smoke and branch != smoke.ref.removeprefix("refs/heads/"):
        raise RoutingError("exact smoke ref changed")


def run(args, *, serial=None):
    if socket.gethostname().split(".")[0] != "kali-strix1":
        raise RuntimeError("expected kali-strix1")
    smoke = getattr(args, "smoke", None)
    shared_image = Path(SMOKE_IMAGE_PATH) if smoke else IMAGE
    third_ordinary = third_ordinary_slot_enabled()
    light_enabled = light_slot_enabled()
    mixed = mixed_slots_enabled()
    expanded = light_enabled or third_ordinary or mixed
    if smoke and expanded:
        raise RoutingError("exact smoke requires the ordinary single guest profile")
    prepared_layer = light_enabled and enabled_flag(DEMO_LAYER_FLAG)
    compact_enabled = light_enabled and enabled_flag(COMPACT_PROFILE_FLAG)
    pooled = False
    if serial is not None:
        from tools.strix_ordinary.admission import SerialAdmission
        from tools.strix_ordinary.pool_admission import PoolAdmission
        pooled = type(serial) is PoolAdmission
        if (type(serial) not in (SerialAdmission, PoolAdmission) or smoke is not None or expanded
                or args.lane != "direct" or getattr(args, "batch", None) is not None
                or getattr(args, "verified_image", None) is not None):
            raise RoutingError("invalid protected serial worker profile")
        serial.verify_request(args, Path(__file__))
    if compact_enabled:
        support, expected = COMPACT_SUPPORT, COMPACT_SUPPORT_SHA
    elif prepared_layer:
        support, expected = LAYER_SUPPORT, LAYER_SUPPORT_SHA
    elif expanded:
        support, expected = LIGHT_SUPPORT, LIGHT_SUPPORT_SHA
    else:
        support, expected = SUPPORT, SUPPORT_SHA
    support_sha = subprocess.check_output(
        ["git", "-C", str(support), "rev-parse", "HEAD"], text=True,
    ).strip()
    if support_sha != expected or subprocess.check_output(
        ["git", "-C", str(support), "status", "--porcelain"], text=True,
    ):
        raise RuntimeError("reviewed fleet support checkout changed")
    support_path = str(support / "tools") if serial is None else "/opt/runspindle-fleet/tools"
    if support_path not in sys.path:
        sys.path.insert(0, support_path)
    from runner_fleet import host_helper
    from tools.runner_fleet import backend, host_helper as direct_host_helper
    from tools.runner_fleet.storage_identity import storage_identity
    from runner_fleet.single_probe import (
        IsolatedMetadata, STATE_DIRECTORY, manager_stopped,
        validate_state_directory, verify_guest_lifetime,
        verify_host_lifetime_policy,
    )
    from runner_fleet.state import State
    if mixed:
        from tools.runner_fleet.state import State

    original_helper = backend.helper
    installed_helper = serial.helper(original_helper) if pooled else original_helper
    compact_identity = None
    light_identity = None
    slim_identity = None
    medium_identity = None
    host_helper.run = network_read
    direct_host_helper.run = network_read

    def verify_network():
        if third_ordinary or mixed or pooled:
            return installed_helper("verify-network")
        return direct_host_helper.verify_network()

    def read_only_helper(command, *values):
        if command == "verify-network":
            return verify_network()
        if command not in ("observe", "start", "stop", "seal-retained"):
            raise RuntimeError("unsupported fleet helper operation")
        if command == "start" and slim_identity is not None and values[1] == slim_identity:
            command = "start-slim"
        if command == "start" and light_identity is not None and values[1] == light_identity:
            command = "start-light"
        if command == "start" and medium_identity is not None and values[1] == medium_identity:
            command = "start-medium"
        if command == "start" and compact_identity is not None and values[1] == compact_identity:
            command = "start-compact"
        return installed_helper(command, *values)

    route = getattr(args, "route", None)
    if args.lane == "host":
        route = Route(HOST, REPOS[HOST], HOST_WORKFLOW, args.workflow_blob)
    repo = route.repository if route else CANARY
    root_validation = is_root_validation_route(route)
    shared_validation = is_shared_validation_route(route) and smoke is None
    require_root_ordinary_profile(
        route,
        lane=args.lane,
        smoke=smoke,
        batch=getattr(args, "batch", None),
        expanded=expanded,
        prepared=prepared_layer,
        compact=compact_enabled,
    )
    if root_validation:
        verify_root_ordinary_trio()
        from runner_fleet.single_probe import verify_deployed_guard
        verify_deployed_guard()

    def lookup():
        if repo == CANARY:
            return canary_job(args.run_id, args.job_id, args.name), None
        attempt, jobs = queued_jobs(api, route, args.run_id, actor_ids={OWNER})
        found = [job for job in jobs if job["id"] == args.job_id]
        if len(found) != 1:
            raise RuntimeError("requested direct job is not queued")
        if repo == PLATFORM_REPOSITORY and route.workflow_id == PLATFORM_VALIDATION_WORKFLOW:
            execution = api("GET", f"/repos/{repo}/actions/runs/{args.run_id}")
            require_checkout_smoke_lane(route, execution.get("head_branch"), smoke)
        if smoke:
            exact_jobs = inventory(api, f"/repos/{repo}/actions/runs/{args.run_id}/attempts/{attempt.attempt}/jobs", "jobs")
            smoke.verify(attempt, exact_jobs)
        return found[0], attempt.workflow_blob

    manager_stopped()
    if mixed and args.lane not in ("direct", "cleanup"):
        raise RoutingError("mixed slot profile requires the direct watch command")
    if third_ordinary or mixed:
        if backend.digest(backend.HELPER) != (MIXED_SLOT_HELPER_SHA if mixed else THIRD_SLOT_HELPER_SHA):
            raise RoutingError("third-slot host helper differs from the reviewed revision")
        verify_network()
    else:
        verify_host_lifetime_policy()
    validate_state_directory(STATE_DIRECTORY)
    state = State(STATE_DIRECTORY) if serial is None else serial.open_state(State, STATE_DIRECTORY)
    runners_path = f"/repos/{repo}/actions/runners"
    backend.helper = read_only_helper
    try:
        batch = getattr(args, "batch", None)
        lifetime = serial.lifetime(state) if pooled else nullcontext() if batch else state.lock()
        with lifetime, ExitStack() as admission:
            manager_stopped()
            if serial is not None and not pooled:
                serial.check_idle(state)
            if pooled:
                # All jobs in this set own distinct slots. Reprice the entire
                # set under custody and the manager lock before each insert.
                occupied = active = []
            elif batch:
                lock = admission.enter_context((STATE_DIRECTORY / "direct-admission.lock").open("a"))
                fcntl.flock(lock, fcntl.LOCK_EX)
                if args.batch_stopping.is_set():
                    return 0
                occupied = []
                active = []
                for peer in state.active():
                    if expanded and peer["phase"] == "uncertain":
                        try:
                            reconcile_stopped_resource(state, backend, installed_helper, peer)
                        except RunnerCleanupPending:
                            if repo == f"newdarwindev/{peer['repository']}":
                                raise CapacityUnavailable("repository runner cleanup is pending") from None
                            occupied.append(peer)
                    else:
                        occupied.append(peer)
                        if expanded and peer["phase"] == "cleaning" and peer_has_stopped(
                            peer, installed_helper("observe", peer["slot"]),
                        ):
                            continue
                        active.append(peer)
                unready = [
                    peer for peer in active
                    if not peer_ready_for_admission(
                        peer, batch, repo.removeprefix("newdarwindev/"), expanded, overlap_boot=mixed,
                    )
                ]
                if unready and all(
                    peer["details"].get("direct_batch") == batch
                    and peer["phase"] in {"reserved", "starting", "isolated"}
                    for peer in unready
                ):
                    raise PeerStarting("an owned parallel guest is still preparing")
                if unready:
                    raise CapacityUnavailable("parallel guest ownership or registration is unresolved")
            else:
                deferral = getattr(args, "preparation_deferral", None)
                if deferral is None:
                    deferral = PreparationDeferral()
                hold = deferral.poll(state.active, report_preparation_hold)
                if hold is not None:
                    # Repeated holds must not nest the per-invocation helper.
                    backend.helper = installed_helper
                    raise PreparationAdmissionHeld(hold)
                pending = reconcile_stopped_direct(
                    state, backend, installed_helper,
                    allow_pending=expanded and args.lane == "cleanup",
                )
                occupied = active = []
            if args.lane == "cleanup":
                return pending
            routes_path = getattr(args, "routes_path", None)
            if routes_path is not None and route not in load_routes(routes_path):
                raise RoutingError("repository route changed before guest admission")
            job, workflow_blob = lookup()
            image_policy = None
            image_pins = None
            if shared_validation:
                selected = read_ordinary_validation_policy(api, route, job)
                if selected is None:
                    raise RoutingError("exact-head ordinary image policy is unavailable")
                image_policy, image_pins = selected
                pinned_base, selected_sha, manifest = pinned_job_image(route, image_pins)
            elif smoke:
                pinned_base, selected_sha, manifest = (
                    shared_image, SMOKE_IMAGE_SHA, SMOKE_MANIFEST
                )
            else:
                pinned_base, selected_sha, manifest = pinned_job_image(route)
            guest_disk_gib, current_disk_extra = guest_disk_plan(route, exact_smoke=bool(smoke))
            if not shared_validation:
                try:
                    backing_links = pinned_base.lstat().st_nlink
                except OSError as error:
                    raise RoutingError(f"pinned guest image unavailable: {pinned_base}") from error
                if backing_links != 1:
                    raise RoutingError("guest backing image must have one link for original retention")
            light_job = light_enabled and batch and light_profile_job(route, job, workflow_blob)
            eligible_slots = (0, 1, 2) if third_ordinary and batch else (0, 1)
            if light_job:
                eligible_slots = (2, 0, 1)
            used_slots = {peer["slot"] for peer in occupied}
            slot = next((choice for choice in eligible_slots if choice not in used_slots), None)
            if pooled:
                slot = serial.slot
            elif mixed:
                mixed_limit = mixed_job_memory(route, job, workflow_blob)
                slot = mixed_slot(occupied, mixed_limit)
            if slot is None:
                raise CapacityUnavailable("no eligible guest slot is available")
            extra_disk = occupied_disk_extra(active)
            compact = (
                compact_enabled and batch and slot in (0, 1)
                and (light_job or compact_profile_job(repo, job, workflow_blob))
            )
            memory_limit = slot_memory_limit(slot)
            if pooled:
                memory_limit = serial.limit
            elif mixed:
                memory_limit = mixed_limit
            elif compact:
                memory_limit = COMPACT_MEMORY_LIMIT
            host_memory_reserve = (
                THREE_ORDINARY_HOST_MEMORY_RESERVE if third_ordinary or mixed
                else PARALLEL_HOST_MEMORY_RESERVE
            )
            budget, disk_reserve = admission_budget(
                STATE_DIRECTORY, used_slots, extra_disk + current_disk_extra, storage_identity,
                minimum_memory=memory_limit + host_memory_reserve,
            )
            disk_free = min(budget["pool_free"], budget["filesystem_free"])
            seed_threshold = disk_reserve + extra_disk + current_disk_extra + CORE_SEED_DISK_EXTRA
            core_seed = (
                compact_enabled and batch
                and repo == "newdarwindev/runspindle-core"
                and job["name"] == "validation / rust"
                and job.get("head_sha") in CORE_SEED_HEADS
                and disk_free >= seed_threshold
            )
            # Reserve the guest cgroup limit in full, as well as the
            # peer's unused limit, and the host reserve for this profile.
            memory_needed = memory_limit + host_memory_reserve
            for peer in active:
                guest = installed_helper("observe", peer["slot"])
                if expanded and peer_has_stopped(peer, guest):
                    # Cleanup still owns this slot but its stopped VM can no
                    # longer grow. Capacity was observed before the stop.
                    continue
                if guest.get("resource_id") != peer["id"] or guest.get("ActiveState") != "active":
                    raise CapacityUnavailable("parallel peer is no longer active")
                try:
                    # MemAvailable already includes reclaimable cache. Credit
                    # only the peer's resident anonymous memory here.
                    peer_limit = peer["details"].get("memory_limit_bytes", slot_memory_limit(peer["slot"]))
                    memory = parallel_memory_group(peer["slot"], peer_limit) / "memory.stat"
                    peer_memory = next(
                        int(line.split()[1]) for line in memory.read_text().splitlines()
                        if line.startswith("anon ")
                    )
                except (FileNotFoundError, StopIteration, ValueError) as error:
                    raise CapacityUnavailable("parallel peer memory is unavailable") from error
                memory_needed += max(0, peer_limit - peer_memory)
            if batch and budget["available_memory"] < memory_needed:
                available = budget["available_memory"]
                shortage = memory_needed - available
                error = NearMemoryLimit if shortage <= RAM_RECHECK_SHORTFALL else InsufficientMemory
                raise error(
                    f"parallel dispatch would consume the {host_memory_reserve // GIB} GiB host RAM reserve "
                    f"(slot={slot} repository={repo} job={job['id']} "
                    f"available_bytes={available} required_bytes={memory_needed})"
                )
            verify_network()
            if not mixed and not pooled:
                verify_owned_runners(active, repo, runners_path)
            prepared = prepared_demo_job(prepared_layer, repo, job, workflow_blob)
            if root_validation and prepared:
                raise RoutingError("Root validation cannot use the prepared image layer")
            image, image_sha = pinned_base, selected_sha
            if smoke:
                image, image_sha, manifest = shared_image, SMOKE_IMAGE_SHA, SMOKE_MANIFEST
            if prepared:
                if backend.digest(IMAGE) != IMAGE_SHA or DEMO_LAYER.lstat().st_nlink != 1:
                    raise RoutingError("prepared Demo backing identity differs")
                image, image_sha, manifest = DEMO_LAYER, DEMO_LAYER_SHA, DEMO_LAYER_MANIFEST
            manifest_bytes = (
                read_trusted_validation_manifest(manifest)
                if shared_validation
                else (STATE_DIRECTORY / manifest).read_bytes()
            )
            shared_image_receipt = None
            if smoke:
                smoke.verify_manifest(json.loads(manifest_bytes), hashlib.sha256(manifest_bytes).hexdigest())
            if not smoke and route is not None and route.repository == PLATFORM_REPOSITORY and route.workflow_id == PLATFORM_VALIDATION_WORKFLOW:
                require_platform_boot_binding(api, route, job, json.loads(manifest_bytes), image_sha)
            if shared_validation:
                manifest_value = json.loads(manifest_bytes)
                try:
                    verify_ordinary_manifest_binding(route, job, image_policy, manifest_value, image_sha)
                except (ValueError, TypeError, KeyError, AttributeError) as error:
                    raise RoutingError("sealed image manifest differs from exact-head pins") from error
                # Refresh policy immediately before reservation; a changed API
                # response cannot redirect a previously verified candidate.
                fresh_pins = require_ordinary_validation_binding(
                    api, route, job, manifest_value, image_sha
                )
                if fresh_pins != image_pins:
                    raise RoutingError("ordinary image policy changed before reservation")
                try:
                    if pooled and serial.book is not None:
                        shared_image_receipt = serial.book.image(image, image_sha)
                    else:
                        shared_image_receipt = fleet_backend.VerifiedImageReceipt.verify(
                            image, image_sha
                        )
                    shared_image_receipt.check_identity()
                except (OSError, ValueError) as error:
                    raise RoutingError("shared sealed image preflight failed") from error
                if serial is None:
                    require_root_image_maintenance_coordination(
                        state, image, image_sha
                    )
            if serial is not None:
                serial.worker(state, job, workflow_blob, image, image_sha, shared_image_receipt)
            if pooled:
                serial.acquire(admission)
                with repository_registration(state, STATE_DIRECTORY, route, runners_path):
                    verify_owned_runners(list(serial.peers().values()), repo, runners_path)
            reservation = {"capacity": 4 if mixed else 3, "eligible_slots": (slot,)} if expanded and batch else {}
            resource = reserve_direct_job(state, job | {"repository": repo.removeprefix("newdarwindev/")}, {
                "isolated_direct_pilot": True, "image_path": str(image),
                "image_sha256": image_sha, "run_id": args.run_id,
                "direct_batch": batch, "memory_limit_bytes": memory_limit,
                **({"exact_smoke": vars(smoke)} if smoke else {}),
                "workflow_id": route.workflow_id if route else None,
                **({"guest_disk_gib": guest_disk_gib} if current_disk_extra else {}),
                **({"guest_disk_gib": CORE_SEED_DISK_GIB} if core_seed else {}),
            }, reservation, shared_image_receipt)
            slot, identity, name = resource["slot"], resource["id"], resource["runner_name"]
            if pooled:
                budget, disk_reserve, used_slots = serial.budget
            if compact:
                compact_identity = identity
            if mixed and memory_limit == MIXED_SLIM_LIMIT:
                slim_identity = identity
            if mixed and memory_limit == MIXED_MEMORY_LIMIT:
                light_identity = identity
            if mixed and memory_limit == MIXED_MEDIUM_LIMIT:
                medium_identity = identity
            directory = STATE_DIRECTORY / "resources" / identity
            directory.mkdir(mode=0o700, exist_ok=True)
            with (directory / "candidate.json").open("xb") as stream:
                stream.write(manifest_bytes)
            machine = backend.Backend(IsolatedMetadata(state, directory), image)
            timing = {}
            report = {
                "resource": identity, "slot": slot, "repository": repo, "capacity": budget,
                "capacity_outcome": {
                    "schema_version": 1,
                    "decision": "admitted",
                    "observed_at_unix": time.time(),
                    "root_free_bytes": budget["root_free"],
                    "root_reserve_bytes": ROOT_FREE_RESERVE,
                    "filesystem_free_bytes": budget["filesystem_free"],
                    "filesystem_paths_free_bytes": budget["filesystem_paths_free"],
                    "pool_free_bytes": budget["pool_free"],
                    "pool_metadata_percent": budget["pool_metadata_percent"],
                    "available_memory_bytes": budget["available_memory"],
                    "disk_reserve_bytes": (disk_reserve if pooled else seed_threshold if core_seed
                                           else disk_reserve + extra_disk + current_disk_extra),
                    "guest_disk_gib": CORE_SEED_DISK_GIB if core_seed else guest_disk_gib,
                    "slots_in_use": sorted(used_slots),
                    "slot_assigned": slot,
                },
                "job_name": job["name"], "workflow_blob": workflow_blob,
                "timing_seconds": timing,
            }
            runner_id = None
            started = checkpoint = time.monotonic()

            def elapsed(stage):
                nonlocal checkpoint
                now = time.monotonic()
                timing[stage] = round(now - checkpoint, 3)
                checkpoint = now
            try:
                proof = getattr(args, "verified_image", None)
                create_direct_guest(
                    machine,
                    resource,
                    image_receipt=shared_image_receipt,
                    verified_image=proof if image == IMAGE else None,
                )
                verify_guest_lifetime(slot)
                if serial is not None:
                    report["vm_start"] = serial.observe_vm("start", resource)
                if pooled:
                    state.update(resource, "starting", boot_admitted=True, vm_start=report["vm_start"])
                    admission.close()
                if batch or smoke:
                    parallel_memory_group(slot, memory_limit)
                if batch:
                    if mixed:
                        # Later admissions verify the live owner and account for
                        # the entire remaining peer budget before launching.
                        state.update(resource, "starting", boot_admitted=True)
                        admission.close()
                deadline = time.monotonic() + 220
                while not machine.ready(resource):
                    if time.monotonic() >= deadline:
                        raise TimeoutError("disposable guest did not become ready")
                    time.sleep(2)
                elapsed("boot_and_ready")
                if mixed or pooled:
                    machine.isolation(resource, check_tooling=False, slots=(0, 1, 2, 3))
                else:
                    machine.isolation(resource, check_tooling=False)
                elapsed("isolation")
                print("Guest online and isolation verified", flush=True)
                if serial is not None and shared_validation:
                    report["guest_pins"] = serial.guest_readback(machine, resource, image_pins)
                    state.update(resource, "isolated", guest_pins=report["guest_pins"],
                                 vm_start=report["vm_start"])
                if batch and expanded:
                    # Cross-repository input preparation cannot conflict with
                    # the exact repository runner-registration inventory.
                    admission.close()

                if (
                    repo == TETHER
                    and (
                        (workflow_blob in TETHER_VISUAL_WORKFLOWS | TETHER_UPSTREAM_WORKFLOWS
                         and job["name"] in {"validation / component", "validation / quality"})
                        or (workflow_blob == TETHER_DIRECT_QUALIFICATION_WORKFLOW
                            and route is not None and route.extra_direct_lane is not None
                            and job["name"] == "strix-linux-x64")
                    )
                ):
                    stage_wheelhouse(
                        machine, resource, STATE_DIRECTORY / TETHER_VISUAL_WHEELHOUSE,
                        TETHER_VISUAL_SUMS, "tether-visual",
                    )
                if (
                    repo == TETHER and (
                        (workflow_blob in TETHER_UPSTREAM_WORKFLOWS
                         and job["name"] == "validation / quality")
                        or (workflow_blob in TETHER_UPSTREAM_COMPONENT_WORKFLOWS
                            and job["name"] == "validation / component")
                        or (route and route.tether_lane and route.tether_lane[0] == "tether-ci")
                        or (workflow_blob == TETHER_DIRECT_QUALIFICATION_WORKFLOW
                            and route is not None and route.extra_direct_lane is not None
                            and job["name"] == "strix-linux-x64")
                    )
                ):
                    stage_wheelhouse(
                        machine, resource, TETHER_UPSTREAM_WHEELHOUSE,
                        TETHER_UPSTREAM_SUMS, "tether-upstream",
                    )
                if (
                    repo == TETHER and workflow_blob == TETHER_NODE_QUALITY_WORKFLOW
                    and job["name"] == "validation / quality"
                ):
                    archive = STATE_DIRECTORY / "downloads/quality-node-modules.tar.gz"
                    with archive.open("rb") as stream:
                        if hashlib.file_digest(stream, "sha256").hexdigest() != TETHER_NODE_QUALITY_ARCHIVE_SHA:
                            raise RuntimeError("Tether Node quality archive changed")
                    machine.copy_prepared(resource, archive, archive.name)
                if (
                    repo == BROWSER
                    and job["name"] in {"validation / component", "validation / quality"}
                ):
                    stage_wheelhouse(
                        machine, resource, STATE_DIRECTORY / BROWSER_PROFILE_WHEELHOUSE,
                        BROWSER_PROFILE_SUMS, "browser-profile",
                    )
                if (
                    repo == CONSOLE
                    and (
                        workflow_blob in CONSOLE_UI_WORKFLOWS
                        and job["name"] == "validation / quality"
                        or route is not None
                        and route.console_lane is not None
                        and route.console_lane[0] == "console-build"
                        and workflow_blob == route.workflow_blob
                        and job["name"] == route.console_lane[1]
                    )
                ):
                    stage_console_ui(machine, resource, STATE_DIRECTORY)
                if repo == HOST and (
                    job["name"] == "validation / rust"
                    or (route is not None and route.host_lane is not None
                        and job["name"] == "synthetic-lifecycle")
                    or job["name"].startswith("validation / mutation_")
                ):
                    stage_host_cargo(machine, resource, job)
                if prepared:
                    verify_prepared_demo(machine, resource)
                elif repo == DEMO:
                    stage_demo(machine, resource, job)
                if repo == DEMO and workflow_blob == DEMO_CHECKOUT_WORKFLOW and job["name"] == "verify":
                    stage_checkout(
                        machine, resource, "demo-checkout",
                        DEMO_CHECKOUT_ARCHIVE, DEMO_CHECKOUT_ARCHIVE_SHA,
                    )
                elif repo == LAB and workflow_blob == LAB_CHECKOUT_WORKFLOW and job["name"] == "verify":
                    archive, digest = LAB_MAIN_CHECKOUT_ARCHIVE, LAB_MAIN_CHECKOUT_ARCHIVE_SHA
                    if job.get("head_sha") == LAB_CHECKOUT_HEAD:
                        archive, digest = LAB_CHECKOUT_ARCHIVE, LAB_CHECKOUT_ARCHIVE_SHA
                    stage_checkout(machine, resource, "lab-checkout", archive, digest)
                if core_seed:
                    stage_core_seed(machine, resource)
                elapsed("input_preparation")
                smoke_worker_baseline = None
                if smoke:
                    baseline_result = machine.ssh(
                        resource, smoke.worker_baseline_script(), timeout=30, check=False,
                    )
                    smoke_worker_baseline = smoke.parse_worker_baseline(baseline_result)
                    report["exact_smoke_worker_baseline"] = list(smoke_worker_baseline)

                def verify_guest():
                    if serial is not None:
                        serial.revalidate(resource)
                    if batch and args.batch_stopping.is_set():
                        raise RuntimeError("manager draining before runner listener startup")
                    active = installed_helper("observe", slot)
                    if active.get("resource_id") != identity or active.get("ActiveState") != "active":
                        raise RuntimeError("disposable guest ownership changed")
                    verify_guest_lifetime(slot)
                    if smoke:
                        parallel_memory_group(slot, memory_limit)
                        lookup()

                def record_runner(value):
                    nonlocal runner_id
                    runner_id = value
                    state.update(resource, "registered", runner_id=value, job_observation={})
                    print(f"GitHub runner {value} registered for job {args.job_id} in slot {slot}", flush=True)

                def ssh(script):
                    try:
                        return machine.ssh(resource, script, timeout=100, check=False)
                    except subprocess.TimeoutExpired as error:
                        raise RuntimeError(
                            f"runner enrollment SSH exceeded {error.timeout:g} seconds"
                        ) from error

                if repo == CANARY:
                    def admit():
                        verify_guest()
                        # GitHub can update queue metadata while the immutable
                        # requested identity and unassigned status stay valid.
                        lookup()

                    record_runner(configure(
                        api, ssh, repo, REPOS[repo], name, job["labels"][0], admit=admit,
                    ))
                    start_listener(ssh, admit=admit)
                else:
                    guard = nullcontext
                    if pooled:
                        guard = lambda: serial.registration(runners_path)
                    elif mixed:
                        guard = lambda: repository_registration(state, STATE_DIRECTORY, route, runners_path)
                    enroll_job(
                        api, api, ssh, route, args.run_id, args.job_id, name,
                        actor_ids={OWNER}, verify_guest=verify_guest, record_runner=record_runner,
                        registration_guard=guard,
                    )
                elapsed("enrollment")
                admission.close()
                def report_status(observation):
                    try:
                        state.update(resource, "registered", job_observation={
                            **observation, "observed_at": time.time(),
                        })
                    except sqlite3.Error:
                        print("Unable to record dashboard job status", flush=True)

                report["job"] = observe_result(
                    repo, args.run_id, job, runner_id, name, 210 if repo == CANARY else (
                        1380 if serial is not None and job["name"] in CORE_SHARD_NAMES else 960
                    ),
                    report_status=report_status,
                    # Leave two minutes under the verified 25-minute guest lifetime.
                    quota_deadline=started + 23 * 60 if batch or serial is not None else None,
                )
                if smoke:
                    # Independent guest readback and actual runner invocation evidence
                    # must be collected before disposable diagnostics are removed.
                    result = machine.ssh(
                        resource, smoke.readback_script(smoke_worker_baseline),
                        timeout=30, check=False,
                    )
                    smoke.verify_readback(result)
                    report["exact_smoke_readback"] = result.stdout
                elapsed("job_observation")
                print(json.dumps(report["job"]), flush=True)
            except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as error:
                report["error"] = type(error).__name__ if serial is not None else str(error)[:400]
                print(report["error"], flush=True)
            finally:
                checkpoint = time.monotonic()
                errors = []
                cleanup_steps = {
                    "guest_stop": "pending",
                    "guest_payload_disposal": "not_attempted",
                    "runner_registration_removal": "not_attempted",
                }
                try:
                    current = installed_helper("observe", slot)
                    if current.get("resource_id") == identity:
                        memory_peak = Path(
                            f"/sys/fs/cgroup/system.slice/runspindle-vm-{slot}.service/memory.peak"
                        )
                        try:
                            report["guest_memory_peak_bytes"] = int(memory_peak.read_text())
                        except (OSError, ValueError):
                            pass
                        installed_helper("stop", slot, identity)
                    current = installed_helper("observe", slot)
                    if int(current.get("MainPID", 0)) or Path(
                        f"/sys/fs/cgroup/system.slice/runspindle-vm-{slot}.service"
                    ).exists():
                        raise RuntimeError("guest cgroup remains")
                    if serial is not None:
                        report["vm_stop"] = serial.observe_vm("stop", resource)
                    cleanup_steps["guest_stop"] = "verified"
                except Exception as error:
                    cleanup_steps["guest_stop"] = "uncertain"
                    errors.append(f"guest stop: {type(error).__name__}")
                if not errors:
                    try:
                        if current.get("resource_id") == identity:
                            dispose_stopped_payload(state, resource, machine.slot(resource), backend)
                            intent = resource["details"].get("guest_payload_disposal", {})
                            seal_retained_archive(
                                installed_helper,
                                backend,
                                resource,
                                intent.get("serial_sha256"),
                            )
                        elif any(machine.slot(resource).iterdir()):
                            raise RuntimeError("unowned files remain in slot")
                        cleanup_steps["guest_payload_disposal"] = "verified"
                    except Exception as error:
                        cleanup_steps["guest_payload_disposal"] = "uncertain"
                        errors.append(f"payload disposal: {type(error).__name__}")
                    try:
                        remove_owned_runner(repo, name, job["labels"][0], runner_id)
                        if pooled:
                            serial.verify_removed(runners_path, resource)
                        elif serial is not None and inventory(api, runners_path, "runners"):
                            raise RuntimeError("registration readback is not empty")
                        cleanup_steps["runner_registration_removal"] = "verified"
                    except Exception as error:
                        cleanup_steps["runner_registration_removal"] = "uncertain"
                        errors.append(f"runner cleanup: {type(error).__name__}")
                elapsed("cleanup")
                timing["total"] = round(time.monotonic() - started, 3)
                report["cleanup"] = "verified" if not errors else "uncertain"
                report["cleanup_errors"] = errors
                report["cleanup_outcome"] = {
                    "schema_version": 2,
                    "status": report["cleanup"],
                    "observed_at_unix": time.time(),
                    "steps": cleanup_steps,
                    "logs_and_evidence": (
                        "preserved" if cleanup_steps["guest_payload_disposal"] == "verified"
                        else "unverified"
                    ),
                    "bytes_reclaimed": None,
                }
                custody = (
                    {
                        "retention_custody_verified": True,
                        "image_retained_dependencies_v1": [],
                    }
                    if not errors else {}
                )
                state.update(
                    resource,
                    "destroyed" if not errors else "uncertain",
                    pilot_result=report,
                    **custody,
                )
                print(json.dumps(report), flush=True)
            wanted = "failure" if repo == CANARY and args.name == "failure-proof" else "success"
            if errors or "job" not in report or (smoke and (
                "error" in report or "exact_smoke_readback" not in report
            )):
                return 2
            return 0 if report["job"]["conclusion"] == wanted else 1
    finally:
        state.db.close()
        backend.helper = original_helper


def drain_host(args):
    """Serve the eight jobs of one authenticated Host push, one guest at a time."""
    route = Route(HOST, REPOS[HOST], HOST_WORKFLOW, args.workflow_blob)
    path = f"/repos/{HOST}/actions/runs/{args.run_id}"
    completed = set()
    deadline = time.monotonic() + 150 * 60
    wait_for_job = time.monotonic() + 90
    while time.monotonic() < deadline:
        execution = api("GET", path)
        if execution.get("status") == "completed":
            return 0 if execution.get("conclusion") == "success" and len(completed) == 8 else 1
        _, jobs = queued_jobs(api, route, args.run_id, actor_ids={OWNER})
        if not jobs:
            if time.monotonic() >= wait_for_job:
                raise TimeoutError("Host workflow did not make another job available")
            time.sleep(3)
            continue
        first = min(jobs, key=lambda job: (job["name"] != "validation / component", job["id"]))
        args.job_id = first["id"]
        if args.job_id in completed:
            raise RuntimeError("job reappeared after pilot reconciliation")
        if run(args) == 2:
            return 2
        completed.add(args.job_id)
        wait_for_job = time.monotonic() + 90
    raise TimeoutError("Host run exceeded its elapsed budget")


@lru_cache(maxsize=128)
def discovery_workflow_blob(read_api, path):
    workflow = read_api("GET", path)
    sha = workflow.get("sha") if isinstance(workflow, dict) else None
    if (
        not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{40}", sha)
        or workflow.get("type") != "file"
    ):
        raise RoutingError("workflow file identity unavailable during discovery")
    return sha


def discovery_api(method, path):
    # Revalidate discovery job lists with GitHub on every lookup. Admission
    # uses the original API and fetches full, unconditional responses.
    if method == "GET" and re.fullmatch(
        r"/repos/[^/]+/[^/]+/contents/\.github/workflows/[^/?]+\?ref=[0-9a-f]{40}",
        path,
    ):
        return {"type": "file", "sha": discovery_workflow_blob(api, path)}
    if method == "GET" and re.fullmatch(
        r"/repos/[^/]+/[^/]+/actions/runs/[0-9]+/attempts/[0-9]+/jobs\?per_page=100&page=[0-9]+",
        path,
    ):
        return queue_listing_api(method, path, field="jobs")
    if method == "GET" and re.fullmatch(r"/repos/[^/]+/[^/]+/actions/runs/[0-9]+", path):
        return discovery_run_api(method, path)
    return api(method, path)


_queue_listing_cache = OrderedDict()
_queue_listing_cache_lock = Lock()
_DISCOVERY_JOB_FIELDS = (
    "id", "name", "run_id", "run_attempt", "head_sha", "labels", "status",
    "runner_id", "runner_name",
)


def revalidate_discovery(method, path, project):
    with _queue_listing_cache_lock:
        entry = _queue_listing_cache.get(path)
    response, etag = api(method, path, include=True, etag=entry[0] if entry else None)
    if response is None:
        if entry is None:
            raise GitHubUnavailable("GitHub returned no queue listing")
        etag, projected = entry
    else:
        projected = project(response)
    with _queue_listing_cache_lock:
        if valid_etag(etag):
            _queue_listing_cache[path] = etag, projected
            _queue_listing_cache.move_to_end(path)
            if len(_queue_listing_cache) > 192:
                _queue_listing_cache.popitem(last=False)
        else:
            _queue_listing_cache.pop(path, None)
    return projected


def discovery_run_api(method, path):
    def project(run):
        fields = ("id", "workflow_id", "path", "event", "status", "head_sha", "head_branch", "run_attempt")
        row = {key: run.get(key) for key in fields}
        for key, keys in (
            ("actor", ("id",)),
            ("triggering_actor", ("id",)),
            ("repository", ("id", "full_name", "private")),
            ("head_repository", ("id", "full_name", "private")),
        ):
            item = run.get(key)
            row[key] = {field: item.get(field) for field in keys} if isinstance(item, dict) else None
        return row

    return revalidate_discovery(method, path, project)


def queue_listing_api(method, path, *, field="workflow_runs"):
    def project(response):
        rows = response.get(field) if isinstance(response, dict) else None
        if not isinstance(rows, list) or len(rows) > 100 or any(not isinstance(row, dict) for row in rows):
            raise RoutingError("GitHub returned an invalid queue listing")
        fields = _DISCOVERY_JOB_FIELDS if field == "jobs" else ("id", "event", "status")
        return {
            "total_count": response.get("total_count"),
            field: [{key: row.get(key) for key in fields} for row in rows],
        }

    return revalidate_discovery(method, path, project)


def next_queued_job(
    routes, cursor, exclude=(), *, light_only=False, active_single_runs=(), compact_only=False,
):
    """Poll one rotation, preserving FIFO order within each workflow."""
    # Leave capacity for terminal observations and runner removal.
    quota_reset_delay = github_rate_limit_delay(0, reserve=320)
    if quota_reset_delay:
        print(
            "GitHub queue discovery paused at the 320-request quota reserve. "
            f"Expected reset in {quota_reset_delay} seconds.",
            flush=True,
        )
        return None
    def candidate_for_route(index):
        route = routes[index]
        path = f"/repos/{route.repository}/actions/workflows/{route.workflow_id}/runs"
        run_ids = set()
        def runs_with_status(query):
            event, status = query
            return inventory(queue_listing_api, path, "workflow_runs", {"event": event, "status": status})

        try:
            # Join all readers before the scheduler can fork a guest worker.
            with ThreadPoolExecutor(max_workers=3) as readers:
                queries = ((event, status) for event in route.events
                           for status in ("pending", "queued", "in_progress"))
                for rows in readers.map(runs_with_status, queries):
                    run_ids.update(row["id"] for row in rows)
        except RoutingError as error:
            print(f"Using recent runs after incomplete workflow inventory for {route.repository}: {error}", flush=True)
            run_ids.clear()
        def candidate_for_run(run_id):
            try:
                # Admission rereads the exact attempt under the fleet lock.
                attempt, jobs = queued_jobs(
                    discovery_api, route, run_id, actor_ids={OWNER}, confirm_attempt=False,
                )
            except RoutingError:
                return None
            eligible = [
                job["id"] for job in jobs
                if (index, run_id, job["id"]) not in exclude
                and (
                    not light_only
                    or (mixed_slim_job if mixed_slots_enabled() else light_profile_job)(route, job, attempt.workflow_blob)
                )
                and (
                    not compact_only
                    or light_profile_job(route, job, attempt.workflow_blob)
                    or compact_profile_job(route.repository, job, attempt.workflow_blob)
                )
            ]
            return (index, run_id, min(eligible)) if eligible else None

        for scan_recent in (False, True):
            candidates = run_ids
            if scan_recent:
                # The status index sometimes omits runnable pushes, even
                # when it lists older runs with no eligible jobs left.
                try:
                    recent = queue_listing_api("GET", f"{path}?per_page=20")["workflow_runs"]
                except RoutingError as error:
                    print(f"Skipping invalid recent runs for {route.repository}: {error}", flush=True)
                    break
                candidates = {
                    row["id"] for row in recent
                    if type(row.get("id")) is int and row["id"] > 0
                    and row.get("event") in route.events
                    and row.get("status") in {"pending", "queued", "in_progress"}
                } - run_ids
            ordered = (run_id for run_id in sorted(candidates) if (index, run_id) not in active_single_runs)
            if not light_only:
                # Limit an opportunistic compact scan to the first few runs
                # in each listing. Normal discovery still scans the full queue.
                if compact_only:
                    ordered = islice(ordered, 3)
                for run_id in ordered:
                    if candidate := candidate_for_run(run_id):
                        return candidate
                continue
            # A light scan can cross many runs waiting for dependencies.
            # Resolve up to three in flight while considering answers in FIFO
            # order. Stop after the first batch with a usable candidate.
            batch = tuple(islice(ordered, 3))
            if batch:
                with ThreadPoolExecutor(max_workers=3) as readers:
                    while batch:
                        for candidate in readers.map(candidate_for_run, batch):
                            if candidate:
                                return candidate
                        batch = tuple(islice(ordered, 3))
        return None

    indexes = ((cursor + offset) % len(routes) for offset in range(len(routes)))
    if not light_only:
        for index in indexes:
            if candidate := candidate_for_route(index):
                return candidate
        return None

    mixed = mixed_slots_enabled()
    if mixed:
        slim_routes = {
            (f"newdarwindev/{repository}", blob)
            for (repository, blob), profiles in MIXED_JOB_PROFILES.items()
            if MIXED_SLIM_LIMIT in profiles
        }
        eligible_indexes = (
            index for index in indexes if any(
                (routes[index].repository, blob) in slim_routes
                for blob in (routes[index].workflow_blob, *routes[index].additional_workflow_blobs)
            )
        )
    else:
        eligible_indexes = (
            index for index in indexes if light_workflow(routes[index])
            or light_aggregate_workflow(routes[index], routes[index].workflow_blob)
        )
    # Check two repositories at once while keeping their round-robin order.
    # Join the readers before returning to the scheduler's fork boundary.
    with ThreadPoolExecutor(max_workers=2) as readers:
        while batch := tuple(islice(eligible_indexes, 2)):
            for candidate in readers.map(candidate_for_route, batch):
                if candidate:
                    return candidate
    return None


def load_routes(routes_path):
    routes = [Route(**row) for row in json.loads(routes_path.read_text())]
    workflows = {(route.repository_id, route.workflow_path) for route in routes}
    primary = [
        route.repository_id for route in routes
        if route.console_lane is None and route.host_lane is None and route.tether_lane is None and route.extra_direct_lane is None and not route.platform_ci
    ]
    if not routes or len(workflows) != len(routes) or len(set(primary)) != len(primary):
        raise ValueError("expected unique approved repository workflow routes")
    return routes


def light_slot_reserved(routes_path):
    """Read the slot assignment rather than inferring it from the job's route."""
    database = routes_path.parent / "fleet.sqlite"
    try:
        with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as connection:
            return connection.execute(
                "SELECT 1 FROM resources WHERE slot = 2 AND phase != 'destroyed' LIMIT 1"
            ).fetchone() is not None
    except sqlite3.OperationalError as error:
        raise RoutingError("fleet ledger unavailable for slot selection") from error


def last_direct_route(routes_path):
    """Resume round-robin ordering after the most recent reconciled guest."""
    database = routes_path.parent / "fleet.sqlite"
    try:
        with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as connection:
            row = connection.execute(
                "SELECT repository, json_extract(details, '$.workflow_id') FROM resources "
                "WHERE phase = 'destroyed' "
                "AND json_extract(details, '$.isolated_direct_pilot') = 1 "
                "ORDER BY updated DESC, id DESC LIMIT 1"
            ).fetchone()
    except sqlite3.OperationalError as error:
        raise RoutingError("fleet ledger unavailable for queue rotation") from error
    return (f"newdarwindev/{row[0]}", row[1]) if row else (None, None)


def run_worker(args):
    # The parent drains workers on shutdown. A direct SIGTERM still unwinds cleanup.
    def interrupted(*_):
        raise SystemExit(2)

    signal.signal(signal.SIGTERM, interrupted)

    def deferred(error, reason):
        print(json.dumps({
            "type": "runner_capacity_outcome",
            "schema_version": 1,
            "decision": "deferred",
            "reason": reason,
            "observed_at_unix": time.time(),
            "detail": str(error)[:400],
        }), flush=True)

    try:
        raise SystemExit(run(args))
    except GitHubRateLimited as error:
        print(str(error), flush=True)
        raise SystemExit(3) from error
    except PeerStarting as error:
        deferred(error, "peer_starting")
        raise SystemExit(PEER_STARTING) from error
    except NearMemoryLimit as error:
        deferred(error, "capacity_recheck")
        raise SystemExit(CAPACITY_RECHECK) from error
    except InsufficientMemory as error:
        deferred(error, "insufficient_memory")
        raise SystemExit(MEMORY_DEFERRED) from error
    except CapacityUnavailable as error:
        deferred(error, "capacity_unavailable")
        raise SystemExit(CAPACITY_DEFERRED) from error
    except (RoutingError, RunnerCleanupPending, GitHubUnavailable) as error:
        print(str(error), flush=True)
        raise SystemExit(2) from error


def run_parallel(routes_path, routes, first, stopping, *, verified_image=None, slim_fill=False):
    # Workers inherit the fleet lock, keeping other controllers excluded even
    # if the watcher dies. Each worker opens its own SQLite connection.
    if routes_path.parent != FLEET_STATE or FLEET_STATE.resolve(strict=True) != FLEET_STATE:
        raise RoutingError("parallel dispatch requires the canonical fleet state directory")
    light_enabled = light_slot_enabled()
    mixed = mixed_slots_enabled()
    capacity = 4 if mixed else 3 if third_ordinary_slot_enabled() or light_enabled else 2
    slim_fill_until = time.monotonic() + SLIM_FILL_SECONDS if mixed and slim_fill else 0
    batch = uuid4().hex
    process_context = get_context("fork")
    batch_stopping = process_context.Event()
    workers = {}
    light_workers = set()
    attempted = set()
    statuses = set()
    candidate = first
    general_index = first[0]
    # Give dedicated one-job workflows the first chance to fill the light
    # slot. Later polls resume rotation from the last light candidate.
    after_first = range(first[0] + 1, first[0] + 1 + len(routes))
    light_index = next(
        (index - 1 for index in after_first if light_workflow(routes[index % len(routes)])),
        first[0],
    )
    next_poll = 0
    light_fallback = False
    memory_alternative_tried = False
    deferred_memory_candidate = None
    with (FLEET_STATE / "manager.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            while candidate or workers:
                slot_freed = False
                for worker in tuple(workers):
                    if not worker.is_alive():
                        worker.join()
                        code = worker.exitcode
                        deferred = code in (
                            CAPACITY_DEFERRED, CAPACITY_RECHECK, MEMORY_DEFERRED, PEER_STARTING,
                        )
                        statuses.add(CAPACITY_DEFERRED if deferred else code)
                        finished = workers.pop(worker)
                        light_workers.discard(worker)
                        if deferred:
                            attempted.discard(finished)
                            if (
                                light_enabled and len(workers) == 1
                                and not light_workers and not light_workflow(routes[finished[0]])
                            ):
                                light_fallback = True
                            now = time.monotonic()
                            if (
                                code == MEMORY_DEFERRED and light_enabled
                                and not memory_alternative_tried
                                and (len(workers) == 2 or (len(workers) == 1 and light_workers))
                            ):
                                # A different workload can fit the same free slot.
                                # Try one alternative before returning to normal polling.
                                memory_alternative_tried = True
                                deferred_memory_candidate = finished
                                next_poll = 0
                            elif mixed and code in (MEMORY_DEFERRED, CAPACITY_RECHECK) and not memory_alternative_tried:
                                memory_alternative_tried = True
                                deferred_memory_candidate = finished
                                next_poll = 0
                            elif code == PEER_STARTING:
                                next_poll = now + PEER_STARTING_RECHECK_SECONDS
                            elif code == CAPACITY_RECHECK:
                                next_poll = now + CAPACITY_RECHECK_SECONDS
                            else:
                                next_poll = max(next_poll, now + VACANT_SLOT_POLL_SECONDS)
                        elif code in (0, 1):
                            slot_freed = True
                if slot_freed:
                    next_poll = 0
                    memory_alternative_tried = False
                    deferred_memory_candidate = None
                if stopping.is_set() or 3 in statuses:
                    batch_stopping.set()
                    break
                if candidate:
                    index, run_id, job_id = candidate
                    args = argparse.Namespace(
                        lane="direct", route=routes[index], run_id=run_id, job_id=job_id,
                        name=None, routes_path=routes_path, batch=batch, batch_stopping=batch_stopping,
                        verified_image=verified_image,
                    )
                    worker = process_context.Process(target=run_worker, args=(args,))
                    worker.start()
                    workers[worker] = candidate
                    if light_workflow(routes[index]):
                        light_workers.add(worker)
                    if len(workers) == capacity:
                        slim_fill_until = 0
                    if (capacity == 3 and len(workers) == 2) or mixed:
                        next_poll = 0
                    attempted.add(candidate)
                    candidate = None
                elif workers and len(workers) < capacity and (
                    light_fallback or time.monotonic() >= next_poll
                ):
                    filling_slim = mixed and time.monotonic() < slim_fill_until
                    light_only = (
                        mixed and (filling_slim or len(workers) == 3 or deferred_memory_candidate is not None)
                    ) or (len(workers) == 1 and light_fallback)
                    if light_enabled and len(workers) == 2:
                        possible_light_worker = light_workers or any(
                            light_aggregate_workflow(routes[index], routes[index].workflow_blob)
                            for index, _, _ in workers.values()
                        )
                        light_only = not possible_light_worker or not light_slot_reserved(routes_path)
                    light_fallback = False
                    cursor = light_index if light_only else general_index
                    queue_options = {"light_only": True} if light_only else {}
                    if light_workers:
                        # Lab and Next have only one job per run attempt. A
                        # rerun can be discovered after this worker releases it.
                        queue_options["active_single_runs"] = {
                            workers[worker][:2] for worker in light_workers
                        }
                    excluded = attempted
                    if deferred_memory_candidate is not None:
                        excluded = attempted | {deferred_memory_candidate}
                        if not light_only and enabled_flag(COMPACT_PROFILE_FLAG):
                            queue_options["compact_only"] = True
                        deferred_memory_candidate = None
                    candidate = next_queued_job(
                        routes, (cursor + 1) % len(routes), exclude=excluded, **queue_options,
                    )
                    if candidate is None and mixed and light_only:
                        # If no slim job is ready, let admission check other profiles.
                        slim_fill_until = 0
                        light_only = False
                        candidate = next_queued_job(
                            routes, (general_index + 1) % len(routes), exclude=excluded,
                        )
                    if candidate:
                        if light_only:
                            light_index = candidate[0]
                        else:
                            general_index = candidate[0]
                    next_poll = time.monotonic() + VACANT_SLOT_POLL_SECONDS
                    if candidate:
                        continue
                stopping.wait(1)
        finally:
            # A poll failure or shutdown lets running jobs finish and prevents
            # a worker still waiting for admission from booting a guest.
            batch_stopping.set()
            for worker in workers:
                worker.join()
                statuses.add(worker.exitcode)
        route = routes[general_index]
        return statuses, (route.repository, route.workflow_id)


def github_rate_limit_delay(fallback, *, reserve=0):
    """Wait through a known primary quota reset, with backoff as a fallback."""
    if POOL_BUDGET is not None:
        return POOL_BUDGET.delay(reserve) or fallback
    try:
        response = api("GET", "/rate_limit")
    except (GitHubRateLimited, GitHubUnavailable, GitHubRejected):
        return fallback
    resources = response.get("resources") if isinstance(response, dict) else None
    core = resources.get("core") if isinstance(resources, dict) else None
    remaining = core.get("remaining") if isinstance(core, dict) else None
    if type(remaining) is int and 0 <= remaining <= reserve:
        reset = core.get("reset")
        if type(reset) is int:
            delay = reset - int(time.time()) + 5
            if 0 < delay <= 3605:
                return delay
    return fallback


def watch(routes_path, stopping, *, reuse_boot_digest=False):
    """Dispatch exact jobs from approved workflows into eligible slots."""
    previous_repository, previous_workflow = None, None
    needs_cursor = True
    rate_limit_delay = 300
    verified_image = None
    next_slim_fill = 0
    preparation_deferral = PreparationDeferral()
    while not stopping.is_set():
        try:
            pending_repositories = run(argparse.Namespace(
                lane="cleanup", preparation_deferral=preparation_deferral,
            ))
            routes = [
                route for route in load_routes(routes_path)
                if route.repository not in pending_repositories
            ]
            if needs_cursor:
                previous_repository, previous_workflow = last_direct_route(routes_path)
                needs_cursor = False
            cursor = next(
                ((index + 1) % len(routes) for index, route in enumerate(routes)
                 if route.repository == previous_repository
                 and (previous_workflow is None or route.workflow_id == previous_workflow)),
                0,
            )
            slim_fill = False
            candidate = None
            if mixed_slots_enabled() and time.monotonic() >= next_slim_fill:
                try:
                    has_headroom = slim_fill_has_headroom(available_memory())
                except (OSError, ValueError, StopIteration):
                    has_headroom = False
                if has_headroom:
                    candidate = next_queued_job(routes, cursor, light_only=True)
                    slim_fill = candidate is not None
                    if slim_fill:
                        next_slim_fill = time.monotonic() + SLIM_FILL_COOLDOWN_SECONDS
            if candidate is None:
                candidate = next_queued_job(routes, cursor)
            if stopping.is_set():
                break
            if candidate is None:
                rate_limit_delay = 300
                stopping.wait(60)
                continue
            if reuse_boot_digest and light_slot_enabled() and enabled_flag(COMPACT_PROFILE_FLAG):
                from runner_fleet.backend import VerifiedBootImage

                if verified_image is not None:
                    try:
                        verified_image.check(IMAGE)
                    except (OSError, ValueError):
                        verified_image = None
                if verified_image is None:
                    started = time.monotonic()
                    try:
                        verified_image = VerifiedBootImage.verify(IMAGE, IMAGE_SHA)
                    except (OSError, ValueError) as error:
                        raise RoutingError(f"Sealed boot image verification failed: {error}") from error
                    print(f"Verified sealed boot image in {time.monotonic() - started:.3f} seconds", flush=True)
            else:
                verified_image = None
            statuses, (previous_repository, previous_workflow) = run_parallel(
                routes_path, routes, candidate, stopping, verified_image=verified_image,
                **({"slim_fill": True} if slim_fill else {}),
            )
            if 3 in statuses:
                raise GitHubRateLimited("GitHub rate-limited a parallel worker")
            # A completed job freed capacity. Retry a deferred admission
            # immediately unless the batch also encountered a dispatch error.
            if statuses & {0, 1}:
                statuses.discard(CAPACITY_DEFERRED)
            status = 2 if statuses - {0, 1} else 0
        except GitHubRateLimited as error:
            delay = github_rate_limit_delay(rate_limit_delay)
            print(f"{error}. Retrying in {delay} seconds.", flush=True)
            stopping.wait(delay)
            rate_limit_delay = min(rate_limit_delay * 2, 3600)
            continue
        except PreparationAdmissionHeld:
            stopping.wait(60)
            continue
        except (BlockingIOError, CapacityUnavailable, RoutingError,
                RunnerCleanupPending, GitHubUnavailable) as error:
            print(str(error), flush=True)
            stopping.wait(60)
            continue
        rate_limit_delay = 300
        if status == 2:
            stopping.wait(60)
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("lane", choices=("canary", "host", "watch", "smoke"))
    parser.add_argument("run_id", type=int, nargs="?")
    parser.add_argument("job_id", type=int, nargs="?")
    parser.add_argument("--name", choices=("proof", "failure-proof"), default="proof")
    parser.add_argument("--workflow-blob")
    parser.add_argument("--routes", type=Path)
    parser.add_argument("--admission", type=Path)
    args = parser.parse_args()
    if args.lane == "smoke":
        if not args.admission or args.routes or args.workflow_blob or args.run_id or args.job_id:
            parser.error("smoke requires only an exact admission contract")
        args.smoke = Smoke(**json.loads(args.admission.read_text()))
        args.route = args.smoke.route
        args.run_id, args.job_id = args.smoke.run_id, args.smoke.job_id
    elif args.admission:
        parser.error("admission contracts are only valid for smoke")
    if args.lane == "watch":
        if not args.routes:
            parser.error("watch requires an approved route file")
    elif args.run_id is None:
        parser.error("the pilot requires an exact run ID")
    if args.job_id is None and args.lane == "canary":
        parser.error("the canary requires an exact job ID")
    if args.lane == "host" and not args.workflow_blob:
        parser.error("the Host pilot requires the approved workflow blob")

    def interrupted(*_):
        # Exit through the cleanup blocks even if SIGTERM arrives during I/O.
        raise SystemExit(0)

    if args.lane == "watch":
        stopping = Event()
        signal.signal(signal.SIGTERM, lambda *_: stopping.set())
        return watch(args.routes, stopping, reuse_boot_digest=True)
    signal.signal(signal.SIGTERM, interrupted)
    return drain_host(args) if args.job_id is None else run(args)


if __name__ == "__main__":
    sys.exit(main())
