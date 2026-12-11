package cn.riskplatform.gateway;

import static cn.riskplatform.common.Json.*;

import cn.riskplatform.audit.AuditLog;
import cn.riskplatform.common.*;
import cn.riskplatform.persistence.Database;
import cn.riskplatform.security.LegacyCryptography;

import java.time.*;
import java.util.*;

/** All methods participate in the caller's locked device transaction. */
public final class CommandQueue {
    private final Database db;
    private final TargetProtocol target;
    private final Clock clock;
    private final AuditLog audit;

    public CommandQueue(Database db, TargetProtocol target, Clock clock, AuditLog audit) {
        this.db = db;
        this.target = target;
        this.clock = clock;
        this.audit = audit;
    }

    public List<Map<String, Object>> active(long id) {
        return db.rows(
                "SELECT * FROM gateway_commands WHERE device_id=? AND status IN"
                        + " ('queued','accepted') ORDER BY created_at DESC,seq DESC",
                id);
    }

    public List<Map<String, Object>> history(long id) {
        return db.rows(
                "SELECT * FROM gateway_commands WHERE device_id=? ORDER BY created_at DESC,seq DESC"
                        + " LIMIT 30",
                id);
    }

    public Map<String, Object> get(Object id) {
        return id == null ? null : db.one("SELECT * FROM gateway_commands WHERE id=?", id);
    }

    public Map<Object, Map<String, Object>> getMany(Collection<Object> identifiers) {
        List<Object> ids = identifiers.stream().filter(Objects::nonNull).distinct().toList();
        Map<Object, Map<String, Object>> result = new HashMap<>();
        for (int offset = 0; offset < ids.size(); offset += 200) {
            List<Object> batch = ids.subList(offset, Math.min(ids.size(), offset + 200));
            for (Map<String, Object> row :
                    db.rows(
                            "SELECT * FROM gateway_commands WHERE id IN ("
                                    + String.join(",", Collections.nCopies(batch.size(), "?"))
                                    + ")",
                            batch.toArray())) result.put(row.get("id"), row);
        }
        return result;
    }

    public Map<String, Object> create(
            Map<String, Object> device,
            GatewayState state,
            Long userId,
            String action,
            Map<String, Object> input) {
        return create(device, state, userId, action, input, null, 6);
    }

    public Map<String, Object> create(
            Map<String, Object> device,
            GatewayState state,
            Long userId,
            String action,
            Map<String, Object> input,
            String id,
            double lifetime) {
        Map<String, Object> payload = target.payload(device, state, action, input);
        if (state.commandSequence >= FirmwareProtocol.UINT32)
            throw new ApiException(409, "command_sequence_exhausted", "指令序号已耗尽，请重启设备并重新规划任务");
        state.commandSequence++;
        Map<String, Object> row =
                db.one(
                        "INSERT INTO"
                            + " gateway_commands(id,device_id,user_id,boot_id,seq,action,payload,status,receipts,created_at,expires_at)"
                            + " VALUES (?,?,?,?,?,?,?::jsonb,'queued','[]'::jsonb,?,?) RETURNING *",
                        id == null ? LegacyCryptography.identifier() : id,
                        state.deviceId,
                        userId,
                        state.bootId,
                        state.commandSequence,
                        action,
                        write(payload),
                        Database.timestamp(clock.instant()),
                        Database.timestamp(clock.instant().plusMillis((long) (lifetime * 1000))));
        audit.record(
                userId == null ? "system" : "web",
                userId,
                "device_command_queued",
                "device",
                state.deviceId,
                null,
                null,
                map(
                        "command_id",
                        row.get("id"),
                        "action",
                        action,
                        "command_seq",
                        state.commandSequence));
        return row;
    }

    public void receipt(Map<String, Object> row, String status, String reason) {
        if (row == null || FirmwareProtocol.TERMINAL.contains(string(row, "status", ""))) return;
        List<Map<String, Object>> receipts = new ArrayList<>(objects(row.get("receipts")));
        if (receipts.stream().anyMatch(entry -> status.equals(entry.get("status")))) return;
        String detail = reason == null ? "" : reason.substring(0, Math.min(256, reason.length()));
        receipts.add(map("status", status, "reason", detail, "at", clock.instant().toString()));
        db.execute(
                "UPDATE gateway_commands SET status=?,receipts=?::jsonb WHERE id=?",
                status,
                write(receipts),
                row.get("id"));
        row.put("status", status);
        row.put("receipts", receipts);
    }

    public void cancel(long deviceId, String reason, boolean excludeLighting) {
        for (Map<String, Object> row : active(deviceId))
            if (!excludeLighting || !"light_test".equals(row.get("action")))
                receipt(row, "cancelled", reason);
    }

    public void cancelFuture(long deviceId, boolean preserveManual) {
        for (Map<String, Object> row :
                db.rows(
                        "SELECT * FROM gateway_commands WHERE device_id=? AND"
                            + " jsonb_exists(payload,'_app') AND payload->'_app'->>'cancelled' IS"
                            + " DISTINCT FROM 'true'",
                        deviceId)) {
            Map<String, Object> payload = object(row.get("payload")),
                    app = new LinkedHashMap<>(object(payload.get("_app")));
            if (preserveManual && yes(app, "manual_task")) {
                app.put("next_motion", null);
                app.put("next_steps", null);
                app.put("next_sent", "cancelled");
            } else if (app.get("remaining_segments") != null
                    || app.get("next_steps") != null
                    || app.get("next_motion") != null
                    || yes(app, "manual_task")) app.put("cancelled", true);
            payload.put("_app", app);
            updatePayload(row, payload);
        }
    }

    public void updatePayload(Map<String, Object> row, Map<String, Object> payload) {
        db.execute(
                "UPDATE gateway_commands SET payload=?::jsonb WHERE id=?",
                write(payload),
                row.get("id"));
        row.put("payload", payload);
    }

    public String effective(Map<String, Object> row) {
        if (row == null) return "unknown";
        Map<String, Object> payload = object(row.get("payload"));
        Map<String, Object> app =
                payload.get("_app") instanceof Map<?, ?> value ? object(value) : Map.of();
        boolean workflow =
                "arm".equals(row.get("action"))
                        && app.get("next_steps") != null
                        && app.get("next_sent") == null;
        if (("queued".equals(row.get("status"))
                        || workflow
                                && Set.of("accepted", "completed")
                                        .contains(string(row, "status", "")))
                && !instant(row.get("expires_at")).isAfter(clock.instant())) return "expired";
        return (String) row.get("status");
    }

    public Map<String, Object> publicCommand(Map<String, Object> row) {
        if (row == null) return null;
        Map<String, Object> result =
                map(
                        "command_id",
                        row.get("id"),
                        "action",
                        row.get("action"),
                        "status",
                        effective(row),
                        "seq",
                        row.get("seq"),
                        "at",
                        row.get("created_at"),
                        "receipts",
                        row.get("receipts"));
        result.putAll(object(row.get("payload")));
        return result;
    }

    public void expire(Map<String, Object> device, GatewayState state) {
        for (Map<String, Object> row : active(state.deviceId)) {
            Map<String, Object> payload = object(row.get("payload"));
            if (payload.get("_embedded_parent") != null || yes(payload, "_suspended")) continue;
            if (effective(row).equals("expired")) receipt(row, "expired", "delivery_timeout");
        }
        if (state.hold != null && state.holdRemaining(clock) <= 0) {
            receipt(get(state.hold.get("command_id")), "stopped", "hold_timeout");
            state.hold = null;
            cancel(state.deviceId, "hold_timeout", true);
            create(device, state, null, "stop", map("pwm", 70, "duration_ms", 500));
        }
    }
}
