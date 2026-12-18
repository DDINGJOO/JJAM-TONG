package example.imported;

import org.springframework.boot.SpringApplication;

class ImportedApplication {
  static void main(String[] args) {
    SpringApplication.run(ImportedApplication.class, "do-not-serialize-imported-argument");
  }
}
