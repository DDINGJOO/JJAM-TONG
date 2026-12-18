package example.uncertain;

import org.springframework.boot.SpringApplication;

class ValueShadowed {
  static final LocalRunner SpringApplication = new LocalRunner();

  static void main(String[] args) {
    SpringApplication.run(ValueShadowed.class, args);
  }
}

class LocalRunner {
  void run(Class<?> app, String... args) { }
}
