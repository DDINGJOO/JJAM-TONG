"""Independent, source-authored Spring correctness fixtures.

The builders only write deterministic Java sources and a source/runtime contract.
They neither import Spring nor inspect any call-graph analyser output at Python
import time.
"""

from pathlib import Path


SCHEMA = "jjamtong.callgraph-oracle.v1"


def build_fixture(destination: Path, variant: str) -> dict:
    """Write one fresh Spring fixture and return its analysis/run contract."""
    destination = Path(destination)
    if variant not in ("annotation", "profile_proxy"):
        raise ValueError("variant must be annotation or profile_proxy")
    if destination.exists():
        raise ValueError("destination must be a fresh root")

    source_root = destination / "sources"
    if variant == "annotation":
        _write(source_root, "springfixture/annotation/AnnotationMain.java", _ANNOTATION_SOURCE)
        include_package = "springfixture.annotation"
        entrypoint = "springfixture.annotation.AnnotationMain"
        module = "spring.annotation_constructor_qualified"
    else:
        _write(source_root, "springfixture/profile/ProfileMain.java", _PROFILE_SOURCE)
        include_package = "springfixture.profile"
        entrypoint = "springfixture.profile.ProfileMain"
        module = "spring.profile_factory_jdk_proxy"

    return {
        "source_root": str(source_root.absolute()),
        "entrypoint": entrypoint,
        "include_package": include_package,
        "module": module,
        "oracle": _oracle(variant, include_package),
    }


def _write(source_root: Path, relative_name: str, contents: str) -> None:
    path = source_root / relative_name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(contents, encoding="utf-8")


def _method(class_name: str, name: str, descriptor: str) -> dict:
    return {"class": class_name, "name": name, "descriptor": descriptor}


def _pair(caller: dict, target: dict) -> dict:
    return {"caller": caller, "target": target}


def _oracle(variant: str, package: str) -> dict:
    if variant == "annotation":
        api = _method(package + ".AnnotationMain$AnnotationApi", "handle", "(Ljava/lang/String;)I")
        port = _method(package + ".AnnotationMain$ServicePort", "apply", "(Ljava/lang/String;)I")
        selected = _method(package + ".AnnotationMain$SelectedPort", "apply", "(Ljava/lang/String;)I")
        helper = _method(package + ".AnnotationMain$SelectedPort", "helper", "(Ljava/lang/String;)I")
        runtime_facts = {"jdkProxy": False}
        framework_boundary = (
            "Spring resolves the qualified ServicePort bean and supplies it to the "
            "AnnotationApi constructor before the declared API root is invoked."
        )
        dispatch_kind = "ordinary-interface-dispatch-after-container-constructor-injection"
    else:
        api = _method(package + ".ProfileMain$ProfileApi", "handle", "(Ljava/lang/String;)I")
        port = _method(package + ".ProfileMain$ServicePort", "apply", "(Ljava/lang/String;)I")
        selected = _method(package + ".ProfileMain$FixturePort", "apply", "(Ljava/lang/String;)I")
        helper = _method(package + ".ProfileMain$FixturePort", "helper", "(Ljava/lang/String;)I")
        runtime_facts = {"jdkProxy": True}
        framework_boundary = (
            "Spring resolves the active profile bean, then ProxyFactory returns an "
            "incoming-api-proxy which delegates to the concrete ProfileApi root. "
            "The internal ProfileApi-to-ServicePort invokeinterface remains ordinary "
            "Java dispatch; this fixture does not model outgoing proxy dispatch."
        )
        dispatch_kind = "ordinary-interface-dispatch-behind-incoming-api-proxy"

    # The API-to-ServicePort declaration is the source-level invokeinterface
    # target, not a resolved implementation edge.  Consumers scoring resolved
    # graphs must keep it separate from source-proved direct method calls.
    declared_bytecode_targets = [_pair(api, port)]
    static_required = [_pair(selected, helper)]
    runtime_positive = [_pair(api, selected), _pair(selected, helper)]
    return {
        "schema": SCHEMA,
        "projection": "api-root-static-required-and-runtime-positive-lower-bound",
        "scopePackage": package,
        "root": api,
        "roots": [api],
        "scoredCallers": [api, selected],
        "requiredPairs": static_required,
        "staticRequiredPairs": static_required,
        "declaredBytecodeTargets": declared_bytecode_targets,
        "forbiddenPairs": [],
        "runtimePositivePairs": runtime_positive,
        "runtimePairClassification": [
            {"pair": runtime_positive[0], "classification": dispatch_kind},
            {"pair": runtime_positive[1], "classification": "direct-java-private"},
        ],
        "runtimeFacts": runtime_facts,
        "frameworkBoundary": framework_boundary,
        "runtimeObservationLimit": (
            "Each runtimePositivePairs entry is an observed positive lower bound; "
            "an unobserved pair is unknown rather than impossible."
        ),
    }


_ANNOTATION_SOURCE = """package springfixture.annotation;

import java.util.ArrayList;
import java.util.List;
import org.springframework.beans.factory.annotation.Qualifier;
import org.springframework.context.annotation.AnnotationConfigApplicationContext;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;

public final class AnnotationMain {
    private static final List<String> EVENTS = new ArrayList<>();
    private static final List<String> RUNTIME_EDGES = new ArrayList<>();

    public static void main(String[] args) {
        try (AnnotationConfigApplicationContext context = new AnnotationConfigApplicationContext(Config.class)) {
            Api api = context.getBean(Api.class);
            System.out.println("jdk-proxy=" + java.lang.reflect.Proxy.isProxyClass(api.getClass()));
            System.out.println("result=" + api.handle("alpha"));
            for (String event : EVENTS) {
                System.out.println("runtime-positive=" + event);
            }
            for (String edge : RUNTIME_EDGES) {
                System.out.println("runtime-edge=" + edge);
            }
        }
    }

    static void record(String label) {
        EVENTS.add(label);
        List<StackWalker.StackFrame> frames = StackWalker.getInstance().walk(
            stream -> stream.skip(1).limit(2).toList());
        if (frames.size() == 2) {
            StackWalker.StackFrame target = frames.get(0);
            StackWalker.StackFrame caller = frames.get(1);
            RUNTIME_EDGES.add(methodKey(caller) + "->" + methodKey(target));
        }
    }

    static String methodKey(StackWalker.StackFrame frame) {
        return frame.getClassName() + "#" + frame.getMethodName() + frame.getDescriptor();
    }

    public interface Api { int handle(String input); }
    interface ServicePort { int apply(String input); }

    public static final class AnnotationApi implements Api {
        private final ServicePort port;
        public AnnotationApi(ServicePort port) { this.port = port; }
        public int handle(String input) {
            return port.apply(input);
        }
    }

    static final class SelectedPort implements ServicePort {
        public int apply(String input) {
            record("annotation.api.handle->annotation.selected.apply");
            return helper(input);
        }
        private int helper(String input) {
            record("annotation.selected.apply->annotation.selected.helper");
            return input.length() + 7;
        }
    }

    static final class UnselectedPort implements ServicePort {
        public int apply(String input) {
            record("annotation.api.handle->annotation.unselected.apply");
            return input.length() - 7;
        }
    }

    @Configuration
    static class Config {
        @Bean(name = "selectedPort") ServicePort selectedPort() { return new SelectedPort(); }
        @Bean(name = "unselectedPort") ServicePort unselectedPort() { return new UnselectedPort(); }
        @Bean Api api(@Qualifier("selectedPort") ServicePort port) { return new AnnotationApi(port); }
    }
}
"""


_PROFILE_SOURCE = """package springfixture.profile;

import java.lang.reflect.Proxy;
import java.util.ArrayList;
import java.util.List;
import org.springframework.aop.framework.ProxyFactory;
import org.springframework.context.annotation.AnnotationConfigApplicationContext;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.context.annotation.Profile;

public final class ProfileMain {
    private static final List<String> EVENTS = new ArrayList<>();
    private static final List<String> RUNTIME_EDGES = new ArrayList<>();

    public static void main(String[] args) {
        try (AnnotationConfigApplicationContext context = new AnnotationConfigApplicationContext()) {
            context.getEnvironment().setActiveProfiles("fixture");
            context.register(Config.class);
            context.refresh();
            Api api = context.getBean(Api.class);
            System.out.println("jdk-proxy=" + Proxy.isProxyClass(api.getClass()));
            System.out.println("result=" + api.handle("alpha"));
            for (String event : EVENTS) {
                System.out.println("runtime-positive=" + event);
            }
            for (String edge : RUNTIME_EDGES) {
                System.out.println("runtime-edge=" + edge);
            }
        }
    }

    static void record(String label) {
        EVENTS.add(label);
        List<StackWalker.StackFrame> frames = StackWalker.getInstance().walk(
            stream -> stream.skip(1).limit(2).toList());
        if (frames.size() == 2) {
            StackWalker.StackFrame target = frames.get(0);
            StackWalker.StackFrame caller = frames.get(1);
            RUNTIME_EDGES.add(methodKey(caller) + "->" + methodKey(target));
        }
    }

    static String methodKey(StackWalker.StackFrame frame) {
        return frame.getClassName() + "#" + frame.getMethodName() + frame.getDescriptor();
    }

    public interface Api { int handle(String input); }
    interface ServicePort { int apply(String input); }

    public static final class ProfileApi implements Api {
        private final ServicePort port;
        public ProfileApi(ServicePort port) { this.port = port; }
        public int handle(String input) {
            return port.apply(input);
        }
    }

    static final class FixturePort implements ServicePort {
        public int apply(String input) {
            record("profile.api.handle->profile.fixture.apply");
            return helper(input);
        }
        private int helper(String input) {
            record("profile.fixture.apply->profile.fixture.helper");
            return input.length() * 3;
        }
    }

    @Configuration
    static class Config {
        @Bean @Profile("fixture") ServicePort fixturePort() { return new FixturePort(); }

        @Bean Api api(ServicePort port) {
            ProxyFactory factory = new ProxyFactory();
            factory.setTarget(new ProfileApi(port));
            factory.setInterfaces(Api.class);
            return (Api) factory.getProxy();
        }
    }
}
"""
