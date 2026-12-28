package io.jjamtong.evidence;

import java.io.IOException;
import java.net.URISyntaxException;
import java.net.URL;
import java.nio.channels.Channels;
import java.nio.channels.FileChannel;
import java.nio.file.AccessDeniedException;
import java.nio.file.FileSystems;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.nio.file.StandardOpenOption;
import java.nio.file.attribute.BasicFileAttributes;
import java.security.CodeSource;
import java.util.Objects;
import java.util.Optional;

/** Startup check for one immutable local application JAR, under the caller's read decision. */
public final class RuntimeBuildEvidence {
    public enum Status { MATCH, MISMATCH, UNKNOWN, RESTRICTED, PARTIAL, UNSUPPORTED }
    public enum Reason {
        VERIFIED, READ_DENIED, MISSING_APPROVAL, MISSING_SOURCE, LOADER, SOURCE_FORMAT,
        LOCATION_MISMATCH, DIGEST_MISMATCH, BYTE_LIMIT, READ_INCOMPLETE
    }
    public enum Source { APPROVED_MANIFEST, ENTRY_CLASS_JAR }

    private final Status status;
    private final Reason reason;
    private final BuildIdentity runtime;

    private RuntimeBuildEvidence(Status status, Reason reason, BuildIdentity runtime) {
        this.status = status;
        this.reason = reason;
        this.runtime = runtime;
    }

    public Status status() { return status; }
    public Reason reason() { return reason; }
    public Optional<BuildIdentity> runtime() { return Optional.ofNullable(runtime); }

    /** Repository, revision, build and module are assertions from the approved manifest. */
    public Optional<Source> identitySource() {
        return runtime().map(ignored -> Source.APPROVED_MANIFEST);
    }

    /** Only the final artifact digest is measured at startup. */
    public Optional<Source> digestSource() {
        return runtime().map(ignored -> Source.ENTRY_CLASS_JAR);
    }

    private static RuntimeBuildEvidence failure(Status status, Reason reason) {
        return new RuntimeBuildEvidence(status, reason, null);
    }

    static RuntimeBuildEvidence verify(Class<?> entry, Path approvedJar, Optional<BuildIdentity> manifest,
                                       boolean readAllowed, long maxBytes) {
        if (!readAllowed) return failure(Status.RESTRICTED, Reason.READ_DENIED);
        if (manifest == null || manifest.isEmpty() || approvedJar == null) {
            return failure(Status.UNKNOWN, Reason.MISSING_APPROVAL);
        }
        if (entry == null) return failure(Status.UNKNOWN, Reason.MISSING_SOURCE);
        try {
            ClassLoader loader = entry.getClassLoader();
            if (loader == null) return failure(Status.UNKNOWN, Reason.MISSING_SOURCE);
            if (loader != ClassLoader.getSystemClassLoader()
                    || loader.getClass().getModule() != Object.class.getModule()) {
                return failure(Status.UNSUPPORTED, Reason.LOADER);
            }
            CodeSource source = entry.getProtectionDomain().getCodeSource();
            URL location = source == null ? null : source.getLocation();
            if (location == null) return failure(Status.UNKNOWN, Reason.MISSING_SOURCE);
            if (!"file".equals(location.getProtocol()) || location.getPath().endsWith("/")
                    || approvedJar.getFileSystem() != FileSystems.getDefault()) {
                return failure(Status.UNSUPPORTED, Reason.SOURCE_FORMAT);
            }
            // Match before any filesystem probe. Do not follow aliases to authorize another path.
            Path jar = approvedJar.toAbsolutePath();
            if (!jar.equals(jar.normalize()) || !jar.equals(Path.of(location.toURI()))) {
                return failure(Status.MISMATCH, Reason.LOCATION_MISMATCH);
            }
            if (maxBytes <= 0) return failure(Status.PARTIAL, Reason.BYTE_LIMIT);
            return measure(jar, manifest.orElseThrow(), maxBytes);
        } catch (AccessDeniedException | SecurityException denied) {
            return failure(Status.RESTRICTED, Reason.READ_DENIED);
        } catch (IOException interrupted) {
            return failure(Status.PARTIAL, Reason.READ_INCOMPLETE);
        } catch (URISyntaxException | IllegalArgumentException | UnsupportedOperationException unsupported) {
            return failure(Status.UNSUPPORTED, Reason.SOURCE_FORMAT);
        }
    }

    private static RuntimeBuildEvidence measure(Path jar, BuildIdentity expected, long maxBytes) throws IOException {
        Path current = jar.getRoot();
        for (Path name : jar) {
            current = current.resolve(name);
            if (Files.isSymbolicLink(current)) return failure(Status.RESTRICTED, Reason.READ_DENIED);
        }
        BasicFileAttributes before = attributes(jar);
        if (!before.isRegularFile()) return failure(Status.UNSUPPORTED, Reason.SOURCE_FORMAT);
        if (before.size() > maxBytes) return failure(Status.PARTIAL, Reason.BYTE_LIMIT);
        String measured;
        try (FileChannel channel = FileChannel.open(jar, StandardOpenOption.READ, LinkOption.NOFOLLOW_LINKS)) {
            measured = ArtifactDigests.sha256(Channels.newInputStream(channel), before.size());
            BasicFileAttributes after = attributes(jar);
            if (Thread.currentThread().isInterrupted() || channel.position() != before.size()
                    || channel.size() != before.size() || after.size() != before.size()
                    || !Objects.equals(before.fileKey(), after.fileKey())
                    || !before.lastModifiedTime().equals(after.lastModifiedTime())) {
                return failure(Status.PARTIAL, Reason.READ_INCOMPLETE);
            }
        }
        if (!measured.equals(expected.artifactSha256())) return failure(Status.MISMATCH, Reason.DIGEST_MISMATCH);
        BuildIdentity identity = new BuildIdentity(expected.repository(), expected.revision(), expected.build(),
                                                   expected.module(), measured);
        return new RuntimeBuildEvidence(Status.MATCH, Reason.VERIFIED, identity);
    }

    private static BasicFileAttributes attributes(Path path) throws IOException {
        return Files.readAttributes(path, BasicFileAttributes.class, LinkOption.NOFOLLOW_LINKS);
    }
}
