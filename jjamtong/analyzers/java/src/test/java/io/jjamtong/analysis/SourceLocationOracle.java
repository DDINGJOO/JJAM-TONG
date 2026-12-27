package io.jjamtong.analysis;

import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.spi.ToolProvider;

/** Independent exact-location expectations across renamed packages and source layouts. */
public final class SourceLocationOracle {
    private SourceLocationOracle() { }

    public static void main(String[] args) throws Exception {
        Path directory = Files.createTempDirectory("jjamtong-source-location-");
        try {
            checkPackageScope();
            check(directory.resolve("conventional/src/main/java"), "sample.pipeline");
            check(directory.resolve("remapped/inputs"), "org.example.renamed");
            System.out.println("PASS: two source layouts; 48 cross-file types each; exact files, lines, descriptors and relation sets; deterministic output; required JARs and bounded literal package scopes");
        } finally {
            try (var paths = Files.walk(directory)) {
                for (Path path : paths.sorted(java.util.Comparator.reverseOrder()).toList()) Files.delete(path);
            }
        }
    }

    @SuppressWarnings("unchecked")
    private static void check(Path sources, String prefix) throws Exception {
        String module = "source-location", mainClass = prefix + ".entry.Bootstrap";
        String gateway = prefix + ".shared.Gateway", integer = "(I)I", string = "(Ljava/lang/String;)Ljava/lang/String;";
        String mainDescriptor = "([Ljava/lang/String;)V", mainPath = mainClass.replace('.', '/') + ".java";
        Set<String> expectedMethods = new HashSet<>(), expectedCalls = new HashSet<>();
        List<String> main = new ArrayList<>(List.of("package " + prefix + ".entry;", "public final class Bootstrap {",
                "  public static void main(String[] args) {", "    int value = args.length;"));
        expectedMethods.add(method(mainClass, "main", mainDescriptor, mainPath, 3));
        for (int i = 0; i < 48; i++) {
            String simple = "Leaf" + i, name = prefix + ".segment" + (i % 4) + "." + simple;
            String relative = name.replace('.', '/') + ".java";
            write(sources, relative, List.of("package " + prefix + ".segment" + (i % 4) + ";",
                    "public final class " + simple + " {", "  public static int apply(int value) {",
                    "    return " + gateway + ".pass(value);", "  }", "}"));
            expectedMethods.add(method(name, "apply", integer, relative, 3));
            expectedCalls.add(call(name, "apply", integer, gateway, "pass", integer, relative, 4));
            main.add("    value += " + name + ".apply(value);");
            expectedCalls.add(call(mainClass, "main", mainDescriptor, name, "apply", integer, mainPath, main.size()));
        }
        main.add("    " + gateway + ".pass(\"value\");");
        expectedCalls.add(call(mainClass, "main", mainDescriptor, gateway, "pass", string, mainPath, main.size()));
        main.add("  }"); main.add("}");
        write(sources, mainPath, main);
        String gatewayPath = gateway.replace('.', '/') + ".java";
        write(sources, gatewayPath, List.of("package " + prefix + ".shared;", "public final class Gateway {",
                "  public static int pass(int value) { return value; }",
                "  public static String pass(String value) { return value; }", "}"));
        expectedMethods.add(method(gateway, "pass", integer, gatewayPath, 3));
        expectedMethods.add(method(gateway, "pass", string, gatewayPath, 4));
        var config = new Config(sources, sources.resolveSibling("classes.jar"), module, sources.resolve("unused.json"),
                sources.resolve("unused-output.json"), mainClass, prefix, List.of());
        requireRejected("missing JavaParser JAR", () -> JavaParserAnalysis.run(config));
        requireRejected("missing JavaParser JAR", () -> JavaParserAnalysis.run(config, List.of()));
        var result = JavaParserAnalysis.runSourceOnly(config);
        compileJar(sources, config.artifact());
        require(Model.JSON.toJson(result).equals(Model.JSON.toJson(JavaParserAnalysis.run(config))),
                "compiled input preserves exact source locations");
        Set<String> methods = new HashSet<>(), calls = new HashSet<>();
        var actualMethods = (List<Map<String, Object>>) result.get("methods");
        var actualCalls = (List<Map<String, Object>>) result.get("calls");
        for (var value : actualMethods) {
            require(module.equals(value.get("module")), "declaration module");
            methods.add(method((String) value.get("class"), (String) value.get("name"), (String) value.get("descriptor"),
                    (String) value.get("source"), ((Number) value.get("line")).intValue()));
        }
        for (var value : actualCalls) {
            var caller = (Map<String, Object>) value.get("caller");
            var target = (Map<String, Object>) value.get("target");
            require(module.equals(caller.get("module")) && module.equals(target.get("module")), "call module");
            require("declared-call".equals(value.get("kind")), "declared relation kind");
            calls.add(call((String) caller.get("class"), (String) caller.get("name"), (String) caller.get("descriptor"),
                    (String) target.get("class"), (String) target.get("name"), (String) target.get("descriptor"),
                    (String) value.get("source"), ((Number) value.get("line")).intValue()));
        }
        require(methods.equals(expectedMethods) && actualMethods.size() == expectedMethods.size(), "exact declarations and locations: " + prefix);
        require(calls.equals(expectedCalls) && actualCalls.size() == expectedCalls.size(), "exact calls and locations: " + prefix);
        require(((List<?>) result.get("unresolved")).isEmpty(), "no unresolved cross-file types");
        require(((List<?>) result.get("excluded")).isEmpty(), "no excluded types");
        require(Model.JSON.toJson(result).equals(Model.JSON.toJson(JavaParserAnalysis.run(config, List.of()))), "deterministic parser result");
    }

    private static void checkPackageScope() throws Exception {
        List<String> args = new ArrayList<>(List.of("--source-root", ".", "--artifact", "classes.jar",
                "--module", "scope", "--metadata", "metadata.json", "--output", "output.json",
                "--include-prefix", "studio.한글2.", "--exclude-package", "studio.한글2.hidden"));
        var config = Main.parse(args.toArray(String[]::new));
        var scope = Main.PackageScope.from(config);
        require("excluded-package".equals(scope.exclusion("studio.한글2.hidden.nested.Reader")), "descendant exclusion");
        require(scope.exclusion("studio.한글2.hiddenwork.Reader") == null, "literal exclusion boundary");
        require("outside-include-package".equals(scope.exclusion("studio.한글20.Reader")), "literal include boundary");
        require("excluded-package".equals(scope.exclusion("studio.한글2.hidden")), "exact-name exclusion");
        for (int index : List.of(11, 13)) {
            String valid = args.get(index);
            for (String invalid : List.of("studio.*", "studio.hid den", " studio.hidden", "studio.hidden\n",
                    "studio..hidden", "studio." + "x".repeat(250))) {
                args.set(index, invalid);
                requireRejected("invalid package scope", () -> Main.parse(args.toArray(String[]::new)));
            }
            args.set(index, valid);
        }
        args.set(13, "studio." + "x".repeat(249));
        for (int i = 1; i < 256; i++) args.addAll(List.of("--exclude-package", "unrelated.group" + i));
        require(Main.parse(args.toArray(String[]::new)).excludedPackages().size() == 256, "scope at the bounds");
        args.addAll(List.of("--exclude-package", "unrelated.extra"));
        requireRejected("too many excluded packages", () -> Main.parse(args.toArray(String[]::new)));
    }

    private static void compileJar(Path sources, Path jar) throws Exception {
        Path classes = Files.createDirectory(jar.resolveSibling("classes"));
        List<String> args = new ArrayList<>(List.of("--release", "17", "-proc:none", "-d", classes.toString()));
        try (var paths = Files.walk(sources)) {
            paths.filter(path -> path.toString().endsWith(".java")).sorted().map(Path::toString).forEach(args::add);
        }
        require(ToolProvider.findFirst("javac").orElseThrow().run(System.out, System.err, args.toArray(String[]::new)) == 0,
                "compile source-location fixture");
        require(ToolProvider.findFirst("jar").orElseThrow().run(System.out, System.err,
                "--create", "--file", jar.toString(), "-C", classes.toString(), ".") == 0, "package source-location fixture");
    }

    @FunctionalInterface
    private interface CheckedAction {
        void run() throws Exception;
    }

    private static void requireRejected(String message, CheckedAction action) throws Exception {
        try {
            action.run();
        } catch (IllegalArgumentException failure) {
            require(failure.getMessage().contains(message), "expected rejection: " + message);
            return;
        }
        throw new AssertionError("expected rejection: " + message);
    }

    private static void write(Path root, String relative, List<String> lines) throws Exception {
        Path file = root.resolve(relative); Files.createDirectories(file.getParent());
        Files.writeString(file, String.join("\n", lines) + "\n");
    }

    private static String method(String owner, String name, String descriptor, String source, int line) {
        return owner + "#" + name + descriptor + "@" + source + ":" + line;
    }

    private static String call(String owner, String name, String descriptor, String target, String called,
                               String targetDescriptor, String source, int line) {
        return owner + "#" + name + descriptor + "->" + method(target, called, targetDescriptor, source, line);
    }

    private static void require(boolean condition, String message) {
        if (!condition) throw new AssertionError(message);
    }
}
