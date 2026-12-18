package gold.extensions;

import org.springframework.boot.SpringApplication;

class ExtendedStaticRuns {
  void startsWithMultipleSourceKnownStrings() {
    SpringApplication.run(ExtendedStaticRuns.class, "alpha", "beta");
  }

  void startsWithSourceResolvedClassAndStringArrays() {
    Class<?>[] applications = new Class<?>[] {ExtendedStaticRuns.class, OtherApplication.class};
    String[] arguments = new String[] {};
    org.springframework.boot.SpringApplication.run(applications, arguments);
  }
}

class OtherApplication {}
