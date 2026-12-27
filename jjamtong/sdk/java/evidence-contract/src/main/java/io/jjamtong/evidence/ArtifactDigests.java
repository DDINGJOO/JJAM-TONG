package io.jjamtong.evidence;

import java.io.IOException;
import java.io.InputStream;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.HexFormat;

public final class ArtifactDigests {
    private ArtifactDigests() {}

    /** Hash a completed, quiescent artifact. The caller must prevent concurrent modification. */
    public static String sha256(Path artifact) throws IOException {
        try (InputStream input = Files.newInputStream(artifact)) {
            return sha256(input, Long.MAX_VALUE);
        }
    }

    static String sha256(InputStream input, long remaining) throws IOException {
        final MessageDigest digest;
        try {
            digest = MessageDigest.getInstance("SHA-256");
        } catch (NoSuchAlgorithmException impossible) {
            throw new IllegalStateException("Required Java SHA-256 algorithm unavailable", impossible);
        }
        byte[] buffer = new byte[8192];
        while (remaining > 0) {
            int read = input.read(buffer, 0, (int) Math.min(remaining, buffer.length));
            if (read == -1) break;
            digest.update(buffer, 0, read);
            remaining -= read;
        }
        return HexFormat.of().formatHex(digest.digest());
    }
}
