import com.sun.source.tree.ClassTree;
import com.sun.source.tree.MethodInvocationTree;
import com.sun.source.tree.MethodTree;
import com.sun.source.util.JavacTask;
import com.sun.source.util.TreeScanner;
import com.sun.source.util.Trees;
import java.io.IOException;
import java.lang.invoke.MethodType;
import java.lang.reflect.Method;
import java.lang.reflect.Modifier;
import java.nio.file.Path;
import java.util.Arrays;
import java.util.Comparator;
import java.util.List;
import javax.tools.ToolProvider;

public final class Evidence {
    public static void main(String[] args) throws IOException, ClassNotFoundException {
        if (args[0].equals("classes")) {
            for (String name : Arrays.copyOfRange(args, 1, args.length)) {
                methods(Class.forName(name));
            }
            return;
        }
        var compiler = ToolProvider.getSystemJavaCompiler();
        try (var files = compiler.getStandardFileManager(null, null, null)) {
            var sources = Arrays.stream(args).map(Path::of).toList();
            var task = (JavacTask) compiler.getTask(null, files, null, List.of("-proc:none"), null,
                files.getJavaFileObjectsFromPaths(sources));
            var positions = Trees.instance(task).getSourcePositions();
            for (var unit : task.parse()) {
                for (var declaration : unit.getTypeDecls()) {
                    if (!(declaration instanceof ClassTree type)) {
                        continue;
                    }
                    String owner = unit.getPackageName() + "." + type.getSimpleName();
                    String path = Path.of(unit.getSourceFile().toUri()).toString();
                    for (var member : type.getMembers()) {
                        if (!(member instanceof MethodTree method) || method.getReturnType() == null) {
                            continue;
                        }
                        String symbol = owner + "#" + method.getName() + "/" + method.getParameters().size();
                        boolean privateMethod = method.getModifiers().getFlags()
                            .contains(javax.lang.model.element.Modifier.PRIVATE);
                        row("source", symbol, privateMethod ? "private" : "non-private",
                            method.getBody() == null ? "abstract" : "body");
                        new TreeScanner<Void, Void>() {
                            @Override
                            public Void visitMethodInvocation(MethodInvocationTree invocation, Void unused) {
                                long start = positions.getStartPosition(unit, invocation);
                                row("call", symbol, invocation.getMethodSelect().toString(), path,
                                    Long.toString(unit.getLineMap().getLineNumber(start)),
                                    Long.toString(unit.getLineMap().getColumnNumber(start)));
                                return super.visitMethodInvocation(invocation, unused);
                            }
                        }.scan(method.getBody(), null);
                    }
                }
            }
        }
    }

    static void methods(Class<?> type) {
        Arrays.stream(type.getDeclaredMethods()).sorted(Comparator.comparing(Method::toString))
            .forEach(method -> method("bytecode", method));
    }

    static void method(String kind, Method method) {
        String descriptor = MethodType.methodType(method.getReturnType(), method.getParameterTypes())
            .descriptorString();
        row(kind, method.getDeclaringClass().getName() + "#" + method.getName(), descriptor,
            Modifier.isPrivate(method.getModifiers()) ? "private" : "non-private",
            Modifier.isAbstract(method.getModifiers()) ? "abstract" : "body");
    }

    private static void row(String... fields) {
        System.out.println(String.join("\t", fields));
    }
}
