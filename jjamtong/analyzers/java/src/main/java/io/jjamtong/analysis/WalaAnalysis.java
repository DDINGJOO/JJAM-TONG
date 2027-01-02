package io.jjamtong.analysis;

import com.ibm.wala.classLoader.IMethod;
import com.ibm.wala.core.util.config.AnalysisScopeReader;
import com.ibm.wala.ipa.callgraph.cha.CHACallGraph;
import com.ibm.wala.ipa.callgraph.impl.Util;
import com.ibm.wala.ipa.callgraph.Entrypoint;
import com.ibm.wala.ipa.callgraph.impl.DefaultEntrypoint;
import java.nio.file.Path;
import java.util.jar.JarFile;
import com.ibm.wala.ipa.cha.ClassHierarchyFactory;
import com.ibm.wala.types.ClassLoaderReference;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;

final class WalaAnalysis {
    private WalaAnalysis() { }
    static Map<String, Object> run(Config config) throws Exception {
        return run(config, List.of());
    }
    static Map<String, Object> run(Config config, List<Path> dependencies) throws Exception {
        return run(config, dependencies, false);
    }

    static Map<String, Object> run(Config config, List<Path> dependencies, boolean offline) throws Exception {
        var packageScope = Main.PackageScope.from(config);
        var scope = AnalysisScopeReader.instance.makeJavaBinaryAnalysisScope(config.artifact().toString(), null);
        List<JarFile> libraries = new ArrayList<>();
        try {
            for (Path dependency : dependencies) {
                var jar = new JarFile(dependency.toFile());
                libraries.add(jar);
                scope.addToScope(ClassLoaderReference.Extension, jar);
            }
            var hierarchy = ClassHierarchyFactory.make(scope);
            var graph = new CHACallGraph(hierarchy, true);
            List<Entrypoint> entrypoints = new ArrayList<>();
            if (config.allMethods()) {
                for (var type : hierarchy) {
                    if (!type.getClassLoader().getReference().equals(ClassLoaderReference.Application)) continue;
                    for (var method : type.getDeclaredMethods()) {
                        if (packageScope.exclusion(className(method)) == null && !method.isAbstract() && !method.isNative()) entrypoints.add(new DefaultEntrypoint(method, hierarchy));
                    }
                }
            } else Util.makeMainEntrypoints(hierarchy, "L" + config.entrypoint().replace('.', '/')).forEach(entrypoints::add);
            List<Map<String, Object>> entrypointKeys = new ArrayList<>();
            entrypoints.forEach(e -> entrypointKeys.add(key(config, e.getMethod())));
            if (entrypointKeys.isEmpty() || (!config.allMethods() && entrypointKeys.size() != 1)) throw new IllegalArgumentException("WALA requires exactly one included main entrypoint");
            graph.init(entrypoints);
            List<Map<String, Object>> methods = new ArrayList<>(), calls = new ArrayList<>(), unresolved = new ArrayList<>(), excluded = new ArrayList<>();
            Set<Map<String, Object>> reachable = new HashSet<>();
            for (var node : graph) {
                var method = node.getMethod();
                if (!application(method) || packageScope.exclusion(className(method)) != null) continue;
                var caller = key(config, method); reachable.add(caller);
                var sites = node.iterateCallSites();
                while (sites.hasNext()) {
                    var site = sites.next();
                    var declared = site.getDeclaredTarget();
                    String declaredClass = declared.getDeclaringClass().getName().toString().substring(1).replace('/', '.');
                    String declaredName = declared.getName().toString();
                    if (JavaParserAnalysis.reflection(declaredClass, declaredName)) unresolved.add(Model.obj("caller", caller, "reason", "reflection-target-not-inferred", "bytecodeIndex", site.getProgramCounter()));
                    var targets = graph.getPossibleTargets(node, site);
                    for (var targetNode : targets) {
                        var target = targetNode.getMethod();
                        String reason = exclusionReason(packageScope, target);
                        if (reason == null) {
                            calls.add(Model.obj("caller", caller, "target", key(config, target), "kind", "possible-call", "bytecodeIndex", site.getProgramCounter()));
                        } else {
                            excluded.add(Model.obj("caller", caller, "target", key(config, target), "reason", reason, "bytecodeIndex", site.getProgramCounter()));
                        }
                    }
                    if (targets.isEmpty()) {
                        // The application-only graph omits library nodes. Check for a known
                        // declaration before interpreting an empty candidate set as a gap.
                        var declaration = hierarchy.resolveMethod(declared);
                        String reason = declaration == null ? null : exclusionReason(packageScope, declaration);
                        if (reason == null) {
                            unresolved.add(Model.obj("caller", caller, "target", Model.key(config.module(), declaredClass,
                                    declaredName, declared.getDescriptor().toString()), "reason", "no-included-CHA-target",
                                    "bytecodeIndex", site.getProgramCounter()));
                        } else {
                            excluded.add(Model.obj("caller", caller, "target", key(config, declaration), "reason", reason,
                                    "bytecodeIndex", site.getProgramCounter()));
                        }
                    }
                }
            }
            for (var type : hierarchy) {
                if (!type.getClassLoader().getReference().equals(ClassLoaderReference.Application)) continue;
                for (var method : type.getDeclaredMethods()) {
                    var methodKey = key(config, method);
                    String exclusion = packageScope.exclusion(className(method));
                    if (exclusion != null) {
                        excluded.add(Model.obj("method", methodKey, "reason", exclusion));
                        continue;
                    }
                    var definition = new java.util.TreeMap<String, Object>(methodKey);
                    definition.putAll(Model.obj("native", method.isNative(), "abstract", method.isAbstract(), "hasBody", !method.isNative() && !method.isAbstract(), "reachable", reachable.contains(methodKey)));
                    methods.add(definition);
                    if (method.isNative()) unresolved.add(Model.obj("method", methodKey, "reason", "native-body-unavailable"));
                }
            }
            if (methods.isEmpty() || (!offline && calls.isEmpty())) throw new IllegalStateException("WALA produced no included methods or calls");
            return Model.obj("version", "1.9.0", "algorithm", "CHA", "kind", "static-possible-call", "applicationOnly", true, "entrypoints", Model.sorted(entrypointKeys), "reflectionPolicy", "not-inferred", "reachability", config.allMethods() ? "all-included-concrete-methods-as-synthetic-roots" : "entrypoint-reachable-call-edges-only", "methods", Model.sorted(methods), "calls", Model.sorted(calls), "unresolved", Model.sorted(unresolved), "excluded", Model.sorted(excluded));
        } finally {
            for (JarFile library : libraries) library.close();
        }
    }
    private static String exclusionReason(Main.PackageScope scope, IMethod method) {
        String exclusion = scope.exclusion(className(method));
        if (exclusion != null) return exclusion + "-call";
        return application(method) ? null : "non-application-call";
    }
    private static boolean application(IMethod method) { return method.getDeclaringClass().getClassLoader().getReference().equals(ClassLoaderReference.Application); }
    private static String className(IMethod method) { return method.getDeclaringClass().getName().toString().substring(1).replace('/', '.'); }
    private static Map<String, Object> key(Config config, IMethod method) { return Model.key(config.module(), className(method), method.getName().toString(), method.getDescriptor().toString()); }
}
