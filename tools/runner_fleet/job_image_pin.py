"""Bind a reviewed Platform partition to its sealed image before boot."""
import re

MANIFEST_TO_PIN = {
    "sha256": "sha256",
    "source_sha": "source_sha",
    "controller_sha256": "controller_sha256",
    "recipe_sha256": "recipe_sha256",
    "tool_closure_sha256": "tool_closure_sha256",
    "quality_closure_sha256": "quality_closure_sha256",
    "rust_closure_sha256": "rust_closure_sha256",
    "builder_archive_sha256": "builder_archive_sha256",
}
ROOT_MANIFEST_TO_PIN = MANIFEST_TO_PIN

ROOT_PARTITIONS = frozenset(
    {
        "quality",
        "component",
        "rust",
        "mutation_1",
        "mutation_2",
        "mutation_3",
        "mutation_4",
    }
)
ROOT_JOB_NAMES = frozenset(
    {f"validation / {name}" for name in ROOT_PARTITIONS}
    | {"validation / strix-linux-x64"}
)
ROOT_IMAGE_PINS = frozenset(
    {
        "sha256",
        "controller_sha256",
        "recipe_sha256",
        "tool_closure_sha256",
        "quality_closure_sha256",
        "rust_closure_sha256",
        "builder_archive_sha256",
        "source_sha",
    }
)


def verify_platform_job_image(policy, job_name, manifest, image_sha):
    """Require exact partition contract plus equality of all immutable pins.

    The caller must already have authenticated and admitted the workflow and
    resolved the policy at the exact job head. This grants no runner access.
    """
    if not isinstance(job_name, str) or not job_name.startswith("validation / "):
        raise ValueError("unsupported Platform validation job")
    partition = job_name.removeprefix("validation / ")
    try:
        contract = (policy["aggregate_contract"] if partition == "strix-linux-x64"
                    else policy["contracts"][partition])
        row = policy["images"][contract["image"]]
        pins = row["pins"]
        if (contract["qualification"] != "pinned" or contract["platform"] != "linux/amd64"
                or row["platform"] != "linux/amd64"):
            raise ValueError("Platform job does not have a pinned Linux x64 contract")
        different = []
        for manifest_key, pin_key in MANIFEST_TO_PIN.items():
            expected = pins[pin_key]
            actual = manifest.get(manifest_key)
            pattern = r"[a-f0-9]{40}" if pin_key == "source_sha" else r"[a-f0-9]{64}"
            if not isinstance(expected, str) or not re.fullmatch(pattern, expected):
                raise ValueError("invalid Platform image pin: " + pin_key)
            if actual != expected:
                different.append(manifest_key)
        if image_sha != manifest.get("sha256"):
            different.append("selected_image_sha256")
        if different:
            raise ValueError("Platform pre-boot image binding differs: " + ", ".join(different))
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError("incomplete Platform validation image contract") from exc


def verify_root_job_image(policy, job_name, expected_pins, manifest, image_sha):
    """Require Root's exact validation policy to select this sealed image."""
    if job_name not in ROOT_JOB_NAMES:
        raise ValueError("unsupported Root validation job")
    if (
        not isinstance(policy, dict)
        or set(policy) != {"schema_version", "image", "partitions"}
        or type(policy.get("schema_version")) is not int
        or policy.get("schema_version") != 1
        or not isinstance(policy.get("partitions"), dict)
        or set(policy["partitions"]) != ROOT_PARTITIONS
        or any(
            not isinstance(value, list)
            or any(not isinstance(item, str) for item in value)
            for value in policy["partitions"].values()
        )
    ):
        raise ValueError("invalid Root validation image policy")
    if not isinstance(expected_pins, dict) or set(expected_pins) != ROOT_IMAGE_PINS:
        raise ValueError("incomplete selected validation image pins")
    pins = policy.get("image")
    if not isinstance(pins, dict) or set(pins) != ROOT_IMAGE_PINS:
        raise ValueError("incomplete Root validation image pins")
    for key, value in pins.items():
        pattern = r"[a-f0-9]{40}" if key == "source_sha" else r"[a-f0-9]{64}"
        if not isinstance(value, str) or not re.fullmatch(pattern, value):
            raise ValueError("invalid Root validation image pin: " + key)
    if pins != expected_pins:
        raise ValueError("Root validation image policy differs from selected image")
    for key in ROOT_MANIFEST_TO_PIN:
        if manifest.get(key) != pins[key]:
            raise ValueError(
                "selected image manifest differs from Root validation policy: " + key
            )
    if image_sha != pins["sha256"] or manifest.get("sha256") != image_sha:
        raise ValueError("selected image digest differs from Root validation policy")


def normalize_validation_image_pins(policy, job_name):
    """Extract one exact eight-pin Linux x64 image contract from a job-head policy."""
    if not isinstance(job_name, str) or job_name not in ROOT_JOB_NAMES:
        raise ValueError("unsupported ordinary image validation job")
    if isinstance(policy, dict) and set(policy) == {"schema_version", "image", "partitions"}:
        verify_root_job_image_shape(policy, job_name)
        pins = policy["image"]
    elif isinstance(policy, dict):
        try:
            partition = job_name.removeprefix("validation / ")
            contract = (
                policy["aggregate_contract"]
                if partition == "strix-linux-x64"
                else policy["contracts"][partition]
            )
            image_row = policy["images"][contract["image"]]
            if (
                contract.get("qualification") != "pinned"
                or contract.get("platform") != "linux/amd64"
                or image_row.get("platform") != "linux/amd64"
            ):
                raise ValueError("ordinary image contract is not pinned Linux x64")
            pins = image_row["pins"]
        except (KeyError, TypeError, AttributeError) as error:
            raise ValueError("incomplete ordinary image validation policy") from error
    else:
        raise ValueError("invalid ordinary image validation policy")
    if not isinstance(pins, dict) or set(pins) != ROOT_IMAGE_PINS:
        raise ValueError("ordinary image policy must contain exactly eight pins")
    for key, value in pins.items():
        pattern = r"[a-f0-9]{40}" if key == "source_sha" else r"[a-f0-9]{64}"
        if not isinstance(value, str) or not re.fullmatch(pattern, value):
            raise ValueError("invalid ordinary image pin: " + key)
    return dict(pins)


def verify_root_job_image_shape(policy, job_name):
    """Validate Root schema and partition inventories before normalizing pins."""
    if job_name not in ROOT_JOB_NAMES:
        raise ValueError("unsupported ordinary image validation job")
    if (
        type(policy.get("schema_version")) is not int
        or policy.get("schema_version") != 1
        or not isinstance(policy.get("partitions"), dict)
        or set(policy["partitions"]) != ROOT_PARTITIONS
        or any(
            not isinstance(value, list)
            or any(not isinstance(item, str) for item in value)
            for value in policy["partitions"].values()
        )
    ):
        raise ValueError("invalid Root validation image policy")


def verify_shared_validation_image(policy, job_name, manifest, image_sha):
    pins = normalize_validation_image_pins(policy, job_name)
    different = [
        manifest_key
        for manifest_key, pin_key in MANIFEST_TO_PIN.items()
        if manifest.get(manifest_key) != pins[pin_key]
    ]
    if image_sha != pins["sha256"] or manifest.get("sha256") != image_sha:
        different.append("selected_image_sha256")
    if different:
        raise ValueError("ordinary validation image pins differ: " + ", ".join(different))
    return pins
