package example.uncertain;

import static org.springframework.boot.SpringApplication.run;

class UnsupportedStaticRunShape {
  static void main(String[] arguments) {
    run();
    run("not-a-class-literal", arguments);
  }
}
