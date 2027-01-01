package io.jjamtong.requestcapture;

import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpServer;
import java.io.OutputStream;
import java.io.PrintStream;
import java.net.InetSocketAddress;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.MessageDigest;
import java.util.HexFormat;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.jar.JarFile;

/** A local two-request probe for a trusted, explicitly instrumented synchronous handler. */
public final class RequestCapture {
    private RequestCapture() {}

    public interface Handler {
        void handle(Child child) throws Exception;
    }

    @FunctionalInterface
    public interface NativeCall {
        void invoke(long high, long low);
    }

    public static final class Child {
        private final Thread owner = Thread.currentThread();
        private long start;
        private long elapsed;
        private int calls;
        private boolean completed;

        private final String request;
        private final PrintStream channel;

        private Child(String request, PrintStream channel) {
            this.request = request;
            this.channel = channel;
        }

        public void runNative(NativeCall operation) {
            if (System.getenv("JJAM_NATIVE") == null) {
                channel.println("NATIVE_REQUIRED");
                throw new IllegalStateException();
            }
            run(() -> {
                channel.println("JNI\t" + request);
                operation.invoke(Long.parseUnsignedLong(request.substring(0, 16), 16),
                        Long.parseUnsignedLong(request.substring(16), 16));
            });
        }

        public void run(Runnable operation) {
            if (Thread.currentThread() != owner || ++calls != 1) {
                throw new IllegalStateException();
            }
            start = System.nanoTime();
            try {
                operation.run();
                completed = true;
            } finally {
                elapsed = System.nanoTime() - start;
            }
        }
    }

    private static Path source(Class<?> type) throws Exception {
        if (type.getClassLoader() != ClassLoader.getSystemClassLoader()) {
            throw new IllegalArgumentException();
        }
        return Path.of(type.getProtectionDomain().getCodeSource().getLocation().toURI()).toRealPath();
    }

    private static String fingerprint(Handler handler) throws Exception {
        Path jar = Path.of("run.jar").toRealPath();
        if (!jar.equals(source(handler.getClass())) || !jar.equals(source(RequestCapture.class))) {
            throw new IllegalArgumentException();
        }
        try (JarFile file = new JarFile(jar.toFile())) {
            var attributes = file.getManifest().getMainAttributes();
            if (attributes.containsKey(java.util.jar.Attributes.Name.CLASS_PATH)
                    || attributes.getValue("Launcher-Agent-Class") != null) {
                throw new IllegalArgumentException();
            }
        }
        return HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(Files.readAllBytes(jar)));
    }

    public static void serve(Handler handler) throws Exception {
        PrintStream channel = System.out;
        System.setOut(new PrintStream(OutputStream.nullOutputStream()));
        String digest;
        try {
            digest = fingerprint(handler);
            String approved = System.getenv("JJAM_NATIVE");
            if (approved != null) {
                Path library = Path.of("probe.native").toRealPath();
                String actual = HexFormat.of().formatHex(
                        MessageDigest.getInstance("SHA-256").digest(Files.readAllBytes(library)));
                if (!approved.equals(actual)) {
                    throw new IllegalArgumentException();
                }
                System.load(library.toString());
                channel.println("LOADED\t" + actual);
            }
        } catch (Exception | UnsatisfiedLinkError unsupported) {
            channel.println("UNSUPPORTED");
            return;
        }
        String session = System.getenv("JJAM_SESSION");
        String route = System.getenv("JJAM_ROUTE");
        HttpServer server;
        try {
            server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 2);
        } catch (java.io.IOException | SecurityException denied) {
            channel.println("LISTENER_UNAVAILABLE");
            return;
        }
        CountDownLatch done = new CountDownLatch(2);
        server.createContext(route, exchange -> {
            try (HttpExchange request = exchange) {
                String id = request.getRequestHeaders().getFirst("X-Request-Id");
                if (!route.equals(request.getRequestURI().toString()) || !"GET".equals(request.getRequestMethod())
                        || id == null || !id.matches("[0-9a-f]{32}")
                        || !session.equals(request.getRequestHeaders().getFirst("X-Probe-Session"))) {
                    request.sendResponseHeaders(404, -1);
                    return;
                }
                Child child = new Child(id, channel);
                long start = System.nanoTime();
                int status = 204;
                try {
                    handler.handle(child);
                } catch (Exception failure) {
                    status = 500;
                }
                long duration = System.nanoTime() - start;
                if (!child.completed) {
                    status = 500;
                }
                if (child.calls == 1) {
                    channel.println(String.join("\t", "SPAN", session, digest, id, Integer.toString(status),
                            Long.toString(duration), Long.toString(child.start - start), Long.toString(child.elapsed)));
                } else {
                    channel.println("PARTIAL");
                }
                request.getResponseHeaders().set("X-Request-Id", id);
                request.sendResponseHeaders(status, -1);
                done.countDown();
            }
        });
        try {
            server.start();
            channel.println(String.join("\t", "READY", session, digest, handler.getClass().getName(),
                    Integer.toString(server.getAddress().getPort())));
            if (!done.await(10, TimeUnit.SECONDS)) {
                throw new IllegalStateException();
            }
        } finally {
            server.stop(0);
        }
    }
}
