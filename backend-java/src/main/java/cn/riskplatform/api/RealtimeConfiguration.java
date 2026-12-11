package cn.riskplatform.api;

import cn.riskplatform.realtime.RealtimeSocketHub;

import org.springframework.context.annotation.Configuration;
import org.springframework.web.socket.config.annotation.*;

@Configuration(proxyBeanMethods = false)
@EnableWebSocket
public class RealtimeConfiguration implements WebSocketConfigurer {
    private final RealtimeSocketHub hub;

    public RealtimeConfiguration(RealtimeSocketHub hub) {
        this.hub = hub;
    }

    @Override
    public void registerWebSocketHandlers(WebSocketHandlerRegistry registry) {
        // Origin and query-token rejection use the existing protocol close codes.
        registry.addHandler(hub, "/ws/realtime").setAllowedOrigins("*");
    }
}
