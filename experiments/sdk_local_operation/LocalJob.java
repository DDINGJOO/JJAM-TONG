package demo.operation;

import io.jjamtong.evidence.AnalysisIdentity;
import io.jjamtong.evidence.ArtifactDigests;
import io.jjamtong.evidence.BuildIdentity;
import io.jjamtong.evidence.EvidenceLinker;
import io.jjamtong.evidence.RuntimeBuildEvidence;
import io.jjamtong.otelcontext.OperationObservation;
import io.jjamtong.otelcontext.OperationObservation.LocalScope;
import io.jjamtong.otelcontext.OperationObservation.TelemetryConfiguration;
import io.jjamtong.otelcontext.OtelContextAdapter;
import io.jjamtong.otelcontext.OtelContextAdapter.CaptureInput;
import io.jjamtong.otelcontext.OtelContextAdapter.OperationInput;
import io.opentelemetry.api.GlobalOpenTelemetry;
import io.opentelemetry.api.trace.Span;
import io.opentelemetry.api.trace.SpanContext;
import io.opentelemetry.api.trace.TraceFlags;
import io.opentelemetry.api.trace.TraceState;
import io.opentelemetry.context.ContextStorage;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.MessageDigest;
import java.util.HexFormat;
import java.util.List;
import java.util.Optional;
import java.util.Set;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.Executors;
import java.util.concurrent.Flow;
import java.util.concurrent.FutureTask;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.function.Supplier;

import static io.jjamtong.otelcontext.OperationObservation.ContextStatus.*;
import static io.jjamtong.otelcontext.OperationObservation.Outcome.*;
import static io.jjamtong.otelcontext.OperationObservation.Verification.*;
import static io.jjamtong.otelcontext.OtelContextAdapter.Completion.*;

public final class LocalJob {
    private static final String ARGUMENT = "sample-private-argument";
    private static final String ERROR = "sample-private-error";
    private static final String TRACE = "0123456789abcdef0123456789abcdef";
    private static final String SPAN = "0123456789abcdef";
    private static final String INDEX = "a".repeat(64);
    private static final Supplier<Span> PROPAGATION = () -> Span.wrap(SpanContext.createFromRemoteParent(
            TRACE, SPAN, TraceFlags.getSampled(), TraceState.getDefault()));

    private LocalJob() {}

    @FunctionalInterface
    public interface Batch {
        String run(String input, IOException failure) throws IOException;
    }

    private record Scenario(Batch batch, String expected, OperationInput input, Path artifact) {
        LocalScope scope(int capacity) { return new LocalScope(Set.of(input.operationId()), capacity); }
    }

    public static void run(String id, Class<?> worker, Batch batch, String expected, String[] args) throws Exception {
        String test = args[0];
        Path jar = Path.of(args[1]);
        var selected = new BuildIdentity("example.invalid/" + id, "revision-1", "batch-1.0", id, args[2]);
        var running = new BuildIdentity(selected.repository(), selected.revision(),
                selected.build(), selected.module(), args[3]);
        var analysis = new AnalysisIdentity(selected, "selected", "fixture", "1", "1", "b".repeat(64), INDEX);
        boolean readAllowed = !test.equals("denied-build");
        long byteLimit = readAllowed ? Files.size(jar) : 0;
        var startup = EvidenceLinker.startup(worker, jar, Optional.of(running), readAllowed, byteLimit);
        byte[] appliedConfig = Files.readAllBytes(Path.of(args[5]));
        Optional<Supplier<Span>> span = switch (new String(appliedConfig, StandardCharsets.US_ASCII)) {
            case "context=propagate\n" -> Optional.of(PROPAGATION);
            case "context=current\n" -> Optional.of(Span::current);
            case "context=off\n" -> Optional.empty();
            default -> throw new IllegalArgumentException("unknown fixture telemetry configuration");
        };
        var config = new TelemetryConfiguration(Optional.of(ArtifactDigests.sha256(Path.of(args[4]))),
                Optional.of(HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(appliedConfig))));
        var input = new OperationInput(id, Optional.of(analysis), Optional.of(startup),
                config, span, SYNCHRONOUS);
        var scenario = new Scenario(batch, expected, input, jar);
        check(!GlobalOpenTelemetry.isSet(), "an SDK initialized before observation");
        if (test.equals("silent")) {
            scopeDenial(scenario);
            check(!GlobalOpenTelemetry.isSet(), "observation initialized a global SDK");
            return;
        }
        var observations = switch (test) {
            case "matched" -> {
                var observed = invoke(scenario, input, MATCH, PROPAGATION_ONLY, Set.of());
                check(config.status() == MATCH, "configuration did not match");
                check(observed.get(0).runtimeBuild().orElseThrow().artifactSha256()
                        .equals(Optional.of(running.artifactSha256())), "actual artifact digest missing");
                extraCases(scenario);
                yield observed;
            }
            case "wrong-build" -> invoke(scenario, input, MISMATCH, PROPAGATION_ONLY, Set.of("artifactSha256"));
            case "wrong-config" -> invoke(scenario, input, MISMATCH, NOT_SUPPLIED, Set.of("telemetryConfigSha256"));
            case "startup-mismatch" -> invoke(scenario, input, MISMATCH, PROPAGATION_ONLY, Set.of("runtime"));
            case "context-init-return", "context-init-throw" ->
                    brokenContextStorage(scenario, test.equals("context-init-throw"));
            case "denied-build" -> {
                var observed = invoke(scenario, input, UNKNOWN, PROPAGATION_ONLY, Set.of("runtime"));
                for (var observation : observed) {
                    var build = observation.runtimeBuild().orElseThrow();
                    check(build.status() == RuntimeBuildEvidence.Status.RESTRICTED
                            && build.reason() == RuntimeBuildEvidence.Reason.READ_DENIED
                            && build.artifactSha256().isEmpty(), "denied build acquired evidence");
                }
                yield observed;
            }
            default -> throw new AssertionError("unknown test scenario");
        };
        check(!GlobalOpenTelemetry.isSet(), "observation initialized a global SDK");
        System.out.printf("%s %s%n", observations.get(0).operationId(), test);
        for (var observation : observations) {
            System.out.printf("  %s %d ns%n", observation.outcome(), observation.elapsedNanos().orElseThrow());
        }
        var first = observations.get(0);
        var build = first.runtimeBuild().orElseThrow();
        var telemetry = first.telemetryConfiguration();
        System.out.printf("  build=%s identity=%s digest=%s%n", build.status(),
                build.identitySource().map(Enum::name).orElse("-"), build.digestSource().map(Enum::name).orElse("-"));
        System.out.printf("  config=%s selected=%s runtime=%s%n", telemetry.status(),
                telemetry.selectedSource().map(Enum::name).orElse("-"),
                telemetry.runtimeSource().map(Enum::name).orElse("-"));
        System.out.printf("  analysis=%s context=%s%n", first.analysisLink().status(), first.context().status());
    }

    private static List<OperationObservation> brokenContextStorage(Scenario scenario, boolean failWork)
            throws IOException {
        var initializations = new AtomicInteger();
        ContextStorage.addWrapper(storage -> {
            initializations.incrementAndGet();
            throw new AssertionError(ERROR);
        });
        var scope = scenario.scope(2);
        var calls = new AtomicInteger();
        var failure = new IOException(ERROR);
        var caller = Thread.currentThread();
        try {
            String result = OtelContextAdapter.observeOperation(scenario.input(), Optional.of(scope), () -> {
                calls.incrementAndGet();
                check(Thread.currentThread() == caller, "operation ran on a different thread");
                return scenario.batch().run(ARGUMENT, failWork ? failure : null);
            });
            check(!failWork && result.equals(scenario.expected()), "work return changed");
        } catch (IOException caught) {
            check(failWork && caught == failure, "work exception identity changed");
        }
        var observations = scope.observations();
        check(initializations.get() == 1 && calls.get() == 1 && observations.size() == 1,
                "expected one context initialization, work call and observation");
        var observed = observations.get(0);
        check(observed.context().status() == READ_FAILED && observed.context().currentSpan().isEmpty(),
                "broken storage supplied context evidence");
        check(!observed.toString().contains(ERROR), "context or work failure text entered observation");
        check(observed.analysisLink().linkedIndexSha256().equals(Optional.of(INDEX)),
                "context failure invalidated matching build and configuration");
        return observations;
    }

    private static List<OperationObservation> invoke(Scenario scenario, OperationInput input,
            OperationObservation.Verification status, OperationObservation.ContextStatus context, Set<String> fields)
            throws Exception {
        var scope = scenario.scope(2);
        var calls = new AtomicInteger();
        var failure = new IOException(ERROR);
        long before = System.nanoTime();
        String result = OtelContextAdapter.observeOperation(input, Optional.of(scope), () -> {
            calls.incrementAndGet();
            Thread.sleep(2);
            return scenario.batch().run(ARGUMENT, null);
        });
        long end = System.nanoTime();
        check(scenario.expected().equals(result), "work result changed");
        try {
            OtelContextAdapter.observeOperation(input, Optional.of(scope), () -> {
                calls.incrementAndGet();
                return scenario.batch().run(ARGUMENT, failure);
            });
            throw new AssertionError("work did not propagate its checked exception");
        } catch (IOException caught) {
            check(caught == failure, "work exception identity changed");
        }
        var observations = scope.observations();
        check(calls.get() == 2 && observations.size() == 2, "expected one entry per call");
        var completed = observations.get(0);
        check(completed.outcome() == COMPLETED && observations.get(1).outcome() == FAILED, "wrong work outcomes");
        check(completed.elapsedNanos().orElseThrow() >= 1_000_000
                && completed.elapsedNanos().orElseThrow() <= end - before, "wrong elapsed time");
        check(observations.get(1).elapsedNanos().orElseThrow() >= 0, "missing failure timing");
        for (OperationObservation observation : observations) {
            check(observation.operationId().equals(input.operationId()), "wrong operation identifier");
            check(observation.analysisLink().status() == status && observation.analysisLink().fields().equals(fields),
                    "wrong analysis link " + observation.analysisLink());
            check(observation.analysisLink().linkedIndexSha256().equals(status == MATCH
                    ? Optional.of(INDEX) : Optional.empty()), "wrong linked index");
            check(observation.context().status() == context, "wrong context status");
            if (context == PROPAGATION_ONLY) {
                var span = observation.context().currentSpan().orElseThrow();
                check(span.traceId().equals(TRACE) && span.spanId().equals(SPAN)
                        && span.remote() && span.sampled() && !span.recording(), "wrong propagation evidence");
            } else {
                check(observation.context().currentSpan().isEmpty(), "unexpected propagation evidence");
            }
            observation.runtimeBuild().filter(build -> build.status() == RuntimeBuildEvidence.Status.MATCH)
                    .ifPresent(build -> check(
                            build.identitySource().equals(Optional.of(RuntimeBuildEvidence.Source.APPROVED_MANIFEST))
                            && build.digestSource().equals(Optional.of(RuntimeBuildEvidence.Source.ENTRY_CLASS_JAR)),
                            "startup provenance was lost"));
            var config = observation.telemetryConfiguration();
            check(config.selectedSource().equals(config.selectedSha256().map(
                    value -> OperationObservation.ConfigurationSource.SELECTED_CONFIGURATION))
                    && config.runtimeSource().equals(config.runtimeSha256().map(
                    value -> OperationObservation.ConfigurationSource.APPLICATION_CONFIGURATION)),
                    "wrong configuration provenance");
            String rendered = observation.toString();
            for (String withheld : Set.of(ARGUMENT, scenario.expected(), ERROR, scenario.artifact().toString())) {
                check(!rendered.contains(withheld), "private value entered observation");
            }
        }
        return observations;
    }

    private static void extraCases(Scenario scenario) throws Exception {
        var base = scenario.input();
        var config = base.telemetryConfiguration();
        var noBuild = new OperationInput(base.operationId(), base.selectedAnalysis(), Optional.empty(),
                config, base.span(), SYNCHRONOUS);
        check(invoke(scenario, noBuild, UNKNOWN, PROPAGATION_ONLY, Set.of("runtime")).get(0).runtimeBuild().isEmpty(),
                "missing runtime build acquired provenance");
        var noAnalysis = new OperationInput(base.operationId(), Optional.empty(), base.runtimeBuild(),
                config, base.span(), SYNCHRONOUS);
        invoke(scenario, noAnalysis, UNKNOWN, PROPAGATION_ONLY, Set.of("analysis"));
        for (var gap : Set.of(new TelemetryConfiguration(config.selectedSha256(), Optional.empty()),
                              new TelemetryConfiguration(Optional.empty(), config.runtimeSha256()))) {
            var input = new OperationInput(base.operationId(), base.selectedAnalysis(), base.runtimeBuild(),
                    gap, Optional.empty(), SYNCHRONOUS);
            check(invoke(scenario, input, UNKNOWN, NOT_SUPPLIED, Set.of("telemetryConfigSha256"))
                    .get(0).telemetryConfiguration().status() == UNKNOWN, "missing configuration marked as known");
        }
        invoke(scenario, withSpan(base, Span::getInvalid), MATCH, INVALID, Set.of());
        invoke(scenario, withSpan(base, () -> Span.wrap(new AppSpanContext(scenario.artifact().toString(), () -> {}))),
                MATCH, INVALID, Set.of());
        // The launcher omits the class referenced only by the optional context supplier.
        invoke(scenario, withSpan(base, () -> UninstalledSpanProvider.span()), MATCH, READ_FAILED, Set.of());
        invoke(scenario, withSpan(base, BrokenInitializer::span), MATCH, READ_FAILED, Set.of());
        var fatal = new InternalError(ERROR);
        for (Throwable fault : List.of(new IllegalStateException(ERROR), new NoClassDefFoundError(ERROR),
                new AssertionError(ERROR), fatal)) {
            Span unreadable = Span.wrap(new AppSpanContext(TRACE, () -> {
                if (fault instanceof RuntimeException runtime) throw runtime;
                throw (Error) fault;
            }));
            try {
                OtelContextAdapter.capture(new CaptureInput(unreadable, base.selectedAnalysis(),
                        base.runtimeBuild().flatMap(RuntimeBuildEvidence::runtime),
                        config.selectedSha256(), config.runtimeSha256()));
                throw new AssertionError("capture suppressed its original failure");
            } catch (RuntimeException | LinkageError | AssertionError | VirtualMachineError caught) {
                check(caught == fault, "capture changed its original failure");
            }
            if (fault != fatal) invoke(scenario, withSpan(base, () -> unreadable), MATCH, READ_FAILED, Set.of());
        }
        var scope = scenario.scope(1);
        for (boolean context : new boolean[]{true, false}) {
            var input = context ? withSpan(base, () -> { throw fatal; }) : base;
            try {
                OtelContextAdapter.observeOperation(input, Optional.of(scope), () -> {
                    check(!context, "work ran after a fatal context error");
                    throw fatal;
                });
                throw new AssertionError("fatal VM error was suppressed");
            } catch (InternalError caught) {
                check(caught == fatal, "fatal error identity changed");
            }
        }
        check(scope.observations().size() == 1 && scope.observations().stream().allMatch(
                observation -> observation.outcome() == PARTIAL && observation.elapsedNanos().isEmpty()),
                "only an entered call should retain a partial observation");
        asyncAndInFlight(scenario);
    }

    private static OperationInput withSpan(OperationInput input, Supplier<Span> span) {
        return new OperationInput(input.operationId(), input.selectedAnalysis(), input.runtimeBuild(),
                input.telemetryConfiguration(), Optional.of(span), input.completion());
    }

    private static void asyncAndInFlight(Scenario scenario) throws Exception {
        var scope = scenario.scope(6);
        var base = scenario.input();
        var completion = new CompletableFuture<String>();
        var future = new FutureTask<>(() -> scenario.expected());
        check(OtelContextAdapter.observeOperation(base, Optional.of(scope), () -> completion) == completion,
                "completion stage changed");
        check(OtelContextAdapter.observeOperation(base, Optional.of(scope), () -> future) == future
                && !future.isDone(), "future was replaced or run");
        Flow.Publisher<String> publisher = subscriber -> {
            throw new AssertionError("adapter subscribed to returned publisher");
        };
        check(OtelContextAdapter.observeOperation(base, Optional.of(scope), () -> publisher) == publisher,
                "publisher was replaced");
        var declaredAsync = new OperationInput(base.operationId(), base.selectedAnalysis(), base.runtimeBuild(),
                base.telemetryConfiguration(), base.span(), ASYNCHRONOUS);
        check(OtelContextAdapter.observeOperation(declaredAsync, Optional.of(scope), () -> null) == null,
                "declared async result changed");
        completion.completeExceptionally(new IOException(ERROR));
        check(scope.observations().size() == 4 && scope.observations().stream().allMatch(
                observation -> observation.outcome() == UNSUPPORTED && observation.elapsedNanos().isEmpty()),
                "asynchronous handoff was turned into a terminal result");
        var value = new Object();
        check(OtelContextAdapter.observeOperation(base, Optional.of(scope), () -> value) == value,
                "synchronous return object was replaced");

        var entered = new CountDownLatch(1);
        var release = new CountDownLatch(1);
        var executor = Executors.newSingleThreadExecutor();
        try {
            var running = executor.submit(() -> OtelContextAdapter.observeOperation(base, Optional.of(scope), () -> {
                entered.countDown();
                check(release.await(5, TimeUnit.SECONDS), "timed out waiting to release worker");
                return scenario.batch().run(ARGUMENT, null);
            }));
            check(entered.await(5, TimeUnit.SECONDS), "work never began");
            var partial = scope.observations().get(5);
            check(partial.outcome() == PARTIAL && partial.elapsedNanos().isEmpty(), "start became completion");
            release.countDown();
            check(running.get(5, TimeUnit.SECONDS).equals(scenario.expected()), "worker return changed");
            check(scope.observations().size() == 6 && scope.observations().get(5).outcome() == COMPLETED
                    && partial.outcome() == PARTIAL, "completion must update the same entry and preserve snapshots");
        } finally {
            release.countDown();
            executor.shutdownNow();
        }
    }

    private static void scopeDenial(Scenario scenario) throws IOException {
        var rejected = new LocalScope(Set.of("different-operation"), 1);
        var full = scenario.scope(1);
        OtelContextAdapter.observeOperation(scenario.input(), Optional.of(full), () -> null);
        var contextReads = new AtomicInteger();
        var sentinel = withSpan(scenario.input(), () -> {
            contextReads.incrementAndGet();
            return Span.getInvalid();
        });
        var original = full.observations();
        for (Optional<LocalScope> scope : Set.of(Optional.<LocalScope>empty(), Optional.of(rejected), Optional.of(full))) {
            var calls = new AtomicInteger();
            var failure = new IOException(ERROR);
            check(OtelContextAdapter.observeOperation(sentinel, scope, () -> {
                calls.incrementAndGet();
                return scenario.batch().run(ARGUMENT, null);
            }).equals(scenario.expected()), "scope denial changed work result");
            try {
                OtelContextAdapter.observeOperation(sentinel, scope, () -> {
                    calls.incrementAndGet();
                    return scenario.batch().run(ARGUMENT, failure);
                });
                throw new AssertionError("scope denial suppressed work failure");
            } catch (IOException caught) {
                check(caught == failure, "scope denial changed work failure");
            }
            check(calls.get() == 2, "scope denial re-ran work");
        }
        check(contextReads.get() == 0, "scope denial read the optional context");
        check(rejected.observations().isEmpty() && full.observations().equals(original), "scope denial retained evidence");
    }

    private static void check(boolean condition, String message) {
        if (!condition) throw new AssertionError(message);
    }

    private record AppSpanContext(String traceId, Runnable onRead) implements SpanContext {
        @Override public String getTraceId() {
            onRead.run();
            return traceId;
        }
        @Override public String getSpanId() { return SPAN; }
        @Override public TraceFlags getTraceFlags() { return TraceFlags.getDefault(); }
        @Override public TraceState getTraceState() { return TraceState.getDefault(); }
        @Override public boolean isRemote() { return false; }
        @Override public boolean isValid() { return true; }
    }

    private static final class BrokenInitializer {
        private static final Span SPAN = initialize();
        private static Span initialize() { throw new IllegalStateException(ERROR); }
        private static Span span() { return SPAN; }
    }
}

final class UninstalledSpanProvider {
    static Span span() { return Span.current(); }
}
