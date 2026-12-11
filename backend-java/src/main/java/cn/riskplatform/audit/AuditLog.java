package cn.riskplatform.audit;

import cn.riskplatform.common.Json;
import cn.riskplatform.persistence.Database;
import cn.riskplatform.security.Principal;

import java.util.*;
import java.util.regex.Pattern;

public final class AuditLog {
    private static final Pattern PRIVATE =
            Pattern.compile(
                    "password|token|secret|credential|fingerprint|binding_code|database_url|cookie|authorization",
                    Pattern.CASE_INSENSITIVE);
    private static final Pattern TOKEN =
            Pattern.compile(
                    "rip_device_[A-Za-z0-9_-]+|eyJ[A-Za-z0-9_-]*\\.[A-Za-z0-9_-]+\\.[A-Za-z0-9_-]+|postgres(?:ql)?(?:\\+[A-Za-z0-9_-]+)?://[^\\s]+",
                    Pattern.CASE_INSENSITIVE);
    private final Database db;

    public AuditLog(Database db) {
        this.db = db;
    }

    public void record(
            Principal actor,
            String action,
            String resource,
            Long identifier,
            Long event,
            Map<String, Object> details) {
        record(
                actor == null ? "system" : "web",
                actor == null ? null : actor.id(),
                action,
                resource,
                identifier,
                event,
                null,
                details);
    }

    public void record(
            String actorType,
            Long actorId,
            String action,
            String resource,
            Long identifier,
            Long event,
            String description,
            Map<String, Object> details) {
        db.execute(
                "INSERT INTO"
                    + " operation_logs(actor_type,actor_id,action,resource_type,resource_id,event_id,result,description,details)"
                    + " VALUES (?,?,?,?,?,?,'success',?,?::jsonb)",
                actorType,
                actorId,
                action,
                resource,
                identifier,
                event,
                description == null ? null : safe(description),
                Json.write(safe(details)));
    }

    public static Object safe(Object value) {
        if (value instanceof Map<?, ?> map) {
            Map<String, Object> result = new LinkedHashMap<>();
            map.forEach(
                    (key, item) -> {
                        if (!PRIVATE.matcher(key.toString()).find())
                            result.put(key.toString(), safe(item));
                    });
            return result;
        }
        if (value instanceof Collection<?> list) return list.stream().map(AuditLog::safe).toList();
        if (value instanceof String text) {
            String clean = TOKEN.matcher(text).replaceAll("[REDACTED]");
            return clean.substring(0, Math.min(10_000, clean.length()));
        }
        return value;
    }
}
