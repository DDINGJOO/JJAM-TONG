package io.jjamtong.evidence;

import java.io.IOException;
import java.nio.file.Path;

/** Caller-supplied identity of one final artifact; this is not provenance attestation. */
public record BuildIdentity(
        String repository, String revision, String build, String module, String artifactSha256) {
    public BuildIdentity {
        repository = IdentityChecks.identifier(repository, "repository");
        revision = IdentityChecks.identifier(revision, "revision");
        build = IdentityChecks.identifier(build, "build");
        module = IdentityChecks.identifier(module, "module");
        artifactSha256 = IdentityChecks.digest(artifactSha256, "artifactSha256");
    }

    /**
     * Build an identity by hashing the supplied, completed artifact. The caller must keep it
     * unchanged while reading and provide the other identity fields. In a linked runtime image,
     * the digest describes the supplied artifact, without attesting to the code currently loaded.
     */
    public static BuildIdentity fromArtifact(String repository, String revision, String build,
                                             String module, Path artifact) throws IOException {
        return new BuildIdentity(repository, revision, build, module, ArtifactDigests.sha256(artifact));
    }
}
