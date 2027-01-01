package archive;

import jakarta.persistence.Entity;
import jakarta.persistence.Id;
import lombok.Getter;

@Entity
public class Shelf {
    @Id @Getter
    private Long id;
    private String section;

    protected Shelf() {}

    public Shelf(Long id, String section) {
        this.id = id;
        this.section = section;
    }

    public String getSection() {
        return section;
    }
}
