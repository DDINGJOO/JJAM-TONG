package io.jjamtong.analysis;

import com.google.gson.JsonObject;
import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.stream.Collectors;
import java.util.jar.JarEntry;
import java.util.jar.JarOutputStream;
import javax.tools.ToolProvider;

/** Tiny synthetic accuracy oracle; no external target business source is embedded here. */
public final class SyntheticOracle {
    private SyntheticOracle() { }
    @SuppressWarnings("unchecked")
    public static void main(String[] args) throws Exception {
        Path directory = Files.createTempDirectory("jjamtong-method-oracle-");
        try {
            Path sources = directory.resolve("src"), file = sources.resolve("fixture/board/Main.java");
            Files.createDirectories(file.getParent());
            Files.writeString(file, """
                package fixture.board;
                public class Main {
                    public static void main(String[] args) throws Exception {
                        Service service = new Service(new A());
                        service.handle("ok"); new B().load("ok");
                        nested(new Input[1][]); generic(new Input());
                        Service.class.getDeclaredMethod("hidden", String.class).invoke(service, "ok");
                        outside();
                        missing();
                        noImplementation(null);
                    }
                    private static void outside() { new external.tools.Outside().visit(); Math.abs(-1); }
                    private static void missing() { fixture.board.excluded.Missing.visit(); }
                    private static void noImplementation(Pending pending) { pending.run(); }
                    public static class Input { }
                    public static Input[][] nested(Input[][] value) { return value; }
                    public static <T extends Input> T generic(T value) { return value; }
                }
                interface Repo { String load(String value); }
                abstract class Pending { abstract void run(); }
                class A implements Repo { public String load(String value) { return value; } }
                class B implements Repo { public String load(String value) { return value; } }
                class Service {
                    private final Repo repo;
                    Service(Repo repo) { this.repo = repo; }
                    public String handle(String value) { return hidden(value) + overload(1) + repo.load(value); }
                    private String hidden(String value) { return overload(value); }
                    private String overload(String value) { return value; }
                    private int overload(int value) { return value; }
                    native int unsupported();
                }
                """);
            Path outside = sources.resolve("external/tools/Outside.java");
            Files.createDirectories(outside.getParent());
            Files.writeString(outside, """
                package external.tools;
                public class Outside { public void visit() {} }
                """);
            Path missing = directory.resolve("compile-only/fixture/board/excluded/Missing.java");
            Files.createDirectories(missing.getParent());
            Files.writeString(missing, """
                package fixture.board.excluded;
                public class Missing { public static void visit() {} }
                """);
            Path classes = directory.resolve("classes"); Files.createDirectories(classes);
            int compilation = ToolProvider.getSystemJavaCompiler().run(null, null, null, "--release", "17", "-d", classes.toString(),
                    file.toString(), outside.toString(), missing.toString());
            require(compilation == 0, "synthetic compile");
            // Leave the compiled caller's reference without a source or bytecode declaration.
            Files.delete(classes.resolve("fixture/board/excluded/Missing.class"));
            Path jar = directory.resolve("oracle.jar");
            try (var output = new JarOutputStream(Files.newOutputStream(jar))) {
                writeClasses(output, classes, "");
            }
            Path metadata = directory.resolve("metadata.json"), result = directory.resolve("result.json");
            Files.writeString(metadata, "{\"revision\":\"synthetic\",\"build\":\"oracle\"}");
            var config = new Config(sources, jar, "oracle", metadata, result, "fixture.board.Main", "fixture.board", List.of("fixture.board.excluded"));
            Main.analyze(config);
            byte[] first = Files.readAllBytes(result);
            var tools = Model.JSON.fromJson(Files.readString(result), JsonObject.class).getAsJsonObject("tools");
            for (String tool : List.of("javaparser", "wala")) {
                var analysis = tools.getAsJsonObject(tool);
                var edges = Model.JSON.fromJson(analysis.getAsJsonArray("calls"), List.class);
                require(edge(edges, "main", "nested", "([[Lfixture/board/Main$Input;)[[Lfixture/board/Main$Input;"), tool + " nested binary-name array descriptor");
                require(edge(edges, "main", "generic", "(Lfixture/board/Main$Input;)Lfixture/board/Main$Input;"), tool + " bounded generic erasure descriptor");
                require(edge(edges, "handle", "hidden", "(Ljava/lang/String;)Ljava/lang/String;"), tool + " private self-call");
                require(edge(edges, "hidden", "overload", "(Ljava/lang/String;)Ljava/lang/String;"), tool + " reference overload");
                require(edge(edges, "handle", "overload", "(I)I"), tool + " primitive overload");
                require(analysis.getAsJsonArray("unresolved").asList().stream().anyMatch(v -> v.getAsJsonObject().get("reason").getAsString().equals("reflection-target-not-inferred")), tool + " reflection gap");
                require(method(analysis, "fixture.board.Service", "unsupported").get("native").getAsBoolean(), tool + " native flag");
                require(analysis.getAsJsonArray("unresolved").asList().stream().map(v -> v.getAsJsonObject())
                        .anyMatch(v -> v.get("reason").getAsString().equals("native-body-unavailable")
                                && named(v.getAsJsonObject("method"), "fixture.board.Service", "unsupported")), tool + " native gap");
                for (var declaration : List.of(Map.entry("fixture.board.Repo", "load"), Map.entry("fixture.board.Pending", "run"))) {
                    var method = method(analysis, declaration.getKey(), declaration.getValue());
                    require(!method.get("hasBody").getAsBoolean() && method.get("abstract").getAsBoolean()
                            && !method.get("native").getAsBoolean(), tool + " ordinary bodyless declaration " + declaration);
                    require(analysis.getAsJsonArray("unresolved").asList().stream().noneMatch(v ->
                            named(v.getAsJsonObject().getAsJsonObject("method"), declaration.getKey(), declaration.getValue())),
                            tool + " resolved declaration does not inflate unresolved " + declaration);
                }
                var filtered = diagnostic(analysis, "excluded", "fixture.board.Main", "outside", "outside-include-package-call");
                for (var target : List.of(Map.entry("external.tools.Outside", "<init>"), Map.entry("external.tools.Outside", "visit"),
                        Map.entry("java.lang.Math", "abs"))) {
                    require(filtered.stream().anyMatch(v -> named(v.getAsJsonObject("target"), target.getKey(), target.getValue())
                            && v.has(tool.equals("javaparser") ? "line" : "bytecodeIndex")), tool + " known out-of-package " + target);
                }
                require(analysis.getAsJsonArray("excluded").asList().stream().noneMatch(v ->
                        named(v.getAsJsonObject().getAsJsonObject("caller"), "fixture.board.Main", "missing")),
                        tool + " missing dependency is not a known exclusion");
            }
            var parser = tools.getAsJsonObject("javaparser");
            var wala = tools.getAsJsonObject("wala");
            var parserFailure = diagnostic(parser, "unresolved", "fixture.board.Main", "missing", "call-resolution-failed");
            require(parserFailure.size() == 1 && parserFailure.get(0).has("failureType")
                    && parserFailure.get(0).get("source").getAsString().equals("fixture/board/Main.java")
                    && parserFailure.get(0).get("line").getAsInt() == 13, "JavaParser preserves the missing-call failure and its source");
            var walaFailure = diagnostic(wala, "unresolved", "fixture.board.Main", "missing", "no-included-CHA-target");
            require(walaFailure.size() == 1 && named(walaFailure.get(0).getAsJsonObject("target"), "fixture.board.excluded.Missing", "visit")
                    && walaFailure.get(0).get("bytecodeIndex").getAsInt() >= 0, "WALA preserves the missing bytecode reference and its location");
            require(diagnostic(wala, "unresolved", "fixture.board.Main", "noImplementation", "no-included-CHA-target").size() == 1,
                    "WALA retains a separate call gap for the abstract declaration without a CHA candidate");
            require(targets(parser, "handle", "load").equals(Set.of("fixture.board.Repo")), "JavaParser selects the interface declaration");
            require(targets(parser, "main", "<init>").contains("fixture.board.Main$Input"),
                    "JavaParser keeps an explicit call to a source type's implicit constructor");
            require(targets(wala, "handle", "load").equals(Set.of("fixture.board.A", "fixture.board.B")), "WALA retains both implementation candidates");
            require(targets(parser, "noImplementation", "run").equals(Set.of("fixture.board.Pending"))
                    && targets(wala, "noImplementation", "run").isEmpty(), "declaration resolution and candidate availability differ");
            Main.analyze(config);
            require(java.util.Arrays.equals(first, Files.readAllBytes(result)), "deterministic same-input output");
            var narrowed = new Config(sources, jar, "oracle", metadata, result, "fixture.board.Main", "fixture.board", List.of("fixture.board.B"));
            Main.analyze(narrowed);
            var narrowedTools = Model.JSON.fromJson(Files.readString(result), JsonObject.class).getAsJsonObject("tools");
            for (String tool : List.of("javaparser", "wala")) require(narrowedTools.getAsJsonObject(tool).getAsJsonArray("methods").asList().stream().noneMatch(v -> v.getAsJsonObject().get("class").getAsString().equals("fixture.board.B")), tool + " actual scope exclusion");
            var narrowedWala = narrowedTools.getAsJsonObject("wala");
            require(targets(narrowedWala, "handle", "load").equals(Set.of("fixture.board.A")), "WALA keeps the in-scope implementation");
            require(diagnostic(narrowedWala, "excluded", "fixture.board.Service", "handle", "excluded-package-call").stream()
                    .anyMatch(v -> named(v.getAsJsonObject("target"), "fixture.board.B", "load")), "WALA preserves the excluded implementation at a mixed site");
            require(diagnostic(narrowedTools.getAsJsonObject("javaparser"), "excluded", "fixture.board.Main", "main", "excluded-package-call").stream()
                    .anyMatch(v -> named(v.getAsJsonObject("target"), "fixture.board.B", "load")), "JavaParser preserves an explicitly excluded call");
            var filteredImplementations = new Config(sources, jar, "oracle", metadata, result, "fixture.board.Main", "fixture.board",
                    List.of("fixture.board.A", "fixture.board.B"));
            Main.analyze(filteredImplementations);
            var filteredWala = Model.JSON.fromJson(Files.readString(result), JsonObject.class).getAsJsonObject("tools").getAsJsonObject("wala");
            require(targets(filteredWala, "handle", "load").isEmpty(), "WALA removes both filtered implementations from calls");
            var exclusions = diagnostic(filteredWala, "excluded", "fixture.board.Service", "handle", "excluded-package-call");
            require(exclusions.size() == 2,
                    "WALA preserves both filtered implementations in excluded");
            var gaps = diagnostic(filteredWala, "unresolved", "fixture.board.Service", "handle", "no-included-CHA-target");
            require(gaps.stream().noneMatch(gap -> exclusions.stream().anyMatch(exclusion ->
                            gap.get("bytecodeIndex").equals(exclusion.get("bytecodeIndex")))),
                    "WALA distinguishes filtered candidates from a resolution gap");
            boolean failed = false;
            try { JavaParserAnalysis.run(new Config(sources, jar, "oracle", metadata, result, "fixture.board.Main", "absent", List.of())); }
            catch (IllegalStateException expected) { failed = true; }
            require(failed, "empty analysis is failure");
            verifyLibraryScope(directory.resolve("boot"));
            System.out.println("PASS: JP/WALA bodyless inventory, missing calls, scope diagnostics, distinct candidates, nested library boundaries, deterministic bytes, and empty-result failure");
        } finally {
            try (var paths = Files.walk(directory)) { for (Path path : paths.sorted(java.util.Comparator.reverseOrder()).toList()) Files.delete(path); }
        }
    }

    private static void verifyLibraryScope(Path directory) throws Exception {
        Path extension = directory.resolve("library/studio/ledger/addons/Template.java");
        Path libraryClasses = directory.resolve("library-classes");
        Files.createDirectories(extension.getParent());
        Files.createDirectories(libraryClasses);
        Files.writeString(extension, """
                package studio.ledger.addons;
                public class Template { public String format() { return "value"; } }
                """);
        var compiler = ToolProvider.getSystemJavaCompiler();
        require(compiler.run(null, null, null, "--release", "17", "-d", libraryClasses.toString(), extension.toString()) == 0,
                "nested library compile");

        Path sources = directory.resolve("src"), view = sources.resolve("studio/ledger/View.java");
        Path appClasses = directory.resolve("classes");
        Files.createDirectories(view.getParent());
        Files.createDirectories(appClasses);
        Files.writeString(view, """
                package studio.ledger;
                import studio.ledger.addons.Template;
                public class View {
                    public String display() { return new Local().caption() + new Template().format(); }
                    interface Caption { default String caption() { return "local"; } }
                    static class Local implements Caption { }
                }
                """);
        require(compiler.run(null, null, null, "--release", "17", "-classpath", libraryClasses.toString(),
                "-d", appClasses.toString(), view.toString()) == 0, "Boot application compile");
        var nested = new java.io.ByteArrayOutputStream();
        try (var output = new JarOutputStream(nested)) { writeClasses(output, libraryClasses, ""); }
        Path boot = directory.resolve("view.jar");
        try (var output = new JarOutputStream(Files.newOutputStream(boot))) {
            writeClasses(output, appClasses, "BOOT-INF/classes/");
            output.putNextEntry(new JarEntry("BOOT-INF/lib/template.jar"));
            output.write(nested.toByteArray());
            output.closeEntry();
        }

        String library = "studio.ledger.addons.Template";
        try (var input = AnalysisInput.open(boot, true)) {
            require(input.dependencies().size() == 1, "nested library extracted from Boot archive");
            for (var excluded : List.of(List.<String>of(), List.of("studio.ledger.addons"))) {
                var config = new Config(sources, input.artifact(), "view", directory.resolve("metadata.json"),
                        directory.resolve("result.json"), "studio.ledger.View", "studio.ledger", excluded, true, true);
                var analyses = Map.of("javaparser", JavaParserAnalysis.run(config, input.dependencies()),
                        "wala", WalaAnalysis.run(config, input.dependencies()));
                String reason = excluded.isEmpty() ? "non-application-call" : "excluded-package-call";
                for (var entry : analyses.entrySet()) {
                    String tool = entry.getKey();
                    var analysis = Model.JSON.toJsonTree(entry.getValue()).getAsJsonObject();
                    require(analysis.getAsJsonArray("methods").asList().stream().noneMatch(v ->
                            v.getAsJsonObject().get("class").getAsString().equals(library)), tool + " no nested library inventory");
                    require(targets(analysis, "display", "format").isEmpty()
                            && !targets(analysis, "display", "<init>").contains(library), tool + " no nested library graph target");
                    var diagnostics = diagnostic(analysis, "excluded", "studio.ledger.View", "display", reason);
                    for (String name : List.of("format", "<init>")) require(diagnostics.stream().anyMatch(v ->
                            named(v.getAsJsonObject("target"), library, name)
                                    && v.has(tool.equals("javaparser") ? "line" : "bytecodeIndex")),
                            tool + " confirmed library target remains visible in " + reason + " " + name);
                    var defaultMethod = method(analysis, "studio.ledger.View$Caption", "caption");
                    require(defaultMethod.get("hasBody").getAsBoolean() && !defaultMethod.get("abstract").getAsBoolean(),
                            tool + " interface default method has its source or bytecode body");
                }
            }
        }
    }

    private static void writeClasses(JarOutputStream output, Path classes, String prefix) throws IOException {
        try (var paths = Files.walk(classes)) {
            for (Path path : paths.filter(Files::isRegularFile).sorted().toList()) {
                output.putNextEntry(new JarEntry(prefix + classes.relativize(path).toString().replace('\\', '/')));
                output.write(Files.readAllBytes(path));
                output.closeEntry();
            }
        }
    }

    private static JsonObject method(JsonObject analysis, String owner, String name) {
        return analysis.getAsJsonArray("methods").asList().stream().map(v -> v.getAsJsonObject())
                .filter(v -> named(v, owner, name)).findFirst().orElseThrow();
    }
    private static boolean named(JsonObject key, String owner, String name) {
        return key != null && key.get("class").getAsString().equals(owner) && key.get("name").getAsString().equals(name);
    }
    private static List<JsonObject> diagnostic(JsonObject analysis, String bucket, String owner, String caller, String reason) {
        return analysis.getAsJsonArray(bucket).asList().stream().map(v -> v.getAsJsonObject())
                .filter(v -> named(v.getAsJsonObject("caller"), owner, caller)
                        && v.get("reason").getAsString().equals(reason)).toList();
    }
    private static Set<String> targets(JsonObject analysis, String caller, String called) {
        return analysis.getAsJsonArray("calls").asList().stream().map(v -> v.getAsJsonObject())
                .filter(v -> v.getAsJsonObject("caller").get("name").getAsString().equals(caller))
                .map(v -> v.getAsJsonObject("target")).filter(v -> v.get("name").getAsString().equals(called))
                .map(v -> v.get("class").getAsString()).collect(Collectors.toSet());
    }
    private static boolean edge(List<Map<String, Object>> edges, String caller, String target, String descriptor) {
        return edges.stream().anyMatch(e -> ((Map<?, ?>) e.get("caller")).get("name").equals(caller) && ((Map<?, ?>) e.get("target")).get("name").equals(target) && ((Map<?, ?>) e.get("target")).get("descriptor").equals(descriptor));
    }
    private static void require(boolean condition, String label) { if (!condition) throw new AssertionError(label); }
}
