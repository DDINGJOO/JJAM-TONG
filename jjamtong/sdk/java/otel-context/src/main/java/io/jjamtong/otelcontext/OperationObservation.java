package io.jjamtong.otelcontext;

import io.jjamtong.evidence.AnalysisIdentity;
import io.jjamtong.evidence.BuildIdentity;
import io.jjamtong.evidence.EvidenceLinker;
import io.jjamtong.evidence.RuntimeBuildEvidence;
import java.util.ArrayList;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Objects;
import java.util.Optional;
import java.util.OptionalLong;
import java.util.Set;
import java.util.regex.Pattern;

/** Immutable snapshot of one explicitly wrapped invocation and its independent evidence. */
public record OperationObservation(String operationId, Outcome outcome, OptionalLong elapsedNanos,
                                   Optional<BuildEvidence> runtimeBuild,
                                   TelemetryConfiguration telemetryConfiguration,
                                   AnalysisLink analysisLink, ContextEvidence context) {
    private static final Pattern ID = Pattern.compile("[A-Za-z0-9][A-Za-z0-9._-]{0,95}");

    public enum Outcome { PARTIAL, COMPLETED, FAILED, UNSUPPORTED }

    public enum Verification { MATCH, MISMATCH, UNKNOWN }

    public enum ContextStatus { NOT_SUPPLIED, INVALID, READ_FAILED, PROPAGATION_ONLY, RECORDING_CONTEXT }

    public enum ConfigurationSource { SELECTED_CONFIGURATION, APPLICATION_CONFIGURATION }

    /** Startup check status, provenance and measured digest. Filesystem paths are never carried forward. */
    public record BuildEvidence(RuntimeBuildEvidence.Status status, RuntimeBuildEvidence.Reason reason,
                                Optional<RuntimeBuildEvidence.Source> identitySource,
                                Optional<RuntimeBuildEvidence.Source> digestSource,
                                Optional<String> artifactSha256) {
        private static BuildEvidence from(RuntimeBuildEvidence evidence) {
            return new BuildEvidence(evidence.status(), evidence.reason(), evidence.identitySource(),
                    evidence.digestSource(), evidence.runtime().map(BuildIdentity::artifactSha256));
        }
    }

    /** App-supplied fingerprints of the selected and effective telemetry configurations. */
    public record TelemetryConfiguration(Optional<String> selectedSha256, Optional<String> runtimeSha256) {
        public TelemetryConfiguration {
            selectedSha256 = selectedSha256.map(OtelContextAdapter::digest);
            runtimeSha256 = runtimeSha256.map(OtelContextAdapter::digest);
        }

        public Verification status() {
            if (selectedSha256.isEmpty() || runtimeSha256.isEmpty()) return Verification.UNKNOWN;
            return selectedSha256.equals(runtimeSha256) ? Verification.MATCH : Verification.MISMATCH;
        }

        public Optional<ConfigurationSource> selectedSource() {
            return selectedSha256.map(ignored -> ConfigurationSource.SELECTED_CONFIGURATION);
        }

        public Optional<ConfigurationSource> runtimeSource() {
            return runtimeSha256.map(ignored -> ConfigurationSource.APPLICATION_CONFIGURATION);
        }
    }

    public record AnalysisLink(Verification status, Set<String> fields, Optional<String> linkedIndexSha256) {
        public AnalysisLink {
            fields = Set.copyOf(fields);
        }
    }

    public record ContextEvidence(ContextStatus status, Optional<ContextCapture.CurrentSpan> currentSpan) {
        static ContextEvidence unavailable(ContextStatus status) {
            return new ContextEvidence(status, Optional.empty());
        }
    }

    /** Bounded, process-local retention. The app shares access by sharing this scope instance. */
    public static final class LocalScope {
        private final Set<String> allowedOperations;
        private final int capacity;
        private final List<Entry> entries = new ArrayList<>();

        public LocalScope(Set<String> allowedOperations, int capacity) {
            this.allowedOperations = Set.copyOf(allowedOperations);
            this.allowedOperations.forEach(OperationObservation::validateId);
            if (capacity < 1) throw new IllegalArgumentException("capacity must be positive");
            this.capacity = capacity;
        }

        /** One snapshot per admitted call, in admission order. */
        public synchronized List<OperationObservation> observations() {
            return entries.stream().map(entry -> entry.observation).filter(Objects::nonNull).toList();
        }

        synchronized Entry reserve(String operationId) {
            if (!allowedOperations.contains(operationId) || entries.size() == capacity) return null;
            Entry entry = new Entry();
            entries.add(entry);
            return entry;
        }

        synchronized void discard(Entry entry) {
            entries.remove(entry);
        }
    }

    static final class Entry {
        volatile OperationObservation observation;
    }

    static void validateId(String operationId) {
        if (!ID.matcher(Objects.requireNonNull(operationId, "operationId")).matches()) {
            throw new IllegalArgumentException("operationId must be a short, path-free identifier");
        }
    }

    static OperationObservation started(OtelContextAdapter.OperationInput input, ContextEvidence context) {
        var build = input.runtimeBuild();
        var comparison = EvidenceLinker.compare(input.selectedAnalysis(), build.flatMap(RuntimeBuildEvidence::runtime));
        var configuration = input.telemetryConfiguration();
        var fields = new LinkedHashSet<>(comparison.fields());
        if (configuration.status() != Verification.MATCH) fields.add("telemetryConfigSha256");
        boolean startupMismatch = build.filter(evidence -> evidence.status() == RuntimeBuildEvidence.Status.MISMATCH)
                .isPresent();
        Verification status = Verification.UNKNOWN;
        if (startupMismatch || comparison.status() == EvidenceLinker.Status.MISMATCH
                || configuration.status() == Verification.MISMATCH) {
            status = Verification.MISMATCH;
        } else if (comparison.status() == EvidenceLinker.Status.MATCH && configuration.status() == Verification.MATCH) {
            status = Verification.MATCH;
        }
        Optional<String> index = status == Verification.MATCH
                ? input.selectedAnalysis().map(AnalysisIdentity::indexSha256) : Optional.empty();
        return new OperationObservation(input.operationId(), Outcome.PARTIAL, OptionalLong.empty(),
                build.map(BuildEvidence::from), configuration, new AnalysisLink(status, fields, index), context);
    }

    OperationObservation finished(Outcome result, OptionalLong elapsed) {
        return new OperationObservation(operationId, result, elapsed, runtimeBuild,
                telemetryConfiguration, analysisLink, context);
    }
}
