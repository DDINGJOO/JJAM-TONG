package sample.ford;

import demo.startup.StartupBuildApp;

public final class FordStart {
    private FordStart() {}

    public static void main(String[] args) throws Exception {
        StartupBuildApp.run(FordStart.class, args);
    }
}
