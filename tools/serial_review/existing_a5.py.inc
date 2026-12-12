

# Existing a5 only. No CLI, environment override, selector writer or default pin.
# Protected readers supply independent reviewed pins, fresh installed measurements,
# a monotone selection and an enrolled release key. They never come from a job.
PROTECTED = None
A5 = "a5db32338fd6721c53e5b5078d82220c4186181a25da28b6aee726787f632cd0"
ROLLBACK = "07370248d05e2aa259d0f046af2809de6fe0dde1e6ae4e5eadfa450a278904df"
OLD_WRITERS = "90747dbc6064025dc38907900409e2c3bde5c80a92f5917b679d58b854e5577a"


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _need(ok, reason):
    if not ok:
        raise ImageMaintenanceError(reason)


def _writers(policy):
    return _sha(canonical({k: policy[k] for k in ("source_participants", "external_participants")}))


def _original_policy(policy):
    prior = policy | {"source_participants": policy["source_participants"] | dict(
        dispatcher="00fcee5f52657a0b6f04a91089f2b7e93c751c5cd59fe3e98f3050ca7acc2e1c",
        state="a92832f4eb57be8dc224c272106efd1c613d66aa2c2066e2b9df65f436b83bdf",
        ordinary_generation="359d057a07437465a144bcaf04bf0486aa3c31a5a3292e413ce3ed64d68c312e")}
    _need(_writers(prior) == OLD_WRITERS, "unreviewed predecessor writers")
    return _sha(canonical(prior))


def _transition(m, image_sha, raw, prior, phase):
    from tools.core_custody_epoch4 import core_retry_signatures_v2 as signatures

    _need(PROTECTED is not None and image_sha == A5, "existing a5 transition unavailable")
    policy = m.held_policy()
    # Root pins are separate from both the signed envelope and measured files.
    approved = PROTECTED.approved()
    release, support, writers, record = approved
    successor = _sha(canonical(policy))
    _need(all(type(x) is str and DIGEST.fullmatch(x) for x in (release, writers, record))
          and type(support) is str and re.fullmatch("[0-9a-f]{40}", support)
          and writers == _writers(policy)
          and PROTECTED.measure() == (release, support, writers, A5, ROLLBACK, prior, successor),
          "installed release differs from independent pins")
    identity = dict(kind="strix-existing-a5-v1", epoch=1, image=A5, original=_sha(raw),
                    rollback=ROLLBACK, predecessor=prior,
                    successor=successor, support=support, release=release)
    _need(_sha(canonical(identity)) == record, "transition record differs")
    selection = ("active" if phase == "retiring" else phase, None if phase == "original" else record)
    _need(PROTECTED.selection() == selection, "wrong transition phase or replay")
    action = "retire" if phase == "retiring" else "activate"
    digest = _sha(canonical(dict(action=action, record=record)))
    pin, package_pin = PROTECTED.pin(), PROTECTED.release_pin()
    _need(type(pin) is signatures.Pin and type(package_pin) is signatures.Pin
          and pin.public_key != package_pin.public_key, "missing or shared release key")
    if action == "activate":
        signatures.verify_release(package_pin, release, PROTECTED.release_signature(), PROTECTED.now())
    signatures.verify_release(pin, digest, PROTECTED.envelope(action), PROTECTED.now())
    _need(PROTECTED.selection() == selection and PROTECTED.approved() == approved
          and PROTECTED.pin() == pin and PROTECTED.release_pin() == package_pin,
          "transition changed during verification")
    return release, record


def verify_bundle(m, image, sha256):
    return _bundle(m, image, sha256, "active")[0]


def verify_selection(m, image, sha256, selected):
    _, (release, _) = _bundle(m, image, sha256, "active")
    _need(release == selected, "release changed during reservation")


def advance(state, action):
    """One-shot protected operation. No implementation of the protected store here."""
    _need(PROTECTED is not None and action in ("stage", "activate", "retire"),
          "unconfigured transition")
    before, after = {"stage": ("original", "staged"), "activate": ("staged", "active"),
                     "retire": ("active", "retired")}[action]
    m = state.image_maintenance
    _need(type(m) is ImageMaintenance and m.test_only is False and not state.db.in_transaction,
          "custody required")
    image = paths(m.lock_path.parent, A5)[0]
    with state.lock(exclusive_image_maintenance=True):
        with state.transaction():
            rows = state.all_resources()
            _need(not state.active() and PROTECTED.quiescent() is True, "unsettled custody")
            baseline, (_, record) = _bundle(m, image, A5, "retiring" if action == "retire" else before)
            current = _cohorts(rows, baseline)
            m.verify_references(current, image, A5, forbid_target=False)
            _need(all(row["details"].get("image_reference_v1", {}).get("state") == "released"
                      for row in current), "unreleased reference")
        # No ledger writes. All writers participate in the outer exclusive
        # custody lock. A failed readback requires reconciliation, never retry.
        source = (before, None if before == "original" else record)
        target = (after, record)
        _need(PROTECTED.compare_exchange(source, target) is True
              and PROTECTED.selection() == target, "uncertain publication")
