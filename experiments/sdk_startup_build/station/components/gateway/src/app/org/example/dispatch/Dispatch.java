package org.example.dispatch;

import demo.startup.StartupBuildApp;

public final class Dispatch {
    private Dispatch() {}

    public static void main(String[] args) throws Exception {
        StartupBuildApp.run(Dispatch.class, args);
    }
}
