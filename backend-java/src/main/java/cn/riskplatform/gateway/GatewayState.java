package cn.riskplatform.gateway;

import static cn.riskplatform.common.Json.*;

import cn.riskplatform.common.*;
import cn.riskplatform.config.RuntimeIdentity;

import java.time.*;
import java.util.*;

/** Mutable only while holding this device's PostgreSQL row lock. */
public final class GatewayState {
    public final long deviceId;
    public String serverSession, bootId;
    public long requestSequence, commandSequence;
    public Instant lastSeen;
    public List<String> retiredBoots;
    public Map<String, Object> status, clients, hold;
    public boolean videoEnabled;

    @SuppressWarnings("unchecked")
    GatewayState(Map<String, Object> row) {
        deviceId = number(row, "device_id", 0);
        serverSession = (String) row.get("server_session");
        bootId = (String) row.get("boot_id");
        requestSequence = number(row, "request_seq", 0);
        commandSequence = number(row, "command_seq", 0);
        lastSeen = row.get("last_seen_at") == null ? null : instant(row.get("last_seen_at"));
        retiredBoots = new ArrayList<>((List<String>) row.get("retired_boots"));
        status = copy(object(row.get("status")));
        clients = copy(object(row.get("control_clients")));
        hold = row.get("hold") == null ? null : copy(object(row.get("hold")));
        videoEnabled = yes(row, "video_enabled");
    }

    public boolean online(Clock clock) {
        if (lastSeen == null) return false;
        long age = Duration.between(lastSeen, clock.instant()).toMillis();
        return age >= 0 && age < 8000;
    }

    public void requireOnline(RuntimeIdentity runtime, Clock clock) {
        if (!runtime.serverSession().equals(serverSession) || !online(clock) || bootId == null)
            throw new ApiException(400, "device_offline", "设备尚未接入或超过 8 秒未通信");
        if (!yes(status, "_cloud_session_ready"))
            throw new ApiException(400, "session_handshake_pending", "请等待设备完成云端会话确认");
    }

    public double holdRemaining(Clock clock) {
        if (hold == null) return 0;
        double wall =
                ((Number) hold.get("deadline")).doubleValue()
                        - clock.instant().toEpochMilli() / 1000.0;
        double monotonic =
                hold.get("monotonic_deadline") instanceof Number value
                        ? value.doubleValue() - System.nanoTime() / 1e9
                        : 1.5;
        return Math.min(wall, monotonic);
    }
}
