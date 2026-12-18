package gold.extensions;

import static org.springframework.boot.SpringApplication.run;
import org.springframework.boot.SpringApplication;

class NegativeBindings<SpringApplication> {
  void typeParameterShadow(String[] arguments) {
    SpringApplication.run(NegativeBindings.class, arguments);
  }

  void fqnRootShadow(Object org, String[] arguments) {
    org.springframework.boot.SpringApplication.run(NegativeBindings.class, arguments);
  }

  void lambdaParameterShadow() {
    java.util.function.Consumer<Runner> consumer = SpringApplication ->
        SpringApplication.run(NegativeBindings.class, "lambda");
  }

  void unknownArgumentType(Object unknown) {
    SpringApplication.run(NegativeBindings.class, unknown);
  }

  void integerArgument() {
    SpringApplication.run(NegativeBindings.class, 7);
  }

  void objectArgument() {
    SpringApplication.run(NegativeBindings.class, new Object());
  }

  void wrongClassArrayContents() {
    Class<?>[] applications = new Class<?>[] {Object.class};
    String[] arguments = new String[] {};
    SpringApplication.run(applications, arguments);
  }

  void lambdaHasNoCallableOwner() {
    Runnable deferred = () -> SpringApplication.run(NegativeBindings.class, "deferred");
  }

  {
    SpringApplication.run(NegativeBindings.class, "initializer");
  }
}

class ParentWithReceiver {
  Runner SpringApplication;
}

class ChildWithInheritedReceiver extends ParentWithReceiver {
  void inheritedReceiver() {
    SpringApplication.run(ChildWithInheritedReceiver.class, "shadowed");
  }
}

class ParentWithRun {
  static void run(Class<?> application, String... arguments) {}
}

class ChildWithInheritedRun extends ParentWithRun {
  void inheritedRun() {
    run(ChildWithInheritedRun.class, "shadowed");
  }
}

class LocalRunShadow {
  void localRun() {
    run(LocalRunShadow.class, "shadowed");
  }

  void run(Class<?> application, String... arguments) {}
}

class Runner {
  void run(Class<?> application, String... arguments) {}
}
