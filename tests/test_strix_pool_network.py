"""Synthetic network startup checks. These tests never change a host network."""

from copy import deepcopy
import json
from unittest import TestCase
from unittest.mock import Mock, patch

from tools.strix_ordinary import (
    pool_network as network,
    pool_transition as transition,
    release as rel,
    witness,
)


class NetworkStartup(TestCase):
    def setUp(self):
        self.package = {"slots": list(range(4))}
        self.rows = [dict(id=str(i), slot=i, phase="destroyed") for i in range(4)]
        self.view = dict(boot="one", owners=[[str(i)] for i in range(4)], desktops={"deck": ("pid", "id")})
        self.helper = Mock()
        self.helper.run.return_value.returncode = 1
        self.helper.verify_network.return_value = dict(status="verified", network_changed="false")
        self.verify = self.enterContext(patch.object(rel, "verify", return_value=self.package))
        self.observe = self.enterContext(patch.object(network, "network_idle", return_value=self.view))

    def restore(self):
        network.restore(self.package, self.helper, self.view, self.rows)

    def test_stable_desktop_and_drained_pool(self):
        self.restore()
        self.helper.network.assert_called_once_with()
        self.helper.verify_network.assert_called_once_with()
        self.assertEqual(self.observe.call_count, 2)
        self.assertEqual(self.verify.call_count, 2)

    def test_occupied_slot_or_missing_owner_prevents_change(self):
        with patch.dict(self.view, {"owners": []}), self.assertRaisesRegex(ValueError, "incomplete"):
            self.restore()
        for phase in ("uncertain", "registered", "cleaning", "starting", "reserved"):
            with patch.dict(self.rows[2], {"phase": phase}), self.assertRaisesRegex(ValueError, "occupied"):
                self.restore()
        self.rows.append(dict(id="later", slot=1, phase="destroyed"))
        with self.assertRaisesRegex(ValueError, "ownership"):
            self.restore()
        self.rows.clear()
        with self.assertRaisesRegex(ValueError, "ownership"):
            self.restore()
        self.helper.network.assert_not_called()

    def test_unowned_tap_refuses_startup(self):
        data = dict(type="tap", user="another", persist=True, multi_queue=False)
        self.helper.run.return_value.returncode = 0
        self.helper.run.return_value.stdout = json.dumps(
            [dict(linkinfo=dict(info_kind="tun", info_data=data))]
        )
        with self.assertRaisesRegex(ValueError, "unowned"):
            self.restore()
        self.helper.network.assert_not_called()

    def test_turnover_before_network_prevents_change(self):
        for change in (dict(desktops={"deck": ("pid", "new")}), dict(boot="new"), dict(owners=[])):
            self.observe.return_value = self.view | change
            with self.assertRaisesRegex(ValueError, "inventory changed"):
                self.restore()
        self.verify.return_value = {}
        with self.assertRaisesRegex(ValueError, "inventory changed"):
            self.restore()
        self.helper.network.assert_not_called()

    def test_same_count_replacement_during_restore_cannot_pass(self):
        self.observe.side_effect = [self.view, self.view | dict(desktops={"deck": ("pid", "new")})]
        with self.assertRaisesRegex(ValueError, "verification failed"):
            self.restore()
        self.helper.network.assert_called_once_with()

    def test_network_readback_and_release_are_required(self):
        self.helper.verify_network.return_value["network_changed"] = "true"
        with self.assertRaisesRegex(ValueError, "verification failed"):
            self.restore()
        self.helper.verify_network.return_value["network_changed"] = "false"
        self.verify.side_effect = [self.package, {}]
        with self.assertRaisesRegex(ValueError, "verification failed"):
            self.restore()


class NetworkHandoff(TestCase):
    def setUp(self):
        self.before = dict(
            release="old",
            epoch=1,
            host_guests=dict(units={"desktop": dict(unit="old", argv="same")}),
            files={"tools/strix_ordinary/pool_network.py": "old", "helper": "same"},
            image="same",
            slots=[0, 1, 2, 3],
            routes="same",
        )
        digest = rel.sha(rel.canonical(self.before))
        self.after = deepcopy(self.before) | dict(
            release="new",
            epoch=2,
            network_predecessor=digest,
            rollback=dict(previous="old", previous_digest=digest),
        )
        self.after["files"]["tools/strix_ordinary/pool_network.py"] = "new"
        self.after["host_guests"]["units"]["desktop"]["unit"] = "new"

    def test_only_bound_network_change(self):
        network.verify_handoff(self.before, self.after)
        for unexpected in (
            dict(epoch=1),
            dict(image="new"),
            dict(slots=[0]),
            dict(routes="other"),
            dict(unknown=True),
            dict(network_predecessor="wrong"),
            dict(files=self.after["files"] | {"helper": "new"}),
            dict(files=self.after["files"] | {"extra": "added"}),
            dict(host_guests=dict(units={"desktop": dict(unit="new", argv="changed")})),
        ):
            with self.subTest(change=unexpected), self.assertRaises(ValueError):
                network.verify_handoff(self.before, self.after | unexpected)

    def test_staged_probe_never_accepts_a_writer_or_path_argument(self):
        with (
            patch.object(witness.os, "geteuid", return_value=0),
            patch.object(witness.os, "umask"),
            patch.object(witness, "record") as record,
            patch.object(witness, "observe") as observe,
        ):
            for mode in ("staged-network-idle", "staged-sizing-idle"):
                for arg in ("writers", "/tmp"):
                    with self.assertRaises(ValueError):
                        witness.main([mode, arg])
            record.assert_not_called()
            observe.assert_not_called()

    def test_sizing_handoff_retains_every_desktop_and_network_pin(self):
        old_helper = "d110da7d8c385d5c0088adf04f2479694c833e17f6e304f3312caa37255e2fa2"
        path = "tools/runner_fleet/host_helper.py"
        policy = transition.policy("a" * 64, dict(release="b" * 64, trials="c" * 64), continuous=True)
        previous = deepcopy(self.before)
        previous["files"][path] = old_helper
        previous["files"].update({k: pins[0] for k, pins in transition.SIZING_CHANGES.items()})
        previous["pool"] = deepcopy(policy) | dict(helper=old_helper)
        sizing = previous["pool"]["continuous"]
        del sizing["core_swap_mib"]
        del sizing["core_rust_mib"]
        del sizing["core_rust_disk_gib"]
        sizing.update(version=2, core_build_mib=6400)
        digest = rel.sha(rel.canonical(previous))
        candidate = deepcopy(previous) | dict(
            release="new",
            epoch=2,
            sizing_predecessor=digest,
            pool=policy,
            rollback=dict(previous="old", previous_digest=digest),
            transition=dict(scope=transition.SCOPE, version=3, pool_sha256=rel.sha(rel.canonical(policy))),
            files=previous["files"]
            | {path: transition.HELPER}
            | {k: pins[1] for k, pins in transition.SIZING_CHANGES.items()},
        )
        transition.verify_sizing_handoff(previous, candidate)
        for change in (
            dict(network_predecessor=digest),
            dict(sizing_predecessor="wrong"),
            dict(epoch=1),
            dict(rollback=dict(previous="other", previous_digest=digest)),
            dict(host_guests=self.after["host_guests"]),
            dict(files=candidate["files"] | {"tools/strix_ordinary/pool_network.py": "other"}),
            dict(files=candidate["files"] | {"tools/strix_pilot.py": "other"}),
            dict(files=candidate["files"] | {"tools/runner_fleet/backend.py": "other"}),
            dict(files=previous["files"]),
            dict(routes="other"),
            dict(image="other"),
            dict(pool=policy | {"host_reserve_mib": 0}),
            dict(pool=policy | {"continuous": policy["continuous"] | {"core_swap_mib": 1024}}),
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                transition.verify_sizing_handoff(previous, candidate | change)
