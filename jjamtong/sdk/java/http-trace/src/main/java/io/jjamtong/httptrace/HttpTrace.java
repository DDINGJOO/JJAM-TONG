package io.jjamtong.httptrace;

import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpServer;
import java.io.IOException;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.InetSocketAddress;
import java.net.Proxy;
import java.net.URI;
import java.net.URL;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.MessageDigest;
import java.security.SecureRandom;
import java.util.HexFormat;
import java.util.List;
import java.util.Locale;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.regex.Pattern;

/** Local HTTP capture for a cooperating, self-contained executable JAR. */
public final class HttpTrace {
    private static final String SESSION_HEADER = "X-JJAM-Session";
    private static final String LOOPBACK = "127.0.0.1";
    private static final SecureRandom RANDOM = new SecureRandom();
    private static final Pattern TRACEPARENT =
            Pattern.compile("00-([0-9a-f]{32})-([0-9a-f]{16})-01");

    private HttpTrace() {}

    public record Context(String traceId, String parentId) {
        public Context {
            if (!validId(traceId, 32) || !validId(parentId, 16)) {
                throw new IllegalArgumentException("invalid trace context");
            }
        }

        public static Context parse(String header) {
            var match = TRACEPARENT.matcher(header);
            if (!match.matches()) {
                throw new IllegalArgumentException("invalid traceparent");
            }
            return new Context(match.group(1), match.group(2));
        }

        public String header() {
            return "00-" + traceId + "-" + parentId + "-01";
        }
    }

    private static boolean validId(String value, int length) {
        return value != null && value.length() == length && value.matches("[0-9a-f]+")
                && !value.equals("0".repeat(length));
    }

    private static String spanId() {
        byte[] bytes = new byte[8];
        String id;
        do {
            RANDOM.nextBytes(bytes);
            id = HexFormat.of().formatHex(bytes);
        } while (!validId(id, 16));
        return id;
    }

    private static Path jarPath(Class<?> type) throws Exception {
        return Path.of(type.getProtectionDomain().getCodeSource().getLocation().toURI()).toRealPath();
    }

    private static String jarDigest(Class<?> application) throws Exception {
        Path jar = jarPath(HttpTrace.class);
        if (!jar.equals(jarPath(application)) || !Files.isRegularFile(jar)) {
            throw new IOException("unsupported load source");
        }
        MessageDigest digest = MessageDigest.getInstance("SHA-256");
        try (InputStream stream = Files.newInputStream(jar)) {
            byte[] buffer = new byte[8192];
            int count;
            while ((count = stream.read(buffer)) != -1) {
                digest.update(buffer, 0, count);
            }
        }
        return HexFormat.of().formatHex(digest.digest());
    }

    private static String route(String name) {
        String value = System.getenv(name);
        if (value == null || !value.matches("/[A-Za-z0-9_/-]{0,127}") || value.contains("//")) {
            throw new IllegalArgumentException("invalid route");
        }
        return value;
    }

    @FunctionalInterface
    public interface Handler {
        int handle(Hop hop) throws IOException;
    }

    private record Span(String id, String parent, int status, long duration, long offset) {
        void write(String role, String session, String digest, String route, String trace) {
            System.out.printf(Locale.ROOT, "SPAN\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%d\t%d\t%d%n",
                    role, session, digest, route, trace, id, parent, status, duration, offset);
        }
    }

    public static final class Hop {
        private final URL destination;
        private final String session;
        private final String trace;
        private final String parent;
        private final long serverStart;
        private boolean attempted;
        private Span observed;

        private Hop(URL destination, String session, String trace, String parent, long serverStart) {
            this.destination = destination;
            this.session = session;
            this.trace = trace;
            this.parent = parent;
            this.serverStart = serverStart;
        }

        /** Issue the single approved synchronous GET and return its HTTP status. */
        public int get() throws IOException {
            if (attempted) {
                throw new IllegalStateException("only one outbound hop is supported");
            }
            attempted = true;
            String id = spanId();
            String header = new Context(trace, id).header();
            long started = System.nanoTime();
            HttpURLConnection request = (HttpURLConnection) destination.openConnection(Proxy.NO_PROXY);
            try {
                request.setRequestMethod("GET");
                request.setInstanceFollowRedirects(false);
                request.setConnectTimeout(3000);
                request.setReadTimeout(3000);
                request.setRequestProperty("Connection", "close");
                request.setRequestProperty("traceparent", header);
                request.setRequestProperty(SESSION_HEADER, session);
                int status = request.getResponseCode();
                List<String> echoed = request.getHeaderFields().entrySet().stream()
                        .filter(entry -> "traceparent".equalsIgnoreCase(entry.getKey()))
                        .flatMap(entry -> entry.getValue().stream()).toList();
                if (!echoed.equals(List.of(header)) || status < 200 || status > 599) {
                    throw new IOException("unbound HTTP response");
                }
                observed = new Span(id, parent, status, System.nanoTime() - started, started - serverStart);
                return status;
            } finally {
                request.disconnect();
            }
        }
    }

    public static void serve(Class<?> application, Handler handler) throws Exception {
        String session = System.getenv("JJAM_SESSION");
        if (!validId(session, 32)) {
            throw new IllegalArgumentException("invalid capture session");
        }
        String inbound = route("JJAM_JAVA_ROUTE");
        String downstream = route("JJAM_RUST_ROUTE");
        int port = Integer.parseInt(System.getenv("JJAM_RUST_PORT"));
        if (port < 1 || port > 65535) {
            throw new IllegalArgumentException("invalid loopback port");
        }
        URL destination = new URI("http", null, LOOPBACK, port, downstream, null, null).toURL();
        String digest = jarDigest(application);
        HttpServer server;
        try {
            server = HttpServer.create(new InetSocketAddress(LOOPBACK, 0), 2);
        } catch (IOException | SecurityException unavailable) {
            System.out.println("LISTENER_UNAVAILABLE");
            return;
        }
        CountDownLatch requests = new CountDownLatch(2);
        try {
            server.createContext(inbound, exchange -> {
                try (exchange) {
                    handle(exchange, handler, inbound, downstream, destination, session, digest);
                } finally {
                    requests.countDown();
                }
            });
            server.start();
            System.out.printf(Locale.ROOT, "READY\t%s\t%s\t%d%n", session, digest, server.getAddress().getPort());
            if (!requests.await(15, TimeUnit.SECONDS)) {
                throw new IOException("incomplete request pair");
            }
        } finally {
            server.stop(0);
        }
    }

    private static void handle(HttpExchange exchange, Handler handler, String inbound, String downstream,
                               URL destination, String session, String digest) throws IOException {
        long started = System.nanoTime();
        List<String> context = exchange.getRequestHeaders().get("traceparent");
        if (!"GET".equals(exchange.getRequestMethod()) || !inbound.equals(exchange.getRequestURI().toString())
                || !List.of(session).equals(exchange.getRequestHeaders().get(SESSION_HEADER))
                || context == null || context.size() != 1) {
            exchange.sendResponseHeaders(400, -1);
            return;
        }
        Context incoming;
        try {
            incoming = Context.parse(context.get(0));
        } catch (IllegalArgumentException invalid) {
            exchange.sendResponseHeaders(400, -1);
            return;
        }
        String id = spanId();
        Hop hop = new Hop(destination, session, incoming.traceId, id, started);
        int status = handler.handle(hop);
        if (hop.observed == null || status < 200 || status > 599) {
            throw new IOException("incomplete hop");
        }
        Span root = new Span(id, incoming.parentId, status, System.nanoTime() - started, 0);
        exchange.getResponseHeaders().set("traceparent", incoming.header());
        exchange.sendResponseHeaders(status, -1);
        root.write("java-server", session, digest, inbound, incoming.traceId);
        hop.observed.write("java-client", session, digest, downstream, incoming.traceId);
    }
}
