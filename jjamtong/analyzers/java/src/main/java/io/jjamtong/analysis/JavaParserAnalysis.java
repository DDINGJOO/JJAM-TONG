package io.jjamtong.analysis;

import com.github.javaparser.JavaParser;
import com.github.javaparser.ParserConfiguration;
import com.github.javaparser.ast.CompilationUnit;
import com.github.javaparser.ast.Node;
import com.github.javaparser.ast.body.CallableDeclaration;
import com.github.javaparser.ast.body.ConstructorDeclaration;
import com.github.javaparser.ast.body.MethodDeclaration;
import com.github.javaparser.ast.expr.MethodCallExpr;
import com.github.javaparser.ast.expr.LambdaExpr;
import com.github.javaparser.ast.expr.MethodReferenceExpr;
import com.github.javaparser.ast.expr.ObjectCreationExpr;
import com.github.javaparser.resolution.types.ResolvedType;
import com.github.javaparser.resolution.declarations.AssociableToAST;
import com.github.javaparser.resolution.declarations.ResolvedConstructorDeclaration;
import com.github.javaparser.resolution.declarations.ResolvedMethodDeclaration;
import com.github.javaparser.resolution.declarations.ResolvedMethodLikeDeclaration;
import com.github.javaparser.resolution.declarations.ResolvedReferenceTypeDeclaration;
import com.github.javaparser.symbolsolver.JavaSymbolSolver;
import com.github.javaparser.symbolsolver.resolution.typesolvers.CombinedTypeSolver;
import com.github.javaparser.symbolsolver.resolution.typesolvers.JarTypeSolver;
import com.github.javaparser.symbolsolver.resolution.typesolvers.JavaParserTypeSolver;
import com.github.javaparser.symbolsolver.resolution.typesolvers.ReflectionTypeSolver;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.IdentityHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.stream.Collectors;

final class JavaParserAnalysis {
    private static final int TYPE_SOLVER_CACHE_ENTRIES = 32;
    private JavaParserAnalysis() { }

    static Map<String, Object> run(Config config) throws Exception {
        return run(config, List.of());
    }
    static Map<String, Object> run(Config config, List<Path> dependencies) throws Exception {
        return run(config, dependencies, false);
    }

    static Map<String, Object> run(Config config, List<Path> dependencies, boolean offline) throws Exception {
        if (!Files.isRegularFile(config.artifact())) throw new IllegalArgumentException("missing JavaParser JAR input");
        return analyzeSources(config, dependencies, offline);
    }

    static Map<String, Object> runSourceOnly(Config config) throws Exception {
        return analyzeSources(config, List.of(), false);
    }

    private static Map<String, Object> analyzeSources(Config config, List<Path> dependencies, boolean offline) throws Exception {
        var scope = Main.PackageScope.from(config);
        Path sourceRoot = config.sourceRoot().toAbsolutePath().normalize();
        var parserConfig = new ParserConfiguration().setLanguageLevel(config.boot() ? ParserConfiguration.LanguageLevel.JAVA_21 : ParserConfiguration.LanguageLevel.JAVA_17);
        // Direct parsing keeps token-backed source positions. Cached lookup units
        // only resolve types; retaining their tokens duplicates the source graph.
        var lookupConfig = new ParserConfiguration().setLanguageLevel(parserConfig.getLanguageLevel())
                .setStoreTokens(false).setAttributeComments(false);
        var solver = new CombinedTypeSolver(new JavaParserTypeSolver(sourceRoot, lookupConfig, TYPE_SOLVER_CACHE_ENTRIES), new ReflectionTypeSolver());
        for (Path dependency : dependencies) solver.add(new JarTypeSolver(dependency));
        var resolver = new JavaSymbolSolver(solver);
        parserConfig.setSymbolResolver(resolver);
        lookupConfig.setSymbolResolver(resolver);
        var parser = new JavaParser(parserConfig);
        List<Map<String, Object>> methods = new ArrayList<>(), calls = new ArrayList<>(), unresolved = new ArrayList<>(), excluded = new ArrayList<>();
        try (var paths = Files.walk(sourceRoot)) {
            Set<Path> sourceFiles = paths.filter(Files::isRegularFile).filter(p -> p.toString().endsWith(".java"))
                    .sorted().collect(Collectors.toCollection(LinkedHashSet::new));
            for (Path source : sourceFiles) {
                var parse = parser.parse(source);
                if (!parse.isSuccessful() || parse.getResult().isEmpty()) {
                    String message = "JavaParser source parse failed: " + sourceRoot.relativize(source);
                    if (offline) throw new OfflineInputCheck.UnsupportedInput(message);
                    throw new IllegalArgumentException(message);
                }
                var unit = parse.getResult().orElseThrow();
                String relative = Model.sourceName(sourceRoot, source);
                Map<Node, Map<String, Object>> owners = new IdentityHashMap<>();
                for (CallableDeclaration<?> declaration : unit.findAll(CallableDeclaration.class)) {
                    try {
                        Map<String, Object> key;
                        boolean nativeMethod = false, abstractMethod = false, body;
                        if (declaration instanceof MethodDeclaration method) {
                            key = key(config, method.resolve()); nativeMethod = method.isNative(); abstractMethod = method.isAbstract(); body = method.getBody().isPresent();
                        } else if (declaration instanceof ConstructorDeclaration constructor) {
                            key = key(config, constructor.resolve()); body = true;
                        } else continue;
                        String className = (String) key.get("class");
                        String exclusion = scope.exclusion(className);
                        if (exclusion != null) {
                            excluded.add(Model.obj("method", key, "reason", exclusion));
                            continue;
                        }
                        owners.put(declaration, key);
                        var definition = new java.util.TreeMap<String, Object>(key);
                        definition.putAll(Model.obj("native", nativeMethod, "abstract", abstractMethod, "hasBody", body, "source", relative, "line", line(declaration)));
                        methods.add(definition);
                        if (!body && !abstractMethod) unresolved.add(Model.obj("method", key, "reason",
                                nativeMethod ? "native-body-unavailable" : "no-body-declaration"));
                    } catch (RuntimeException failure) {
                        unresolved.add(Model.obj("reason", "declaration-resolution-failed", "failureType", failure.getClass().getSimpleName(), "source", relative, "line", line(declaration)));
                    }
                }
                for (MethodCallExpr call : unit.findAll(MethodCallExpr.class)) {
                    var caller = owner(call, owners);
                    if (caller == null) continue;
                    // Chained calls share the start of their receiver expression.
                    var position = call.getName();
                    try {
                        var resolved = call.resolve();
                        var target = key(config, resolved);
                        String targetClass = (String) target.get("class");
                        if (reflection(targetClass, (String) target.get("name"))) unresolved.add(sourceSite(relative, position,
                                "caller", caller, "reason", "reflection-target-not-inferred"));
                        recordCall(scope, calls, excluded, sourceSite(relative, position, "caller", caller, "target", target),
                                targetClass, "declared-call", resolved, sourceFiles);
                    } catch (RuntimeException failure) {
                        unresolved.add(sourceSite(relative, position, "caller", caller, "reason", "call-resolution-failed",
                                "failureType", failure.getClass().getSimpleName()));
                    }
                }
                for (LambdaExpr lambda : unit.findAll(LambdaExpr.class)) {
                    var caller = owner(lambda, owners);
                    if (caller != null) unresolved.add(sourceSite(relative, lambda,
                            "caller", caller, "reason", "lambda-body-not-attributed-to-enclosing-method"));
                }
                for (MethodReferenceExpr reference : unit.findAll(MethodReferenceExpr.class)) {
                    var caller = owner(reference, owners);
                    if (caller != null) unresolved.add(sourceSite(relative, reference,
                            "caller", caller, "reason", "method-reference-not-expanded"));
                }
                for (ObjectCreationExpr creation : unit.findAll(ObjectCreationExpr.class)) {
                    var caller = owner(creation, owners);
                    if (caller == null) continue;
                    try {
                        var resolved = creation.resolve();
                        var target = key(config, resolved);
                        recordCall(scope, calls, excluded, sourceSite(relative, creation, "caller", caller, "target", target),
                                (String) target.get("class"),
                                "declared-constructor-call", resolved, sourceFiles);
                    } catch (RuntimeException failure) {
                        unresolved.add(sourceSite(relative, creation, "caller", caller, "reason", "constructor-resolution-failed",
                                "failureType", failure.getClass().getSimpleName()));
                    }
                }
            }
        }
        if (methods.isEmpty() || (!offline && calls.isEmpty())) throw new IllegalStateException("JavaParser produced no included methods or calls");
        return Model.obj("version", "3.28.2", "kind", "declaration-resolution", "languageLevel", config.boot() ? "JAVA_21" : "JAVA_17", "methods", Model.sorted(methods), "calls", Model.sorted(calls), "unresolved", Model.sorted(unresolved), "excluded", Model.sorted(excluded));
    }

    private static void recordCall(Main.PackageScope scope, List<Map<String, Object>> calls, List<Map<String, Object>> excluded,
                                   Map<String, Object> site, String targetClass, String kind,
                                   ResolvedMethodLikeDeclaration resolved, Set<Path> sourceFiles) {
        String reason = scope.exclusion(targetClass);
        if (reason != null) {
            reason += "-call";
        } else if (!fromSelectedSource(resolved.declaringType(), sourceFiles) && !fromSelectedSource(resolved, sourceFiles)) {
            reason = "non-application-call";
        } else {
            site.put("kind", kind);
            calls.add(site);
            return;
        }
        site.put("reason", reason);
        excluded.add(site);
    }

    private static boolean fromSelectedSource(AssociableToAST declaration, Set<Path> sourceFiles) {
        return declaration.toAst().flatMap(Node::findCompilationUnit).flatMap(CompilationUnit::getStorage)
                .map(storage -> storage.getPath().toAbsolutePath().normalize())
                .filter(sourceFiles::contains).isPresent();
    }

    private static Map<String, Object> key(Config config, ResolvedMethodDeclaration method) {
        StringBuilder descriptor = new StringBuilder("(");
        for (int i = 0; i < method.getNumberOfParams(); i++) descriptor.append(descriptor(method.getParam(i).getType(), 0));
        return Model.key(config.module(), binaryName(method.declaringType()), method.getName(),
                descriptor.append(")").append(descriptor(method.getReturnType(), 0)).toString());
    }
    private static Map<String, Object> key(Config config, ResolvedConstructorDeclaration constructor) {
        StringBuilder descriptor = new StringBuilder("(");
        for (int i = 0; i < constructor.getNumberOfParams(); i++) descriptor.append(descriptor(constructor.getParam(i).getType(), 0));
        return Model.key(config.module(), binaryName(constructor.declaringType()), "<init>", descriptor.append(")V").toString());
    }
    private static String descriptor(ResolvedType type, int depth) {
        if (depth > 16) throw new IllegalArgumentException("recursive type erasure");
        if (type.isArray()) return "[" + descriptor(type.asArrayType().getComponentType(), depth + 1);
        if (type.isTypeVariable()) return descriptor(type.erasure(), depth + 1);
        if (type.isReferenceType()) return "L" + binaryName(type.asReferenceType().getTypeDeclaration().orElseThrow()).replace('.', '/') + ";";
        return type.toDescriptor();
    }
    private static String binaryName(ResolvedReferenceTypeDeclaration declaration) {
        String prefix = declaration.getPackageName();
        return (prefix.isEmpty() ? "" : prefix + ".") + declaration.getClassName().replace('.', '$');
    }
    private static int line(Node node) { return node.getBegin().map(p -> p.line).orElse(-1); }
    private static Map<String, Object> sourceSite(String source, Node node, Object... fields) {
        var site = Model.obj(fields);
        var begin = node.getBegin();
        site.put("source", source);
        site.put("line", begin.map(p -> p.line).orElse(-1));
        begin.filter(p -> p.line > 0 && p.column > 0).ifPresent(p -> site.put("column", p.column));
        return site;
    }
    private static Map<String, Object> owner(Node node, Map<Node, Map<String, Object>> owners) {
        Node current = node;
        while (current.getParentNode().isPresent()) {
            current = current.getParentNode().orElseThrow();
            if (current instanceof LambdaExpr) return null;
            if (current instanceof CallableDeclaration<?>) return owners.get(current);
        }
        return null;
    }
    static boolean reflection(String className, String method) {
        return className.startsWith("java.lang.reflect.") || (className.equals("java.lang.Class") && (method.startsWith("getDeclared") || method.equals("getMethod") || method.equals("forName")));
    }
}
