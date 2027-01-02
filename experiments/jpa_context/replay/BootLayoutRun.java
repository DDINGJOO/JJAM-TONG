import java.io.File;
import java.net.URI;
import java.net.URL;
import java.net.URLClassLoader;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.regex.Pattern;

/** Load the exact analyzed class entries and the replay's pinned local classpath. */
public final class BootLayoutRun {
    public static void main(String[] args) throws Exception {
        var urls = new ArrayList<URL>();
        urls.add(URI.create("jar:" + Path.of(args[0]).toUri() + "!/BOOT-INF/classes/").toURL());
        for (String entry : args[1].split(Pattern.quote(File.pathSeparator))) {
            urls.add(Path.of(entry).toUri().toURL());
        }
        try (var loader = new URLClassLoader(urls.toArray(URL[]::new), ClassLoader.getPlatformClassLoader())) {
            Thread thread = Thread.currentThread();
            var previous = thread.getContextClassLoader();
            thread.setContextClassLoader(loader);
            try {
                String[] probeArgs = Arrays.copyOfRange(args, 1, args.length);
                probeArgs[0] = args[0];
                loader.loadClass("Run").getMethod("main", String[].class).invoke(null, (Object) probeArgs);
            } finally {
                thread.setContextClassLoader(previous);
            }
        }
    }
}
