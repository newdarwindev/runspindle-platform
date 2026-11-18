# platform specification

Status: bounded Temporal development lane locally tested; remaining platform implementation and live acceptance not verified.

## Responsibility

Dependency composition, local runners, distribution and deploy overlays.

## Shared identifiers

Correlate task, intent revision, selected host, native session, browser instance, lease epoch, trace/span, artifact digest and Slack destination without placing credentials or raw private content in public receipts.

## Required behavior

Preserve explicit authority and unknown outcomes. Distinguish request admission, execution, validation, acceptance and delivery. Exact state transitions belong in component-specific specs added beside this file.

## Acceptance

1. Unit/contract tests with synthetic data.
2. Isolated integration tests against pinned upstream dependencies.
3. Bounded live acceptance in an authorized target.
4. Failure, restart, uncertain-effect reconciliation and rollback evidence.

A pinned Linux arm64 Temporal development lane now has real readiness, killed-server persistence and cleanup tests. This is bounded development evidence, not the full platform gates. See [lane instructions](../docs/TEMPORAL_LANE.md) and [exact observations](../docs/temporal-lane-evidence.json).

Detailed adaptation: [native-monitoring.md](native-monitoring.md).

The [historical Langfuse archive handoff](../docs/HISTORICAL_LANGFUSE_ARCHIVE.md)
records a separate migration procedure and readback boundary. Its scope leaves
native enrollment and the pinned Langfuse candidate gates open.

[Bounded maintained-workflow qualification](maintained-offline.md) covers separate synthetic standard-Collector diagnostics and disposable development-metadata installation. Langfuse/native/full-product gates remain blocked.

[Pinned Langfuse image metadata](langfuse-image-inventory.md) records the verified Linux arm64 manifests, configurations and layer descriptors for the five registry images.

## Engineering direction

[Desired intent](desired-intent.md) connects this component to scoped access,
managed sessions, explicit human exceptions and evaluated maintained workflows.
It adds design and verification obligations without changing runtime schemas,
existing acceptance results or operational permissions.

Runner lifecycle progress for platform #15 adds exact candidate-image/recipe
identity, conservative capacity observations and durable requested source bindings.
See [scope and remaining gaps](../docs/fleet-lifecycle-progress.json); synthetic
faults and actual SQLite restart checks do not qualify target guest operation.

## Optional fleet telemetry

[Explicit manager observation adapter](fleet-telemetry-v1.md) provides bounded
metadata and optional off-path SDK conversion; installed fleet is unchanged.
