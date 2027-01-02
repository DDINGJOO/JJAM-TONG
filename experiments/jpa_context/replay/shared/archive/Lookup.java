package archive;

import java.lang.reflect.Proxy;
import java.util.Objects;
import java.util.Optional;

public final class Lookup {
    private final ShelfStore store;

    public Lookup(ShelfStore store) {
        this.store = store;
        if (store != null) {
            System.out.println("proxy\t" + store.getClass().getName() + "\t"
                + Proxy.getInvocationHandler(store).getClass().getName());
        }
    }

    public Optional<Shelf> byId(long id) {
        return store.findById(id);
    }

    public Optional<Shelf> bySection(String section) {
        return store.findBySection(section);
    }

    public boolean hasSection(Shelf shelf, String section) {
        return Objects.equals(shelf.getSection(), section);
    }

    public boolean sameId(Shelf left, Shelf right) {
        return matches(left.getId(), right.getId());
    }

    private boolean matches(Long left, Long right) {
        return Objects.equals(left, right);
    }
}
