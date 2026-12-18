package example.uncertain;

class TypeShadowed {
  static void main(String[] args) {
    SpringApplication.run(TypeShadowed.class, args);
  }
}

class SpringApplication {
  static void run(Class<?> app, String... args) { }
}
