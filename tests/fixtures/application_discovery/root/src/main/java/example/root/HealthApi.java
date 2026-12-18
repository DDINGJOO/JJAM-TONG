package example.root;

class HealthApi {
  @org.springframework.web.bind.annotation.GetMapping("/health")
  String health() {
    return "ok";
  }
}
