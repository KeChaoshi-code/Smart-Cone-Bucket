package cn.riskplatform.api;

import cn.riskplatform.diagnostics.*;

import org.springframework.boot.web.servlet.FilterRegistrationBean;
import org.springframework.context.annotation.*;
import org.springframework.core.env.Environment;

@Configuration(proxyBeanMethods = false)
public class TraceConfiguration {
    @Bean
    public FilterRegistrationBean<RequestTraceFilter> requestTrace(
            DebugBuffer business, Environment environment) {
        FilterRegistrationBean<RequestTraceFilter> filter =
                new FilterRegistrationBean<>(
                        new RequestTraceFilter(
                                business,
                                java.util.Arrays.asList(environment.getActiveProfiles())
                                                .contains("business")
                                        ? "app"
                                        : "web"));
        filter.setName("business-trace");
        filter.setAsyncSupported(true);
        filter.setOrder(-100);
        return filter;
    }
}
