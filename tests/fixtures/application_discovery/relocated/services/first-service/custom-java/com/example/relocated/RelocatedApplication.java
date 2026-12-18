package com.example.relocated;

public class RelocatedApplication {
  public static void main(String[] arguments) {
    org.springframework.boot.SpringApplication.run(RelocatedApplication.class, arguments);
    org.springframework.boot.SpringApplication.run(RelocatedApplication.class, new String[] {"do-not-serialize-relocated-argument"});
  }

  String configValue = "spring.config.location=/private/relocated.properties";
}
