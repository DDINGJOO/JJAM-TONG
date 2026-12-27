package demo.startup;

import io.jjamtong.evidence.AnalysisIdentity;
import io.jjamtong.evidence.BuildIdentity;
import io.jjamtong.evidence.EvidenceLinker;
import io.jjamtong.evidence.RuntimeBuildEvidence;
import io.jjamtong.otelcontext.ContextCapture;
import io.jjamtong.otelcontext.OtelContextAdapter;
import io.opentelemetry.api.trace.Span;
import io.opentelemetry.api.trace.SpanContext;
import io.opentelemetry.api.trace.TraceFlags;
import io.opentelemetry.api.trace.TraceState;
import java.lang.reflect.Proxy;
import java.net.URI;
import java.net.URL;
import java.net.URLClassLoader;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.CodeSource;
import java.security.SecureClassLoader;
import java.security.cert.Certificate;
import java.util.Optional;
import java.util.jar.JarFile;
import java.util.jar.JarInputStream;

public final class StartupBuildApp {
    private static final String CONFIG = "a".repeat(64);
    private static final Span SPAN = Span.wrap(SpanContext.create(
            "12345678901234567890123456789012", "1234567890123456",
            TraceFlags.getSampled(), TraceState.getDefault()));

    private StartupBuildApp() {}

    public static void run(Class<?> entry, String[] args) throws Exception {
        String scenario = args[0];
        Path jar = Path.of(args[1]);
        long limit = Long.parseLong(args[2]);
        BuildIdentity approved = new BuildIdentity(args[3], args[4], args[5], args[6], args[7]);
        Optional<BuildIdentity> manifest = scenario.equals("missing-approval")
                ? Optional.empty() : Optional.of(approved);

        if (scenario.equals("custom-loader")) {
            ClassLoader parent = ClassLoader.getPlatformClassLoader();
            try (URLClassLoader custom = new URLClassLoader(new URL[]{jar.toUri().toURL()}, parent)) {
                check(custom.loadClass(entry.getName()), jar, manifest, approved, true, limit);
            }
            return;
        }
        if (scenario.equals("missing-source")) {
            entry = Proxy.newProxyInstance(entry.getClassLoader(), new Class<?>[]{Runnable.class},
                    (proxy, method, arguments) -> null).getClass();
        }
        if (scenario.equals("nested-jar")) {
            entry = new NestedAppLoader().loadEntry(Path.of(args[8]), entry.getName());
        }
        if (scenario.equals("read-unavailable")) {
            Files.delete(jar);
        }
        if (scenario.equals("denied")) {
            // Fail on any attempt to use the supplied path, even for file metadata.
            jar = (Path) Proxy.newProxyInstance(Path.class.getClassLoader(), new Class<?>[]{Path.class},
                    (proxy, method, arguments) -> {
                        throw new AssertionError("denied path was accessed");
                    });
        }
        if (scenario.equals("read-interrupted")) Thread.currentThread().interrupt();
        try {
            check(entry, jar, manifest, approved, !scenario.equals("denied"), limit);
        } finally {
            if (scenario.equals("read-interrupted")) Thread.interrupted();
        }
    }

    private static void check(Class<?> entry, Path jar, Optional<BuildIdentity> manifest,
                              BuildIdentity approved, boolean allowed, long limit) {
        RuntimeBuildEvidence evidence = EvidenceLinker.startup(entry, jar, manifest, allowed, limit);
        boolean linked = evidence.runtime().isPresent();
        if (linked) {
            if (!evidence.runtime().orElseThrow().equals(approved)) {
                throw new AssertionError("verified identity differs from the recorded build");
            }
            if (!evidence.identitySource().equals(Optional.of(RuntimeBuildEvidence.Source.APPROVED_MANIFEST))
                    || !evidence.digestSource().equals(Optional.of(RuntimeBuildEvidence.Source.ENTRY_CLASS_JAR))) {
                throw new AssertionError("verified identity must distinguish both sources");
            }
        } else if (evidence.identitySource().isPresent() || evidence.digestSource().isPresent()) {
            throw new AssertionError("unverified result exposed evidence provenance");
        }
        AnalysisIdentity selected = new AnalysisIdentity(
                approved, "startup-example", "synthetic-analyzer", "1", "1", CONFIG, "b".repeat(64));
        ContextCapture capture = OtelContextAdapter.capture(new OtelContextAdapter.CaptureInput(
                SPAN, Optional.of(selected), evidence.runtime(), Optional.of(CONFIG), Optional.of(CONFIG)));
        System.out.printf("startup=%s reason=%s runtime=%s otel=%s%n",
                evidence.status(), evidence.reason(), linked ? "linked" : "absent", capture.status());
    }

    private static final class NestedAppLoader extends SecureClassLoader {
        Class<?> loadEntry(Path outer, String name) throws Exception {
            String classFile = name.replace('.', '/') + ".class";
            try (JarFile archive = new JarFile(outer.toFile());
                 JarInputStream nested = new JarInputStream(
                         archive.getInputStream(archive.getJarEntry("lib/app.jar")))) {
                for (var item = nested.getNextJarEntry(); item != null; item = nested.getNextJarEntry()) {
                    if (item.getName().equals(classFile)) {
                        byte[] bytes = nested.readAllBytes();
                        URL location = URI.create("jar:" + outer.toUri() + "!/lib/app.jar").toURL();
                        return defineClass(name, bytes, 0, bytes.length,
                                new CodeSource(location, (Certificate[]) null));
                    }
                }
            }
            throw new ClassNotFoundException(name);
        }
    }
}
