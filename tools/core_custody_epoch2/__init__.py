"""Additive epoch-2 support. Never replace the previously installed v1 package."""
from importlib import import_module
from pathlib import Path
import sys

V1 = Path("/opt/runspindle-fleet/tools/runner_fleet")
for mod in ("image_maintenance","ordinary_generation","stage_image"):
    if __name__ == "core_custody_epoch2":
        impl = import_module("runner_fleet." + mod)
        if Path(impl.__file__) != V1 / (mod + ".py"):
            raise ImportError("epoch 2 tried to use an untrusted v1 dependency")
    else:
        # Repository tests only; the production package has a fixed name,
        # fixed path and imports the installed measured v1 modules above.
        impl = import_module("tools.runner_fleet." + mod)
    sys.modules[__name__+"."+mod] = impl
