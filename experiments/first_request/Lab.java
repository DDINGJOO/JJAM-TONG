import io.jjamtong.requestcapture.RequestCapture;

public final class Lab implements RequestCapture.Handler {
    private static native int score(long high, long low, int value);

    public void handle(RequestCapture.Child child) {
        child.runNative((high, low) -> {
            if (score(high, low, 4) != 10) {
                throw new IllegalStateException();
            }
        });
    }

    public static void main(String[] args) throws Exception {
        RequestCapture.serve(new Lab());
    }
}
