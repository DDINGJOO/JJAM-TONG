package sample;

import io.jjamtong.requestcapture.RequestCapture;
import java.util.concurrent.atomic.AtomicInteger;

public final class LocalHttpApp implements RequestCapture.Handler {
    private final AtomicInteger requests = new AtomicInteger();

    public static void main(String[] args) throws Exception {
        RequestCapture.serve(new LocalHttpApp());
    }

    @Override
    public void handle(RequestCapture.Child child) {
        child.run(requests::incrementAndGet);
    }
}
