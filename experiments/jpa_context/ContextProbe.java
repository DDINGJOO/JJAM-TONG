import archive.Lookup;
import archive.Shelf;
import archive.ShelfStore;
import java.lang.reflect.Proxy;
import javax.sql.DataSource;
import org.h2.jdbcx.JdbcDataSource;
import org.hibernate.Session;
import org.hibernate.cfg.Configuration;
import org.springframework.aop.support.AopUtils;
import org.springframework.data.jpa.repository.support.JpaRepositoryFactory;
import org.springframework.data.repository.CrudRepository;

// Single-threaded experiment. Run supplies the existing JDBC completion counter.
public final class ContextProbe {
    static void measure(Session session, String label, Runnable action) {
        var statistics = session.getSessionFactory().getStatistics();
        Run.require(statistics.isStatisticsEnabled() && session.getTransaction().isActive());
        long before = statistics.getPrepareStatementCount();
        int completed = Run.completedQueries;
        action.run();
        System.out.println(label + " " + (statistics.getPrepareStatementCount() - before)
            + " " + (Run.completedQueries - completed));
    }

    static Lookup lookup(Session session) {
        var repository = new JpaRepositoryFactory(session).getRepository(ShelfStore.class);
        Run.require(AopUtils.isJdkDynamicProxy(repository) && Proxy.isProxyClass(repository.getClass()));
        return new Lookup(repository);
    }

    static Shelf read(Session session, Lookup lookup, String label) {
        Shelf[] result = new Shelf[1];
        measure(session, label, () -> result[0] = lookup.byId(42L).orElseThrow());
        Run.require(session.contains(result[0]));
        return result[0];
    }

    public static void main(String[] args) throws ReflectiveOperationException {
        Run.require(ShelfStore.class.getMethod("findById", Object.class)
            .getDeclaringClass() == CrudRepository.class);
        Run.require(ShelfStore.class.getDeclaredMethod("findBySection", String.class)
            .getDeclaringClass() == ShelfStore.class);

        var db = new JdbcDataSource();
        db.setURL("jdbc:h2:mem:context_probe;DB_CLOSE_DELAY=-1");
        var config = new Configuration().addAnnotatedClass(Shelf.class);
        config.getProperties().put("hibernate.connection.datasource", Run.observed(DataSource.class, db));
        config.setProperty("hibernate.generate_statistics", "true");
        config.setProperty("hibernate.hbm2ddl.auto", "create-drop");
        config.setProperty("hibernate.cache.use_second_level_cache", "false");
        config.setProperty("hibernate.show_sql", "false");
        try (var factory = config.buildSessionFactory()) {
            try (var seed = factory.openSession()) {
                var tx = seed.beginTransaction();
                seed.persist(new Shelf(42L, "west"));
                tx.commit();
            }
            Shelf afterClear;
            try (var session = factory.openSession()) {
                var first = session.beginTransaction();
                var lookup = lookup(session);
                var shelf = read(session, lookup, "cold");
                Run.require(read(session, lookup, "repeat") == shelf);
                measure(session, "accessor", () -> Run.require("west".equals(shelf.getSection())));
                measure(session, "private", () -> Run.require(lookup.sameId(shelf, shelf)));
                first.commit();
                Run.require(!session.getTransaction().isActive());

                var second = session.beginTransaction();
                Run.require(session.contains(shelf));
                Run.require(read(session, lookup, "next_tx") == shelf);
                measure(session, "declared",
                    () -> Run.require(lookup.bySection("west").orElseThrow() == shelf));
                session.clear();
                Run.require(!session.contains(shelf));
                afterClear = read(session, lookup, "cleared");
                Run.require(afterClear != shelf);
                second.commit();
            }
            try (var fresh = factory.openSession()) {
                var third = fresh.beginTransaction();
                var lookup = lookup(fresh);
                Run.require(!fresh.contains(afterClear));
                var other = read(fresh, lookup, "new_session");
                Run.require(other != afterClear && read(fresh, lookup, "new_repeat") == other);
                third.commit();
            }
        }
    }
}
