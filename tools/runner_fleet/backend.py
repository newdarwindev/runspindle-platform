"""Disposable QEMU lifecycle. All external mutations follow a durable reservation."""

import base64
import hashlib
import json
import os
import re
import resource as process_resource
import shlex
import socket
import stat
import subprocess
import tempfile
import time
import uuid
from contextlib import ExitStack
from pathlib import Path
from typing import Any, Callable, cast

from .image_maintenance import ImageMaintenance
from .retention import (
    capture_bytes,
    capture_file,
    file_digest,
    snapshot_guest_disk,
    sync_directory,
)

ROOT = Path("/var/lib/runspindle-fleet")
HELPER = "/opt/runspindle-fleet/tools/runner_fleet/host_helper.py"
GUEST_DISK_GIB = 24
OFFLINE_WHEELS = {
    "runspindle-browser": (
        "browser-profile-wheels.rHUFxUbY",
        "157cd92e4b14e91e7fc36fb16ed97a93598f385f7df06e2bbc850e95de2d7cac",
        "browser-profile",
    ),
    "runspindle-tether": (
        "tether-visual-cp312-linux-x64-v1",
        "11ec4d2ecfa4c17ef0ab504940b45756916b9a8c1f6d279a1e6af35c229cf3a4",
        "tether-visual",
    ),
}
TETHER_UPSTREAM_WHEELS = Path("/srv/builds/runspindle-quality/tether-upstream-wheels")
TETHER_UPSTREAM_SUMS = (
    "9a290a4b53d612536795e7167fe9ee5988f641159982d57a1e25c9445dc04396"
)
TETHER_NODE_SHA256 = "ec040b616152ddaecc4d8324639e2097b320078aafbe3ed08bb90f92d09dda23"
CONSOLE_UI_SHA256 = "d208a9d34bebc3460dd9d18a2405d3a7a1b2e7dac4cadb5eb093db8c958e3494"


def _image_stamp(info: os.stat_result) -> tuple[int, ...]:
    return (
        info.st_dev,
        info.st_ino,
        info.st_mode,
        info.st_uid,
        info.st_gid,
        info.st_nlink,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )


def execute(
    argv: list[str],
    *,
    timeout: float = 60,
    input: str | None = None,
    check: bool = True,
    output_limit: int | None = None,
    retained_output_directory: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    if retained_output_directory is not None and output_limit is None:
        raise ValueError("Raw nonsecret output retention requires an explicit bound")
    if output_limit is None:
        result = subprocess.run(
            argv, input=input, text=True, capture_output=True, timeout=timeout
        )
    else:
        # Guest-controlled stdout must not become unbounded host memory/disk.
        # RLIMIT_FSIZE applies to the host SSH process, never guest workloads.
        with ExitStack() as stack:
            generation = None
            if retained_output_directory is None:
                stdout = stack.enter_context(tempfile.TemporaryFile())
                stderr = stack.enter_context(tempfile.TemporaryFile())
            else:
                generation = (
                    retained_output_directory / f"preparation-output-{uuid.uuid4().hex}"
                )
                generation.mkdir(mode=0o700)
                stdout = stack.enter_context(
                    os.fdopen(
                        os.open(
                            generation / "stdout.log",
                            os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                            0o600,
                        ),
                        "w+b",
                    )
                )
                stderr = stack.enter_context(
                    os.fdopen(
                        os.open(
                            generation / "stderr.log",
                            os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                            0o600,
                        ),
                        "w+b",
                    )
                )

            def bounded_files() -> None:
                process_resource.setrlimit(
                    process_resource.RLIMIT_FSIZE, (output_limit, output_limit)
                )

            completed = None
            error_kind = None
            try:
                completed = subprocess.run(
                    argv,
                    input=input,
                    text=True,
                    stdout=stdout,
                    stderr=stderr,
                    timeout=timeout,
                    preexec_fn=bounded_files,
                )
                if (
                    max(
                        os.fstat(stdout.fileno()).st_size,
                        os.fstat(stderr.fileno()).st_size,
                    )
                    >= output_limit
                ):
                    raise RuntimeError("Guest diagnostic output limit exceeded")
                stdout.seek(0)
                stderr.seek(0)
                result = subprocess.CompletedProcess(
                    argv,
                    completed.returncode,
                    stdout.read(output_limit).decode("utf-8", errors="replace"),
                    stderr.read(output_limit).decode("utf-8", errors="replace"),
                )
            except BaseException as error:
                error_kind = type(error).__name__
                raise
            finally:
                if generation is not None:
                    for stream in (stdout, stderr):
                        stream.flush()
                        os.fsync(stream.fileno())
                    capture_bytes(
                        generation,
                        "receipt.json",
                        json.dumps(
                            {
                                "scope": "raw nonsecret preparation output; no stdin or argv captured",
                                "exception": error_kind,
                                "returncode": completed.returncode
                                if completed is not None
                                else None,
                                "output_limit": output_limit,
                                "stdout_bytes": os.fstat(stdout.fileno()).st_size,
                                "stderr_bytes": os.fstat(stderr.fileno()).st_size,
                                "stdout_sha256": file_digest(generation / "stdout.log"),
                                "stderr_sha256": file_digest(generation / "stderr.log"),
                                "complete_within_bound": error_kind is None,
                            },
                            sort_keys=True,
                        ).encode(),
                    )
    if check and result.returncode:
        # Never embed input (registration token) or argv in an exception.
        raise RuntimeError(
            f"{Path(argv[0]).name} failed ({result.returncode}): {result.stderr[-2000:]}"
        )
    return result


def helper(
    command: str,
    slot: int | None = None,
    identity: str | None = None,
    profile: str | None = None,
) -> Any:
    argv = ["sudo", "-n", "python3", HELPER, command]
    if slot is not None:
        argv.append(str(slot))
    if identity is not None:
        argv.append(identity)
    if profile is not None:
        argv.append(profile)
    return json.loads(execute(argv).stdout)


def digest(path: str | os.PathLike[str]) -> str:
    value = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(4 * 1024 * 1024), b""):
            value.update(chunk)
    return value.hexdigest()


def frozen_preparation_text(source: Path, revision: str, relative: str) -> str:
    if (
        not re.fullmatch(r"[0-9a-f]{40}", revision)
        or Path(relative).is_absolute()
        or ".." in Path(relative).parts
    ):
        raise RuntimeError("Exact committed preparation source required")
    return subprocess.check_output(
        ["git", "-C", str(source), "show", f"{revision}:{relative}"], text=True
    )


def image_binding(
    image: str | os.PathLike[str],
    manifest_path: str | os.PathLike[str],
    image_sha: str,
    *,
    candidate: bool,
) -> dict[str, str]:
    manifest = json.loads(Path(manifest_path).read_text())
    if candidate and str(image) != manifest.get("candidate_path"):
        raise RuntimeError("Candidate image path differs from recorded manifest")
    if manifest.get("sha256") != image_sha:
        raise RuntimeError("Image digest differs from recorded manifest")
    values = {}
    for field in ("controller_sha256", "recipe_sha256", "tool_closure_sha256"):
        value = manifest.get(field)
        if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
            raise RuntimeError("Missing exact image binding: " + field)
        values[field] = value
    source = manifest.get("source_sha")
    if not isinstance(source, str) or not re.fullmatch(r"[0-9a-f]{40}", source):
        raise RuntimeError("Missing exact image source revision")
    values["image_source_sha"] = source
    return values


class Backend:
    def __init__(
        self,
        state: Any,
        image: str | os.PathLike[str] | None = None,
        *,
        preparation_source_sha: str | None = None,
        discard_ci_guest_disk: bool = False,
    ) -> None:
        self.state = state
        self.image = Path(image or ROOT / "images/qualified.qcow2")
        self.preparation_source_sha = preparation_source_sha
        self.discard_ci_guest_disk = discard_ci_guest_disk

    def expected_image_reference(self) -> dict[str, str]:
        qualified = ROOT / "images/qualified.qcow2"
        manifest_path = (
            ROOT / "images/qualified.json"
            if self.image == qualified
            else self.state.directory / "candidate.json"
        )
        try:
            manifest = json.loads(manifest_path.read_text())
            image_sha = manifest["sha256"]
        except (OSError, ValueError, KeyError, TypeError) as error:
            raise RuntimeError(
                "Durable image reference manifest unavailable"
            ) from error
        if (
            not isinstance(image_sha, str)
            or not re.fullmatch(r"[0-9a-f]{64}", image_sha)
            or (
                self.image != qualified
                and manifest.get("candidate_path") != str(self.image)
            )
        ):
            raise RuntimeError("Durable image reference manifest differs")
        return {"image_path": str(self.image), "image_sha256": image_sha}

    def directory(self, resource: dict[str, Any]) -> Path:
        path = self.state.directory / "resources" / resource["id"]
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        return cast(Path, path)

    def slot(self, resource: dict[str, Any]) -> Path:
        return ROOT / "slots" / str(resource["slot"])

    def ssh(
        self,
        resource: dict[str, Any],
        script: str,
        timeout: float = 30,
        check: bool = True,
        *,
        retain_nonsecret_output: bool = False,
    ) -> subprocess.CompletedProcess[str]:
        # Raw retention is opt-in only for known nonsecret preparation scripts.
        # Registration keeps its separate redacted capture; stdin is never logged.
        directory = self.directory(resource)
        return execute(
            [
                "ssh",
                "-F",
                "/dev/null",
                "-i",
                str(directory / "key"),
                "-o",
                "IdentitiesOnly=yes",
                "-o",
                "BatchMode=yes",
                "-o",
                "StrictHostKeyChecking=accept-new",
                "-o",
                "UserKnownHostsFile=" + str(directory / "known_hosts"),
                "-o",
                "ConnectTimeout=3",
                "-o",
                "ForwardAgent=no",
                "-o",
                "ClearAllForwardings=yes",
                f"runner@10.231.{resource['slot']}.2",
                "bash",
                "-s",
            ],
            input=script,
            timeout=timeout,
            check=check,
            output_limit=32 * 1024**2,
            retained_output_directory=directory if retain_nonsecret_output else None,
        )

    def copy_prepared(
        self, resource: dict[str, Any], source: str | os.PathLike[str], relative: str
    ) -> None:
        """Transfer one preverified archive through the guest's existing SSH identity."""
        if not re.fullmatch(r"[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*", relative):
            raise ValueError("unsafe preparation destination")
        source = Path(source)
        if not source.is_file() or source.is_symlink():
            raise ValueError("missing preparation archive")
        directory = self.directory(resource)
        target = "/home/runner/preparation/" + relative
        parent = target.rsplit("/", 1)[0]
        self.ssh(resource, "mkdir -p " + shlex.quote(parent), timeout=15)
        result = execute(
            [
                "scp",
                "-F",
                "/dev/null",
                "-i",
                str(directory / "key"),
                "-o",
                "IdentitiesOnly=yes",
                "-o",
                "BatchMode=yes",
                "-o",
                "StrictHostKeyChecking=yes",
                "-o",
                "UserKnownHostsFile=" + str(directory / "known_hosts"),
                "-o",
                "ConnectTimeout=3",
                "-o",
                "ClearAllForwardings=yes",
                str(source),
                f"runner@10.231.{resource['slot']}.2:{target}",
            ],
            timeout=600,
            check=False,
        )
        if result.returncode:
            raise RuntimeError("verified preparation transfer failed")

    def _stage_archive(
        self, resource: dict[str, Any], source: Path, expected: str, target: str
    ) -> None:
        if source.is_symlink() or not source.is_file() or digest(source) != expected:
            raise RuntimeError("Pinned offline archive missing or changed")
        self.copy_prepared(resource, source, target)

    def _stage_wheelhouse(
        self,
        resource: dict[str, Any],
        wheelhouse: Path,
        expected_sums: str,
        destination: str,
    ) -> None:
        manifest = wheelhouse / "SHA256SUMS"
        if wheelhouse.is_symlink() or manifest.is_symlink() or not manifest.is_file():
            raise RuntimeError("Pinned offline wheel manifest missing")
        data = manifest.read_bytes()
        if hashlib.sha256(data).hexdigest() != expected_sums:
            raise RuntimeError("Pinned offline wheel manifest changed")
        wheels = []
        names = set()
        for line in data.decode("ascii").splitlines():
            sha, name = line.split("  ", 1)
            if (
                not re.fullmatch(r"[a-z0-9_.-]+\.whl", name)
                or name in names
                or not re.fullmatch(r"[0-9a-f]{64}", sha)
            ):
                raise RuntimeError("Invalid offline wheel inventory")
            names.add(name)
            wheel = wheelhouse / name
            if wheel.is_symlink() or not wheel.is_file() or digest(wheel) != sha:
                raise RuntimeError("Pinned offline wheel missing or changed")
            wheels.append(wheel)
        if not wheels:
            raise RuntimeError("Empty offline wheel inventory")
        for wheel in wheels:
            self.copy_prepared(resource, wheel, f"{destination}/wheels/{wheel.name}")

    def stage_repository_inputs(self, resource: dict[str, Any]) -> None:
        """Stage locked job inputs before repository-wide runner registration."""
        repo = resource["repository"]
        if repo in OFFLINE_WHEELS:
            name, sums, destination = OFFLINE_WHEELS[repo]
            self._stage_wheelhouse(
                resource, self.state.directory / name, sums, destination
            )
        if repo == "runspindle-tether":
            self._stage_wheelhouse(
                resource,
                TETHER_UPSTREAM_WHEELS,
                TETHER_UPSTREAM_SUMS,
                "tether-upstream",
            )
            self._stage_archive(
                resource,
                self.state.directory / "downloads/quality-node-modules.tar.gz",
                TETHER_NODE_SHA256,
                "quality-node-modules.tar.gz",
            )
        elif repo == "runspindle-console":
            self._stage_archive(
                resource,
                self.state.directory / "console-ui-cache-d208a9d3.tar.gz",
                CONSOLE_UI_SHA256,
                "console-ui-cache.tar.gz",
            )

    def create(self, resource, prepare=False):
        if prepare and (
            not isinstance(self.preparation_source_sha, str)
            or not re.fullmatch(r"[0-9a-f]{40}", self.preparation_source_sha)
        ):
            raise RuntimeError(
                "Preparation requires frozen source revision before effects"
            )
        directory = self.directory(resource)
        slot = self.slot(resource)
        reference = resource.get("details", {}).get("image_reference_v1")
        if (
            not isinstance(reference, dict)
            or reference.get("version") != 1
            or reference.get("path") != str(self.image)
        ):
            raise RuntimeError("Guest reservation lacks durable image custody")
        reference_info = self.image.lstat()
        if list(_image_stamp(reference_info)) != reference.get("identity"):
            raise RuntimeError("Reserved image identity changed before guest creation")
        image_sha = digest(self.image)
        if reference.get("sha256") != image_sha:
            raise RuntimeError("Reserved image bytes differ before guest creation")
        instance = {
            "resource": resource["id"],
            "slot": resource["slot"],
            "image_sha256": image_sha,
        }
        if prepare:
            instance["preparation"] = True
        if not prepare:
            if (
                self.image.is_symlink()
                or self.image.stat().st_uid != 0
                or self.image.stat().st_mode & 0o222
            ):
                raise RuntimeError("Unsealed guest image refused")
            qualified = ROOT / "images/qualified.qcow2"
            path = (
                ROOT / "images/qualified.json"
                if self.image == qualified
                else self.state.directory / "candidate.json"
            )
            instance.update(
                image_binding(
                    self.image, path, image_sha, candidate=self.image != qualified
                )
            )
        self.state.update(
            resource,
            "starting",
            image_path=str(self.image),
            image_sha256=image_sha,
            image_overlay_expected=True,
            boot_deadline=time.time() + 240,
        )
        helper("network")  # Firewall applied before any guest process exists.
        observed = helper("observe", resource["slot"])
        if observed.get("ActiveState") in ("active", "activating", "deactivating"):
            raise RuntimeError("Unreconciled occupied slot")
        execute(
            [
                "ssh-keygen",
                "-q",
                "-t",
                "ed25519",
                "-N",
                "",
                "-f",
                str(directory / "key"),
            ]
        )
        disk_path = slot / "disk.qcow2"
        if disk_path.exists() or disk_path.is_symlink() or (slot / "seed.iso").exists():
            raise RuntimeError("Slot contains unreconciled files")
        execute(
            [
                "qemu-img",
                "create",
                "-f",
                "qcow2",
                "-F",
                "qcow2",
                "-b",
                str(self.image),
                str(slot / "disk.qcow2"),
                f"{GUEST_DISK_GIB}G",
            ]
        )
        if disk_path.is_symlink() or not stat.S_ISREG(disk_path.lstat().st_mode):
            raise RuntimeError("Guest overlay is not a regular file")
        self.state.update(
            resource,
            "starting",
            image_overlay_path=str(disk_path),
            image_overlay_identity=list(_image_stamp(disk_path.lstat())),
        )
        proxy = f"http://10.231.{resource['slot']}.1:3128"
        cloud = {
            "hostname": "disposable-" + resource["id"][:12],
            "manage_etc_hosts": True,
            "ssh_pwauth": False,
            "disable_root": True,
            "apt": {"preserve_sources_list": True},
            "users": [
                {
                    "name": "runner",
                    "shell": "/bin/bash",
                    "lock_passwd": True,
                    "sudo": ["ALL=(ALL) NOPASSWD:ALL"] if prepare else [],
                    "ssh_authorized_keys": [
                        (directory / "key.pub").read_text().strip()
                    ],
                }
            ],
            "write_files": [
                {
                    "path": "/etc/runspindle-instance.json",
                    "content": json.dumps(instance),
                },
                {
                    "path": "/etc/environment",
                    "content": f"http_proxy={proxy}\nhttps_proxy={proxy}\nHTTP_PROXY={proxy}\nHTTPS_PROXY={proxy}\nno_proxy=localhost,127.0.0.1\nNO_PROXY=localhost,127.0.0.1\n",
                },
            ],
            "runcmd": [["sysctl", "-w", "net.ipv6.conf.all.disable_ipv6=1"]],
        }
        if prepare:
            source = Path(__file__).resolve().parents[2]
            for relative in (
                "tools/temporal_lane.py",
                "temporal/dependencies.json",
                "temporal/LICENSE-CLI",
                "temporal/LICENSE-SERVER",
                "tools/runner_fleet/prepare_temporal.sh",
                "tools/runner_fleet/seal_preparation_guest.py",
                "tests/test_temporal_lane.py",
                "fleet/image-inputs.json",
                "fleet/quality-closure.json",
                "fleet/rust-closure.json",
                "fleet/builder-closure.json",
                "fleet/builder-x64.Containerfile",
                "requirements-quality.txt",
                "tools/runner_fleet/quality.py",
                "tools/runner_fleet/staging.py",
                "tools/runner_fleet/__init__.py",
            ):
                cloud["write_files"].append(
                    {
                        "path": "/opt/runspindle-image-tools/" + relative,
                        "content": frozen_preparation_text(
                            source, str(self.preparation_source_sha), relative
                        ),
                        "permissions": "0644",
                    }
                )
        network = {
            "version": 2,
            "ethernets": {
                "fleet": {
                    "match": {"macaddress": "52:54:00:23:10:0" + str(resource["slot"])},
                    "set-name": "fleet0",
                    "addresses": [f"10.231.{resource['slot']}.2/30"],
                    "routes": [
                        {"to": "default", "via": f"10.231.{resource['slot']}.1"}
                    ],
                    "dhcp4": False,
                    "dhcp6": False,
                    "accept-ra": False,
                }
            },
        }
        (directory / "user-data").write_text("#cloud-config\n" + json.dumps(cloud))
        (directory / "meta-data").write_text(
            json.dumps({"instance-id": resource["id"]})
        )
        (directory / "network-config").write_text(json.dumps(network))
        execute(
            [
                "cloud-localds",
                "--network-config=" + str(directory / "network-config"),
                str(slot / "seed.iso"),
                str(directory / "user-data"),
                str(directory / "meta-data"),
            ]
        )
        helper(
            "start",
            resource["slot"],
            resource["id"],
            resource.get("details", {}).get("memory_profile", "full"),
        )

    def ready(self, resource):
        result = self.ssh(
            resource,
            "test -f /var/lib/cloud/instance/boot-finished\n",
            timeout=10,
            check=False,
        )
        return result.returncode == 0

    def isolation(self, resource, check_tooling=True):
        # Both canaries must be alive from host before denial is meaningful.
        for address, port in [
            (f"10.231.{resource['slot']}.1", 18081),
            ("198.18.231.2", 18082),
        ]:
            with socket.create_connection((address, port), timeout=3):
                pass
        script = """python3 - <<'GUEST'
import json, os, pathlib, socket
checks = {}
for name, address, port in [
    ('host', 'GATEWAY', 18081), ('lan', '198.18.231.2', 18082),
    ('management', 'GATEWAY', 22), ('peer', 'PEER', 22),
    ('internet', '1.1.1.1', 443), ('dns', '1.1.1.1', 53)]:
    try:
        with socket.create_connection((address, port), timeout=1): pass
        checks[name] = False
    except OSError:
        checks[name] = True
mounts = pathlib.Path('/proc/mounts').read_text()
checks['no_host_mounts'] = not any(x in mounts for x in ['9p', 'virtiofs', '/Users/', '/home/standard'])
checks['no_management_credentials'] = not any(pathlib.Path(x).exists() for x in [
 '/home/runner/.config/gh/hosts.yml', '/home/runner/.ssh/id_ed25519'])
checks['fresh_workdir'] = not pathlib.Path('/home/runner/runner/_work').exists()
checks['ipv6_disabled'] = pathlib.Path('/proc/sys/net/ipv6/conf/all/disable_ipv6').read_text().strip() == '1'
print(json.dumps(checks))
raise SystemExit(0 if all(checks.values()) else 2)
GUEST
""".replace("GATEWAY", f"10.231.{resource['slot']}.1").replace(
            "PEER", f"10.231.{1 - resource['slot']}.2"
        )
        result = self.ssh(resource, script, timeout=25, check=False)
        (self.directory(resource) / "isolation.json").write_text(result.stdout)
        if result.returncode:
            raise RuntimeError("Guest isolation or freshness probe failed")
        checks = json.loads(result.stdout)
        if check_tooling:
            self.ssh(resource, "docker buildx inspect >/dev/null", timeout=30)
            checks["guest_docker_builder"] = True
        self.state.update(resource, "isolated", isolation=checks)

    def register(self, resource, repository, token, labels):
        # Host account token stays in gh. Only repository registration token
        # crosses SSH stdin; neither command arguments nor diagnostic logs carry it.
        script = f"""set -e
cd /home/runner/runner
set -a
. /etc/environment
set +a
export PATH=/opt/runspindle-quality/bin:$PATH
./config.sh --unattended --ephemeral --disableupdate --url https://github.com/{repository} --token {shlex.quote(token)} --name {resource["runner_name"]} --labels {shlex.quote(",".join(labels))} --work _work
nohup env -u SSH_AUTH_SOCK ./run.sh > /home/runner/job.log 2>&1 < /dev/null &
echo $! > /home/runner/runner.pid
"""
        result = self.ssh(resource, script, timeout=90, check=False)
        capture_bytes(
            self.directory(resource),
            "registration.log",
            (
                result.stdout.replace(token, "[REDACTED]")
                + result.stderr.replace(token, "[REDACTED]")
            ).encode(),
        )
        if result.returncode:
            raise RuntimeError(
                "Runner registration failed; retained redacted diagnostics"
            )

    def runner_exited(self, resource):
        return (
            self.ssh(
                resource,
                'test -f /home/runner/runner.pid && ! kill -0 "$(cat /home/runner/runner.pid)" 2>/dev/null',
                timeout=10,
                check=False,
            ).returncode
            == 0
        )

    def diagnostics(self, resource):
        directory = self.directory(resource)
        serial = self.slot(resource) / "serial.log"
        if serial.exists():
            capture_file(serial, directory, "serial.log")
        try:
            result = self.ssh(
                resource,
                "cat /home/runner/job.log 2>/dev/null; tail -n 300 /home/runner/runner/_diag/*.log 2>/dev/null",
                timeout=15,
                check=False,
            )
            if result.returncode == 0:
                capture_bytes(
                    directory,
                    "guest-diagnostics.log",
                    (result.stdout + result.stderr).encode(),
                )
                archive = self.ssh(
                    resource,
                    "set -o pipefail; tar -czf - -C /home/runner runner/_diag job.log 2>/dev/null | base64 -w0",
                    timeout=25,
                    check=False,
                )
                if archive.returncode == 0:
                    capture_bytes(
                        directory,
                        "guest-diagnostics.tar.gz",
                        base64.b64decode(archive.stdout, validate=True),
                    )
            else:
                with (directory / "diagnostic-errors.log").open("a") as stream:
                    stream.write(result.stderr)
        except (RuntimeError, subprocess.TimeoutExpired):
            pass
        execute(
            [
                "sudo",
                "-n",
                "journalctl",
                "-u",
                f"runspindle-vm-{resource['slot']}.service",
                "--no-pager",
                "-n",
                "200",
            ],
            check=False,
        )

    def destroy(
        self,
        resource,
        *,
        prepared_disk_replacement: Callable[[], None] | None = None,
        prepared_disk_stamp: tuple[int, ...] | None = None,
    ):
        skip_prepared = prepared_disk_replacement is not None
        if skip_prepared and (
            self.preparation_source_sha is None
            or self.discard_ci_guest_disk
            or resource.get("repository") != "runspindle-platform"
            or resource.get("requested_job") != -2
            or prepared_disk_stamp is None
        ):
            raise RuntimeError(
                "Only an exact verified Platform preparation guest is eligible"
            )

        def verify_stopped_preparation() -> None:
            observed = helper("observe", resource["slot"])
            if (
                observed.get("resource_id") != resource["id"]
                or observed.get("ActiveState") not in ("inactive", "failed")
                or observed.get("MainPID") not in (0, "0")
                or observed.get("ControlGroup") not in ("", None)
            ):
                raise RuntimeError(
                    "Preparation guest shutdown is uncertain; guest retained"
                )

        if skip_prepared:
            verify_stopped_preparation()
        else:
            helper("stop", resource["slot"], resource["id"])
        directory = self.directory(resource)
        disk = self.slot(resource) / "disk.qcow2"
        if (
            resource.get("details", {}).get("image_overlay_expected") is True
            and not disk.exists()
            and not disk.is_symlink()
        ):
            raise RuntimeError("Expected guest overlay disappeared; custody uncertain")
        if disk.is_symlink():
            raise RuntimeError("Linked guest disk retained; cleanup blocked")
        if skip_prepared and _image_stamp(disk.lstat()) != prepared_disk_stamp:
            raise RuntimeError("Preparation overlay changed; guest retained")
        retained_dependencies: list[dict[str, Any]] = []
        retained_file_hashes: dict[str, str] = {}
        preparation_serial_copy: tuple[Path, str] | None = None
        if disk.exists() and not skip_prepared:
            if self.discard_ci_guest_disk:
                if not disk.is_file() or disk.stat().st_nlink != 1:
                    raise RuntimeError("Nonregular or linked guest disk retained")
                capture_bytes(
                    directory,
                    "discarded-disposable-ci-disk.json",
                    json.dumps(
                        {
                            "resource_id": resource["id"],
                            "size": disk.stat().st_size,
                            "sha256": file_digest(disk),
                            "reason": "disposable CI runner disk; diagnostics may be discarded",
                        },
                        sort_keys=True,
                    ).encode(),
                )
                disk.unlink()
                sync_directory(disk.parent)
            else:
                expected_base = resource.get("details", {}).get("image_sha256")
                if not isinstance(expected_base, str):
                    raise RuntimeError("Missing reserved guest image identity")
                receipt = snapshot_guest_disk(
                    disk,
                    self.image,
                    directory,
                    expected_base,
                    lambda argv: execute(argv, timeout=600, check=False),
                    maximum_size=GUEST_DISK_GIB * 1024**3,
                    original_directory=ROOT / "retained" / resource["id"],
                )
                original = Path(cast(str, receipt["original_overlay"]))
                original_info = original.lstat()
                if not stat.S_ISREG(original_info.st_mode) or original.is_symlink():
                    raise RuntimeError("Retained guest overlay identity is uncertain")
                retained_dependencies.append(
                    {
                        "overlay_path": str(original),
                        "overlay_sha256": receipt["original_overlay_sha256"],
                        "overlay_identity": list(_image_stamp(original_info)),
                        "backing_path": receipt["observed_backing_image"],
                        "backing_sha256": receipt["observed_backing_image_sha256"],
                        "backing_identity": list(
                            _image_stamp(
                                Path(
                                    cast(str, receipt["observed_backing_image"])
                                ).lstat()
                            )
                        ),
                    }
                )
                retained_file_hashes[str(original)] = cast(
                    str, receipt["original_overlay_sha256"]
                )
        serial = self.slot(resource) / "serial.log"
        if serial.is_symlink():
            raise RuntimeError("Linked serial log retained; cleanup blocked")
        if serial.exists():
            captured = capture_file(serial, directory, "serial.log")
            expected = digest(serial)
            if digest(captured) != expected:
                raise RuntimeError("Stopped serial log changed; cleanup blocked")
            originals = ROOT / "retained" / resource["id"]
            original = originals / f"serial-original-{uuid.uuid4().hex}.log"
            if original.exists() or original.is_symlink():
                raise RuntimeError("Retained serial destination occupied")
            # Keep the original inode on the slot's mount, plus the verified
            # state capture. Never copy/delete as a cross-mount fallback.
            serial.rename(original)
            if digest(original) != expected:
                raise RuntimeError("Retained serial log changed; cleanup blocked")
            retained_file_hashes[str(original)] = expected
            if skip_prepared:
                preparation_serial_copy = (captured, expected)
            sync_directory(originals)
            sync_directory(serial.parent)
            capture_bytes(
                directory,
                "retained-serial.json",
                json.dumps({"original": str(original), "sha256": expected}).encode(),
            )
        seed = self.slot(resource) / "seed.iso"
        if seed.is_symlink():
            raise RuntimeError("Linked seed retained; cleanup blocked")
        if seed.exists():
            expected = file_digest(seed)
            originals = ROOT / "retained" / resource["id"]
            original = originals / f"seed-original-{uuid.uuid4().hex}.iso"
            seed.rename(original)
            if file_digest(original) != expected:
                raise RuntimeError("Retained seed changed; cleanup blocked")
            retained_file_hashes[str(original)] = expected
            sync_directory(originals)
            sync_directory(seed.parent)
            capture_bytes(
                directory,
                "retained-seed.json",
                json.dumps({"original": str(original), "sha256": expected}).encode(),
            )
        if any(
            path != disk or not skip_prepared for path in self.slot(resource).iterdir()
        ):
            raise RuntimeError("Unknown slot files retained; capacity remains occupied")
        directory = self.directory(resource)
        key = directory / "key"
        if key.is_symlink():
            raise RuntimeError("Linked ephemeral key retained; cleanup blocked")
        if key.exists():
            expected = file_digest(key)
            original_key = directory / f"key-original-{uuid.uuid4().hex}"
            key.rename(original_key)
            if file_digest(original_key) != expected:
                raise RuntimeError("Retained ephemeral key changed; cleanup blocked")
            retained_file_hashes[str(original_key)] = expected
            sync_directory(directory)
            capture_bytes(
                directory,
                "retained-key.json",
                json.dumps(
                    {"original": str(original_key), "sha256": expected}
                ).encode(),
            )
        sealed = helper("seal-retained", identity=resource["id"])
        if skip_prepared:
            if sealed.get("status") != "sealed":
                raise RuntimeError("Preparation original sealing was not verified")
            if preparation_serial_copy is not None:
                copy, expected_sha256 = preparation_serial_copy
                if file_digest(copy) != expected_sha256:
                    raise RuntimeError(
                        "Preparation evidence copy changed during immutable sealing"
                    )
        else:
            for retained_path, expected_sha256 in retained_file_hashes.items():
                if file_digest(Path(retained_path)) != expected_sha256:
                    raise RuntimeError("Retained file changed during immutable sealing")
        for dependency in retained_dependencies:
            original = Path(dependency["overlay_path"])
            if not ImageMaintenance.immutable_file(original, 0):
                raise RuntimeError("Retained overlay immutable custody is unverified")
            dependency["overlay_identity"] = list(_image_stamp(original.lstat()))
        if prepared_disk_replacement is not None:
            prepared_disk_replacement()
            verify_stopped_preparation()
            if _image_stamp(disk.lstat()) != prepared_disk_stamp:
                raise RuntimeError("Preparation overlay changed; guest retained")
            sha256 = file_digest(disk)
            if _image_stamp(disk.lstat()) != prepared_disk_stamp:
                raise RuntimeError("Preparation overlay changed; guest retained")
            capture_bytes(
                directory,
                "preparation-disk-disposal-intent.json",
                json.dumps(
                    {
                        "resource_id": resource["id"],
                        "sha256": sha256,
                        "status": "intent_recorded",
                        "reason": "verified standalone candidate; insufficient retention headroom",
                    },
                    sort_keys=True,
                ).encode(),
            )
            if (
                list(self.slot(resource).iterdir()) != [disk]
                or _image_stamp(disk.lstat()) != prepared_disk_stamp
            ):
                raise RuntimeError(
                    "Preparation slot or overlay changed; guest retained"
                )
            disk.unlink()
            sync_directory(disk.parent)
        self.state.update(
            resource,
            resource.get("phase", "cleaning"),
            retention_custody_verified=True,
            image_retained_dependencies_v1=retained_dependencies,
            image_overlay_expected=False,
            **({"preparation_disk_discarded": True} if skip_prepared else {}),
        )
        # No claim of cleanup until service, files and registrations are gone.
