package archive;

import java.util.Optional;
import org.springframework.data.repository.CrudRepository;

public interface ShelfStore extends CrudRepository<Shelf, Long> {
    Optional<Shelf> findBySection(String section);
}
