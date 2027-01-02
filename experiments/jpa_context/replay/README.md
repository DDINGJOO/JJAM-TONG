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

## Consumer acceptance

The consumer test builds the generated variant under `src/main/java` and the handwritten variant under `components/catalogue/java`. It places the Java 21 classes and the pinned local libraries in the Boot archive layout supported by the JavaParser/WALA adapter. The probe loads the application classes from the same archive that the adapter analyzes and checks its actual code source and digest. The separate probe, which starts Hibernate directly, supplies the proxy and JDBC evidence. The application entrypoint is a Spring Boot source candidate.

Set `JDK21_HOME` to the local JDK 21 directory, `LOMBOK_JAR` to the verified Lombok JAR file, and `JJAMTONG_ANALYZER_DEPENDENCIES` to the directory containing the approved analyzer JARs. The two additional [cache fingerprints](consumer.sha256) identify the Spring Boot libraries used by the synthetic application declaration. The tests use a writable `TMPDIR` for temporary publications, compiler output and browser profiles.

```sh
python3 -B -m unittest tests.test_generated_method_consumer -v

JDK21_HOME="${JDK21_HOME:?Set the JDK 21 directory}" \
  LOMBOK_JAR="${LOMBOK_JAR:?Set the Lombok 1.18.48 JAR path}" \
  JJAMTONG_ANALYZER_DEPENDENCIES="${JJAMTONG_ANALYZER_DEPENDENCIES:?Set the analyzer JAR directory}" \
  JJAMTONG_REQUIRE_GENERATED_BROWSER=1 \
  JJAMTONG_TEST_CHROME="${JJAMTONG_TEST_CHROME:-/Applications/Google Chrome.app/Contents/MacOS/Google Chrome}" \
  python3 -B -m unittest tests.test_generated_method_consumer -v
```

Check for `Generated method terminal evidence` in the first command's output. Missing prerequisites can skip the integration class while `unittest` still reports `OK`. The second command requires the browser test and emits `Generated method browser evidence` for widths 390 and 1280. It needs Node and Chrome or Chromium on a host that allows loopback connections. Set `JJAMTONG_TEST_CHROME` to that host's executable path.

At each width, the keyboard replay opens `Lookup.bySection` from the current connected list and checks the abstract repository declaration in its graph. It also opens `Lookup.sameId` from the baseline connected list, where the graph shows both `getId` declarations. A `getId` search reports two hidden declarations in the connected list and shows both after switching to the full list. The replay also checks version-specific application and call-site locations, the external repository declaration, and the private-method control. The terminal tests run the declaration and static-call-map commands on persisted method indexes and verify both directions of wrong-build rejection, missing approval, and mismatching source or artifact bytes.

| Boundary | Evidence |
| --- | --- |
| Accessor origin | JavaParser/WALA declaration lookup reports `PARTIAL` for the Lombok-generated getter and `MATCHED` for the handwritten getter. The processor-off control establishes the generation cause in this fixture. |
| Repeated unresolved calls | The source viewer and the public `declaration` command preserve both generated getter positions on the same line. The CLI reports the starting columns of their method names. WALA records two bytecode positions. A legacy index may only have one row and no column. |
| Repository | Source resolves the abstract `ShelfStore.findBySection` and the external `CrudRepository.findById` declaration. WALA leaves both implementation targets unresolved. The probe observes two Spring Data proxies and four completed reads per variant across the nine phases. |
| Presentation | The connected list omits zero-argument getters that return a field, including parenthesized reads, and same-name `super` delegations that resolve through indexed getters to a field read. It also omits setters that assign their single parameter directly to a field. The full list and graph retain these declarations and their calls. The plain Java test keeps parameterized overloads, computed getters and assignments, and unresolved delegation visible. The private control applies to the list and graph. |

The source viewer currently exposes source evidence. The terminal and runtime replay supply the bytecode and generation controls. The viewer cannot yet show those controls or attribute JDBC reads to runtime implementation methods. Each variant has a 45-second build and analysis budget. The merged analyzer has a 768 MiB heap cap, and the source viewer's analysis output is limited to 1 MiB. The terminal report includes total producer time for the two fixtures. The browser has a 50-second process deadline.
