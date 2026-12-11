package cn.riskplatform.media;

import static cn.riskplatform.common.Json.*;

import java.util.*;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.atomic.AtomicLong;

public final class VideoTelemetry {
    public volatile boolean appRunning;
    public volatile int appPort = 8082;
    public volatile String appError = "";
    public final Map<String, Integer> appSessions = new ConcurrentHashMap<>();
    public final AtomicLong framesSent = new AtomicLong(), datagramsSent = new AtomicLong();

    public Map<String, Object> appInfo(String code) {
        return map(
                "running",
                appRunning,
                "port",
                appPort,
                "error",
                appError,
                "sessions",
                code == null
                        ? appSessions.values().stream().mapToInt(Integer::intValue).sum()
                        : appSessions.getOrDefault(code, 0),
                "frames_sent",
                framesSent.get(),
                "datagrams_sent",
                datagramsSent.get());
    }
}
