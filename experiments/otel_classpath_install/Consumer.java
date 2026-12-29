package sample.otelinstall;

import io.jjamtong.evidence.AnalysisIdentity;
import io.jjamtong.evidence.BuildIdentity;
import io.jjamtong.otelcontext.OtelContextAdapter;
import io.opentelemetry.api.trace.Span;
import io.opentelemetry.api.trace.SpanContext;
import io.opentelemetry.api.trace.TraceFlags;
import io.opentelemetry.api.trace.TraceState;
import io.opentelemetry.context.Scope;
import java.io.ByteArrayInputStream;
import java.io.File;
import java.io.IOException;
import java.net.JarURLConnection;
import java.net.URI;
import java.net.URISyntaxException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.security.CodeSource;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.security.SecureClassLoader;
import java.security.cert.Certificate;
import java.util.HashMap;
import java.util.HexFormat;
import java.util.Map;
import java.util.Optional;
import java.util.jar.Attributes;
import java.util.jar.JarInputStream;
import java.util.regex.Pattern;

public final class Consumer {
    private static final String[] ROLES = {
        "otel-context", "evidence-contract", "otel-api", "otel-context-api", "otel-common"
    };
    private static final String[][] REQUIRED_CLASSES = {
        {"io.jjamtong.otelcontext.OtelContextAdapter", "io.jjamtong.otelcontext.OtelContextAdapter$CaptureInput",
         "io.jjamtong.otelcontext.ContextCapture", "io.jjamtong.otelcontext.ContextCapture$Status"},
        {"io.jjamtong.evidence.EvidenceLinker", "io.jjamtong.evidence.BuildIdentity",
         "io.jjamtong.evidence.AnalysisIdentity"},
        {"io.opentelemetry.api.trace.Span", "io.opentelemetry.api.trace.SpanContext",
         "io.opentelemetry.api.trace.TraceFlags", "io.opentelemetry.api.trace.TraceState"},
        {"io.opentelemetry.context.Context", "io.opentelemetry.context.Scope"},
        {"io.opentelemetry.common.ComponentLoader"}
    };
    private static final int MAX_JAR = 16 * 1024 * 1024;
    private static final int MAX_EXPANDED = 64 * 1024 * 1024;

    private Consumer() {}

    public static void main(String[] args) {
        if (report(args) != 0) {
            System.exit(1);
        }
    }

    private static int report(String[] args) {
        boolean check = args.length > 0 && args[0].equals("--check");
        boolean snapshot = args.length > 0 && args[0].equals("--snapshot");
        int first = check || snapshot ? 1 : 0;
        int stride = snapshot ? 3 : 2;
        if (args.length != first + 1 + stride * ROLES.length
                || !args[first].matches("[A-Za-z0-9][A-Za-z0-9._/@+-]{0,49}")) {
            return unconfirmed("approval-unavailable");
        }
        try {
            var loader = new SnapshotLoader();
            var snapshots = new Snapshot[ROLES.length];
            var origins = new Path[ROLES.length];
            for (int i = 0; i < ROLES.length; i++) {
                int index = first + 1 + stride * i;
                Path path = Path.of(args[index]);
                // Snapshot origins are labels supplied by the launcher after
                // reading the installed JARs. Only the copies are opened here.
                origins[i] = snapshot ? Path.of(args[index + 1]) : path;
                String pin = args[index + stride - 1];
                if (!pin.matches("[0-9a-fA-F]{64}")) {
                    return unconfirmed("approval-unavailable");
                }
                if (!relativePath(origins[i]) || !relativePath(path)
                        || !path.toAbsolutePath().equals(path.toRealPath())) {
                    return unconfirmed("unexpected-code-source");
                }
                snapshots[i] = loader.read(path, pin);
                for (String required : REQUIRED_CLASSES[i]) {
                    if (!loader.from(required, snapshots[i].source())) {
                        return unconfirmed("unexpected-code-source");
                    }
                }
                if (i >= 2 && !"1.66.0".equals(snapshots[i].release())) {
                    return unconfirmed("otel-version");
                }
            }
            String adapterRelease = snapshots[0].release();
            if (adapterRelease == null || adapterRelease.isEmpty()) {
                return unconfirmed("adapter-release-unavailable");
            }
            if (!args[first].equals(adapterRelease)) {
                System.out.println("status=MISMATCH reason=adapter-release-mismatch");
                return 1;
            }
            if (check) {
                // Verify definitions and the types in their signatures without initializing libraries.
                loader.verifyDefinitions();
                System.out.println("status=CHECKED");
                return 0;
            }
            if (!explicitClasspath(snapshots)) {
                return unconfirmed("unexpected-code-source");
            }
            Class<?> entry = loader.consumerEntry();
            String status = (String) entry.getMethod("capture").invoke(null);
            if (!"CONTEXT_AVAILABLE".equals(status)) {
                return unconfirmed("context-unavailable");
            }
            var output = new StringBuilder()
                    .append("contextStatus=").append(status).append('\n')
                    .append("adapterRelease=").append(adapterRelease).append('\n');
            for (int i = 0; i < ROLES.length; i++) {
                output.append(ROLES[i]).append(".path=").append(origins[i]).append('\n');
                output.append(ROLES[i]).append(".sha256=").append(snapshots[i].digest()).append('\n');
            }
            System.out.writeBytes(output.toString().getBytes(StandardCharsets.UTF_8));
            return 0;
        } catch (PinMismatch unavailable) {
            return unconfirmed("sha256-mismatch");
        } catch (IOException | SecurityException unavailable) {
            return unconfirmed("jar-unreadable");
        } catch (URISyntaxException | IllegalArgumentException unavailable) {
            return unconfirmed("unexpected-code-source");
        } catch (ReflectiveOperationException | NoSuchAlgorithmException | LinkageError unavailable) {
            return unconfirmed("classpath-load-failed");
        }
    }

    private static boolean relativePath(Path path) {
        return !path.isAbsolute() && !path.startsWith("..") && !path.toString().isEmpty()
                && path.normalize().equals(path)
                && path.toString().chars().noneMatch(ch -> ch < 32 || ch == 0x85 || ch == 0x2028 || ch == 0x2029);
    }

    private static boolean explicitClasspath(Snapshot[] snapshots) throws IOException, URISyntaxException {
        String[] entries = System.getProperty("java.class.path").split(Pattern.quote(File.pathSeparator), -1);
        Path app = Path.of(Consumer.class.getProtectionDomain().getCodeSource().getLocation().toURI());
        if (entries.length != snapshots.length + 1 || entries[0].isEmpty()
                || !Files.isDirectory(app) || !Path.of(entries[0]).toRealPath().equals(app.toRealPath())) {
            return false;
        }
        for (int i = 0; i < snapshots.length; i++) {
            String expected = snapshots[i].path().toString();
            if (i == 0 && expected.startsWith("@")) {
                expected = "./" + expected;
            }
            if (!entries[i + 1].equals(expected)) {
                return false;
            }
            for (String required : REQUIRED_CLASSES[i]) {
                var resource = ClassLoader.getSystemResource(required.replace('.', '/') + ".class");
                if (resource == null || !(resource.openConnection() instanceof JarURLConnection jar)
                        || !jar.getJarFileURL().toURI().equals(snapshots[i].source())) {
                    return false;
                }
            }
        }
        return true;
    }

    private static int unconfirmed(String reason) {
        System.out.println("status=UNKNOWN reason=" + reason);
        return 1;
    }

    private record Snapshot(Path path, URI source, String release, String digest) {}
    private record Definition(byte[] bytes, CodeSource source) {}

    private static final class PinMismatch extends IOException {
        private static final long serialVersionUID = 1L;
    }

    private static final class SnapshotLoader extends SecureClassLoader {
        private final Map<String, Definition> classes = new HashMap<>();

        SnapshotLoader() {
            super(ClassLoader.getPlatformClassLoader());
        }

        Snapshot read(Path path, String pin) throws IOException, NoSuchAlgorithmException {
            if (!Files.isRegularFile(path, LinkOption.NOFOLLOW_LINKS)) {
                throw new IOException("JAR unavailable");
            }
            byte[] archive;
            try (var input = Files.newInputStream(path, LinkOption.NOFOLLOW_LINKS)) {
                archive = input.readNBytes(MAX_JAR + 1);
            }
            if (archive.length > MAX_JAR) {
                throw new IOException("JAR byte limit");
            }
            String digest = HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(archive));
            if (!digest.equalsIgnoreCase(pin)) {
                throw new PinMismatch();
            }
            URI uri = path.toUri();
            var source = new CodeSource(uri.toURL(), (Certificate[]) null);
            String release;
            try (var jar = new JarInputStream(new ByteArrayInputStream(archive), false)) {
                var manifest = jar.getManifest();
                var attrs = manifest == null ? new Attributes() : manifest.getMainAttributes();
                release = attrs.getValue(Attributes.Name.IMPLEMENTATION_VERSION);
                if (attrs.getValue(Attributes.Name.CLASS_PATH) != null
                        || attrs.getValue(Attributes.Name.MULTI_RELEASE) != null) {
                    throw new IOException("Unsupported JAR classpath");
                }
                int remaining = MAX_EXPANDED;
                for (var entry = jar.getNextJarEntry(); entry != null; entry = jar.getNextJarEntry()) {
                    byte[] bytes = jar.readNBytes(remaining + 1);
                    remaining -= bytes.length;
                    if (remaining < 0) {
                        throw new IOException("Expanded JAR byte limit");
                    }
                    String name = entry.getName();
                    if (entry.isDirectory() || name.startsWith("META-INF/") || !name.endsWith(".class")
                            || name.equals("module-info.class")) {
                        continue;
                    }
                    String binary = name.substring(0, name.length() - ".class".length()).replace('/', '.');
                    if (classes.putIfAbsent(binary, new Definition(bytes, source)) != null) {
                        throw new IOException("Duplicate class");
                    }
                }
            }
            return new Snapshot(path, uri, release, digest);
        }

        boolean from(String name, URI source) throws URISyntaxException {
            Definition definition = classes.get(name);
            return definition != null && definition.source().getLocation().toURI().equals(source);
        }

        void verifyDefinitions() throws ClassNotFoundException {
            for (String name : classes.keySet()) {
                var type = Class.forName(name, false, this);
                if (type.getClassLoader() != this) {
                    throw new LinkageError("Class shadowed by platform loader");
                }
                type.getDeclaredFields();
                type.getDeclaredConstructors();
                type.getDeclaredMethods();
            }
        }

        @Override
        protected Class<?> findClass(String name) throws ClassNotFoundException {
            Definition definition = classes.get(name);
            if (definition == null) {
                throw new ClassNotFoundException(name);
            }
            byte[] bytes = definition.bytes();
            return defineClass(name, bytes, 0, bytes.length, definition.source());
        }

        Class<?> consumerEntry() throws IOException, ClassNotFoundException {
            // Define the app call in the same loader as the JAR bytes whose hashes were checked.
            try (var input = Consumer.class.getResourceAsStream("Consumer$Capture.class")) {
                if (input == null) {
                    throw new ClassNotFoundException("Consumer entry");
                }
                byte[] bytes = input.readAllBytes();
                return defineClass(Consumer.class.getName() + "$Capture", bytes, 0, bytes.length);
            }
        }
    }

    public static final class Capture {
        private Capture() {}

        public static String capture() {
            String hash = "a".repeat(64);
            String traceId = "0123456789abcdef0123456789abcdef";
            String spanId = "0123456789abcdef";
            var build = new BuildIdentity("sample/otel-install", "commit", "local-build", "app", hash);
            var analysis = new AnalysisIdentity(build, "run", "sample", "1", "v1", hash, hash);
            var span = Span.wrap(SpanContext.create(traceId, spanId, TraceFlags.getSampled(), TraceState.getDefault()));
            try (Scope scope = span.makeCurrent()) {
                if (scope == null || Span.current() != span) {
                    return "UNRESOLVED";
                }
                var capture = OtelContextAdapter.capture(new OtelContextAdapter.CaptureInput(
                        Span.current(), Optional.of(analysis), Optional.of(build), Optional.of(hash), Optional.of(hash)));
                if (capture.currentSpan().filter(observed ->
                        traceId.equals(observed.traceId()) && spanId.equals(observed.spanId())).isEmpty()) {
                    return "UNRESOLVED";
                }
                return capture.status().name();
            }
        }
    }
}
