"""Exact, single-site changes to the pinned V1 package. No edits to input trees."""
from build import replace_once as edit


def launcher(source, old, new):
    text = edit(source.decode(), old, new)
    text = edit(text, "def main():", "def main(*, retry_v2_provider=None):")
    return edit(text, "    return d.main()", """    # Only a separately reviewed in-process caller can supply this capability.
    require(retry_v2_provider is None or callable(retry_v2_provider), "invalid V2 provider")
    require(d.RETRY_V2_PROVIDER is None, "prior registration still active")
    d.RETRY_V2_PROVIDER = retry_v2_provider
    try:
        return d.main()
    finally:
        d.RETRY_V2_PROVIDER = None""").encode()


def worker(source):
    text = edit(source.decode(), "def reserve_direct_job(", """RETRY_V2_PROVIDER = None


def reserve_direct_job(""")
    text = edit(text, "ordinary_retry=None, custody_proof=None):",
                "ordinary_retry=None, custody_proof=None, retry_v2=None):")
    text = edit(text, "    if ordinary_retry is not None:", """    if retry_v2 is not None or RETRY_V2_PROVIDER is not None:
        from tools.core_custody_epoch4.core_retry_v2 import Registration

        if (type(retry_v2) is not Registration or image_receipt is not retry_v2.receipt
                or ordinary_retry is not None or custody_proof is not None or reservation != {}):
            raise RoutingError("missing or mixed V2 registration")
        return retry_v2.reserve(state, job, details)
    if ordinary_retry is not None:""")
    text = edit(text, "            resource = reserve_direct_job(state,", """            retry_options = {}
            if RETRY_V2_PROVIDER is not None:
                if (not shared_validation or batch is not None or expanded or smoke
                        or args.lane != "direct" or shared_image_receipt is None):
                    raise RoutingError("V2 requires unbatched ordinary admission")
                retry_options["retry_v2"] = RETRY_V2_PROVIDER(shared_image_receipt)
            resource = reserve_direct_job(state,""")
    return edit(text, "}, reservation, shared_image_receipt)",
                "}, reservation, shared_image_receipt, **retry_options)").encode()


def state(source):
    text = edit(source.decode(), "import fcntl", "import fcntl\nimport threading")
    text = edit(text, """                with state_lock():
                    yield""", """                with state_lock():
                    self._serial_owner = (os.getpid(), threading.get_ident(), maintenance,
                                          exclusive_image_maintenance)
                    try:
                        yield
                    finally:
                        self._serial_owner = None

    def require_serial_owner(self):
        maintenance = self.image_maintenance
        if (type(maintenance) is not ImageMaintenance or maintenance.test_only is not False
                or self.image_maintenance_mode != "shared"
                or getattr(self, "_serial_owner", None) != (
                    os.getpid(), threading.get_ident(), maintenance, False)):
            raise SchemaRejected("V2 requires the existing shared custody and manager lock")
        maintenance.held_policy()""")
    text = edit(text, "        ordinary_retry_proof: Any = None,", """        ordinary_retry_proof: Any = None,
        retry_v2: Any = None,
        preview_v2: Any = None,""")
    text = edit(text, "        with self.transaction():\n            # Capture identity",
                """        if retry_v2 is not None or preview_v2 is not None:
            from tools.core_custody_epoch4.core_retry_v2 import Registration, Preview
            from .ordinary_generation import paths

            self.require_serial_owner()
            if (type(retry_v2) is not Registration or type(preview_v2) is not Preview
                    or ordinary_retry is not None or ordinary_retry_proof is not None
                    or type(capacity) is not int or capacity != 2 or binding is not None
                    or image_sha is None or image_path != str(paths(
                        self.image_maintenance.trusted_root / "images", image_sha)[0])):
                raise SchemaRejected("invalid V2 reservation or generation path")
        with self.transaction():
            # Capture identity""")
    text = edit(text, "            occupied = self.active()", """            # The original generation admission and durable reference have succeeded.
            signed_claim = (retry_v2.claim(self, job, details, preview_v2)
                            if retry_v2 is not None else None)
            occupied = self.active()""")
    return edit(text, "            if retry_record is not None:", """            if signed_claim is not None:
                record_details["ordinary_core_retry_v2"] = signed_claim
            if retry_record is not None:""").encode()


def registration(source):
    # Standalone issuer/preflight acquire the support guard once. In run() it
    # already surrounds both preview and reservation and remains held thereafter.
    text = edit(source.decode(), 'with backend.locked(exclusive=False, participant="state"), state.lock():',
                'with state.lock():\n            state.require_serial_owner()')
    text = edit(text, """        with self.guard(state):
            self._check(state, details)
            proof = self.worker.observe(state, self.grant, self.release, job)""",
                """        state.require_serial_owner()
        need(not state.db.in_transaction, "preview inside transaction")
        self._check(state, details)
        proof = self.worker.observe(state, self.grant, self.release, job)""")
    text = edit(text, "        fresh = self.reservation.observe(", """        state.require_serial_owner()
        fresh = self.reservation.observe(""")
    text = edit(text, "    CORE, PARTITIONS, RUN_FIELDS,", "    MIN_EXECUTION_LIFETIME_SECONDS, CORE, PARTITIONS, RUN_FIELDS,")
    text = edit(text, "        scope.verify_shape(end)", """        scope.verify_shape(end)
        need(scope.expires_unix - end >= MIN_EXECUTION_LIFETIME_SECONDS,
             "insufficient ordinary job lifetime")""")
    return edit(text, "and end - proof.view.observed <= 30,",
                "and final.view.expires - end >= MIN_EXECUTION_LIFETIME_SECONDS\n"
                "             and end - proof.view.observed <= 30,").encode()
