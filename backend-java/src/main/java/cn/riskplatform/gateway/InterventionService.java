package cn.riskplatform.gateway;

import static cn.riskplatform.common.Json.*;
import static cn.riskplatform.gateway.CooperationService.*;

import cn.riskplatform.audit.AuditLog;
import cn.riskplatform.common.*;
import cn.riskplatform.config.RuntimeIdentity;
import cn.riskplatform.persistence.Database;
import cn.riskplatform.security.LegacyCryptography;

import java.time.*;
import java.util.*;

/** An 800 ms permission grants future bounded pulses; renewal never extends a delivered pulse. */
public final class InterventionService {
    private final Database db;
    private final TargetProtocol targets;
    private final CommandQueue commands;
    private final CooperationService cooperation;
    private final RuntimeIdentity runtime;
    private final Clock clock;
    private final AuditLog audit;

    InterventionService(
            Database db,
            TargetProtocol targets,
            CommandQueue commands,
            CooperationService cooperation,
            RuntimeIdentity runtime,
            Clock clock,
            AuditLog audit) {
        this.db = db;
        this.targets = targets;
        this.commands = commands;
        this.cooperation = cooperation;
        this.runtime = runtime;
        this.clock = clock;
        this.audit = audit;
    }

    public double remaining(Map<String, Object> lease) {
        if (lease == null
                || !yes(lease, "active")
                || !runtime.serverSession().equals(lease.get("server"))) return 0;
        return Math.min(
                ((Number) lease.get("deadline")).doubleValue() - clock.millis() / 1000.0,
                ((Number) lease.get("monotonic")).doubleValue() - System.nanoTime() / 1e9);
    }

    private Map<String, Object> lease(Plan plan) {
        return plan.data.get("_manual") instanceof Map<?, ?> value ? object(value) : map();
    }

    public List<Map<String, Object>> inFlight(Plan plan) {
        return commands.active(plan.gatewayId).stream()
                .filter(
                        row ->
                                "jog".equals(row.get("action"))
                                        && Objects.equals(
                                                object(row.get("payload")).get("task_id"),
                                                plan.data.get("group_command_id"))
                                        && !FirmwareProtocol.TERMINAL.contains(
                                                commands.effective(row)))
                .toList();
    }

    private void supported(GatewayState state, boolean manual) {
        if (!targets.interventionSupported(state))
            throw error(
                    manual ? "manual_control_not_supported" : "distance_control_not_supported",
                    "需同时升级主从桶至 r8 / ESP-NOW v7，并上报两端人工干预能力");
    }

    public Map<String, Object> issueJog(
            Plan plan,
            Map<String, Object> device,
            GatewayState state,
            String code,
            String direction,
            int duration,
            int pwm,
            double lifetime) {
        Map<String, Object> row =
                commands.create(
                        device,
                        state,
                        plan.userId,
                        "jog",
                        map(
                                "target_device_code",
                                code,
                                "task_id",
                                plan.data.get("group_command_id"),
                                "direction",
                                direction,
                                "duration_ms",
                                duration,
                                "pwm",
                                pwm),
                        null,
                        lifetime);
        Map<String, Object> node =
                plan.nodes().stream()
                        .filter(value -> code.equals(value.get("target_device_code")))
                        .findFirst()
                        .orElseThrow(() -> error("intervention_task_mismatch", "点动目标不是任务成员"));
        appendCommand(node, row.get("id"));
        if (!direction.equals("stop")) {
            plan.data.put("manual_used", true);
            node.put("pose_uncertain", true);
        }
        cooperation.persist(plan);
        return row;
    }

    public Map<String, Object> stopPulses(
            Plan plan, Map<String, Object> device, GatewayState state, String code) {
        List<Map<String, Object>> active = inFlight(plan);
        List<Object> moving = new ArrayList<>();
        for (Map<String, Object> row : active)
            if ("stop".equals(object(row.get("payload")).get("direction"))) return row;
        for (Map<String, Object> row : active) {
            if ("queued".equals(row.get("status"))
                    && object(row.get("payload")).get("_delivered_at") == null)
                commands.receipt(row, "cancelled", "manual_permission_closed");
            else moving.add(row.get("id"));
        }
        if (moving.isEmpty() && !yes(targets.groupReport(state), "manual_active")) return null;
        Map<String, Object> row = issueJog(plan, device, state, code, "stop", 200, 70, 6),
                payload = object(row.get("payload"));
        payload.put("_stops", moving);
        commands.updatePayload(row, payload);
        return row;
    }

    private void history(Plan plan, String action, String code) {
        Map<String, Object> value = map("type", action, "device_code", code, "at", clock.millis());
        List<Map<String, Object>> history =
                new ArrayList<>(objects(plan.data.get("manual_history")));
        history.add(value);
        plan.data.put(
                "manual_history",
                history.size() > 256
                        ? new ArrayList<>(history.subList(history.size() - 256, history.size()))
                        : history);
        cooperation.persist(plan);
        audit.record(
                "system",
                null,
                action,
                "device",
                plan.gatewayId,
                null,
                null,
                map(
                        "deploymentId",
                        plan.id,
                        "type",
                        action,
                        "device_code",
                        code,
                        "at",
                        clock.millis()));
    }

    public void close(Plan plan, Map<String, Object> device, GatewayState state, String reason) {
        Map<String, Object> lease = lease(plan);
        if (!yes(lease, "active")) return;
        lease.put("active", false);
        Map<String, Object> sessions =
                plan.data.get("_manual_sessions") instanceof Map<?, ?> values
                        ? object(values)
                        : map();
        if (sessions.get(lease.get("sid")) instanceof Map<?, ?> session)
            object(session).put("closed", true);
        cooperation.persist(plan);
        String code = (String) lease.get("code");
        if (state.online(clock)
                && runtime.serverSession().equals(state.serverSession)
                && targets.interventionSupported(state)
                && "paused".equals(targets.groupReport(state).get("state")))
            stopPulses(plan, device, state, code);
        else
            for (Map<String, Object> row : inFlight(plan))
                if ("queued".equals(row.get("status"))
                        && object(row.get("payload")).get("_delivered_at") == null)
                    commands.receipt(row, "cancelled", reason);
        history(plan, reason, code);
    }

    public void tick(Plan plan, Map<String, Object> device, GatewayState state) {
        Map<String, Object> lease = lease(plan);
        if (!yes(lease, "active")) return;
        if (remaining(lease) <= 0
                || !plan.state.equals("paused")
                || !state.online(clock)
                || !runtime.serverSession().equals(state.serverSession)) {
            close(plan, device, state, "manual_timeout");
            return;
        }
        if (!inFlight(plan).isEmpty()) return;
        try {
            targets.requirePaused(device, state, plan.data);
        } catch (ApiException error) {
            return;
        }
        if (remaining(lease) >= .25) {
            Map<String, Object> row =
                    issueJog(
                            plan,
                            device,
                            state,
                            (String) lease.get("code"),
                            (String) lease.get("direction"),
                            200,
                            70,
                            remaining(lease));
            Map<String, Object> payload = object(row.get("payload"));
            payload.put("_manual_session", lease.get("sid"));
            commands.updatePayload(row, payload);
        }
    }

    public boolean manual(
            Plan plan,
            Map<String, Object> device,
            GatewayState state,
            String action,
            Map<String, Object> value) {
        String sessionId = Validation.text(value, "sessionId", 1, 128, false),
                code = Validation.code(value, "device_code");
        long sequence = Validation.integer(value, "seq", 1, FirmwareProtocol.UINT32);
        String sid = LegacyCryptography.sha256(sessionId);
        Map<String, Object> sessions =
                object(plan.data.computeIfAbsent("_manual_sessions", key -> map()));
        Map<String, Object>
                old = sessions.get(sid) instanceof Map<?, ?> previous ? object(previous) : null,
                lease = lease(plan);
        if (old != null && !code.equals(old.get("code")))
            throw error("manual_session_mismatch", "同一手动会话不能切换设备");
        if (old != null && (yes(old, "closed") || sequence <= number(old, "seq", 0))) return true;
        if (action.equals("stop")) {
            if (sessions.size() >= 512 && !sessions.containsKey(sid))
                throw error("too_many_control_sessions", "本任务手动会话过多，请重新规划");
            sessions.put(sid, map("seq", sequence, "closed", true, "code", code));
            cooperation.persist(plan);
            if (sid.equals(lease.get("sid"))) close(plan, device, state, "manual_stop");
            return !sid.equals(lease.get("sid"));
        }
        if (!Set.of("move", "renew").contains(action)) throw ApiException.invalid("未知手动操作");
        String direction =
                Validation.choice(
                        value, "dir", null, "fwd", "back", "left", "right", "forward", "backward");
        direction =
                switch (direction) {
                    case "fwd" -> "forward";
                    case "back" -> "backward";
                    default -> direction;
                };
        if (!plan.state.equals("paused")) throw error("deployment_not_paused", "请先暂停布设并等待设备确认");
        supported(state, true);
        state.requireOnline(runtime, clock);
        if (yes(lease, "active") && remaining(lease) <= 0) {
            close(plan, device, state, "manual_timeout");
            if (sid.equals(lease.get("sid"))) return true;
            lease = lease(plan);
        }
        if (yes(lease, "active") && !code.equals(lease.get("code")))
            throw error("manual_busy", "另一台设备正在人工调整，请先结束该会话");
        if (yes(lease, "active") && !sid.equals(lease.get("sid"))) {
            close(plan, device, state, "manual_stop");
            lease = lease(plan);
        }
        if (!yes(lease, "active") && inFlight(plan).isEmpty())
            targets.requirePaused(device, state, plan.data);
        if (!sessions.containsKey(sid) && sessions.size() >= 512)
            throw error("too_many_control_sessions", "本任务手动会话过多，请重新规划");
        if (plan.nodes().stream().noneMatch(node -> code.equals(node.get("target_device_code"))))
            throw error("intervention_task_mismatch", "手动目标不是任务成员");
        boolean first = !yes(lease, "active") || !sid.equals(lease.get("sid"));
        sessions.put(sid, map("seq", sequence, "closed", false, "code", code));
        plan.data.put(
                "_manual",
                map(
                        "sid",
                        sid,
                        "code",
                        code,
                        "direction",
                        direction,
                        "active",
                        true,
                        "deadline",
                        clock.millis() / 1000.0 + .8,
                        "monotonic",
                        System.nanoTime() / 1e9 + .8,
                        "server",
                        runtime.serverSession()));
        cooperation.persist(plan);
        if (first) history(plan, "manual_move", code);
        tick(plan, device, state);
        return false;
    }

    public Map<String, Object> control(
            Plan plan,
            Map<String, Object> device,
            GatewayState state,
            String action,
            boolean positionConfirmed) {
        supported(state, false);
        state.requireOnline(runtime, clock);
        if (!Set.of("pause", "resume").contains(action))
            throw error("distance_control_not_supported", "距离协同仅支持整组暂停、恢复和中止");
        if (action.equals("pause") && Set.of("paused", "pause_pending").contains(plan.state)) {
            close(plan, device, state, "manual_stop");
            return cooperation.snapshot(plan);
        }
        boolean suspended = yes(plan.data, "startup_suspended");
        if (!(action.equals("pause") ? Set.of("running", "arming", "preparing") : Set.of("paused"))
                        .contains(plan.state)
                && !(action.equals("resume") && suspended))
            throw error("task_control_not_allowed", "请等待当前整组操作确认");
        Map<String, Object> parent = commands.get(plan.data.get("group_command_id"));
        if (action.equals("pause")
                && (plan.state.equals("preparing")
                        || parent != null
                                && "queued".equals(parent.get("status"))
                                && object(parent.get("payload")).get("_delivered_at") == null)) {
            plan.data.put("startup_suspended", true);
            if (parent != null) {
                Map<String, Object> payload = object(parent.get("payload"));
                payload.put("_suspended", true);
                commands.updatePayload(parent, payload);
            }
            cooperation.persist(plan);
            return cooperation.snapshot(plan);
        }
        if (action.equals("resume") && suspended) {
            plan.data.remove("startup_suspended");
            if (parent != null) {
                Map<String, Object> payload = object(parent.get("payload"));
                payload.remove("_suspended");
                commands.updatePayload(parent, payload);
                db.execute(
                        "UPDATE gateway_commands SET expires_at=? WHERE id=?",
                        Database.timestamp(clock.instant().plusSeconds(6)),
                        parent.get("id"));
            }
            cooperation.persist(plan);
            return cooperation.snapshot(plan);
        }
        if (action.equals("resume") && (remaining(lease(plan)) > 0 || !inFlight(plan).isEmpty()))
            throw error("stop_jog_before_resume", "请停止人工会话并等待点动回执后恢复");
        Map<String, Object> payload =
                map(
                        "task_id",
                        plan.data.get("group_command_id"),
                        "target_device_code",
                        device.get("device_code"));
        if (action.equals("resume")) payload.put("position_confirmed", positionConfirmed);
        Map<String, Object> row = commands.create(device, state, plan.userId, action, payload);
        plan.data.putAll(
                map(
                        "group_control_id",
                        row.get("id"),
                        "group_control_action",
                        action,
                        "group_control_acked",
                        false,
                        "intervention_error",
                        ""));
        if (action.equals("pause")) plan.data.put("manual_used", false);
        appendCommand(plan.nodes().getFirst(), row.get("id"));
        plan.state = action + "_pending";
        cooperation.persist(plan);
        return cooperation.snapshot(plan);
    }

    boolean consume(Plan plan, Map<String, Object> event, boolean valid) {
        if (!valid || !Set.of("pause", "resume", "jog").contains(string(event, "action", "")))
            return false;
        Map<String, Object> row = commands.get(event.get("command_id")),
                payload = object(row.get("payload"));
        if (!Objects.equals(payload.get("task_id"), plan.data.get("group_command_id")))
            return false;
        String status = (String) event.get("status");
        if (FirmwareProtocol.TERMINAL.contains(string(row, "status", ""))
                && !status.equals(row.get("status"))) return true;
        if (Objects.equals(event.get("command_id"), plan.data.get("group_control_id"))) {
            if (status.equals("completed")) plan.data.put("group_control_acked", true);
            else if (Set.of("rejected", "stopped").contains(status))
                plan.data.put("intervention_error", string(event, "reason", status));
        }
        if ("jog".equals(event.get("action")) && Set.of("rejected", "stopped").contains(status)) {
            plan.data.put("intervention_error", string(event, "reason", status));
            Map<String, Object> lease = lease(plan);
            lease.put("active", false);
            if (plan.data.get("_manual_sessions") instanceof Map<?, ?> sessions
                    && sessions.get(lease.get("sid")) instanceof Map<?, ?> session)
                object(session).put("closed", true);
        }
        if ("jog".equals(event.get("action"))
                && status.equals("completed")
                && "stop".equals(payload.get("direction"))
                && payload.get("_stops") instanceof List<?> stopped)
            stopped.forEach(id -> commands.receipt(commands.get(id), "stopped", "jog_stopped"));
        return true;
    }
}
