import com.google.gson.Gson;
import com.google.gson.GsonBuilder;
import com.ibm.wala.classLoader.IMethod;
import com.ibm.wala.classLoader.JavaLanguage;
import com.ibm.wala.core.util.config.AnalysisScopeReader;
import com.ibm.wala.ipa.callgraph.AnalysisCacheImpl;
import com.ibm.wala.ipa.callgraph.AnalysisOptions;
import com.ibm.wala.ipa.callgraph.CGNode;
import com.ibm.wala.ipa.callgraph.CallGraph;
import com.ibm.wala.ipa.callgraph.Entrypoint;
import com.ibm.wala.ipa.callgraph.cha.CHACallGraph;
import com.ibm.wala.ipa.callgraph.impl.DefaultEntrypoint;
import com.ibm.wala.ipa.callgraph.impl.Util;
import com.ibm.wala.ipa.callgraph.propagation.SSAPropagationCallGraphBuilder;
import com.ibm.wala.ipa.callgraph.propagation.cfa.ZeroXInstanceKeys;
import com.ibm.wala.ipa.cha.ClassHierarchyFactory;
import com.ibm.wala.types.ClassLoaderReference;
import com.ibm.wala.types.Selector;
import com.ibm.wala.types.TypeName;
import com.ibm.wala.types.TypeReference;

import java.io.File;
import java.io.IOException;
import java.io.OutputStream;
import java.io.OutputStreamWriter;
import java.io.Writer;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardOpenOption;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.HashMap;
import java.util.HashSet;
import java.util.Iterator;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TreeMap;

/** Bounded WALA 1.9.0 experiment probe; it never executes the analyzed program. */
public final class StrategyProbe {
  private static final Gson JSON = new GsonBuilder().disableHtmlEscaping().serializeNulls().setPrettyPrinting().create();
  private static final int ZERO_X_FLAGS = ZeroXInstanceKeys.ALLOCATIONS | ZeroXInstanceKeys.SMUSH_STRINGS
      | ZeroXInstanceKeys.SMUSH_THROWABLES | ZeroXInstanceKeys.SMUSH_PRIMITIVE_HOLDERS | ZeroXInstanceKeys.SMUSH_MANY;
  private static final List<String> ZERO_X_FLAG_NAMES = List.of(
      "ALLOCATIONS", "SMUSH_STRINGS", "SMUSH_THROWABLES", "SMUSH_PRIMITIVE_HOLDERS", "SMUSH_MANY");

  private StrategyProbe() {}

  public static void main(String[] args) throws Exception {
    Map<String, String> arguments = arguments(args);
    String algorithm = required(arguments, "algorithm");
    if (!Set.of("CHA", "0-CFA", "0-1-CFA", "NCFA-0", "NCFA-1").contains(algorithm)) {
      throw new IllegalArgumentException("algorithm must be CHA, 0-CFA, 0-1-CFA, NCFA-0, or NCFA-1");
    }
    String artifact = required(arguments, "artifact");
    String entrypoint = required(arguments, "entrypoint");
    String includePackage = required(arguments, "include-package");

    String analysisClasspath = arguments.getOrDefault("classpath", artifact);
    if (analysisClasspath.isBlank()) throw new IllegalArgumentException("--classpath must not be blank");
    Path declaredArtifact = Path.of(artifact).toRealPath();
    Set<Path> classpathInputs = new HashSet<>();
    for (String part : analysisClasspath.split(java.util.regex.Pattern.quote(File.pathSeparator), -1)) {
      if (part.isBlank()) throw new IllegalArgumentException("classpath must not contain empty entries");
      Path input = Path.of(part).toRealPath();
      if (!Files.isRegularFile(input) || !classpathInputs.add(input)) {
        throw new IllegalArgumentException("classpath requires unique regular JAR inputs");
      }
    }
    if (!classpathInputs.contains(declaredArtifact)) {
      throw new IllegalArgumentException("classpath must include the declared artifact exactly once");
    }
    var scope = AnalysisScopeReader.instance.makeJavaBinaryAnalysisScope(analysisClasspath, (File) null);
    var hierarchy = ClassHierarchyFactory.make(scope);
    RootSelection roots = selectEntrypoints(hierarchy, entrypoint, includePackage, arguments.get("entrypoint-method"));
    List<Entrypoint> entrypoints = roots.entrypoints;

    CallGraph graph;
    Map<String, Object> analysisPolicy;
    if (algorithm.equals("CHA")) {
      graph = new CHACallGraph(hierarchy, true);
      ((CHACallGraph) graph).init(entrypoints);
      analysisPolicy = chaPolicy();
    } else {
      AnalysisOptions options = new AnalysisOptions(scope, entrypoints);
      // Every pointer policy uses this setting. CHA has no reflection expansion option.
      options.setReflectionOptions(AnalysisOptions.ReflectionOptions.NONE);
      var cache = new AnalysisCacheImpl();
      SSAPropagationCallGraphBuilder builder;
      if (algorithm.equals("0-CFA")) {
        builder = Util.makeZeroCFABuilder(JavaLanguage.get(), options, cache, hierarchy);
        analysisPolicy = pointerPolicy("Util.makeZeroCFABuilder(Language, AnalysisOptions, IAnalysisCacheView, IClassHierarchy)", null, builder, ZeroXInstanceKeys.NONE);
      } else if (algorithm.equals("0-1-CFA")) {
        builder = Util.makeZeroOneCFABuilder(JavaLanguage.get(), options, cache, hierarchy);
        analysisPolicy = pointerPolicy("Util.makeZeroOneCFABuilder(Language, AnalysisOptions, IAnalysisCacheView, IClassHierarchy)", null, builder, ZERO_X_FLAGS);
      } else {
        int depth = algorithm.equals("NCFA-0") ? 0 : 1;
        builder = Util.makeNCFABuilder(depth, JavaLanguage.get(), options, cache, hierarchy);
        analysisPolicy = pointerPolicy("Util.makeNCFABuilder(int, Language, AnalysisOptions, IAnalysisCacheView, IClassHierarchy)", depth, builder, ZERO_X_FLAGS);
      }
      graph = builder.makeCallGraph(options, null);
    }

    Map<String, Object> result = report(graph, hierarchy, algorithm, includePackage, entrypoint, analysisPolicy, roots.policy);
    String output = arguments.get("output");
    long limit = Long.parseLong(arguments.getOrDefault("max-output-bytes", "16777216"));
    if (limit < 1024 || limit > 67108864) throw new IllegalArgumentException("output budget must be 1 KiB..64 MiB");
    OutputStream destination = output == null ? System.out
        : Files.newOutputStream(Path.of(output), StandardOpenOption.CREATE_NEW, StandardOpenOption.WRITE);
    try (Writer writer = new OutputStreamWriter(new LimitedOutput(destination, limit), StandardCharsets.UTF_8)) {
      JSON.toJson(result, writer);
      writer.write("\n");
    }
  }

  private static Map<String, Object> report(CallGraph graph, Iterable<com.ibm.wala.classLoader.IClass> hierarchy,
                                            String algorithm, String includePackage, String entrypoint,
                                            Map<String, Object> analysisPolicy, Map<String, Object> entrypointPolicy) {
    Set<Map<String, String>> reachable = new HashSet<>();
    List<Map<String, Object>> rawCalls = new ArrayList<>();
    List<Map<String, Object>> unresolved = new ArrayList<>();
    List<Map<String, Object>> excludedCalls = new ArrayList<>();
    Set<String> applicationSites = new HashSet<>();
    int wholeEdges = 0;
    for (CGNode node : graph) {
      Iterator<CGNode> successors = graph.getSuccNodes(node);
      while (successors.hasNext()) { successors.next(); wholeEdges++; }
      IMethod method = node.getMethod();
      if (!included(method, includePackage)) continue;
      Map<String, String> caller = key(method);
      reachable.add(caller);
      var sites = node.iterateCallSites();
      while (sites.hasNext()) {
        var site = sites.next();
        applicationSites.add(JSON.toJson(caller) + "|" + node.getContext() + "|" + site.getProgramCounter());
        boolean foundIncludedTarget = false;
        for (CGNode targetNode : graph.getPossibleTargets(node, site)) {
          IMethod target = targetNode.getMethod();
          if (included(target, includePackage)) {
            foundIncludedTarget = true;
            Map<String, Object> call = new TreeMap<>();
            call.put("caller", caller); call.put("target", key(target));
            call.put("bytecodeIndex", site.getProgramCounter());
            call.put("callerContext", node.getContext().toString());
            call.put("targetContext", targetNode.getContext().toString());
            rawCalls.add(call);
          }
        }
        if (!foundIncludedTarget) {
          Map<String, Object> missing = new TreeMap<>();
          missing.put("caller", caller); missing.put("bytecodeIndex", site.getProgramCounter());
          String declaredClass = site.getDeclaredTarget().getDeclaringClass().getName().toString().substring(1).replace('/', '.');
          missing.put("declaredTargetClass", declaredClass);
          if (classIncluded(declaredClass, includePackage)) {
            missing.put("reason", "no-included-target");
            unresolved.add(missing);
          } else {
            missing.put("reason", "outside-application-report-scope");
            excludedCalls.add(missing);
          }
        }
      }
    }

    List<Map<String, Object>> methods = new ArrayList<>();
    for (var type : hierarchy) {
      if (!type.getClassLoader().getReference().equals(ClassLoaderReference.Application)) continue;
      for (IMethod method : type.getDeclaredMethods()) {
        if (!classIncluded(className(method), includePackage)) continue;
        Map<String, Object> item = new TreeMap<>(key(method));
        item.put("reachable", reachable.contains(key(method)));
        item.put("native", method.isNative()); item.put("abstract", method.isAbstract());
        methods.add(item);
      }
    }
    List<Map<String, Object>> projected = new ArrayList<>();
    Set<String> seen = new HashSet<>();
    for (Map<String, Object> call : rawCalls) {
      String identity = JSON.toJson(call.get("caller")) + "->" + JSON.toJson(call.get("target"));
      if (seen.add(identity)) {
        Map<String, Object> pair = new TreeMap<>();
        pair.put("caller", call.get("caller")); pair.put("target", call.get("target"));
        projected.add(pair);
      }
    }
    Comparator<Map<String, ?>> order = Comparator.comparing(JSON::toJson);
    methods.sort(order); rawCalls.sort(order); projected.sort(order); unresolved.sort(order); excludedCalls.sort(order);
    Map<String, Object> wholeGraph = new TreeMap<>();
    wholeGraph.put("contextNodeCount", graph.getNumberOfNodes()); wholeGraph.put("edgeCount", wholeEdges);
    Map<String, Object> result = new TreeMap<>();
    result.put("schema", "jjamtong.callgraph-strategy.v1");
    result.put("status", "complete"); result.put("walaVersion", "1.9.0");
    result.put("algorithm", algorithm); result.put("entrypoint", entrypoint); result.put("includePackage", includePackage);
    result.put("entrypointPolicy", entrypointPolicy);
    result.put("analysisPolicy", analysisPolicy);
    result.put("reflectionPolicy", "NONE");
    result.put("reflectionPolicyNote", algorithm.equals("CHA")
        ? "CHA is initialized from the declared entrypoints without pointer-analysis reflection expansion."
        : "AnalysisOptions.ReflectionOptions.NONE.");
    result.put("methods", methods); result.put("calls", rawCalls); result.put("projectedPairs", projected);
    result.put("rawApplicationCallsiteCount", applicationSites.size());
    result.put("rawApplicationCallEdgeCount", rawCalls.size()); result.put("wholeGraph", wholeGraph);
    result.put("unresolved", unresolved);
    result.put("excludedCalls", excludedCalls);
    return result;
  }

  private static Map<String, Object> chaPolicy() {
    Map<String, Object> policy = new TreeMap<>();
    policy.put("builderApi", "new CHACallGraph(IClassHierarchy, boolean).init(Iterable<Entrypoint>)");
    policy.put("configuredCallStringDepth", null);
    policy.put("configuredHeapAbstraction", null);
    policy.put("runtimeBuilderClass", CHACallGraph.class.getName());
    policy.put("runtimeContextSelectorClass", null);
    policy.put("runtimeInstanceKeyFactoryClass", null);
    return policy;
  }

  private static Map<String, Object> pointerPolicy(String builderApi, Integer depth,
                                                     SSAPropagationCallGraphBuilder builder, int heapFlags) {
    Map<String, Object> heap = new TreeMap<>();
    heap.put("factory", "com.ibm.wala.ipa.callgraph.propagation.cfa.ZeroXInstanceKeys");
    heap.put("flags", heapFlags);
    heap.put("flagNames", heapFlags == ZeroXInstanceKeys.NONE ? List.of() : ZERO_X_FLAG_NAMES);
    Map<String, Object> policy = new TreeMap<>();
    policy.put("builderApi", builderApi);
    policy.put("configuredCallStringDepth", depth);
    policy.put("configuredHeapAbstraction", heap);
    policy.put("runtimeBuilderClass", builder.getClass().getName());
    policy.put("runtimeContextSelectorClass", builder.getContextSelector().getClass().getName());
    policy.put("runtimeInstanceKeyFactoryClass", builder.getInstanceKeys().getClass().getName());
    return policy;
  }

  private static RootSelection selectEntrypoints(com.ibm.wala.ipa.cha.IClassHierarchy hierarchy,
                                                  String entrypoint, String includePackage, String selectorText) {
    List<Entrypoint> roots = new ArrayList<>();
    Map<String, Object> policy = new TreeMap<>();
    policy.put("requestedClass", entrypoint);
    policy.put("requestedSelector", selectorText);
    policy.put("frameworkModel", "NONE");
    if (selectorText == null) {
      Util.makeMainEntrypoints(hierarchy, "L" + entrypoint.replace('.', '/')).forEach(roots::add);
      if (roots.size() != 1) throw new IllegalArgumentException("expected exactly one main entrypoint: " + entrypoint);
      policy.put("kind", "main");
      policy.put("resolvedMethods", List.of(key(roots.get(0).getMethod())));
      policy.put("receiverParameterModel", "WALA Util.makeMainEntrypoints default main entrypoint");
      return new RootSelection(roots, policy);
    }
    if (!selectorText.matches("[^\\s()]+\\([^\\s()]*\\).+")) {
      throw new IllegalArgumentException("--entrypoint-method must be an exact JVM selector such as handle(I)I");
    }
    final Selector selector;
    try {
      selector = Selector.make(selectorText);
    } catch (RuntimeException error) {
      throw new IllegalArgumentException("malformed --entrypoint-method selector: " + selectorText, error);
    }
    TypeReference type = TypeReference.findOrCreate(ClassLoaderReference.Application,
        TypeName.string2TypeName("L" + entrypoint.replace('.', '/')));
    var owner = hierarchy.lookupClass(type);
    if (owner == null || !owner.getClassLoader().getReference().equals(ClassLoaderReference.Application)) {
      throw new IllegalArgumentException("exact entrypoint class is not an application class: " + entrypoint);
    }
    if (!classIncluded(entrypoint, includePackage)) {
      throw new IllegalArgumentException("exact entrypoint class is outside --include-package: " + entrypoint);
    }
    IMethod method = null;
    for (IMethod candidate : owner.getDeclaredMethods()) {
      if (candidate.getSelector().equals(selector)) {
        method = candidate;
        break;
      }
    }
    if (method == null) throw new IllegalArgumentException("exact entrypoint method not declared by class: " + selectorText);
    if (method.isNative() || method.isAbstract()) {
      throw new IllegalArgumentException("exact entrypoint method must be concrete and non-native: " + selectorText);
    }
    roots.add(new DefaultEntrypoint(method, hierarchy));
    policy.put("kind", "exact-method");
    policy.put("resolvedMethods", List.of(key(method)));
    policy.put("receiverParameterModel", "WALA DefaultEntrypoint(IMethod, IClassHierarchy)");
    return new RootSelection(roots, policy);
  }

  private static final class RootSelection {
    private final List<Entrypoint> entrypoints;
    private final Map<String, Object> policy;
    private RootSelection(List<Entrypoint> entrypoints, Map<String, Object> policy) {
      this.entrypoints = entrypoints;
      this.policy = policy;
    }
  }

  private static boolean included(IMethod method, String includePackage) {
    return method.getDeclaringClass().getClassLoader().getReference().equals(ClassLoaderReference.Application)
        && classIncluded(className(method), includePackage);
  }
  private static boolean classIncluded(String className, String includePackage) {
    return className.equals(includePackage) || className.startsWith(includePackage + ".");
  }
  private static String className(IMethod method) {
    return method.getDeclaringClass().getName().toString().substring(1).replace('/', '.');
  }
  private static Map<String, String> key(IMethod method) {
    Map<String, String> key = new TreeMap<>();
    key.put("class", className(method)); key.put("name", method.getName().toString());
    key.put("descriptor", method.getDescriptor().toString()); return key;
  }
  private static Map<String, String> arguments(String[] args) {
    Map<String, String> values = new HashMap<>();
    for (int index = 0; index < args.length; index += 2) {
      if (!Set.of("--algorithm", "--artifact", "--classpath", "--entrypoint", "--entrypoint-method", "--include-package", "--output", "--max-output-bytes").contains(args[index])
          || index + 1 >= args.length || values.put(args[index].substring(2), args[index + 1]) != null) {
        throw new IllegalArgumentException("expected unique --name value arguments");
      }
    }
    return values;
  }
  private static String required(Map<String, String> arguments, String name) {
    String value = arguments.get(name);
    if (value == null || value.isBlank()) throw new IllegalArgumentException("missing --" + name);
    return value;
  }

  private static final class LimitedOutput extends OutputStream {
    private final OutputStream delegate;
    private final long maximum;
    private long count;

    LimitedOutput(OutputStream delegate, long maximum) { this.delegate = delegate; this.maximum = maximum; }
    @Override public void write(int value) throws IOException {
      if (count == maximum) throw new IOException("serialized output byte budget exceeded");
      delegate.write(value); count++;
    }
    @Override public void write(byte[] data, int offset, int length) throws IOException {
      if (length > maximum - count) throw new IOException("serialized output byte budget exceeded");
      delegate.write(data, offset, length); count += length;
    }
    @Override public void flush() throws IOException { delegate.flush(); }
    @Override public void close() throws IOException { delegate.close(); }
  }
}
