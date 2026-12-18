package gold.extensions;

import org.springframework.boot.SpringApplication;

class NestedOwner {
  void enclosingMethod() {}

  class NestedApplication {
    void nestedMethod() {
      SpringApplication.run(NestedApplication.class, "nested");
    }
  }
}
