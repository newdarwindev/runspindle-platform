"""Conservative Strix guest sizes and admission with unrelated workloads intact."""

from pathlib import Path
from typing import Any

# GiB. The full profile remains the fallback for an unfamiliar job.
PROFILES = {"light": (2560, 3), "medium": (4096, 5), "full": (6144, 7)}


def startup_required_gib(host_reserve_gib: int) -> int:
    """Admit a full guest or two light guests; later jobs use live headroom."""
    return host_reserve_gib + max(2 * PROFILES["light"][1], PROFILES["full"][1])


def profile(job: dict[str, Any]) -> str:
    repo, name = job.get("repository"), job.get("name")
    if name == "strix-linux-x64" and repo in {
        "runspindle",
        "runspindle-tether",
        "runspindle-console",
    }:
        return "medium"
    if not isinstance(name, str) or not name.startswith("validation / "):
        return "full"
    task = name.removeprefix("validation / ")
    if repo == "runspindle-core" and (
        task == "rust" or task.startswith(("auth_", "mutation_"))
    ):
        return "full"
    if (repo, task) in {
        ("runspindle", "rust"),
        ("runspindle-platform", "component"),
        ("runspindle-host", "rust"),
    } or (repo == "runspindle-host" and task.startswith("mutation_")):
        return "medium"
    if repo in {
        "runspindle",
        "runspindle-core",
        "runspindle-host",
        "runspindle-browser",
        "runspindle-tether",
        "runspindle-refinery",
        "runspindle-console",
        "runspindle-platform",
    } and (
        task in {"quality", "component", "aggregate", "rust"}
        or task.startswith("mutation_")
    ):
        return "light"
    return "full"


def available_gib(path: Path = Path("/proc/meminfo")) -> float:
    for line in path.read_text().splitlines():
        if line.startswith("MemAvailable:"):
            return int(line.split()[1]) / 1024**2
    raise RuntimeError("MemAvailable missing")


def required_gib(
    candidate: str,
    active: list[dict[str, Any]],
    observed: dict[int, dict[str, Any]],
    host_reserve_gib: int,
) -> float:
    """MemAvailable already excludes resident pages; hold unused guest headroom."""
    required: float = host_reserve_gib + PROFILES[candidate][1]
    for resource in active:
        name = resource.get("details", {}).get("memory_profile", "full")
        cap = PROFILES.get(name, PROFILES["full"])[1]
        fields = observed.get(resource["slot"], {})
        try:
            current = int(fields["MemoryCurrent"]) / 1024**3
            if current < 0:
                raise ValueError
        except (KeyError, TypeError, ValueError):
            current = 0
        required += max(0, cap - current)
    return required
