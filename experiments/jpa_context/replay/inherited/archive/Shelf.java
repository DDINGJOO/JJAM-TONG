package archive;

import catalog.key.RecordKey;
import jakarta.persistence.Entity;

@Entity
public class Shelf extends RecordKey {
    private String section;

    protected Shelf() {}

    public Shelf(Long id, String section) {
        super(id);
        this.section = section;
    }

    @Override
    public Long getId() {
        return ((super.getId()));
    }

    public String getSection() {
        return ((this.section));
    }
}
