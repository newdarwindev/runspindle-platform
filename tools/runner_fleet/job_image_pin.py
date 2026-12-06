"""Bind a reviewed Platform partition to its sealed image before boot."""
import re

MANIFEST_TO_PIN = {
    "sha256": "sha256",
    "source_sha": "source_sha",
    "controller_sha256": "controller_sha256",
    "recipe_sha256": "recipe_sha256",
    "tool_closure_sha256": "tool_closure_sha256",
}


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
