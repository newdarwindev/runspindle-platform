# Isolated E4 custody ABI binding

The audited worker recognizes an exact type under a historical ABI namespace.
The namespace name does not establish generations or confer authority. The
loader binds a new provider only inside a fresh isolated interpreter, using
detached reviewed pins and immutable closed leaves supplied by the external
root wrapper. It refuses an already loaded new or legacy binding, exact
predecessor bytes, older generation declarations, an old authority namespace,
and extra, changed or unresolved relative imports. It does not patch or
replace the previous worker or its existing modules. Its empty relative search
path allows only the exact prior modules listed in the reviewed manifest.

The new provider source must independently enforce the additive E4 writer
policy and selector, verified prior image custody provenance, and exact new
job authority. An older E3 transition is not valid E4 authority even if it
already covers the same image or includes that job. Bootstrap, interpreter,
system runtime and dependencies outside this ABI package must independently
pass complete import closure review before loading. A syntactically valid
provider declaration is not proof of production semantics.

The tests exercise the actual, unchanged worker's module/type identity
check with a synthetic newly loaded provider type and verify denial of a
lookalike, prebound module, old source/namespace, missing or changed
transitive import. They do not implement or certify the real E4 custody
provider, register a protected root entry or launch any job.

```sh
python3 -B -m unittest tests.test_core_successor_gate_abi
python3 -O -B -m unittest tests.test_core_successor_gate_abi
```
