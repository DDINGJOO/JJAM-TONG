package example.staticimported;

import static org.springframework.boot.SpringApplication.run;

class StaticImportedApplication {
  static void main(String[] args) {
    run(StaticImportedApplication.class, "do-not-serialize-static-argument");
  }
}
