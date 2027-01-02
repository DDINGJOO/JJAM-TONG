import com.github.javaparser.*;
import com.github.javaparser.ast.*;
import com.github.javaparser.ast.body.*;
import com.github.javaparser.ast.expr.*;
import com.github.javaparser.ast.stmt.*;
import com.github.javaparser.ast.type.*;
import com.github.javaparser.resolution.declarations.*;
import com.github.javaparser.resolution.UnsolvedSymbolException;
import com.github.javaparser.symbolsolver.JavaSymbolSolver;
import com.github.javaparser.symbolsolver.javaparsermodel.JavaParserFacade;
import com.github.javaparser.symbolsolver.resolution.typesolvers.*;
import com.google.gson.*;
import java.io.*;
import java.nio.*;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.nio.file.attribute.BasicFileAttributes;
import java.security.*;
import java.time.*;
import java.util.*;
import java.util.stream.*;

/** Conservative source declaration index; it never runs target code or reads target configuration. */
public final class SourceIndex {
  static final Gson JSON=new GsonBuilder().disableHtmlEscaping().serializeNulls().create();
  static final Map<String,Map<String,Object>> METHODS=new TreeMap<>();
  static final Map<String,List<String>> DECLARATIONS=new HashMap<>();
  static final Map<String,List<String>> GETTER_DELEGATES=new HashMap<>();
  static final Map<String,Map<String,Integer>> DIAG_COUNTS=new TreeMap<>();
  static final Map<String,Integer> LIMIT_COUNTS=new TreeMap<>(), MODULE_FILES=new TreeMap<>();
  static final Map<String,Integer> RESOLUTION_COUNTS=new TreeMap<>();
  static final List<Map<String,Object>> EDGES=new ArrayList<>(), ROUTES=new ArrayList<>();
  static final List<Map<String,Object>> FIELDS=new ArrayList<>();
  static final List<Map<String,Object>> CALLS=new ArrayList<>();
  static final List<Map<String,Object>> FILE_DIAGNOSTICS=new ArrayList<>();
  static final List<Map<String,Object>> APPLICATIONS=new ArrayList<>();
  static final List<Map<String,Object>> SPRING_DIAGNOSTICS=new ArrayList<>();
  static final Map<CallableDeclaration<?>,String> CALLABLE_IDS=new IdentityHashMap<>();
  static final Set<String> SOURCE_CLASSES=new HashSet<>();
  static final Map<String,TypeDeclaration<?>> SOURCE_TYPES=new HashMap<>();
  static int files,parsed,failed,abstractCount,unresolved,externalCalls;
  static Path source,gitRoot; static String label;
  static final int CACHE=32, MAX_GUARD_DEPTH=16, MAX_GUARD_LENGTH=512, MAX_CLASSPATH_JARS=8;
  static final long MAX_CLASSPATH_JAR_BYTES=32L*1024*1024, MAX_CLASSPATH_BYTES=64L*1024*1024;

  public static void main(String[] a) throws Exception {
    Map<String,String> args=arguments(a); source=Path.of(req(args,"--source")).toRealPath();
    gitRoot=Path.of(args.getOrDefault("--git-root",source.toString())).toRealPath();
    Path output=Path.of(req(args,"--output")); label=args.getOrDefault("--label","service");
    long outputBudget=Long.parseLong(args.getOrDefault("--max-output-bytes","67108864"));
    if(outputBudget<=0)throw new IllegalArgumentException("serialized output budget must be positive");
    List<ClasspathInput> classpath=classpath(args.getOrDefault("--classpath-json","[]"));
    long started=System.nanoTime(); GitIdentity gitBefore=gitIdentity();
    String layoutJson=args.get("--module-layout-json");
    boolean includeAllSelectedJava=args.containsKey("--include-all-selected-java");
    if(includeAllSelectedJava&&(layoutJson==null||!"true".equals(args.get("--include-all-selected-java"))))
      throw new IllegalArgumentException("full Java source traversal requires an explicit layout");
    JsonObject layout=args.containsKey("--module-layout-json")?readLayout(args.get("--module-layout-json")):null;
    List<SourceRoot> roots=roots(source,layout);
    List<Path> java=files(roots,layout!=null);
    if(layout!=null)validateSelectedFiles(roots,java);
    String pre=digest(java); files=java.size();
    // Direct source parsing needs token ranges; type resolution reuses these ASTs without a second source parser.
    ParserConfiguration parseCfg=new ParserConfiguration().setLanguageLevel(ParserConfiguration.LanguageLevel.JAVA_21).setStoreTokens(true).setAttributeComments(false);
    MemoryTypeSolver memory=new MemoryTypeSolver();
    CombinedTypeSolver solver=new CombinedTypeSolver(memory,new ReflectionTypeSolver());
    for(ClasspathInput input:classpath) solver.add(new JarTypeSolver(input.path));
    JavaSymbolSolver resolver=new JavaSymbolSolver(solver); parseCfg.setSymbolResolver(resolver);
    JavaParser parser=new JavaParser(parseCfg); List<Unit> units=new ArrayList<>();
    for(Path p:java) { MODULE_FILES.merge(module(p,roots),1,Integer::sum); try {
      ParseResult<CompilationUnit> result=parser.parse(p);
      if(!result.isSuccessful()||result.getResult().isEmpty()){fileFailure(p,roots);continue;}
      parsed++; units.add(new Unit(p,result.getResult().orElseThrow(),module(p,roots),relative(p)));
    } catch(Exception e) { fileFailure(p,roots); } }
    // Reuse the ASTs already parsed; missing dependency types must not trigger disk reparsing.
    Map<String,List<TypeDeclaration<?>>> types=new TreeMap<>();
    for(Unit u:units) for(TypeDeclaration<?> type:u.cu.findAll(TypeDeclaration.class))
      types.computeIfAbsent(clazz(type),k->new ArrayList<>()).add(type);
    JavaParserFacade facade=JavaParserFacade.get(solver);
    SOURCE_CLASSES.addAll(types.keySet());
    for(var entry:types.entrySet()) if(entry.getValue().size()==1) SOURCE_TYPES.put(entry.getKey(),entry.getValue().get(0));
    boolean cyclicSource=hasSimpleSourceCycle(types.values().stream().flatMap(Collection::stream).toList());
    if(cyclicSource)limit("SOURCE_INHERITANCE_CYCLE_OR_DEPTH");
    for(var entry:types.entrySet()) {
      if(entry.getValue().size()!=1){limit("AMBIGUOUS_SOURCE_TYPE");continue;}
      if(cyclicSource)continue;
      try { memory.addDeclaration(entry.getKey(),facade.getTypeDeclaration(entry.getValue().get(0))); }
      catch(Exception|StackOverflowError error){limit("UNSUPPORTED_SOURCE_TYPE");}
    }
    for(Unit u:units) declarations(u);
    Map<String,Object> springInjection=springInjection(units);
    discoverApplications(units);
    for(Unit u:units) calls(u);
    markDelegatingGetters();
    List<Path> postFiles=files(roots(source,layout),layout!=null); String post=digest(postFiles); GitIdentity gitAfter=gitIdentity();
    if(!samePaths(java,postFiles)||!pre.equals(post)||!gitBefore.equals(gitAfter))
      throw new IllegalStateException("selected source or git revision changed during collection; no exact snapshot published");
    if(!sameClasspath(classpath))throw new IllegalStateException("explicit dependency JAR changed during collection; no exact snapshot published");
    Map<String,Object> service=obj("name",label,"revision",gitBefore.revision,"dirty",gitBefore.dirty,"sourceSha256",pre,"capturedAt",Instant.now().toString(),"scope","SOURCE_DECLARATIONS","runtime","not-collected","artifact","not-linked");
    List<Map<String,Object>> modules=MODULE_FILES.keySet().stream().map(m->obj("id",m,"name",m,"sourceFiles",MODULE_FILES.get(m),"methods",(int)METHODS.values().stream().filter(x->m.equals(x.get("module"))).count(),"routes",(int)ROUTES.stream().filter(x->m.equals(x.get("module"))).count())).toList();
    Map<String,Object> metrics=obj("sourceFiles",files,"parsedFiles",parsed,"failedFiles",failed,"methodCount",METHODS.size(),"routeCount",ROUTES.size(),"edgeCount",EDGES.size(),"unresolvedCallCount",unresolved,"externalCallCount",externalCalls,"abstractDeclarations",abstractCount,"analysisSeconds",(System.nanoTime()-started)/1_000_000_000.0,"maxRssBytes",0);
    metrics.put("callSiteCount",CALLS.size()); metrics.put("resolutionReasonCounts",new TreeMap<>(RESOLUTION_COUNTS));
    String typePolicy=classpath.isEmpty()?"source AST declarations in memory; JDK reflection; no dependency classpath":"source AST declarations in memory; JDK reflection; explicit bounded dependency JARs";
    String parsePolicy="JAVA_21; token ranges retained; comment attribution disabled; unsuccessful or partial parse rejected";
    String snapshotPolicy="root-relative deterministic framed bytes; source-set, dependency JAR hashes, and original Git identity rechecked";
    if(includeAllSelectedJava)snapshotPolicy+="; all directories within explicit roots";
    String repositoryRef=gitBefore.remote;
    String repositoryFingerprint=repositoryRef.isEmpty()?"":stableId(repositoryRef);
    String collectionPolicyFingerprint=stableId("jjamtong.service-source.v1|JavaParser 3.28.2|"+typePolicy+"|"+parsePolicy+"|"+snapshotPolicy);
    Map<String,Object> provenance=obj("javaVersion",System.getProperty("java.version"),"parser","JavaParser 3.28.2","typePolicy",typePolicy,"parsePolicy",parsePolicy,"guardPolicy","lexical branch guards only; not execution proof","snapshotPolicy",snapshotPolicy,"repositoryFingerprintSha256",repositoryFingerprint,"collectionPolicyFingerprintSha256",collectionPolicyFingerprint);
    if(layout!=null)provenance.put("sourceLayout",layout);
    provenance.put("serializedOutputBudgetBytes",outputBudget);
    if(!classpath.isEmpty())provenance.put("classpathInputs",classpath.stream().map(x->obj("kind","explicit-jar","sha256",x.sha256,"bytes",x.bytes)).toList());
    Map<String,Object> out=obj("schema","jjamtong.service-source.v1","service",service,"metrics",metrics,"modules",modules,"limitations",limits(),"methods",new ArrayList<>(METHODS.values()),"fields",FIELDS,"endpoints",ROUTES,"edges",EDGES,"calls",CALLS,"diagnostics",diagnostics(),"provenance",provenance);
    out.put("applicationDiscovery",applicationDiscovery());
    out.put("springInjection",springInjection);
    out.put("fileDiagnostics",FILE_DIAGNOSTICS);
    Path parent=output.toAbsolutePath().getParent(); if(parent==null)throw new IllegalArgumentException("output requires a parent directory"); Files.createDirectories(parent);
    writeSnapshot(output,out,outputBudget);
  }
  static void writeSnapshot(Path output,Map<String,Object> value,long limit)throws IOException {
    boolean created=false;
    try {
      OutputStream file=Files.newOutputStream(output,StandardOpenOption.CREATE_NEW);
      created=true;
      try(Writer writer=new OutputStreamWriter(new LimitedOutputStream(file,limit),StandardCharsets.UTF_8)) {
        JSON.toJson(value,writer); writer.write('\n');
      }
    } catch(IOException|RuntimeException error) {
      if(created)Files.deleteIfExists(output);
      throw error;
    }
  }
  static final class LimitedOutputStream extends FilterOutputStream {
    final long limit; long written;
    LimitedOutputStream(OutputStream out,long limit){super(out);this.limit=limit;}
    void require(int bytes)throws IOException {
      if(bytes>limit-written)throw new IOException("serialized output bytes exceeds configured budget");
    }
    @Override public void write(int value)throws IOException {require(1);out.write(value);written++;}
    @Override public void write(byte[] bytes,int offset,int length)throws IOException {require(length);out.write(bytes,offset,length);written+=length;}
  }
  static void declarations(Unit u) {
    for(FieldDeclaration field:u.cu.findAll(FieldDeclaration.class)) for(VariableDeclarator variable:field.getVariables()) {
      String cls=clazz(field), key=u.module+":"+cls+"@"+u.path+"#"+variable.getNameAsString();
      FIELDS.add(obj("key",stableId(key),"fingerprintSha256",stableId(field.toString())));
    }
    for(CallableDeclaration<?> d:u.cu.findAll(CallableDeclaration.class)) {
      String cls=clazz(d), name=d instanceof ConstructorDeclaration?"<init>":d.getNameAsString(), sig=signature(d);
      // Keep the identifier of previously collected declarations, which used the unknown line sentinel.
      String id=stableId(u.module+":"+cls+"#"+name+sig+"@"+u.path+":0");
      CALLABLE_IDS.put(d,id);
      boolean abs=d instanceof MethodDeclaration m&&m.getBody().isEmpty()&&!m.isNative(); if(abs)abstractCount++;
      String visibility=d.isPublic()?"public":d.isProtected()?"protected":d.isPrivate()?"private":"package";
      List<String> noise=new ArrayList<>();if(d instanceof ConstructorDeclaration)noise.add("constructor");if(accessor(d))noise.add("simple-accessor");
      METHODS.put(id,obj("id",id,"module",u.module,"className",cls,"name",name,"signature",sig,"path",u.path,"line",line(d.getName()),"kind",d instanceof ConstructorDeclaration?"constructor":"method","visibility",visibility,"abstract",abs,"static",d.isStatic(),"fingerprintSha256",stableId(d.toString()),"incoming",0,"outgoing",0,"noiseReasons",noise));
      DECLARATIONS.computeIfAbsent(key(cls,name,sig),k->new ArrayList<>()).add(id); routes(u,d,id,cls);
    }
  }
  static String stableId(String value) {
    try{return HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(value.getBytes(StandardCharsets.UTF_8)));}
    catch(NoSuchAlgorithmException error){throw new IllegalStateException(error);}
  }
  static void fileFailure(Path path,List<SourceRoot> roots) {
    failed++;limit("PARSE_FAILURE");
    FILE_DIAGNOSTICS.add(obj("code","PARSE_FAILURE","path",relative(path),"module",module(path,roots),"message","Source file could not be parsed completely; declarations and calls are unknown."));
    SPRING_DIAGNOSTICS.add(springDiagnostic("PARSE_FAILURE",module(path,roots),relative(path),0));
  }
  static Map<String,Object> springInjection(List<Unit> units) {
    List<Map<String,Object>> records=new ArrayList<>();
    for(Unit u:units) for(CallableDeclaration<?> callable:u.cu.findAll(CallableDeclaration.class)) {
      String consumer=CALLABLE_IDS.get(callable);
      if(consumer==null)continue;
      String kind=callable instanceof ConstructorDeclaration?"constructor_parameter":springBean(callable,u)==AnnotationEvidence.POSITIVE?"bean_factory_parameter":null;
      if(kind==null)continue;
      for(int index=0;index<callable.getParameters().size();index++)
        records.add(springParameter(u,callable,consumer,index,kind));
    }
    records.sort(Comparator.comparing((Map<String,Object> x)->(String)x.get("module"))
        .thenComparing(x->(String)x.get("path")).thenComparingInt(x->((Number)x.get("line")).intValue())
        .thenComparing(x->(String)x.get("consumerRef")).thenComparingInt(x->((Number)x.get("parameterIndex")).intValue()));
    SPRING_DIAGNOSTICS.sort(Comparator.comparing((Map<String,Object> x)->(String)x.get("module"))
        .thenComparing(x->(String)x.get("path")).thenComparingInt(x->((Number)x.get("line")).intValue())
        .thenComparing(x->(String)x.get("code")));
    boolean partial=failed>0||!SPRING_DIAGNOSTICS.isEmpty()||records.stream().anyMatch(x->x.get("status").equals("PARTIAL"));
    return obj("schema","jjamtong.spring-injection-declarations.v1","policy","source-declarations-only.v1",
        "status",partial?"PARTIAL":"DECLARATIONS_ONLY","records",records,"diagnostics",new ArrayList<>(SPRING_DIAGNOSTICS),
        "limitations",List.of("Does not establish bean registration or selection.","Does not evaluate profiles, constants, or other configuration.","Does not include runtime evidence.","Does not complete proxy, condition, or meta-annotation support.","Does not repair framework call graphs."));
  }
  static Map<String,Object> springParameter(Unit u,CallableDeclaration<?> callable,String consumer,int index,String kind) {
    Parameter parameter=callable.getParameter(index); String id=stableId(u.module+":"+consumer+":"+index); List<String> reasons=new ArrayList<>(List.of("SOURCE_DECLARATION_ONLY"));
    String requestedType; String typeEvidence="RESOLVED_TYPE";
    try { requestedType=parameter.getType().resolve().describe()+(parameter.isVarArgs()?"[]":""); }
    catch(Exception|StackOverflowError error) { requestedType=parameter.getType().asString()+(parameter.isVarArgs()?"[]":""); typeEvidence="SOURCE_SPELLING_ONLY"; reasons.add("REQUESTED_TYPE_UNRESOLVED"); }
    AnnotationValue qualifier=springQualifier(parameter,u); if(qualifier.status.equals("UNRESOLVED"))reasons.addAll(qualifier.reasonCodes);
    List<Map<String,Object>> profiles=new ArrayList<>();
    TypeDeclaration<?> type=ownerType(callable);
    ProfileValue typeProfiles=springProfiles(type,"type",id,u); if(typeProfiles.value!=null)profiles.add(typeProfiles.value); if(typeProfiles.partial)reasons.addAll(typeProfiles.reasonCodes);
    ProfileValue callableProfiles=springProfiles(callable,"callable",id,u); if(callableProfiles.value!=null)profiles.add(callableProfiles.value); if(callableProfiles.partial)reasons.addAll(callableProfiles.reasonCodes);
    boolean partial=!typeEvidence.equals("RESOLVED_TYPE")||qualifier.status.equals("UNRESOLVED")||typeProfiles.partial||callableProfiles.partial;
    return obj("id",id,"kind",kind,"consumerRef",consumer,"parameterIndex",index,"requestedType",requestedType,"typeEvidence",typeEvidence,
        "qualifier",obj("status",qualifier.status,"value",qualifier.value,"reasonCodes",qualifier.reasonCodes),"profileDeclarations",profiles,
        "module",u.module,"className",clazz(callable),"path",u.path,"line",line(parameter),"provenance",obj("kind","source","ref",id,"path",u.path,"line",line(parameter)),
        "status",partial?"PARTIAL":"DECLARED","reasonCodes",reasons);
  }
  static AnnotationValue springQualifier(Parameter parameter,Unit u) {
    List<AnnotationExpr> annotations=parameter.getAnnotations().stream().filter(a->a.getName().getIdentifier().equals("Qualifier")).toList();
    if(annotations.isEmpty())return new AnnotationValue("ABSENT",null,List.of());
    List<AnnotationExpr> relevant=new ArrayList<>(); boolean ambiguous=false;
    for(AnnotationExpr annotation:annotations) { AnnotationEvidence evidence=springAnnotation(annotation,"org.springframework.beans.factory.annotation.Qualifier",u); if(evidence==AnnotationEvidence.POSITIVE)relevant.add(annotation); else if(evidence==AnnotationEvidence.AMBIGUOUS) { ambiguous=true; springDiagnosticOnce("SPRING_QUALIFIER_ANNOTATION_AMBIGUOUS",u,annotation); } }
    if(relevant.isEmpty())return ambiguous?new AnnotationValue("UNRESOLVED",null,List.of("QUALIFIER_ANNOTATION_UNRESOLVED")):new AnnotationValue("ABSENT",null,List.of());
    if(ambiguous||relevant.size()!=1)return new AnnotationValue("UNRESOLVED",null,List.of(ambiguous?"QUALIFIER_ANNOTATION_UNRESOLVED":"QUALIFIER_REPEATED"));
    AnnotationExpr annotation=relevant.get(0);
    Expression value=annotationValue(annotation); if(value!=null&&value.isStringLiteralExpr())return new AnnotationValue("LITERAL",value.asStringLiteralExpr().asString(),List.of());
    springDiagnosticOnce("SPRING_QUALIFIER_VALUE_UNRESOLVED",u,annotation);
    return new AnnotationValue("UNRESOLVED",null,List.of("QUALIFIER_VALUE_UNRESOLVED"));
  }
  static ProfileValue springProfiles(Node annotated,String scope,String ref,Unit u) {
    if(!(annotated instanceof com.github.javaparser.ast.nodeTypes.NodeWithAnnotations<?> node))return new ProfileValue(null,false,List.of());
    List<AnnotationExpr> annotations=node.getAnnotations().stream().filter(a->a.getName().getIdentifier().equals("Profile")).toList();
    if(annotations.isEmpty())return new ProfileValue(null,false,List.of());
    List<String> values=new ArrayList<>(); boolean partial=false;
    boolean relevant=false;
    for(AnnotationExpr annotation:annotations) {
      AnnotationEvidence evidence=springAnnotation(annotation,"org.springframework.context.annotation.Profile",u);
      if(evidence==AnnotationEvidence.NONE)continue;
      relevant=true;
      if(evidence!=AnnotationEvidence.POSITIVE) { partial=true; springDiagnosticOnce("SPRING_PROFILE_ANNOTATION_AMBIGUOUS",u,annotation); continue; }
      List<Expression> expressions=profileValues(annotationValue(annotation));
      if(expressions.isEmpty()||expressions.stream().anyMatch(x->!x.isStringLiteralExpr())) { partial=true; springDiagnosticOnce("SPRING_PROFILE_VALUE_UNRESOLVED",u,annotation); continue; }
      for(Expression expression:expressions)values.add(expression.asStringLiteralExpr().asString());
    }
    if(!relevant)return new ProfileValue(null,false,List.of());
    if(partial)return new ProfileValue(obj("scope",scope,"status","UNRESOLVED","values",List.of(),"provenance",obj("kind","source","ref",ref,"path",u.path,"line",line(annotated))),true,List.of("PROFILE_DECLARATION_UNRESOLVED"));
    return new ProfileValue(obj("scope",scope,"status","LITERAL","values",values,"provenance",obj("kind","source","ref",ref,"path",u.path,"line",line(annotated))),false,List.of());
  }
  static AnnotationEvidence springBean(CallableDeclaration<?> callable,Unit u) {
    if(!(callable instanceof MethodDeclaration method))return AnnotationEvidence.NONE;
    boolean positive=false, ambiguous=false;
    for(AnnotationExpr annotation:method.getAnnotations())if(annotation.getName().getIdentifier().equals("Bean")) {
      AnnotationEvidence evidence=springAnnotation(annotation,"org.springframework.context.annotation.Bean",u);
      if(evidence==AnnotationEvidence.POSITIVE)positive=true;
      if(evidence==AnnotationEvidence.AMBIGUOUS) { ambiguous=true; springDiagnosticOnce("SPRING_BEAN_ANNOTATION_AMBIGUOUS",u,annotation); }
    }
    return positive?AnnotationEvidence.POSITIVE:ambiguous?AnnotationEvidence.AMBIGUOUS:AnnotationEvidence.NONE;
  }
  static AnnotationEvidence springAnnotation(AnnotationExpr annotation,String qualified,Unit u) {
    String name=annotation.getNameAsString(), simple=qualified.substring(qualified.lastIndexOf('.')+1);
    if(name.equals(qualified))return AnnotationEvidence.POSITIVE;
    if(!name.equals(simple))return AnnotationEvidence.NONE;
    CompilationUnit cu=annotation.findCompilationUnit().orElse(null); if(cu==null)return AnnotationEvidence.NONE;
    List<ImportDeclaration> exact=cu.getImports().stream().filter(i->!i.isStatic()&&!i.isAsterisk()&&i.getNameAsString().equals(qualified)).toList();
    boolean collision=cu.getImports().stream().anyMatch(i->!i.isStatic()&&!i.isAsterisk()&&i.getName().getIdentifier().equals(simple)&&!i.getNameAsString().equals(qualified));
    if(collision||exact.size()>1)return AnnotationEvidence.AMBIGUOUS;
    if(exact.size()==1)return annotationShadowed(annotation,simple)?AnnotationEvidence.AMBIGUOUS:AnnotationEvidence.POSITIVE;
    boolean wildcard=cu.getImports().stream().anyMatch(i->!i.isStatic()&&i.isAsterisk()&&i.getNameAsString().equals(qualified.substring(0,qualified.lastIndexOf('.'))));
    return wildcard?AnnotationEvidence.AMBIGUOUS:AnnotationEvidence.NONE;
  }
  static boolean annotationShadowed(AnnotationExpr annotation,String name) {
    CompilationUnit cu=annotation.findCompilationUnit().orElse(null);
    if(cu!=null&&cu.getTypes().stream().anyMatch(type->type.getNameAsString().equals(name)))return true;
    for(Node p=annotation.getParentNode().orElse(null);p!=null;p=p.getParentNode().orElse(null)) {
      if(p instanceof CallableDeclaration<?> callable&&typeParameterNamed(callable,name))return true;
      if(p instanceof TypeDeclaration<?> type&&(typeParameterNamed(type,name)||annotationMemberTypeShadowed(type,name)))return true;
    }
    if(cu!=null&&cu.findAll(TypeDeclaration.class).stream().anyMatch(type->annotationLocalTypeShadowed(type,annotation,name)))return true;
    return false;
  }
  static boolean annotationMemberTypeShadowed(TypeDeclaration<?> type,String name) {
    return annotationMemberTypeNamed(type,name,Collections.newSetFromMap(new IdentityHashMap<>()),new int[]{0});
  }
  static boolean annotationMemberTypeNamed(TypeDeclaration<?> type,String name,Set<TypeDeclaration<?>> path,int[] steps) {
    if(++steps[0]>128||!path.add(type))return true;
    try {
      if(type.getMembers().stream().anyMatch(member->member instanceof TypeDeclaration<?> nested&&nested.getNameAsString().equals(name)))return true;
      if(type instanceof ClassOrInterfaceDeclaration cls)for(ClassOrInterfaceType parent:parents(cls)) {
        TypeDeclaration<?> inherited=sourceType(parent);
        // Missing hierarchy evidence cannot prove that an imported simple name is unshadowed.
        if(inherited==null||annotationMemberTypeNamed(inherited,name,path,steps))return true;
      }
      return false;
    } finally { path.remove(type); }
  }
  static boolean annotationLocalTypeShadowed(TypeDeclaration<?> type,AnnotationExpr annotation,String name) {
    return type.getNameAsString().equals(name)&&!(type.getParentNode().orElse(null) instanceof CompilationUnit)
        &&!(type.getParentNode().orElse(null) instanceof TypeDeclaration<?>)&&before(type,annotation)&&sameLexicalScope(type,annotation);
  }
  static Expression annotationValue(AnnotationExpr annotation) {
    if(annotation instanceof SingleMemberAnnotationExpr single)return single.getMemberValue();
    if(annotation instanceof NormalAnnotationExpr normal) {
      List<MemberValuePair> values=normal.getPairs().stream().filter(p->p.getNameAsString().equals("value")).toList();
      return values.size()==1?values.get(0).getValue():null;
    }
    return null;
  }
  static List<Expression> profileValues(Expression value) { if(value==null)return List.of(); return value.isArrayInitializerExpr()?value.asArrayInitializerExpr().getValues():List.of(value); }
  static TypeDeclaration<?> ownerType(Node node) { for(Node p=node.getParentNode().orElse(null);p!=null;p=p.getParentNode().orElse(null))if(p instanceof TypeDeclaration<?> type)return type; return null; }
  static void springDiagnosticOnce(String code,Unit u,Node node) { springDiagnosticOnce(code,u.module,u.path,line(node)); }
  static void springDiagnosticOnce(String code,String module,String path,int line) { if(SPRING_DIAGNOSTICS.stream().noneMatch(x->x.get("code").equals(code)&&x.get("module").equals(module)&&x.get("path").equals(path)&&((Number)x.get("line")).intValue()==line))SPRING_DIAGNOSTICS.add(springDiagnostic(code,module,path,line)); }
  static Map<String,Object> springDiagnostic(String code,String module,String path,int line) { return obj("code",code,"module",module,"path",path,"line",line); }
  enum AnnotationEvidence { POSITIVE, AMBIGUOUS, NONE }
  record AnnotationValue(String status,String value,List<String> reasonCodes){}
  record ProfileValue(Map<String,Object> value,boolean partial,List<String> reasonCodes){}
  static Map<String,Object> applicationDiscovery() {
    List<Map<String,Object>> records=new ArrayList<>(APPLICATIONS);
    records.sort(Comparator.comparing((Map<String,Object> x)->(String)x.get("module"))
        .thenComparing(x->(String)x.get("path"))
        .thenComparingInt(x->((Number)x.get("line")).intValue())
        .thenComparingInt(x->((Number)x.get("column")).intValue()));
    return obj("schema","jjamtong.source-applications.v1",
        "status",failed==0&&records.stream().allMatch(x->x.get("status").equals("CANDIDATE"))?"CANDIDATES_ONLY":"PARTIAL",
        "policy","spring-static-run.v2","records",records,
        "limitations",List.of(
            obj("code","SOURCE_CANDIDATES_NOT_RUNTIME_PROOF","message","Source candidates are not proof of application startup, registered APIs, or observed requests."),
            obj("code","DIRECT_RUN_SHAPE","message","Supports run(Class<?>) and run(Class<?>, String...), plus run(Class<?>[], String[]) when source types establish the array; other direct shapes remain unresolved."),
            obj("code","CALLABLE_OWNER_BOUNDARY","message","Calls in initializers and deferred lambda bodies have no callable owner in this schema and remain unsupported."),
            obj("code","INSTANCE_RUN_UNFINISHED","message","instance-run remains unfinished."),
            obj("code","BUILDER_UNFINISHED","message","builder remains unfinished."),
            obj("code","SERVLET_INITIALIZER_UNFINISHED","message","servlet-initializer remains unfinished."),
            obj("code","KOTLIN_UNFINISHED","message","kotlin remains unfinished."),
            obj("code","WRAPPERS_OR_DYNAMIC_EVALUATION_UNFINISHED","message","wrappers-or-dynamic-evaluation remains unfinished.")));
  }
  static void discoverApplications(List<Unit> units) {
    for(Unit u:units) for(MethodCallExpr call:u.cu.findAll(MethodCallExpr.class)) {
      if(!call.getNameAsString().equals("run"))continue;
      CallableDeclaration<?> owner=callableOwner(call);
      String ownerId=owner==null?null:CALLABLE_IDS.get(owner);
      String evidence=applicationEvidence(u,call,owner);
      if(evidence==null)continue;
      boolean supported=ownerId!=null&&directRunShape(call);
      String status=supported&&Set.of("FULLY_QUALIFIED","EXPLICIT_IMPORT","STATIC_IMPORT").contains(evidence)?"CANDIDATE":ownerId==null?"UNSUPPORTED":"UNRESOLVED";
      String reason=status.equals("CANDIDATE")?evidence:status.equals("UNSUPPORTED")?"NO_CALLABLE_OWNER":directRunShape(call)?"AMBIGUOUS_OR_SHADOWED":"UNSUPPORTED_SIGNATURE";
      int column=call.getRange().map(x->x.begin.column).orElse(0);
      String cls=clazz(call);
      APPLICATIONS.add(obj("id",stableId(u.module+":"+cls+"#spring-static-run@"+u.path+":"+line(call)+":"+column),
          "module",u.module,"className",cls,"ownerMethodId",ownerId,"path",u.path,"line",line(call),"column",column,
          "kind","SPRING_APPLICATION_STATIC_RUN","status",status,"typeEvidence",evidence,"reasonCodes",List.of(reason)));
    }
  }
  static CallableDeclaration<?> callableOwner(MethodCallExpr call) {
    for(Node p=call.getParentNode().orElse(null);p!=null;p=p.getParentNode().orElse(null)) {
      if(p instanceof LambdaExpr)return null;
      if(p instanceof CallableDeclaration<?> d)return d;
      // A field/initializer (including one declared by a local class) is not owned by
      // the method which happens to lexically contain that class declaration.
      if(p instanceof FieldDeclaration||p instanceof InitializerDeclaration||p instanceof TypeDeclaration<?>)return null;
    }
    return null;
  }
  static boolean directRunShape(MethodCallExpr call) {
    int count=call.getArguments().size(); if(count==0)return false;
    Expression primary=call.getArgument(0);
    if(primary.isClassExpr()) {
      if(count==1)return true;
      if(count==2)return isStringArgument(call.getArgument(1),false);
      for(int i=1;i<count;i++)if(!isStringValue(call.getArgument(i)))return false;
      return true;
    }
    return count==2&&sourceClassArray(primary)&&isStringArgument(call.getArgument(1),true);
  }
  static boolean isStringArgument(Expression expression,boolean arrayOnly) {
    if(expression.isStringLiteralExpr())return !arrayOnly;
    try { String type=expression.calculateResolvedType().describe(); return arrayOnly?type.equals("java.lang.String[]"):(type.equals("java.lang.String")||type.equals("java.lang.String[]")); }
    catch(Exception|StackOverflowError ignored) { return false; }
  }
  static boolean isStringValue(Expression expression) {
    if(expression.isStringLiteralExpr())return true;
    try { return expression.calculateResolvedType().describe().equals("java.lang.String"); }
    catch(Exception|StackOverflowError ignored) { return false; }
  }
  static boolean sourceClassArray(Expression expression) {
    if(!isClassArray(expression))return false;
    Expression value=arrayValue(expression);
    if(value==null)return false;
    if(!value.isArrayCreationExpr())return true; // A typed Class<?>[] parameter is a supported source shape.
    ArrayCreationExpr array=value.asArrayCreationExpr();
    return array.getInitializer().isPresent()&&!array.getInitializer().get().getValues().isEmpty()
        &&array.getInitializer().get().getValues().stream().allMatch(SourceIndex::sourceClassLiteral);
  }
  static boolean isClassArray(Expression expression) {
    try {
      var type=expression.calculateResolvedType();
      return type.isArray()&&type.asArrayType().getComponentType().isReferenceType()
          &&type.asArrayType().getComponentType().asReferenceType().getQualifiedName().equals("java.lang.Class");
    } catch(Exception|StackOverflowError ignored) {
      if(expression.isArrayCreationExpr())return classType(expression.asArrayCreationExpr().getElementType());
      if(!expression.isNameExpr())return false;
      String name=expression.asNameExpr().getNameAsString();
      Optional<VariableDeclarator> variable=expression.findAncestor(CallableDeclaration.class).flatMap(owner->owner.findAll(VariableDeclarator.class).stream()
          .filter(v->v.getNameAsString().equals(name)&&before(v,expression)&&sameLexicalScope(v,expression)).max(Comparator.comparing(v->v.getRange().map(r->r.begin).orElse(new Position(0,0)))));
      if(variable.isPresent())return variable.get().getType().isArrayType()&&classType(variable.get().getType().asArrayType().getComponentType());
      return expression.findAncestor(CallableDeclaration.class).map(owner->parameterClassArray(owner,name)).orElse(false);
    }
  }
  static boolean parameterClassArray(CallableDeclaration<?> owner,String name) { for(Parameter parameter:owner.getParameters())if(parameter.getNameAsString().equals(name))return parameter.getType().isArrayType()&&classType(parameter.getType().asArrayType().getComponentType()); return false; }
  static boolean classType(Type type) { try { return type.resolve().asReferenceType().getQualifiedName().equals("java.lang.Class"); } catch(Exception|StackOverflowError ignored) { return false; } }
  static Expression arrayValue(Expression expression) {
    if(!expression.isNameExpr())return expression;
    String variable=expression.asNameExpr().getNameAsString();
    return expression.findAncestor(CallableDeclaration.class).flatMap(owner->owner.findAll(VariableDeclarator.class).stream()
        .filter(v->v.getNameAsString().equals(variable)&&before(v,expression)&&sameLexicalScope(v,expression))
        .max(Comparator.comparing(v->v.getRange().map(r->r.begin).orElse(new Position(0,0)))))
        .flatMap(VariableDeclarator::getInitializer).orElse(expression);
  }
  static boolean before(Node declaration,Node use) { return declaration.getRange().isPresent()&&use.getRange().isPresent()&&declaration.getRange().get().begin.isBefore(use.getRange().get().begin); }
  static boolean sourceClassLiteral(Expression expression) {
    if(!expression.isClassExpr())return false;
    try {
      String name=expression.asClassExpr().getType().resolve().asReferenceType().getQualifiedName();
      return SOURCE_TYPES.containsKey(name);
    } catch(Exception|StackOverflowError ignored) { return false; }
  }
  static String applicationEvidence(Unit u,MethodCallExpr call,CallableDeclaration<?> owner) {
    CompilationUnit cu=u.cu;
    if(call.getScope().isEmpty()) {
      boolean exact=cu.getImports().stream().anyMatch(i->i.isStatic()&&!i.isAsterisk()&&i.getNameAsString().equals("org.springframework.boot.SpringApplication.run"));
      if(!exact)return null;
      if(shadowed(call,owner,"run")||declaresRun(owner))return "AMBIGUOUS_OR_SHADOWED";
      boolean collision=cu.getImports().stream().anyMatch(i->i.isStatic()&&i.getName().getIdentifier().equals("run")&&!i.getNameAsString().equals("org.springframework.boot.SpringApplication.run"));
      return exact&&!collision?"STATIC_IMPORT":exact?"AMBIGUOUS_OR_SHADOWED":null;
    }
    Expression scope=call.getScope().orElseThrow();
    if(scope instanceof NameExpr name&&name.getNameAsString().equals("SpringApplication")) {
      if(shadowed(call,owner,"SpringApplication"))return "AMBIGUOUS_OR_SHADOWED";
      boolean exact=cu.getImports().stream().anyMatch(i->!i.isStatic()&&!i.isAsterisk()&&i.getNameAsString().equals("org.springframework.boot.SpringApplication"));
      boolean collision=cu.getImports().stream().anyMatch(i->!i.isStatic()&&!i.isAsterisk()&&i.getName().getIdentifier().equals("SpringApplication")&&!i.getNameAsString().equals("org.springframework.boot.SpringApplication"));
      return exact&&!collision?"EXPLICIT_IMPORT":exact?"AMBIGUOUS_OR_SHADOWED":null;
    }
    if(scopeName(scope).equals("org.springframework.boot.SpringApplication"))
      return shadowed(call,owner,"org")?"AMBIGUOUS_OR_SHADOWED":"FULLY_QUALIFIED";
    return null;
  }
  static boolean shadowed(MethodCallExpr call,CallableDeclaration<?> owner,String name) {
    if(call.findCompilationUnit().map(cu->cu.getTypes().stream().anyMatch(type->type.getNameAsString().equals(name))).orElse(false))return true;
    for(Node p=call;p!=null;p=p.getParentNode().orElse(null)) {
      if(p instanceof LambdaExpr lambda&&lambda.getParameters().stream().anyMatch(x->x.getNameAsString().equals(name)))return true;
      if(p instanceof CallableDeclaration<?> callable&&(callable.getParameters().stream().anyMatch(x->x.getNameAsString().equals(name))||typeParameterNamed(callable,name)))return true;
      if(p instanceof ClassOrInterfaceDeclaration type&&(typeParameterNamed(type,name)||declaresField(type,name)))return true;
    }
    return owner!=null&&(owner.findAll(VariableDeclarator.class).stream().anyMatch(v->v.getNameAsString().equals(name)&&before(v,call)&&sameLexicalScope(v,call))
        ||owner.findAll(TypeDeclaration.class).stream().anyMatch(t->t.getNameAsString().equals(name)&&before(t,call)&&sameLexicalScope(t,call)));
  }
  static boolean typeParameterNamed(Node n,String name) { return n instanceof com.github.javaparser.ast.nodeTypes.NodeWithTypeParameters<?> typed&&typed.getTypeParameters().stream().anyMatch(x->x.getNameAsString().equals(name)); }
  static boolean declaresField(ClassOrInterfaceDeclaration type,String name) { return declaresField(type,name,Collections.newSetFromMap(new IdentityHashMap<>())); }
  static boolean declaresField(ClassOrInterfaceDeclaration type,String name,Set<TypeDeclaration<?>> visited) {
    if(visited.size()>=128||!visited.add(type))return true;
    if(type.getFields().stream().flatMap(f->f.getVariables().stream()).anyMatch(v->v.getNameAsString().equals(name)))return true;
    for(ClassOrInterfaceType parent:parents(type)) { TypeDeclaration<?> source=sourceType(parent); if(!(source instanceof ClassOrInterfaceDeclaration inherited))return true; if(declaresField(inherited,name,visited))return true; }
    return false;
  }
  static boolean sameLexicalScope(Node declaration,Node use) {
    Node scope=lexicalScope(declaration);
    return scope!=null&&inside(use,scope);
  }
  static Node lexicalScope(Node declaration) {
    for(Node p=declaration.getParentNode().orElse(null);p!=null;p=p.getParentNode().orElse(null)) {
      if(p instanceof CatchClause||p instanceof ForEachStmt||p instanceof ForStmt||p instanceof SwitchEntry||p instanceof TryStmt||p instanceof BlockStmt)return p;
      if(p instanceof CallableDeclaration<?>||p instanceof TypeDeclaration<?>)return p;
    }
    return null;
  }
  static List<ClassOrInterfaceType> parents(ClassOrInterfaceDeclaration type) { List<ClassOrInterfaceType> result=new ArrayList<>(type.getExtendedTypes()); result.addAll(type.getImplementedTypes()); return result; }
  static boolean hasSimpleSourceCycle(List<TypeDeclaration<?>> types) {
    Map<String,List<TypeDeclaration<?>>> named=new HashMap<>(); for(TypeDeclaration<?> type:types)named.computeIfAbsent(type.getNameAsString(),k->new ArrayList<>()).add(type);
    Set<TypeDeclaration<?>> visiting=Collections.newSetFromMap(new IdentityHashMap<>()), finished=Collections.newSetFromMap(new IdentityHashMap<>());
    for(TypeDeclaration<?> type:types)if(simpleCycle(type,named,visiting,finished))return true;
    return false;
  }
  static boolean simpleCycle(TypeDeclaration<?> type,Map<String,List<TypeDeclaration<?>>> named,Set<TypeDeclaration<?>> visiting,Set<TypeDeclaration<?>> finished) {
    if(finished.contains(type))return false; if(visiting.size()>=128||!visiting.add(type))return true;
    if(type instanceof ClassOrInterfaceDeclaration declaration)for(ClassOrInterfaceType parent:parents(declaration)) {
      List<TypeDeclaration<?>> candidates=named.getOrDefault(parent.getName().getIdentifier(),List.of());
      if(candidates.size()==1&&simpleCycle(candidates.get(0),named,visiting,finished))return true;
    }
    visiting.remove(type);finished.add(type);return false;
  }
  static boolean cyclicSourceType(TypeDeclaration<?> type,Set<TypeDeclaration<?>> visiting,Set<TypeDeclaration<?>> finished) {
    if(finished.contains(type))return false;
    if(visiting.size()>=128||!visiting.add(type))return true;
    if(type instanceof ClassOrInterfaceDeclaration declaration) for(ClassOrInterfaceType parent:parents(declaration)) {
      String own=clazz(type), raw=parent.getNameWithScope();
      String pkg=own.contains(".")?own.substring(0,own.lastIndexOf('.')):"";
      String name=raw.contains(".")?raw:(pkg.isEmpty()?raw:pkg+"."+raw);
      TypeDeclaration<?> source=SOURCE_TYPES.get(name);
      if(source==null) { name=sourceTypeName(parent); source=name==null?null:SOURCE_TYPES.get(name); }
      if(source!=null&&cyclicSourceType(source,visiting,finished))return true;
    }
    visiting.remove(type); finished.add(type); return false;
  }
  static TypeDeclaration<?> sourceType(ClassOrInterfaceType parent) {
    // Do not ask the symbol solver for an inheritance graph here: parser-accepted
    // source cycles can make its inherited-method traversal recurse indefinitely.
    String name=sourceTypeName(parent);
    if(name==null||!SOURCE_TYPES.containsKey(name))return null;
    return SOURCE_TYPES.get(name);
  }
  static String sourceTypeName(ClassOrInterfaceType parent) {
    return sourceTypeName(parent,parent.getNameWithScope());
  }
  static String sourceTypeName(Node context,String raw) {
    if(raw.contains("."))return raw;
    CompilationUnit cu=context.findCompilationUnit().orElse(null); if(cu==null)return null;
    String imported=cu.getImports().stream().filter(i->!i.isStatic()&&!i.isAsterisk()&&i.getName().getIdentifier().equals(raw)).map(i->i.getNameAsString()).findFirst().orElse(null);
    if(imported!=null)return imported;
    String pkg=cu.getPackageDeclaration().map(x->x.getNameAsString()).orElse("");
    return pkg.isEmpty()?raw:pkg+"."+raw;
  }
  static boolean declaresRun(CallableDeclaration<?> owner) {
    if(owner==null)return false;
    for(Node p=owner;p!=null;p=p.getParentNode().orElse(null))if(p instanceof ClassOrInterfaceDeclaration type&&declaresRun(type,Collections.newSetFromMap(new IdentityHashMap<>())))return true;
    return false;
  }
  static boolean declaresRun(ClassOrInterfaceDeclaration type,Set<TypeDeclaration<?>> visited) {
    if(visited.size()>=128||!visited.add(type))return true;
    if(!type.getMethodsByName("run").isEmpty())return true;
    for(ClassOrInterfaceType parent:parents(type)) { TypeDeclaration<?> source=sourceType(parent); if(!(source instanceof ClassOrInterfaceDeclaration inherited))return true; if(declaresRun(inherited,visited))return true; }
    return false;
  }
  static void calls(Unit u) { for(CallableDeclaration<?> d:u.cu.findAll(CallableDeclaration.class)) {
    String src=CALLABLE_IDS.get(d);
    if(!METHODS.containsKey(src)||(d instanceof MethodDeclaration m&&m.getBody().isEmpty()))continue;
    MethodCallExpr delegation=delegatingGetterCall(d);
    for(MethodCallExpr call:d.findAll(MethodCallExpr.class))if(ownedBy(d,call,src))edge(src,call,call==delegation);
    for(ObjectCreationExpr call:d.findAll(ObjectCreationExpr.class))if(ownedBy(d,call,src))edge(src,call,false);
  }}
  static boolean ownedBy(CallableDeclaration<?> owner,Node n,String src) {
    if(n.findAncestor(CallableDeclaration.class).orElse(null)!=owner)return false;
    for(Node p=n;p!=null;p=p.getParentNode().orElse(null)) {
    if(p instanceof LambdaExpr){diag(src,"LAMBDA_CALL_OMITTED");Map<String,Object> record=callRecord(src,(Expression)n,"DEFERRED_LAMBDA");reason(record,"DEFERRED_LAMBDA");CALLS.add(record);return false;} if(p instanceof CallableDeclaration<?>)return p==owner;
  }return false;}
  static boolean duplicateSourceType(String name) {
    return SOURCE_CLASSES.contains(name)&&!SOURCE_TYPES.containsKey(name);
  }
  static boolean ambiguousScope(Expression call) {
    if(call instanceof ObjectCreationExpr creation)return duplicateSourceType(sourceTypeName(creation.getType()));
    if(call instanceof MethodCallExpr method&&method.getScope().orElse(null) instanceof NameExpr scope)
      return duplicateSourceType(sourceTypeName(scope,scope.getNameAsString()));
    return false;
  }
  static void ambiguousCall(String src,Map<String,Object> record) {
    unresolved++;diag(src,"AMBIGUOUS_SOURCE_DECLARATION");resolution(record,"AMBIGUOUS","AMBIGUOUS_SOURCE_DECLARATION");
  }
  static void edge(String src,Expression call,boolean getterDelegation) {
    Map<String,Object> record=callRecord(src,call,"UNRESOLVED");CALLS.add(record);
    String target; try {
      ResolvedMethodLikeDeclaration r=call instanceof MethodCallExpr?((MethodCallExpr)call).resolve():((ObjectCreationExpr)call).resolve();
      if(duplicateSourceType(r.declaringType().getQualifiedName())){ambiguousCall(src,record);return;}
      String name=r instanceof ResolvedConstructorDeclaration?"<init>":r.getName(), sig="("+IntStream.range(0,r.getNumberOfParams()).mapToObj(i->r.getParam(i).getType().describe()).collect(Collectors.joining(","))+")";
      List<String> ids=DECLARATIONS.getOrDefault(key(r.declaringType().getQualifiedName(),name,sig),List.of());
      if(ids.isEmpty()){
        record.put("declaredTarget",key(r.declaringType().getQualifiedName(),name,sig));
        if(SOURCE_CLASSES.contains(r.declaringType().getQualifiedName())){unresolved++;diag(src,"SOURCE_DECLARATION_NOT_INDEXED");resolution(record,"UNRESOLVED","SOURCE_DECLARATION_NOT_INDEXED");}
        else{externalCalls++;diag(src,"EXTERNAL_BOUNDARY");resolution(record,"EXTERNAL_DECLARATION","EXTERNAL_DECLARATION");}
        return;
      }
      if(ids.size()!=1){ambiguousCall(src,record);return;} target=ids.get(0);
    } catch(UnsolvedSymbolException e) {
      if(ambiguousScope(call)){ambiguousCall(src,record);return;}
      unresolved++;diag(src,"UNRESOLVED_CALL");resolution(record,"UNRESOLVED","UNRESOLVED_SYMBOL");return;
    } catch(UnsupportedOperationException e) { unresolved++;diag(src,"UNRESOLVED_CALL");resolution(record,"UNRESOLVED","UNSUPPORTED_RESOLUTION");return;
    } catch(StackOverflowError error) { unresolved++;diag(src,"UNRESOLVED_CALL");resolution(record,"UNRESOLVED","UNSUPPORTED_RESOLUTION");return;
    } catch(Exception e) { unresolved++;diag(src,"UNRESOLVED_CALL");resolution(record,"UNRESOLVED","ANALYZER_EXCEPTION");return; }
    resolution(record,"SOURCE_DECLARATION","SOURCE_DECLARATION");record.put("target",target);
    EDGES.add(obj("source",src,"target",target,"kind","source-resolved","sites",List.of(obj("line",record.get("line"),"conditions",record.get("conditions")))));
    Map<String,Object> targetMethod=METHODS.get(target);
    METHODS.get(src).put("outgoing",((Number)METHODS.get(src).get("outgoing")).intValue()+1);
    targetMethod.put("incoming",((Number)targetMethod.get("incoming")).intValue()+1);
    if(getterDelegation&&"()".equals(targetMethod.get("signature"))&&Boolean.FALSE.equals(targetMethod.get("static")))
      GETTER_DELEGATES.computeIfAbsent(target,k->new ArrayList<>()).add(src);
  }
  static Map<String,Object> callRecord(String src,Expression call,String resolution) {
    String expression;
    Node position=call;
    if(call instanceof MethodCallExpr method) {
      String receiver=method.getScope().map(SourceIndex::scopeName).orElse("");
      expression=(receiver.isEmpty()?"":receiver+".")+method.getNameAsString()+"(…)";
      position=method.getName();
    } else expression="new "+((ObjectCreationExpr)call).getType().getNameAsString()+"(…)";
    int sourceLine=line(position);
    return obj("id",src+":call:"+sourceLine+":"+position.getBegin().map(x->x.column).orElse(0),"source",src,"path",METHODS.get(src).get("path"),"line",sourceLine,"expression",expression,"resolution",resolution,"conditions",guards(call));
  }
  static void resolution(Map<String,Object> record,String state,String code){record.put("resolution",state);reason(record,code);}
  static void reason(Map<String,Object> record,String code){record.put("resolutionReason",code);RESOLUTION_COUNTS.merge(code,1,Integer::sum);}
  static String scopeName(Expression scope) {
    if(scope instanceof NameExpr name)return name.getNameAsString();
    if(scope instanceof ThisExpr)return "this";
    if(scope instanceof SuperExpr)return "super";
    if(scope instanceof FieldAccessExpr field)return scopeName(field.getScope())+"."+field.getNameAsString();
    if(scope instanceof MethodCallExpr method)return method.getNameAsString()+"(…)";
    return "<expression>";
  }
  static void routes(Unit u,CallableDeclaration<?> d,String id,String cls) {
    if(!(d instanceof MethodDeclaration))return;
    Mapping own=mapping(d);
    if(own.status==MappingStatus.ABSENT)return;
    ClassOrInterfaceDeclaration owner=ownerClass(d);
    Mapping base=mapping(owner);
    if(own.status==MappingStatus.STACKED||base.status==MappingStatus.STACKED){limit("ROUTE_MULTIPLE_MAPPINGS_UNSUPPORTED");return;}
    if(own.status==MappingStatus.UNSUPPORTED||base.status==MappingStatus.UNSUPPORTED){limit("ROUTE_MAPPING_UNSUPPORTED");return;}
    if(owner!=null&&(!owner.getExtendedTypes().isEmpty()||!owner.getImplementedTypes().isEmpty()))limit("ROUTE_INHERITANCE_UNSUPPORTED");
    if(own.verbs.isEmpty()){limit("ROUTE_HTTP_METHOD_UNKNOWN");return;}
    Set<String> verbs=new TreeSet<>(own.verbs);if(!base.verbs.isEmpty())verbs.retainAll(base.verbs);if(verbs.isEmpty())return;
    for(String b:base.paths)for(String p:own.paths)for(String v:verbs) {
      boolean template=b.contains("{")||p.contains("{");
      String resolution=(b.equals("{unresolved}")||p.equals("{unresolved}"))?"unresolved":"literal";
      String routePath=join(b,p);
      ROUTES.add(obj("id",stableId(u.module+":"+cls+":"+v+":"+routePath),"module",u.module,"httpMethod",v,"path",routePath,"controller",cls,"handlerId",id,"source",obj("path",u.path,"line",own.line),"resolution",resolution,"pathKind",template?"template":"literal","fingerprintSha256",stableId(d.toString()+"|"+v+"|"+routePath),"notes",resolution.equals("unresolved")?List.of("Mapping expression was not evaluated."):List.of()));
    }
  }
  enum MappingStatus { ABSENT, SUPPORTED, UNSUPPORTED, STACKED }
  record Mapping(MappingStatus status,List<String> paths,Set<String> verbs,int line) {
    static Mapping withoutEvidence(MappingStatus status){return new Mapping(status,List.of(""),Set.of(),0);}
  }
  static Mapping mapping(Node n) {
    if(!(n instanceof com.github.javaparser.ast.nodeTypes.NodeWithAnnotations<?> annotated))return Mapping.withoutEvidence(MappingStatus.ABSENT);
    AnnotationExpr selected=null;
    boolean unsupported=false;
    for(AnnotationExpr annotation:annotated.getAnnotations()) {
      String name=annotation.getName().getIdentifier();
      if(!mappingAnnotation(annotation,name)){
        if(name.endsWith("Mapping"))unsupported=true;
        continue;
      }
      if(selected!=null)return Mapping.withoutEvidence(MappingStatus.STACKED);
      selected=annotation;
    }
    if(unsupported)return Mapping.withoutEvidence(MappingStatus.UNSUPPORTED);
    if(selected==null)return Mapping.withoutEvidence(MappingStatus.ABSENT);
    if(selected instanceof NormalAnnotationExpr normal&&normal.getPairs().stream().anyMatch(p->Set.of("params","headers","consumes","produces").contains(p.getNameAsString())))limit("ROUTE_CONDITIONS_UNSUPPORTED");
    List<String> paths=mappingPaths(selected);
    return new Mapping(MappingStatus.SUPPORTED,paths.isEmpty()?List.of(""):paths,mappingVerbs(selected,selected.getName().getIdentifier()),line(selected));
  }
  static boolean mappingAnnotation(AnnotationExpr a,String s){return Set.of("RequestMapping","GetMapping","PostMapping","PutMapping","DeleteMapping","PatchMapping").contains(s)&&spring(a,s);}
  static boolean spring(AnnotationExpr annotation, String simpleName) {
    String springPackage = "org.springframework.web.bind.annotation";
    String canonicalName = springPackage + "." + simpleName;
    if (annotation.getName().getQualifier().isPresent()) {
      return canonicalName.equals(annotation.getNameAsString());
    }
    CompilationUnit unit = annotation.findCompilationUnit().orElse(null);
    if (unit == null || unit.getTypes().stream().anyMatch(type -> type.getNameAsString().equals(simpleName))) {
      return false;
    }
    // A member type shadows imports within its owning type's body.
    Node child = annotation;
    for (Node scope = annotation.getParentNode().orElse(null); scope != null; scope = scope.getParentNode().orElse(null)) {
      if (child != annotation && scope instanceof TypeDeclaration<?> type &&
          (SOURCE_CLASSES.contains(clazz(type) + "." + simpleName) || inheritedAnnotation(annotation, type))) {
        return false;
      }
      child = scope;
    }
    List<ImportDeclaration> direct = unit.getImports().stream()
        .filter(entry -> !entry.isAsterisk() && entry.getName().getIdentifier().equals(simpleName))
        .toList();
    if (!direct.isEmpty()) {
      return direct.stream().allMatch(entry -> !entry.isStatic() && canonicalName.equals(entry.getNameAsString()));
    }
    // The collector has source and JDK types only. Check visible source candidates before using a wildcard.
    String packageName = unit.getPackageDeclaration().map(declaration -> declaration.getNameAsString() + ".").orElse("");
    if (SOURCE_CLASSES.contains(packageName + simpleName)) {
      return false;
    }
    boolean springWildcard = false;
    for (ImportDeclaration entry : unit.getImports()) {
      if (!entry.isAsterisk()) continue;
      String imported = entry.getNameAsString();
      if (!entry.isStatic() && imported.equals(springPackage)) {
        springWildcard = true;
      } else if (SOURCE_CLASSES.contains(imported + "." + simpleName)) {
        return false;
      }
    }
    return springWildcard;
  }
  static boolean inheritedAnnotation(AnnotationExpr annotation, TypeDeclaration<?> owner) {
    if (!(owner instanceof ClassOrInterfaceDeclaration declaration) ||
        (declaration.getExtendedTypes().isEmpty() && declaration.getImplementedTypes().isEmpty())) {
      return false;
    }
    try {
      AnnotationDeclaration member = annotation.resolve().toAst(AnnotationDeclaration.class).orElse(null);
      if (member == null || member.isPrivate() ||
          !(member.getParentNode().orElse(null) instanceof TypeDeclaration<?> declaringType)) {
        return false;
      }
      String memberOwner = clazz(declaringType);
      // An interface member is implicitly public. A package-private class member
      // can be inherited only through an unbroken chain in its declaring package.
      String requiredPackage = null;
      if (member.getAccessSpecifier() == AccessSpecifier.NONE &&
          declaringType instanceof ClassOrInterfaceDeclaration memberClass && !memberClass.isInterface()) {
        requiredPackage = memberClass.resolve().getPackageName();
      }
      Deque<ResolvedReferenceTypeDeclaration> ancestors = new ArrayDeque<>();
      Set<String> visited = new HashSet<>();
      ancestors.add(declaration.resolve());
      while (!ancestors.isEmpty()) {
        ResolvedReferenceTypeDeclaration ancestor = ancestors.removeFirst();
        if (requiredPackage != null && !requiredPackage.equals(ancestor.getPackageName())) continue;
        String name = ancestor.getQualifiedName();
        if (name.equals(memberOwner)) return true;
        if (!visited.add(name)) continue;
        for (var parent : ancestor.getAncestors(true)) {
          parent.getTypeDeclaration().ifPresent(ancestors::addLast);
        }
      }
      return false;
    } catch (RuntimeException unavailable) {
      // The source-only resolver may lack external dependencies. Keep the existing import checks.
      return false;
    }
  }
  static List<String> mappingPaths(AnnotationExpr a){if(a instanceof SingleMemberAnnotationExpr s)return values(s.getMemberValue());if(a instanceof NormalAnnotationExpr n)for(MemberValuePair p:n.getPairs())if(p.getNameAsString().equals("value")||p.getNameAsString().equals("path"))return values(p.getValue());return List.of("");}
  static Set<String> mappingVerbs(AnnotationExpr a,String s) {
    Map<String,String> direct=Map.of("GetMapping","GET","PostMapping","POST","PutMapping","PUT","DeleteMapping","DELETE","PatchMapping","PATCH");if(direct.containsKey(s))return Set.of(direct.get(s));if(!s.equals("RequestMapping"))return Set.of();
    if(a instanceof NormalAnnotationExpr n)for(MemberValuePair p:n.getPairs())if(p.getNameAsString().equals("method")) {Set<String> r=new TreeSet<>();for(Expression e:expressions(p.getValue())){String x=e.toString();int dot=x.lastIndexOf('.');x=dot>=0?x.substring(dot+1):x;if(Set.of("GET","POST","PUT","DELETE","PATCH","HEAD","OPTIONS","TRACE").contains(x))r.add(x);else limit("ROUTE_HTTP_METHOD_UNKNOWN");}return r;} return Set.of();
  }
  static List<Expression> expressions(Expression e){return e.isArrayInitializerExpr()?e.asArrayInitializerExpr().getValues():List.of(e);}
  static List<String> values(Expression e){if(e.isStringLiteralExpr())return List.of(e.asStringLiteralExpr().asString());if(e.isArrayInitializerExpr())return e.asArrayInitializerExpr().getValues().stream().flatMap(x->values(x).stream()).toList();return List.of("{unresolved}");}
  static List<Map<String,Object>> guards(Node node) {
    List<Map<String,Object>> g=new ArrayList<>();Node child=node;int depth=0;
    for(Node p=node.getParentNode().orElse(null);p!=null;p=p.getParentNode().orElse(null)) {
      if(p instanceof CallableDeclaration<?>||p instanceof LambdaExpr)break;if(depth++>=MAX_GUARD_DEPTH){limit("GUARD_DEPTH_LIMIT");break;}
      if(p instanceof IfStmt x){if(inside(child,x.getThenStmt()))g.add(guard("if",x.getCondition(),"then",x));else if(inside(child,x.getElseStmt().orElse(null)))g.add(guard("if",x.getCondition(),"else",x));}
      else if(p instanceof ForStmt x){if(inside(child,x.getBody()))g.add(guard("for",x.getCompare().orElse(null),"body",x));}
      else if(p instanceof ForEachStmt x){if(inside(child,x.getBody()))g.add(guard("for-each",x.getIterable(),"body",x));}
      else if(p instanceof WhileStmt x){if(inside(child,x.getBody()))g.add(guard("while",x.getCondition(),"body",x));}
      else if(p instanceof DoStmt x){if(inside(child,x.getBody()))g.add(guard("do",null,"body-no-precondition",x));}
      else if(p instanceof SwitchEntry x){g.add(obj("kind","switch","expression",x.getLabels().stream().map(SourceIndex::clean).collect(Collectors.joining(",")),"branch",x.getLabels().isEmpty()?"default":"case","line",line(x)));limit("SWITCH_FALLTHROUGH_UNSUPPORTED");}
      else if(p instanceof ConditionalExpr x){if(inside(child,x.getThenExpr()))g.add(guard("ternary",x.getCondition(),"true",x));else if(inside(child,x.getElseExpr()))g.add(guard("ternary",x.getCondition(),"false",x));}
      child=p;
    }return g;
  }
  static Map<String,Object> guard(String kind,Expression e,String branch,Node statement){return obj("kind",kind,"expression",clean(e),"branch",branch,"line",line(e==null?statement:e));}
  static boolean inside(Node n,Node ancestor){if(ancestor==null)return false;for(Node p=n;p!=null;p=p.getParentNode().orElse(null))if(p==ancestor)return true;return false;}
  static String clean(Expression e){if(e==null)return "";Expression c=e.clone();c.findAll(StringLiteralExpr.class).forEach(x->x.setString("<string>"));c.findAll(TextBlockLiteralExpr.class).forEach(x->x.setValue("<text-block>"));c.findAll(CharLiteralExpr.class).forEach(x->x.setChar('<'));String s=c.toString();return s.length()>MAX_GUARD_LENGTH?s.substring(0,MAX_GUARD_LENGTH)+"…":s;}
  static ClassOrInterfaceDeclaration ownerClass(Node n){for(Node p=n.getParentNode().orElse(null);p!=null;p=p.getParentNode().orElse(null))if(p instanceof ClassOrInterfaceDeclaration c)return c;return null;}
  static String clazz(Node n){List<String> names=new ArrayList<>();for(Node p=n;p!=null;p=p.getParentNode().orElse(null))if(p instanceof TypeDeclaration<?> t)names.add(t.getNameAsString());Collections.reverse(names);String pkg=n.findCompilationUnit().flatMap(CompilationUnit::getPackageDeclaration).map(x->x.getNameAsString()).orElse("");return pkg+(pkg.isEmpty()?"":".")+String.join(".",names);}
  static String signature(CallableDeclaration<?> d){try{ResolvedMethodLikeDeclaration r=d instanceof MethodDeclaration m?m.resolve():((ConstructorDeclaration)d).resolve();return "("+IntStream.range(0,r.getNumberOfParams()).mapToObj(i->r.getParam(i).getType().describe()).collect(Collectors.joining(","))+")";}catch(Exception|StackOverflowError ignored){return "("+d.getParameters().stream().map(x->x.getType().asString()).collect(Collectors.joining(","))+")";}}
  static String key(String c,String n,String s){return c+"#"+n+s;}static int line(Node n){return n.getRange().map(x->x.begin.line).orElse(0);}
  static boolean getterName(String name) { return name.startsWith("get")||name.startsWith("is"); }
  static boolean accessor(CallableDeclaration<?> d) {
    if(!(d instanceof MethodDeclaration method)||method.getBody().isEmpty())return false;
    List<Statement> statements=method.getBody().orElseThrow().getStatements();
    if(statements.size()!=1)return false;
    Statement statement=statements.get(0);
    String name=method.getNameAsString();
    if(statement.isReturnStmt()&&getterName(name)&&method.getParameters().isEmpty()) {
      return statement.asReturnStmt().getExpression().map(SourceIndex::fieldReference).orElse(false);
    }
    if(name.startsWith("set")&&method.getParameters().size()==1&&statement.isExpressionStmt()
        &&statement.asExpressionStmt().getExpression() instanceof AssignExpr assignment) {
      return assignment.getOperator()==AssignExpr.Operator.ASSIGN
          &&withoutParentheses(assignment.getValue()) instanceof NameExpr value
          &&value.getNameAsString().equals(method.getParameter(0).getNameAsString())
          &&fieldReference(assignment.getTarget());
    }
    return false;
  }
  static Expression withoutParentheses(Expression expression) {
    while(expression instanceof EnclosedExpr enclosed)expression=enclosed.getInner();
    return expression;
  }
  static boolean fieldReference(Expression expression) {
    expression=withoutParentheses(expression);
    if(expression.isFieldAccessExpr()) {
      Expression scope=expression;
      while(scope instanceof FieldAccessExpr field)scope=withoutParentheses(field.getScope());
      return scope.isNameExpr()||scope.isThisExpr()||scope.isSuperExpr();
    }
    if(expression instanceof NameExpr name) {
      try { return name.resolve().isField(); }
      catch(RuntimeException|StackOverflowError ignored) { return false; }
    }
    return false;
  }
  static MethodCallExpr delegatingGetterCall(CallableDeclaration<?> declaration) {
    if(!(declaration instanceof MethodDeclaration method)||!method.getParameters().isEmpty()
        ||!getterName(method.getNameAsString())||method.getBody().isEmpty())return null;
    List<Statement> statements=method.getBody().orElseThrow().getStatements();
    if(statements.size()!=1||!(statements.get(0) instanceof ReturnStmt statement))return null;
    Expression returned=statement.getExpression().map(SourceIndex::withoutParentheses).orElse(null);
    if(!(returned instanceof MethodCallExpr call))return null;
    // A same-name super call binds directly to a superclass implementation.
    if(!call.getArguments().isEmpty()||!call.getNameAsString().equals(method.getNameAsString())
        ||!(call.getScope().orElse(null) instanceof SuperExpr scope)||scope.getTypeName().isPresent())return null;
    return call;
  }
  static void markDelegatingGetters() {
    // Propagate from field getters along resolved calls independently of source order.
    Deque<String> getters=new ArrayDeque<>();
    for(String target:GETTER_DELEGATES.keySet())
      if(((List<?>)METHODS.get(target).get("noiseReasons")).contains("simple-accessor"))getters.addLast(target);
    while(!getters.isEmpty()) {
      for(String delegate:GETTER_DELEGATES.getOrDefault(getters.removeFirst(),List.of())) {
        METHODS.get(delegate).put("noiseReasons",List.of("simple-accessor"));
        getters.addLast(delegate);
      }
    }
  }
  static String join(String a,String b){String x=(a+"/"+b).replaceAll("/+","/");return x.startsWith("/")?x:"/"+x;}
  static void diag(String id,String code){DIAG_COUNTS.computeIfAbsent(id,k->new TreeMap<>()).merge(code,1,Integer::sum);}static void limit(String code){LIMIT_COUNTS.merge(code,1,Integer::sum);}
  static Map<String,List<Map<String,Object>>> diagnostics(){Map<String,List<Map<String,Object>>> r=new TreeMap<>();DIAG_COUNTS.forEach((id,counts)->r.put(id,counts.entrySet().stream().map(e->obj("code",e.getKey(),"count",e.getValue(),"message",diagnosticMessage(e.getKey()))).toList()));return r;}
  static String diagnosticMessage(String c){return switch(c){case "EXTERNAL_BOUNDARY"->"Resolved call leaves the indexed source declarations; no dangling graph edge was emitted.";case "AMBIGUOUS_SOURCE_DECLARATION"->"Resolved declaration identity is duplicated across indexed modules; no arbitrary graph edge was emitted.";case "LAMBDA_CALL_OMITTED"->"Calls in lambda bodies are omitted rather than attributed to the enclosing callable.";default->"A source call could not be resolved conservatively.";};}
  static List<Map<String,Object>> limits(){return LIMIT_COUNTS.entrySet().stream().map(e->obj("code",e.getKey(),"count",e.getValue(),"message",limitMessage(e.getKey()))).toList();}
  static String limitMessage(String c){return switch(c){case "AMBIGUOUS_SOURCE_TYPE"->"Multiple source declarations share a qualified type name. The type was not registered for call resolution.";case "SOURCE_INHERITANCE_CYCLE_OR_DEPTH"->"Cyclic or deeper-than-128 source ancestry was not registered for type solving.";case "PARSE_FAILURE"->"A Java source file could not be parsed completely.";case "GUARD_DEPTH_LIMIT"->"Nested guard collection is bounded and may omit outer guards.";case "SWITCH_FALLTHROUGH_UNSUPPORTED"->"Switch fallthrough is not modeled as a route or guard relationship.";case "ROUTE_HTTP_METHOD_UNKNOWN"->"RequestMapping without an explicit supported HTTP method is not emitted as an endpoint.";case "ROUTE_CONDITIONS_UNSUPPORTED"->"Mapping conditions such as headers, params, consumes, and produces are not modeled.";case "ROUTE_INHERITANCE_UNSUPPORTED"->"Controller inheritance is not followed for route discovery.";default->"A composed or unsupported mapping annotation was not guessed.";};}
  record SourceRoot(String module,Path path){}
  static final Path GIT_METADATA_DIRECTORY=Path.of(".git");
  static final Set<String> LEGACY_EXCLUDED_DIRECTORIES=Set.of(".git","build",".gradle","node_modules");

  static JsonObject readLayout(String json) {
    JsonElement value=JsonParser.parseString(json);
    if(!value.isJsonObject())throw new IllegalArgumentException("invalid source layout");
    JsonObject layout=value.getAsJsonObject();
    if(!layout.keySet().equals(Set.of("schema","modules"))||!"jjamtong.source-layout.v1".equals(jsonString(layout.get("schema")))
        ||!layout.get("modules").isJsonArray()||layout.getAsJsonArray("modules").isEmpty())
      throw new IllegalArgumentException("invalid source layout");
    return layout;
  }

  static String jsonString(JsonElement value) {
    if(!value.isJsonPrimitive()||!value.getAsJsonPrimitive().isString())throw new IllegalArgumentException("invalid source layout string");
    return value.getAsString();
  }

  static List<SourceRoot> roots(Path source,JsonObject layout)throws Exception {
    if(layout!=null)return layoutRoots(source,layout);
    try(Stream<Path> paths=Files.walk(source)){
      return paths.filter(Files::isDirectory).filter(SourceIndex::legacySourcePath)
          .filter(path->path.endsWith("src/main/java")).sorted().map(path->{
            Path module=path.getParent().getParent().getParent();
            return new SourceRoot(module.equals(source)?"root":relative(module),path);
          }).toList();
    }
  }

  static boolean legacySourcePath(Path path){
    Path current=source;
    for(Path part:source.relativize(path)){
      current=current.resolve(part);
      if(Files.isSymbolicLink(current)||LEGACY_EXCLUDED_DIRECTORIES.contains(part.toString()))return false;
    }
    return path.normalize().startsWith(source);
  }

  static List<SourceRoot> layoutRoots(Path source,JsonObject layout)throws Exception {
    List<SourceRoot> roots=new ArrayList<>();
    Set<String> ids=new HashSet<>();
    for(JsonElement value:layout.getAsJsonArray("modules")){
      if(!value.isJsonObject())throw new IllegalArgumentException("invalid source layout module");
      JsonObject module=value.getAsJsonObject();
      if(!module.keySet().equals(Set.of("id","sourceRoots"))||!module.get("sourceRoots").isJsonArray()
          ||module.getAsJsonArray("sourceRoots").isEmpty())throw new IllegalArgumentException("invalid source layout module");
      String id=jsonString(module.get("id"));
      if(!id.matches("[A-Za-z0-9_.-]{1,120}")||id.equals(".")||id.equals("..")||!ids.add(id))
        throw new IllegalArgumentException("invalid or duplicate source layout module ID");
      for(JsonElement root:module.getAsJsonArray("sourceRoots")){
        String text=jsonString(root);
        if(text.indexOf('\\')>=0||text.indexOf('\0')>=0)throw new IllegalArgumentException("invalid source layout source root");
        Path path=source;
        for(String part:text.split("/",-1)){
          if(part.isEmpty()||part.equals(".")||part.equals(".."))throw new IllegalArgumentException("invalid source layout source root");
          path=path.resolve(part);
          if(Files.isSymbolicLink(path))throw new IllegalArgumentException("source layout root contains a symlink");
        }
        if(!Files.isDirectory(path))throw new IllegalArgumentException("invalid source layout source root");
        Path resolved=path.toRealPath();
        if(!resolved.startsWith(source)||roots.stream().anyMatch(other->resolved.startsWith(other.path)||other.path.startsWith(resolved)))
          throw new IllegalArgumentException("source layout roots must be inside the source and must not overlap");
        for(Path part:source.relativize(resolved))if(part.equals(GIT_METADATA_DIRECTORY))
          throw new IllegalArgumentException("source layout roots must not select .git metadata");
        roots.add(new SourceRoot(id,resolved));
      }
    }
    return roots;
  }

  static List<Path> files(List<SourceRoot> roots,boolean explicit)throws Exception {
    List<Path> result=explicit?layoutFiles(roots):legacyFiles(roots);
    result.sort(Comparator.comparing(SourceIndex::relative));
    return result;
  }

  static List<Path> legacyFiles(List<SourceRoot> roots)throws Exception {
    List<Path> result=new ArrayList<>();
    for(SourceRoot root:roots)try(Stream<Path> paths=Files.walk(root.path)){
      paths.filter(Files::isRegularFile).filter(SourceIndex::legacySourcePath)
          .filter(path->path.toString().endsWith(".java")).forEach(result::add);
    }
    return result;
  }

  static List<Path> layoutFiles(List<SourceRoot> roots)throws Exception {
    List<Path> result=new ArrayList<>();
    for(SourceRoot root:roots)Files.walkFileTree(root.path,new SimpleFileVisitor<>(){
      @Override public FileVisitResult preVisitDirectory(Path dir,BasicFileAttributes attrs){
        if(Files.isSymbolicLink(dir))throw new IllegalArgumentException("selected source symlink unavailable: "+relative(dir));
        return GIT_METADATA_DIRECTORY.equals(dir.getFileName())?FileVisitResult.SKIP_SUBTREE:FileVisitResult.CONTINUE;
      }
      @Override public FileVisitResult visitFile(Path path,BasicFileAttributes attrs){
        if(attrs.isSymbolicLink())throw new IllegalArgumentException("selected source symlink unavailable: "+relative(path));
        if(attrs.isRegularFile()&&path.toString().endsWith(".java")){
          for(Path part:source.relativize(path))if(part.toString().indexOf('\\')>=0)
            throw new IllegalArgumentException("selected Java path contains a literal backslash");
          result.add(path);
        }
        return FileVisitResult.CONTINUE;
      }
    });
    return result;
  }

  static void validateSelectedFiles(List<SourceRoot> roots,List<Path> paths){
    Set<String> emptyModules=roots.stream().map(SourceRoot::module).collect(Collectors.toCollection(TreeSet::new));
    Map<String,Set<Path>> modulePaths=new HashMap<>();
    for(Path path:paths){
      SourceRoot root=root(path,roots);
      emptyModules.remove(root.module);
      if(!modulePaths.computeIfAbsent(root.module,ignored->new HashSet<>()).add(root.path.relativize(path)))
        throw new IllegalArgumentException("duplicate package-relative Java path within module layout");
    }
    if(!emptyModules.isEmpty())throw new IllegalArgumentException("module-source-unavailable: "+emptyModules.iterator().next()+" has no Java source files");
  }

  static SourceRoot root(Path path,List<SourceRoot> roots){
    for(SourceRoot root:roots)if(path.startsWith(root.path))return root;
    throw new IllegalArgumentException("selected file is outside source roots");
  }
  static String relative(Path path){return source.relativize(path).toString().replace('\\','/');}
  static String module(Path path,List<SourceRoot> roots){return root(path,roots).module;}
  record ClasspathInput(Path path,long bytes,String sha256){}
  static List<ClasspathInput> classpath(String value)throws Exception{String[] entries=JSON.fromJson(value,String[].class);if(entries==null)throw new IllegalArgumentException("explicit dependency JAR list required");if(entries.length>MAX_CLASSPATH_JARS)throw new IllegalArgumentException("too many explicit dependency JARs");List<ClasspathInput> result=new ArrayList<>();long total=0;Set<Path> seen=new HashSet<>();for(String entry:entries){Path requested=Path.of(entry);if(Files.isSymbolicLink(requested)||!entry.endsWith(".jar")||!Files.isRegularFile(requested))throw new IllegalArgumentException("classpath inputs must be explicit regular .jar files");Path path=requested.toRealPath();long bytes=Files.size(path);total+=bytes;if(bytes>MAX_CLASSPATH_JAR_BYTES||total>MAX_CLASSPATH_BYTES)throw new IllegalArgumentException("explicit dependency JAR input exceeds the collection budget");if(!seen.add(path))throw new IllegalArgumentException("duplicate explicit dependency JAR");result.add(new ClasspathInput(path,bytes,sha256(path)));}return List.copyOf(result);}
  static boolean sameClasspath(List<ClasspathInput> before)throws Exception{for(ClasspathInput input:before)if(!Files.isRegularFile(input.path)||Files.size(input.path)!=input.bytes||!sha256(input.path).equals(input.sha256))return false;return true;}
  static String sha256(Path path)throws Exception{return HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(Files.readAllBytes(path)));}
  static String digest(List<Path> ps)throws Exception{MessageDigest md=MessageDigest.getInstance("SHA-256");for(Path p:ps){frame(md,relative(p).getBytes(StandardCharsets.UTF_8));frame(md,Files.readAllBytes(p));}return HexFormat.of().formatHex(md.digest());}static void frame(MessageDigest md,byte[] b){md.update(ByteBuffer.allocate(8).putLong(b.length).array());md.update(b);}static boolean samePaths(List<Path>a,List<Path>b){return a.stream().map(SourceIndex::relative).toList().equals(b.stream().map(SourceIndex::relative).toList());}
  record GitIdentity(String revision,boolean dirty,String remote){}
  static GitIdentity gitIdentity() {
    GitIdentity unknown = new GitIdentity("unknown", true, "");
    if (!git("rev-parse", "--is-inside-work-tree")
        .map(bytes -> new String(bytes, StandardCharsets.US_ASCII).trim()).orElse("").equals("true")) return unknown;
    Optional<byte[]> revision = git("rev-parse", "HEAD");
    Optional<byte[]> status = git("status", "--porcelain", "--untracked-files=all");
    if (revision.isEmpty() || status.isEmpty()) return unknown;
    String remote = git("config", "--null", "--get", "remote.origin.url")
        .map(SourceIndex::originValue).orElse("");
    return new GitIdentity(new String(revision.get(), StandardCharsets.US_ASCII).trim(),
        status.get().length != 0, remote);
  }

  static String originValue(byte[] bytes) {
    // Remove Git's NUL delimiter only. A replacement character could match another origin.
    if (bytes.length == 0 || bytes[bytes.length - 1] != 0) return "";
    try {
      return StandardCharsets.UTF_8.newDecoder().decode(ByteBuffer.wrap(bytes, 0, bytes.length - 1)).toString();
    } catch (java.nio.charset.CharacterCodingException invalid) {
      return "";
    }
  }

  static Optional<byte[]> git(String...cmd) {
    try {
      List<String> command = new ArrayList<>(List.of("git", "-C", gitRoot.toString()));
      command.addAll(Arrays.asList(cmd));
      Process process = new ProcessBuilder(command).redirectError(ProcessBuilder.Redirect.DISCARD).start();
      byte[] bytes = process.getInputStream().readAllBytes();
      return process.waitFor() == 0 ? Optional.of(bytes) : Optional.empty();
    } catch (InterruptedException interrupted) {
      Thread.currentThread().interrupt();
      return Optional.empty();
    } catch (IOException error) {
      return Optional.empty();
    }
  }
  static Map<String,String> arguments(String[] a){Map<String,String>m=new HashMap<>();for(int i=0;i<a.length;i+=2){if(i+1>=a.length||!a[i].startsWith("--"))throw new IllegalArgumentException("arguments are --name value pairs");m.put(a[i],a[i+1]);}return m;}static String req(Map<String,String>m,String k){if(!m.containsKey(k)||m.get(k).isBlank())throw new IllegalArgumentException("required "+k);return m.get(k);}static Map<String,Object> obj(Object...a){Map<String,Object>m=new LinkedHashMap<>();for(int i=0;i<a.length;i+=2)m.put((String)a[i],a[i+1]);return m;}record Unit(Path file,CompilationUnit cu,String module,String path){}
}
