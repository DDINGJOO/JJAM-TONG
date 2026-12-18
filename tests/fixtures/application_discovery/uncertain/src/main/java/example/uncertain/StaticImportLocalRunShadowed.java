package example.uncertain;

import static org.springframework.boot.SpringApplication.run;

class StaticImportLocalRunShadowed {
  static void main(String[] arguments) {
    run(StaticImportLocalRunShadowed.class, arguments);
  }

  static void run(Class<?> application, String[] arguments) { }
}
