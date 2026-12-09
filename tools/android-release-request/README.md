# Attended Android release request

The sealed request uses an invocation-bound signing gate, durable run
records and operator settlement for interrupted runs. It checks the frozen
producer and proves that each selected key matches a public identity from the
authenticated earlier release's system partition before transfer.

These source members are staged with a release's frozen input manifests and
build and comparison payloads. The staged request's `dry-check.sh` verifies
the seal before qualification. The offline fixtures use generated data and
transport shims. The live fixtures use the builder's user manager and run
under the operator's job lock.

[Android release signing](../../android/lineage-24/README.md#release-signing)
