package cn.riskplatform;

import cn.riskplatform.api.*;
import cn.riskplatform.config.*;

import org.springframework.boot.autoconfigure.EnableAutoConfiguration;
import org.springframework.boot.builder.SpringApplicationBuilder;
import org.springframework.context.ConfigurableApplicationContext;
import org.springframework.context.annotation.*;

import java.util.*;

/** Two isolated HTTP applications in one JVM, sharing services and live state. */
public final class RiskPlatformApplication {
    private RiskPlatformApplication() {}

    public static void main(String[] args) {
        if (PlatformCommand.handle(args)) return;
        AnnotationConfigApplicationContext shared =
                new AnnotationConfigApplicationContext(CoreConfiguration.class);
        PlatformSettings settings = shared.getBean(PlatformSettings.class);
        List<ConfigurableApplicationContext> children = new ArrayList<>();
        try {
            children.add(
                    start(
                            ManagementEntry.class,
                            shared,
                            settings.get("RISK_MANAGEMENT_HOST", "127.0.0.1"),
                            settings.port("RISK_MANAGEMENT_PORT", 8000),
                            "management",
                            args));
            if (!Set.of("false", "0")
                    .contains(
                            settings.get("BUSINESS_GATEWAY_ENABLED", "true")
                                    .toLowerCase(Locale.ROOT)))
                children.add(
                        start(
                                BusinessEntry.class,
                                shared,
                                settings.get(
                                        "RISK_BUSINESS_HOST",
                                        settings.get("BUSINESS_GATEWAY_HOST", "0.0.0.0")),
                                settings.port(
                                        "RISK_BUSINESS_PORT",
                                        settings.port("BUSINESS_GATEWAY_PORT", 8082)),
                                "business",
                                args));
            shared.getBean(cn.riskplatform.media.VideoTransportRuntime.class).start();
            shared.getBean(RuntimeIdentity.class).ready(true);
        } catch (RuntimeException error) {
            children.reversed().forEach(ConfigurableApplicationContext::close);
            shared.close();
            throw error;
        }
        Runtime.getRuntime()
                .addShutdownHook(
                        new Thread(
                                () -> {
                                    shared.getBean(RuntimeIdentity.class).ready(false);
                                    children.reversed()
                                            .forEach(ConfigurableApplicationContext::close);
                                    shared.close();
                                },
                                "risk-shutdown"));
    }

    private static ConfigurableApplicationContext start(
            Class<?> entry,
            AnnotationConfigApplicationContext parent,
            String host,
            int port,
            String name,
            String[] args) {
        return new SpringApplicationBuilder(entry)
                .parent(parent)
                .profiles(name)
                .registerShutdownHook(false)
                .properties(
                        Map.of(
                                "spring.application.name",
                                "risk-platform-" + name,
                                "server.address",
                                host,
                                "server.port",
                                port,
                                "server.shutdown",
                                "graceful",
                                "spring.lifecycle.timeout-per-shutdown-phase",
                                "5s",
                                "spring.main.banner-mode",
                                "off",
                                "spring.jmx.enabled",
                                "false",
                                "spring.threads.virtual.enabled",
                                "true",
                                "server.error.include-message",
                                "never",
                                "server.error.include-stacktrace",
                                "never"))
                .run(args);
    }

    @Configuration(proxyBeanMethods = false)
    @EnableAutoConfiguration
    @Import({
        ManagementApi.class,
        DeviceQueries.class,
        DeviceAdministrationApi.class,
        TriangleApi.class,
        ConeApi.class,
        HistoryApi.class,
        SetupApi.class,
        GatewayApi.class,
        GatewayConsoleApi.class,
        OperationsConsoleApi.class,
        PortDebugApi.class,
        MediaApi.class,
        ApiErrors.class,
        ApiDocumentation.class,
        ReadinessApi.class,
        RealtimeConfiguration.class,
        TraceConfiguration.class
    })
    public static class ManagementEntry {}

    @Configuration(proxyBeanMethods = false)
    @EnableAutoConfiguration
    @Import({
        BusinessApi.class,
        AppDeviceApi.class,
        AppDeploymentApi.class,
        AppRecordsApi.class,
        AppCommandApi.class,
        GatewayApi.class,
        MediaApi.class,
        ApiErrors.class,
        ApiDocumentation.class,
        ReadinessApi.class,
        RealtimeConfiguration.class,
        TraceConfiguration.class
    })
    public static class BusinessEntry {}
}
