import java.io.IOException;
import java.lang.reflect.InvocationTargetException;
import java.lang.reflect.Proxy;
import java.net.JarURLConnection;
import java.net.URISyntaxException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.sql.Connection;
import java.sql.PreparedStatement;
import java.util.HexFormat;
import javax.sql.DataSource;
import archive.Lookup;
import archive.Shelf;
import archive.ShelfStore;

// Contract used by the unchanged ContextProbe. The experiment is single-threaded.
public final class Run {
    static int completedQueries;

    public static void main(String[] args)
            throws ReflectiveOperationException, IOException, URISyntaxException, NoSuchAlgorithmException {
        Path jar = Path.of(args[0]);
        for (int index = 1; index < args.length; index++) {
            Class<?> type = Class.forName(args[index]);
            var location = type.getProtectionDomain().getCodeSource().getLocation();
            if (location.openConnection() instanceof JarURLConnection nested) {
                require(nested.getEntryName().equals("BOOT-INF/classes/"));
                location = nested.getJarFileURL();
            }
            Path loadedFrom = Path.of(location.toURI());
            require(Files.isSameFile(jar, loadedFrom));
            Evidence.methods(type);
        }
        var digest = MessageDigest.getInstance("SHA-256").digest(Files.readAllBytes(jar));
        System.out.println("artifact\t" + HexFormat.of().formatHex(digest));
        var inherited = ShelfStore.class.getMethod("findById", Object.class);
        Evidence.method("external", inherited);

        var lookup = new Lookup(null);
        var first = new Shelf(42L, "west");
        require(first.getId().equals(42L));
        require(lookup.sameId(first, new Shelf(42L, "east")));
        require(!lookup.sameId(first, new Shelf(43L, "west")));
        ContextProbe.main(new String[0]);
    }

    static void require(boolean condition) {
        if (!condition) {
            throw new AssertionError("fixture check failed");
        }
    }

    static <T> T observed(Class<T> api, T delegate) {
        return api.cast(Proxy.newProxyInstance(api.getClassLoader(), new Class<?>[]{api},
            (proxy, method, args) -> {
                Object result;
                try {
                    result = method.invoke(delegate, args);
                } catch (InvocationTargetException error) {
                    throw error.getCause();
                }
                if (api == DataSource.class && result instanceof Connection connection) {
                    return observed(Connection.class, connection);
                }
                if (api == Connection.class && result instanceof PreparedStatement statement) {
                    return observed(PreparedStatement.class, statement);
                }
                if (api == PreparedStatement.class && method.getName().equals("executeQuery")) {
                    completedQueries++;
                }
                return result;
            }));
    }
}
