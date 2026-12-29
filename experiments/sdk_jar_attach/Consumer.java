package sample.attach;

import io.jjamtong.evidence.EvidenceLinker;
import java.io.ByteArrayInputStream;
import java.io.IOException;
import java.net.JarURLConnection;
import java.net.URISyntaxException;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.NoSuchFileException;
import java.nio.file.Path;
import java.nio.file.attribute.BasicFileAttributes;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.HashMap;
import java.util.HexFormat;
import java.util.Map;
import java.util.Optional;
import java.util.zip.ZipEntry;
import java.util.zip.ZipInputStream;

public final class Consumer {
    private static final Path ATTACHED_JAR = Path.of("lib", "evidence-contract.jar");
    private static final int MAX_JAR_BYTES = 16 * 1024 * 1024;
    private static final int MAX_EXPANDED_BYTES = 64 * 1024 * 1024;

    private Consumer() {}

    public static void main(String[] args) {
        System.exit(report(args.length == 1 ? args[0] : null));
    }

    public static int report(String approvedSha256) {
        if (approvedSha256 == null || !approvedSha256.matches("[0-9a-fA-F]{64}")) {
            return unconfirmed("approval-unavailable");
        }

        Path project = Path.of("").toAbsolutePath();
        Path approvedJar = project.resolve(ATTACHED_JAR);
        try {
            if (!Files.isDirectory(approvedJar.getParent(), LinkOption.NOFOLLOW_LINKS)) {
                return unconfirmed("jar-unavailable");
            }
            var before = attributes(approvedJar);
            if (!before.isRegularFile()) {
                return unconfirmed("jar-unavailable");
            }
            byte[] archive;
            try (var input = Files.newInputStream(approvedJar, LinkOption.NOFOLLOW_LINKS)) {
                archive = input.readNBytes(MAX_JAR_BYTES + 1);
            }
            if (archive.length > MAX_JAR_BYTES) {
                return unconfirmed("byte-limit");
            }
            String digest = HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(archive));
            if (!digest.equalsIgnoreCase(approvedSha256)) {
                return unconfirmed("sha256-mismatch");
            }

            // Check the classpath selection. This URL establishes only the
            // expected location, since the system loader could have cached a different JAR.
            var resource = ClassLoader.getSystemResource("io/jjamtong/evidence/EvidenceLinker.class");
            if (resource == null) {
                return unconfirmed("classpath-load-failed");
            }
            if (!"jar".equals(resource.getProtocol())
                    || !(resource.openConnection() instanceof JarURLConnection jarResource)
                    || !"file".equals(jarResource.getJarFileURL().getProtocol())
                    || !approvedJar.equals(Path.of(jarResource.getJarFileURL().toURI()))) {
                return unconfirmed("unexpected-code-source");
            }

            String status = new SnapshotLoader(archive).callSdk();
            var after = attributes(approvedJar);
            if (!after.isRegularFile() || !java.util.Objects.equals(before.fileKey(), after.fileKey())
                    || before.size() != after.size()
                    || !before.lastModifiedTime().equals(after.lastModifiedTime())) {
                return unconfirmed("jar-changed");
            }
            // Providers without a file key can attest content, not continuous file identity.
            if (before.fileKey() == null) {
                try (var input = Files.newInputStream(approvedJar, LinkOption.NOFOLLOW_LINKS)) {
                    if (!java.util.Arrays.equals(archive, input.readNBytes(MAX_JAR_BYTES + 1))) {
                        return unconfirmed("jar-changed");
                    }
                }
            }
            System.out.println("sdkStatus=" + status);
            System.out.println("loadedJar=" + ATTACHED_JAR.toString().replace(java.io.File.separatorChar, '/'));
            System.out.println("loadedSha256=" + digest);
            return 0;
        } catch (NoSuchFileException unavailable) {
            return unconfirmed("jar-unavailable");
        } catch (IOException | SecurityException unavailable) {
            return unconfirmed("jar-unreadable");
        } catch (URISyntaxException | IllegalArgumentException unavailable) {
            return unconfirmed("unexpected-code-source");
        } catch (ReflectiveOperationException | NoSuchAlgorithmException | LinkageError unavailable) {
            return unconfirmed("classpath-load-failed");
        }
    }

    private static BasicFileAttributes attributes(Path jar) throws IOException {
        return Files.readAttributes(jar, BasicFileAttributes.class, LinkOption.NOFOLLOW_LINKS);
    }

    private static final class SnapshotLoader extends ClassLoader {
        private final Map<String, byte[]> classes = new HashMap<>();

        SnapshotLoader(byte[] archive) throws IOException {
            // The platform loader provides JDK classes and cannot supply the
            // application's preloaded copy of the SDK.
            super(ClassLoader.getPlatformClassLoader());
            int remaining = MAX_EXPANDED_BYTES;
            try (var entries = new ZipInputStream(new ByteArrayInputStream(archive))) {
                for (ZipEntry entry; (entry = entries.getNextEntry()) != null; ) {
                    byte[] bytes = entries.readNBytes(remaining + 1);
                    remaining -= bytes.length;
                    if (remaining < 0) {
                        throw new IOException("Expanded JAR exceeds the limit");
                    }
                    String name = entry.getName();
                    if (name.endsWith(".class") && !name.startsWith("META-INF/")) {
                        if (classes.putIfAbsent(name, bytes) != null) {
                            throw new IOException("Duplicate class entry");
                        }
                    }
                }
            }
        }

        @Override
        protected Class<?> findClass(String name) throws ClassNotFoundException {
            byte[] bytes = classes.get(name.replace('.', '/') + ".class");
            if (bytes == null) {
                throw new ClassNotFoundException(name);
            }
            return defineClass(name, bytes, 0, bytes.length);
        }

        String callSdk() throws IOException, ReflectiveOperationException {
            // Define the app's compiled call in the same loader as the SDK it uses.
            try (var input = Consumer.class.getResourceAsStream("Consumer$SdkCall.class")) {
                if (input == null) {
                    throw new ClassNotFoundException(SdkCall.class.getName());
                }
                byte[] bytes = input.readAllBytes();
                Class<?> call = defineClass(SdkCall.class.getName(), bytes, 0, bytes.length);
                return (String) call.getMethod("status").invoke(null);
            }
        }
    }

    public static final class SdkCall {
        private SdkCall() {}

        public static String status() {
            if (EvidenceLinker.class.getClassLoader() != SdkCall.class.getClassLoader()) {
                throw new LinkageError("SDK class came from outside the snapshot");
            }
            return EvidenceLinker.compare(Optional.empty(), Optional.empty()).status().name();
        }
    }

    private static int unconfirmed(String reason) {
        System.out.println("status=UNKNOWN reason=" + reason);
        return 1;
    }
}
