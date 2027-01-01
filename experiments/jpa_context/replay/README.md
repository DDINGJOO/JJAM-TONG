# Synthetic JPA replay for #85

This fixture runs [ContextProbe.java](../ContextProbe.java) against two freshly built JARs and checks each run with the existing [oracle](../oracle.py). The fixture uses synthetic inputs and has its own source and build identities.

## Replay

From the repository root, set `JDK21_HOME` to a local JDK 21 and `LOMBOK_JAR` to the verified Lombok 1.18.48 JAR. The replay uses Python 3.9+ and the standard library. It reads the [19 pinned runtime JARs](runtime.sha256) from `$GRADLE_USER_HOME/caches/modules-2/files-2.1`, with `~/.gradle` as the default Gradle directory. The classpath contains only the staged fixture, harness, and runtime JARs. Lombok is available to the compiler and annotation processor only.

```sh
python3 -B -m unittest experiments.jpa_context.test_oracle -v
python3 -B -m experiments.jpa_context.replay.replay
```

The replay uses the operating system's temporary directory or `TMPDIR` for all staged files and build products. It checks each dependency's SHA-256 digest before compilation and exits with an error if a JAR is missing, ambiguous, or has different bytes. The JSON report goes to standard output.

## Evidence and results

| Check | `generated` | `inherited` |
| --- | --- | --- |
| `Shelf.getId()` | Appears only in the build with Lombok enabled | Handwritten override calls `RecordKey.getId()` in a mapped superclass in another package |
| `Lookup.sameId` getter call sites | Both source locations retained as `UNRESOLVED` | Both source locations resolve to the handwritten declaration |
| Handwritten `getSection` and private `matches` | Source and compiled declarations present | Source and compiled declarations present |
| Repository | `findBySection` declared abstract in `ShelfStore`. `findById` has a retained unresolved source site and a separate external declaration in `CrudRepository`. | Same declarations and source status |
| Runtime | Two actual Spring Data JDK proxy instances | Two actual Spring Data JDK proxy instances |
| Exact class entries verified against the executed JAR | 3 | 4 |

The source evidence uses the JDK syntax tree for the fixture's selected methods and call locations. The compiled evidence uses reflection with JVM descriptors. The runtime reports the SHA-256 of the JAR that supplied the fixture classes. The replay checks it against the build record and checks that the staged sources and JAR bytes still match. The JSON report includes the source manifest, class hashes, dependency hashes, and build identity. Both same-build pairs matched. The cross-build pair and the independent changes to the source, JAR, and build identity each yielded `MISMATCH`. A record without version evidence yielded `UNRESOLVED`.

Each variant matched the oracle in all nine phases. The numbers are Hibernate statement preparations and completed JDBC `executeQuery` calls per phase.

| Phase | Hibernate | JDBC |
| --- | ---: | ---: |
| `cold` | 1 | 1 |
| `repeat` | 0 | 0 |
| `accessor` | 0 | 0 |
| `private` | 0 | 0 |
| `next_tx` | 0 | 0 |
| `declared` | 1 | 1 |
| `cleared` | 1 | 1 |
| `new_session` | 1 | 1 |
| `new_repeat` | 0 | 0 |
| Total per variant | 4 | 4 |

On macOS arm64 with Corretto 21.0.11, Spring Data JPA 3.4.5, Hibernate 6.6.13.Final, and H2 2.2.224, two fresh replays produced the same source, class, and JAR digests. The replays took 3.94 and 4.14 seconds wall time. Fixture compilation took 0.41–0.47 seconds and the Java runtime probe took 0.61–0.78 seconds per variant, including process startup. Each Java tool process has a 256 MiB heap cap and a 45-second timeout. These are local sample timings.

Coverage is one thread, one synthetic row in in-memory H2, an explicitly retained Hibernate session, and a disabled second-level cache. The counters cover the measured read phases and exclude setup and commits. Proxy creation, method declarations, and completed reads each have their own evidence. A zero read count leaves open whether an individual method ran. The fixture exercises this pinned stack and source layout for comparison, including the mapped superclass variant. Production database behavior, framework-managed transaction boundaries, and full method tracing are outside this measurement.
