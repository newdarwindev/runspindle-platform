"""Single-worker admission for routes whose manifest permits only ordinary profile."""
import argparse

def wire_serial(dispatch):
    original = dispatch.run_parallel
    canonical_routes = dispatch.FLEET_STATE.resolve(strict=True)

    def invoke(routes_path, routes, first, stopping, *, verified_image=None, slim_fill=False):
        index, run_id, job_id = first
        selected = routes[index]
        if not dispatch.is_shared_validation_route(selected):
            legacy = [route for route in routes if not dispatch.is_shared_validation_route(route)]
            return original(routes_path, legacy, (legacy.index(selected), run_id, job_id), stopping,
                            verified_image=verified_image, slim_fill=slim_fill)
        label = (selected.repository, selected.workflow_id)
        if stopping.is_set():
            return set(), label
        if (slim_fill or routes_path.parent != canonical_routes
                or dispatch.mixed_slots_enabled() or dispatch.light_slot_enabled()
                or dispatch.third_ordinary_slot_enabled()):
            raise dispatch.RoutingError("ordinary validation requires a single unbatched worker")
        ctx = dispatch.get_context("fork")
        drain = ctx.Event()

        def ordinary_worker(args):
            if not drain.is_set():
                dispatch.run_worker(args)

        args = argparse.Namespace(lane="direct", route=selected, run_id=run_id, job_id=job_id,
                                  name=None, routes_path=routes_path, batch=None,
                                  batch_stopping=drain, verified_image=None)
        child = ctx.Process(target=ordinary_worker, args=(args,))
        child.start()
        try:
            while child.is_alive():
                child.join(0.5)
                if stopping.is_set():
                    drain.set()
        finally:
            drain.set()
            child.join()
        return {child.exitcode}, label

    dispatch.run_parallel = invoke
