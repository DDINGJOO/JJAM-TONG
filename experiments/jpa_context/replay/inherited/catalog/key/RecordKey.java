package catalog.key;

import jakarta.persistence.Id;
import jakarta.persistence.MappedSuperclass;

@MappedSuperclass
public abstract class RecordKey {
    @Id
    private Long id;

    protected RecordKey() {}

    protected RecordKey(Long id) {
        this.id = id;
    }

    public Long getId() {
        return id;
    }
}
