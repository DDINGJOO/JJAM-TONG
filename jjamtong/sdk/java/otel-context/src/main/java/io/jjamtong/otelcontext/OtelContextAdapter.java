package io.jjamtong.otelcontext;

import io.jjamtong.evidence.AnalysisIdentity;
import io.jjamtong.evidence.BuildIdentity;
import io.jjamtong.evidence.EvidenceLinker;
import io.jjamtong.evidence.RuntimeBuildEvidence;
import io.opentelemetry.api.trace.Span;
import io.opentelemetry.api.trace.SpanContext;
import io.opentelemetry.api.trace.SpanId;
import io.opentelemetry.api.trace.TraceId;
import java.util.LinkedHashSet;
import java.util.Locale;
import java.util.Objects;
import java.util.Optional;
import java.util.OptionalLong;
import java.util.Set;
import java.util.concurrent.CompletionStage;
import java.util.concurrent.Flow;
import java.util.concurrent.Future;
import java.util.function.Supplier;

/**
 * Reads supplied API context and observes explicitly wrapped operations in app-owned memory.
 */
public final class OtelContextAdapter {
    private static final String CONFIG_FIELD = "telemetryConfigSha256";
    private static final String CONTEXT_FIELD = "runtimeContext";

    private OtelContextAdapter() {}

    /** Capture the supplied span as a context candidate; never attests the current thread or execution. */
    public static ContextCapture capture(CaptureInput input) {
        Objects.requireNonNull(input, "input");
        Optional<ContextCapture.CurrentSpan> current = readSpan(input.span());

        EvidenceLinker.Result comparison = EvidenceLinker.compare(
                input.selectedAnalysis(), input.runtimeBuild());
        Set<String> fields = new LinkedHashSet<>(comparison.fields());
        Optional<String> selectedConfig = input.selectedTelemetryConfigSha256();
        if (selectedConfig.isEmpty() || input.runtimeConfigSha256().isEmpty()) {
            fields.add(CONFIG_FIELD);
        } else if (!selectedConfig.orElseThrow().equals(input.runtimeConfigSha256().orElseThrow())) {
            fields.add(CONFIG_FIELD);
        }
        if (current.isEmpty()) fields.add(CONTEXT_FIELD);

        ContextCapture.Status status;
        if (current.isEmpty() || comparison.status() == EvidenceLinker.Status.UNRESOLVED
                || selectedConfig.isEmpty() || input.runtimeConfigSha256().isEmpty()) {
            status = ContextCapture.Status.UNRESOLVED;
        } else if (comparison.status() == EvidenceLinker.Status.MISMATCH
                || !selectedConfig.orElseThrow().equals(input.runtimeConfigSha256().orElseThrow())) {
            status = ContextCapture.Status.MISMATCH;
        } else {
            status = ContextCapture.Status.CONTEXT_AVAILABLE;
        }
        Optional<AnalysisIdentity> linked = status == ContextCapture.Status.CONTEXT_AVAILABLE
                ? input.selectedAnalysis() : Optional.empty();
        return new ContextCapture(status, fields, current, comparison, selectedConfig,
                input.runtimeConfigSha256(), linked);
    }

    /** Run the work on the caller's thread, preserving its return value or throwable. */
    public static <T, E extends Throwable> T observeOperation(OperationInput input,
            Optional<OperationObservation.LocalScope> scope, Operation<T, E> work) throws E {
        Objects.requireNonNull(input, "input");
        Objects.requireNonNull(scope, "scope");
        Objects.requireNonNull(work, "work");
        var entry = scope.map(local -> local.reserve(input.operationId())).orElse(null);
        if (entry == null) return work.run();

        OperationObservation started;
        try {
            started = OperationObservation.started(input, readOperationContext(input.span()));
        } catch (RuntimeException | Error failure) {
            scope.orElseThrow().discard(entry);
            throw failure;
        }
        entry.observation = started;
        long startNanos = System.nanoTime();
        T result;
        try {
            result = work.run();
        } catch (VirtualMachineError | ThreadDeath fatal) {
            throw fatal;
        } catch (Throwable failure) {
            entry.observation = started.finished(OperationObservation.Outcome.FAILED, elapsed(startNanos));
            throw failure;
        }
        OptionalLong elapsed = elapsed(startNanos);
        if (input.completion() == Completion.ASYNCHRONOUS || result instanceof CompletionStage<?>
                || result instanceof Future<?> || result instanceof Flow.Publisher<?>) {
            entry.observation = started.finished(OperationObservation.Outcome.UNSUPPORTED, OptionalLong.empty());
        } else {
            entry.observation = started.finished(OperationObservation.Outcome.COMPLETED, elapsed);
        }
        return result;
    }

    @FunctionalInterface
    public interface Operation<T, E extends Throwable> {
        T run() throws E;
    }

    public enum Completion { SYNCHRONOUS, ASYNCHRONOUS }

    /** Optional context is resolved only for an admitted observation, before the operation is timed. */
    public record OperationInput(String operationId, Optional<AnalysisIdentity> selectedAnalysis,
                                 Optional<RuntimeBuildEvidence> runtimeBuild,
                                 OperationObservation.TelemetryConfiguration telemetryConfiguration,
                                 Optional<Supplier<Span>> span, Completion completion) {
        public OperationInput {
            OperationObservation.validateId(operationId);
            Objects.requireNonNull(selectedAnalysis, "selectedAnalysis");
            Objects.requireNonNull(runtimeBuild, "runtimeBuild");
            Objects.requireNonNull(telemetryConfiguration, "telemetryConfiguration");
            Objects.requireNonNull(span, "span");
            Objects.requireNonNull(completion, "completion");
        }
    }

    private static OptionalLong elapsed(long startNanos) {
        return OptionalLong.of(System.nanoTime() - startNanos);
    }

    private static OperationObservation.ContextEvidence readOperationContext(Optional<Supplier<Span>> span) {
        if (span.isEmpty()) {
            return OperationObservation.ContextEvidence.unavailable(OperationObservation.ContextStatus.NOT_SUPPLIED);
        }
        try {
            var current = readSpan(span.orElseThrow().get());
            if (current.isPresent()) {
                var value = current.orElseThrow();
                if (TraceId.isValid(value.traceId()) && SpanId.isValid(value.spanId())) {
                    return new OperationObservation.ContextEvidence(value.recording()
                            ? OperationObservation.ContextStatus.RECORDING_CONTEXT
                            : OperationObservation.ContextStatus.PROPAGATION_ONLY, current);
                }
            }
            return OperationObservation.ContextEvidence.unavailable(OperationObservation.ContextStatus.INVALID);
        } catch (VirtualMachineError | ThreadDeath fatal) {
            throw fatal;
        } catch (RuntimeException | Error unavailable) {
            return OperationObservation.ContextEvidence.unavailable(OperationObservation.ContextStatus.READ_FAILED);
        }
    }

    private static Optional<ContextCapture.CurrentSpan> readSpan(Span span) {
        SpanContext spanContext = span.getSpanContext();
        return spanContext.isValid()
                ? Optional.of(new ContextCapture.CurrentSpan(
                        spanContext.getTraceId(), spanContext.getSpanId(), spanContext.isRemote(),
                        spanContext.isSampled(), span.isRecording()))
                : Optional.empty();
    }

    /** Explicit caller-owned inputs; absent identities remain absent rather than receiving synthetic values. */
    public record CaptureInput(Span span, Optional<AnalysisIdentity> selectedAnalysis,
                               Optional<BuildIdentity> runtimeBuild,
                               Optional<String> selectedTelemetryConfigSha256,
                               Optional<String> runtimeConfigSha256) {
        public CaptureInput {
            Objects.requireNonNull(span, "span");
            Objects.requireNonNull(selectedAnalysis, "selectedAnalysis");
            Objects.requireNonNull(runtimeBuild, "runtimeBuild");
            Objects.requireNonNull(selectedTelemetryConfigSha256, "selectedTelemetryConfigSha256");
            Objects.requireNonNull(runtimeConfigSha256, "runtimeConfigSha256");
            selectedTelemetryConfigSha256 = selectedTelemetryConfigSha256.map(OtelContextAdapter::digest);
            runtimeConfigSha256 = runtimeConfigSha256.map(OtelContextAdapter::digest);
        }
    }

    static String digest(String value) {
        Objects.requireNonNull(value, "runtimeConfigSha256");
        if (!value.matches("[0-9a-fA-F]{64}")) {
            throw new IllegalArgumentException("runtimeConfigSha256 must be a SHA-256 hex digest");
        }
        return value.toLowerCase(Locale.ROOT);
    }
}
