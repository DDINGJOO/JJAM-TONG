package demo;

import io.jjamtong.httptrace.HttpTrace;

public final class Frontend {
    public static void main(String[] args) throws Exception {
        HttpTrace.serve(Frontend.class, HttpTrace.Hop::get);
    }
}
