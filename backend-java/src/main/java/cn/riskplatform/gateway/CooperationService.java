package cn.riskplatform.gateway;

import static cn.riskplatform.common.Json.*;

import cn.riskplatform.audit.AuditLog;
import cn.riskplatform.common.*;
import cn.riskplatform.config.RuntimeIdentity;
import cn.riskplatform.persistence.Database;
import cn.riskplatform.security.*;

import java.nio.charset.StandardCharsets;
import java.time.*;
import java.util.*;

/** Receipt-driven lifecycle. Callers must hold the gateway device row lock. */
public final class CooperationService {
    public static final Set<String> DONE = Set.of("completed", "aborted", "cancelled");

    public static final class Plan {
        public final String id;
        public final long userId, gatewayId;
        public String state;
        public Map<String, Object> data;
        private String persistedState;
        private Map<String, Object> persistedData;

        Plan(Map<String, Object> row) {
            id = (String) row.get("id");
            userId = number(row, "user_id", 0);
            gatewayId = number(row, "gateway_id", 0);
            state = (String) row.get("state");
            data = copy(object(row.get("data")));
            persistedState = state;
            persistedData = copy(data);
        }

        public boolean distance() {
            return "distance".equals(data.get("executionMode"));
        }

        public List<Map<String, Object>> nodes() {
            return objects(data.get("nodes"));
        }

        public Map<String, Object> current() {
            return nodes().get(Math.min((int) number(data, "index", 0), nodes().size() - 1));
        }
    }

    private final Database db;
    private final TargetProtocol targets;
    private final CommandQueue commands;
    private final RuntimeIdentity runtime;
    private final Clock clock;
    private final AuditLog audit;
    private final DistanceCoordinator distance;
    private final InterventionService intervention;

    public CooperationService(
            Database db,
            TargetProtocol targets,
            CommandQueue commands,
            RuntimeIdentity runtime,
            Clock clock,
            AuditLog audit) {
        this.db = db;
        this.targets = targets;
        this.commands = commands;
        this.runtime = runtime;
        this.clock = clock;
        this.audit = audit;
        intervention = new InterventionService(db, targets, commands, this, runtime, clock, audit);
        distance = new DistanceCoordinator(db, targets, commands, this, intervention, clock);
    }

    public InterventionService intervention() {
        return intervention;
    }

    public Plan active(long id) {
        return plan(
                db.one(
                        "SELECT * FROM cooperation_plans WHERE gateway_id=? AND state NOT IN"
                            + " ('completed','aborted','cancelled') ORDER BY created_at DESC LIMIT"
                            + " 1",
                        id));
    }

    public Plan latest(long id) {
        return plan(
                db.one(
                        "SELECT * FROM cooperation_plans WHERE gateway_id=? ORDER BY created_at"
                                + " DESC LIMIT 1",
                        id));
    }

    public Plan get(String id) {
        return plan(db.one("SELECT * FROM cooperation_plans WHERE id=?", id));
    }

    private Plan plan(Map<String, Object> row) {
        return row == null ? null : new Plan(row);
    }

    public void persist(Plan plan) {
        if (plan.state.equals(plan.persistedState) && copy(plan.data).equals(plan.persistedData))
            return;
        plan.data.put("revision", number(plan.data, "revision", 0) + 1);
        plan.data.put("updatedAt", clock.millis());
        db.execute(
                "UPDATE cooperation_plans SET state=?,data=?::jsonb,updated_at=clock_timestamp()"
                        + " WHERE id=?",
                plan.state,
                write(plan.data),
                plan.id);
        plan.persistedState = plan.state;
        plan.persistedData = copy(plan.data);
    }

    public void stopPlan(long gatewayId, String reason) {
        Plan plan = active(gatewayId);
        if (plan == null) return;
        plan.state = "aborted";
        plan.data.putAll(map("state", "aborted", "reason", reason));
        closePermissions(plan);
        persist(plan);
    }

    static void closePermissions(Plan plan) {
        if (plan.data.get("_manual") instanceof Map<?, ?> lease) object(lease).put("active", false);
        if (plan.data.get("_manual_sessions") instanceof Map<?, ?> sessions)
            sessions.values().forEach(value -> object(value).put("closed", true));
    }

    public Map<String, Object> cancel(
            Plan plan, Map<String, Object> device, GatewayState state, String reason) {
        commands.cancel(state.deviceId, "cooperation_stopped", true);
        commands.cancelFuture(state.deviceId, false);
        state.hold = null;
        plan.state = "aborted";
        plan.data.putAll(map("state", "aborted", "reason", reason, "cancelledAt", clock.millis()));
        if (plan.distance()) plan.data.put("distance_state", "aborted");
        closePermissions(plan);
        String master = (String) device.get("device_code"),
                target =
                        plan.distance()
                                ? master
                                : (String) plan.current().get("target_device_code");
        List<Map<String, Object>> unavailable = new ArrayList<>();
        Map<String, Object> delivery =
                map(
                        "status",
                        "unavailable",
                        "command_id",
                        null,
                        "target_device_code",
                        target,
                        "unavailable_targets",
                        unavailable);
        try {
            state.requireOnline(runtime, clock);
        } catch (ApiException error) {
            unavailable.add(map("device_code", target, "reason", error.code()));
        }
        if (unavailable.isEmpty())
            for (String candidate : new LinkedHashSet<>(List.of(target, master))) {
                try {
                    Map<String, Object> row =
                            commands.create(
                                    device,
                                    state,
                                    plan.userId,
                                    "disarm",
                                    map(
                                            "pwm",
                                            70,
                                            "duration_ms",
                                            500,
                                            "target_device_code",
                                            candidate));
                    delivery.putAll(
                            map(
                                    "status",
                                    unavailable.isEmpty() ? "queued" : "partial",
                                    "command_id",
                                    row.get("id"),
                                    "target_device_code",
                                    candidate));
                    break;
                } catch (ApiException error) {
                    unavailable.add(map("device_code", candidate, "reason", error.code()));
                }
            }
        plan.data.put("stop_request", delivery);
        persist(plan);
        audit.record(
                "system",
                null,
                "cooperation_cancelled",
                "device",
                state.deviceId,
                null,
                null,
                map("deployment_id", plan.id, "reason", reason, "stop_request", delivery));
        return snapshot(plan);
    }

    public Plan create(
            Principal user,
            Map<String, Object> device,
            GatewayState state,
            String requestId,
            List<Map<String, Object>> nodes,
            String phase,
            Map<String, Object> metadata,
            boolean autoPrepare,
            String mode,
            Long launch) {
        Map<String, Object> identityMetadata = copy(metadata);
        if (identityMetadata.get("turns") == null
                || identityMetadata.get("turns") instanceof List<?> list && list.isEmpty())
            identityMetadata.remove("turns");
        if (identityMetadata.get("turn") == null) identityMetadata.remove("turn");
        Map<String, Object> identity =
                map("nodes", nodes, "phase", phase, "metadata", identityMetadata);
        if (autoPrepare) identity.put("auto_prepare", true);
        if (!mode.equals("sequential"))
            identity.putAll(map("execution_mode", mode, "launch_distance_cm", launch));
        String fingerprint =
                LegacyCryptography.sha256(
                        compactAscii(identity).getBytes(StandardCharsets.US_ASCII));
        Map<String, Object> previous =
                db.one(
                        "SELECT * FROM cooperation_plans WHERE user_id=? AND request_id=?",
                        user.id(),
                        requestId);
        if (previous != null) {
            if (!fingerprint.equals(previous.get("fingerprint")))
                throw error("idempotency_conflict", "同一请求编号的内容不一致");
            return new Plan(previous);
        }
        state.requireOnline(runtime, clock);
        if (yes(state.status, "_cloud_app_estop_locked"))
            throw error("estop_locked", "急停锁定中，请先明确启用主桶解锁");
        if (!targets.capable(device, state) || !yes(state.status, "event_replay_capable"))
            throw error("cooperation_not_supported", "需使用支持协同及事件补传的新固件主锥桶");
        if (targets.distanceActive(state))
            throw error("distance_cooperation_in_progress", "设备尚未确认整组距离协同停止");
        if (mode.equals("distance"))
            targets.validateDistance(device, state, nodes, launch == null ? 0 : launch);
        else if (!mode.equals("sequential")) throw ApiException.invalid("未知协同执行模式");
        if (active(state.deviceId) != null)
            throw error("active_deployment_exists", "该主锥桶已有未结束的布设任务");
        if (state.hold != null
                || commands.active(state.deviceId).stream()
                        .anyMatch(
                                row ->
                                        "queued".equals(row.get("status"))
                                                && !"light_test".equals(row.get("action"))
                                                && instant(row.get("expires_at"))
                                                        .isAfter(clock.instant())))
            throw error("device_occupied", "已有控制指令待确认");
        Set<String> codes = new LinkedHashSet<>();
        for (Map<String, Object> node : nodes) {
            String code = Validation.code(node, "target_device_code");
            codes.add(code);
            FirmwareProtocol.steps(node.get("steps"));
            if (node.containsKey("pwm")) Validation.integer(node, "pwm", 45, 140);
            if (node.containsKey("planned_spacing_cm"))
                Validation.integer(node, "planned_spacing_cm", 0, 500);
            Map<String, Object> raw = targets.status(device, state, code, true);
            requireParked(raw);
            if (!(raw.get("armed") instanceof Boolean) || yes(raw, "armed") && !autoPrepare)
                throw error("device_occupied", "创建接力需要目标停车禁用");
        }
        if (codes.size() != nodes.size() || nodes.isEmpty() || nodes.size() > 2)
            throw ApiException.invalid("最多支持两台不同设备");
        // Every competing gateway locks its reported members in numeric order.
        List<Long> ids = new ArrayList<>();
        for (String code : codes)
            ids.add(number(db.one("SELECT id FROM devices WHERE device_code=?", code), "id", 0));
        ids.sort(Long::compare);
        for (long id : ids) db.one("SELECT id FROM devices WHERE id=? FOR UPDATE", id);
        for (Map<String, Object> other :
                db.rows(
                        "SELECT data FROM cooperation_plans WHERE state NOT IN"
                                + " ('completed','aborted','cancelled')"))
            if (objects(object(other.get("data")).get("nodes")).stream()
                    .anyMatch(node -> codes.contains(node.get("target_device_code"))))
                throw error("device_occupied", "设备已被其他布设任务占用");
        for (long id : ids)
            if (db.count(
                            "SELECT count(*) FROM cone_operation_devices WHERE device_id=? AND"
                                + " operation_status IN"
                                + " ('created','grouping','ready','active','returning','paused')",
                            id)
                    > 0) throw error("device_occupied", "设备已被既有锥桶作业占用");
        List<Map<String, Object>> storedNodes = new ArrayList<>();
        for (Map<String, Object> node : nodes) {
            Map<String, Object> stored = copy(node),
                    raw =
                            targets.status(
                                    device, state, (String) node.get("target_device_code"), false);
            stored.putAll(
                    map(
                            "result",
                            null,
                            "verify",
                            map("state", "not_done"),
                            "boot_id",
                            raw.getOrDefault("boot_id", state.bootId)));
            storedNodes.add(stored);
        }
        Map<String, Object> data =
                map(
                        "task_phase",
                        phase,
                        "index",
                        0,
                        "reason",
                        "",
                        "revision",
                        1,
                        "gateway_boot",
                        state.bootId,
                        "server_session",
                        runtime.serverSession(),
                        "createdAt",
                        clock.millis(),
                        "updatedAt",
                        clock.millis(),
                        "startedAt",
                        null,
                        "completedAt",
                        null,
                        "executionMode",
                        mode,
                        "launch_distance_cm",
                        launch,
                        "metadata",
                        metadata,
                        "auto_prepare",
                        autoPrepare,
                        "nodes",
                        storedNodes,
                        "actions",
                        map());
        return new Plan(
                db.one(
                        "INSERT INTO"
                            + " cooperation_plans(id,user_id,gateway_id,request_id,fingerprint,state,data)"
                            + " VALUES (?,?,?,?,?,'ready',?::jsonb) RETURNING *",
                        "dep-" + LegacyCryptography.identifier(),
                        user.id(),
                        state.deviceId,
                        requestId,
                        fingerprint,
                        write(data)));
    }

    static ApiException error(String code, String message) {
        return new ApiException(409, code, message);
    }

    static void requireParked(Map<String, Object> raw) {
        if (!Boolean.FALSE.equals(raw.get("moving"))
                || yes(raw, "quarantined")
                || yes(raw, "snapshot_busy")
                || Arrays.asList(null, "unknown", "deploying", "paused")
                        .contains(raw.get("deployment_state")))
            throw error("device_occupied", "目标仍在运动、执行路线或未准备就绪");
    }

    public Map<String, Object> issue(
            Plan plan,
            Map<String, Object> device,
            GatewayState state,
            Map<String, Object> node,
            String action) {
        Map<String, Object> values =
                map(
                        "pwm",
                        node.getOrDefault("pwm", 70),
                        "duration_ms",
                        500,
                        "target_device_code",
                        node.get("target_device_code"));
        if (action.equals("deploy"))
            values.putAll(
                    map(
                            "steps",
                            node.get("steps"),
                            "task_phase",
                            plan.data.get("task_phase"),
                            "planned_spacing_cm",
                            node.getOrDefault("planned_spacing_cm", 0)));
        else if (FirmwareProtocol.TASK.contains(action)) values.put("task_id", node.get("task_id"));
        Map<String, Object> row = commands.create(device, state, plan.userId, action, values);
        appendCommand(node, row.get("id"));
        return row;
    }

    static void appendCommand(Map<String, Object> node, Object id) {
        List<Object> ids =
                node.get("command_ids") instanceof List<?> values
                        ? new ArrayList<>(values)
                        : new ArrayList<>();
        ids.add(id);
        node.put("command_ids", ids);
    }

    private void begin(
            Plan plan,
            Map<String, Object> device,
            GatewayState state,
            Map<String, Object> node,
            Map<String, Object> raw) {
        requireParked(raw);
        if (yes(raw, "armed") && yes(plan.data, "auto_prepare")) {
            node.put("prepare_id", issue(plan, device, state, node, "disarm").get("id"));
            plan.state = "preparing";
        } else if (Boolean.FALSE.equals(raw.get("armed"))) {
            node.put("arm_id", issue(plan, device, state, node, "arm").get("id"));
            plan.state = "arming";
        } else throw error("device_occupied", "启动前目标须停车禁用");
    }

    public void start(Plan plan, Map<String, Object> device, GatewayState state) {
        if (!plan.state.equals("ready")) throw error("deployment_not_ready", "仅待启动布设可以启动");
        state.requireOnline(runtime, clock);
        if (yes(state.status, "_cloud_app_estop_locked")) throw error("estop_locked", "请先明确启用主桶解锁");
        if (!epochs(plan, state)) throw error("deployment_session_changed", "设备或服务器会话已变化，请重新创建计划");
        plan.data.putAll(map("startedAt", clock.millis(), "reason", ""));
        if (plan.distance()) distance.prepareOrDispatch(plan, device, state);
        else
            begin(
                    plan,
                    device,
                    state,
                    plan.nodes().getFirst(),
                    targets.status(
                            device,
                            state,
                            (String) plan.nodes().getFirst().get("target_device_code"),
                            true));
        persist(plan);
    }

    public void pauseStartup(Plan plan, Map<String, Object> device, GatewayState state) {
        state.requireOnline(runtime, clock);
        plan.data.put("startup_suspended", true);
        commands.cancel(state.deviceId, "startup_pause", true);
        plan.data.put(
                "startup_stop_id", issue(plan, device, state, plan.current(), "disarm").get("id"));
        persist(plan);
    }

    public void resumeStartup(Plan plan, Map<String, Object> device, GatewayState state) {
        state.requireOnline(runtime, clock);
        Map<String, Object> node = plan.current(),
                raw = targets.status(device, state, (String) node.get("target_device_code"), true),
                row = commands.get(plan.data.get("startup_stop_id"));
        if (row == null
                || !"completed".equals(row.get("status"))
                || !Boolean.FALSE.equals(raw.get("armed"))
                || !Boolean.FALSE.equals(raw.get("moving")))
            throw error("stop_confirmation_pending", "请等待启动准备已停止的设备回执");
        plan.data.remove("startup_suspended");
        node.put("arm_acked", false);
        begin(plan, device, state, node, raw);
        persist(plan);
    }

    boolean epochs(Plan plan, GatewayState state) {
        return Objects.equals(plan.data.get("gateway_boot"), state.bootId)
                && Objects.equals(plan.data.get("server_session"), runtime.serverSession());
    }

    public void advance(Map<String, Object> device, GatewayState state) {
        Plan plan = active(state.deviceId);
        if (plan == null || plan.state.equals("ready")) return;
        if (!epochs(plan, state)) {
            stopPlan(state.deviceId, "gateway_or_server_restarted");
            return;
        }
        if (plan.distance()) {
            distance.advance(plan, device, state);
            return;
        }
        if (yes(plan.data, "startup_suspended")
                || number(plan.data, "index", 0) >= plan.nodes().size()) return;
        Map<String, Object> node = plan.current(), raw;
        try {
            raw = targets.status(device, state, (String) node.get("target_device_code"), true);
        } catch (ApiException error) {
            plan.state = "blocked";
            plan.data.put("reason", "target_offline");
            persist(plan);
            return;
        }
        if (!Objects.equals(node.get("boot_id"), raw.getOrDefault("boot_id", state.bootId))) {
            stopPlan(state.deviceId, "target_restarted");
            return;
        }
        for (String key : List.of("prepare_id", "arm_id", "control_id", "task_id")) {
            Map<String, Object> row = commands.get(node.get(key));
            if (row != null
                    && Set.of("expired", "rejected", "cancelled").contains(commands.effective(row))
                    && !Set.of("blocked", "paused").contains(plan.state)) {
                if (key.equals("task_id")
                        && (yes(node, "retried") || "skip".equals(node.get("control_action"))))
                    continue;
                plan.state = "blocked";
                plan.data.put("reason", "command_" + commands.effective(row));
            }
        }
        if (plan.state.equals("preparing")
                && yes(node, "prepare_acked")
                && parked(raw)
                && Boolean.FALSE.equals(raw.get("armed"))) {
            node.put("arm_id", issue(plan, device, state, node, "arm").get("id"));
            plan.state = "arming";
        } else if (plan.state.equals("arming")
                && yes(node, "arm_acked")
                && parked(raw)
                && yes(raw, "armed")) {
            Map<String, Object> row = issue(plan, device, state, node, "deploy");
            node.putAll(
                    map(
                            "task_id",
                            row.get("id"),
                            "task_revision",
                            object(row.get("payload")).get("task_revision"),
                            "result",
                            "running"));
            plan.state = "running";
        } else if (Set.of("pause_pending", "resume_pending", "retry_pending", "skip_pending")
                        .contains(plan.state)
                && yes(node, "control_acked")
                && matching(node, raw)) {
            String action = (String) node.get("control_action"),
                    phase = string(raw, "deployment_state", "");
            if (action.equals("pause") && phase.equals("paused") && parked(raw))
                plan.state = "paused";
            else if (Set.of("resume", "retry").contains(action)
                    && Set.of("deploying", "deployed").contains(phase)) plan.state = "running";
            else if (action.equals("skip")
                    && phase.equals("skipped")
                    && parked(raw)
                    && Boolean.FALSE.equals(raw.get("armed"))
                    && yes(raw, "quarantined")) {
                node.putAll(
                        map(
                                "result",
                                "skipped_manual",
                                "skip",
                                plan.data.getOrDefault("skipEvidence", map()),
                                "motion_complete",
                                false));
                next(plan);
            }
        }
        if (plan.state.equals("running")
                && yes(node, "motion_complete")
                && matching(node, raw)
                && "deployed".equals(raw.get("deployment_state"))
                && parked(raw)
                && Boolean.FALSE.equals(raw.get("armed"))) {
            node.put("result", "arrived");
            next(plan);
        }
        if (plan.state.equals("next")) {
            if (number(plan.data, "index", 0) == plan.nodes().size()) plan.state = "pending_verify";
            else
                try {
                    Map<String, Object> following = plan.current(),
                            followingRaw =
                                    targets.status(
                                            device,
                                            state,
                                            (String) following.get("target_device_code"),
                                            true);
                    if (!Objects.equals(
                            following.get("boot_id"),
                            followingRaw.getOrDefault("boot_id", state.bootId)))
                        throw error("target_not_ready", "目标会话已变化");
                    begin(plan, device, state, following, followingRaw);
                } catch (ApiException error) {
                    plan.state = "blocked";
                    plan.data.put("reason", "next_target_not_ready");
                }
        }
        List<Map<String, Object>> observations =
                plan.nodes().stream().map(value -> value == node ? raw : map()).toList();
        DeploymentRoutes.observe(plan.data, observations, clock.millis());
        persist(plan);
    }

    static boolean parked(Map<String, Object> raw) {
        return Boolean.FALSE.equals(raw.get("moving"));
    }

    static boolean matching(Map<String, Object> node, Map<String, Object> raw) {
        return Objects.equals(node.get("task_id"), raw.get("deployment_id"))
                && number(node, "task_revision", -1) == number(raw, "task_revision", -2);
    }

    private void next(Plan plan) {
        plan.data.put("index", number(plan.data, "index", 0) + 1);
        plan.state = "next";
    }

    public long events(
            Map<String, Object> device,
            GatewayState state,
            List<Map<String, Object>> batch,
            long base) {
        Map<String, Object> window =
                state.status.get("_cloud_events") instanceof Map<?, ?> old ? object(old) : map();
        long ack = state.bootId.equals(window.get("boot")) ? number(window, "ack", base) : base;
        Plan plan = active(state.deviceId);
        List<Map<String, Object>> ordered = new ArrayList<>(batch);
        ordered.sort(Comparator.comparingLong(event -> number(event, "event_seq", 0)));
        for (Map<String, Object> event : ordered) {
            long seq = number(event, "event_seq", 0);
            if (seq <= ack) continue;
            if (seq != ack + 1) break;
            Map<String, Object> row = commands.get(event.get("command_id")),
                    payload = row == null ? map() : object(row.get("payload"));
            boolean valid =
                    row != null
                            && number(row, "device_id", 0) == state.deviceId
                            && state.bootId.equals(row.get("boot_id"))
                            && Objects.equals(row.get("action"), event.get("action"))
                            && Objects.equals(
                                    payload.getOrDefault(
                                            "target_device_code", device.get("device_code")),
                                    event.get("target_device_code"))
                            && number(payload, "task_revision", 0)
                                    == number(event, "task_revision", -1);
            Map<String, Object> node =
                    plan != null && number(plan.data, "index", 0) < plan.nodes().size()
                            ? plan.current()
                            : null;
            boolean routeEvent =
                    plan != null
                            && !plan.distance()
                            && node != null
                            && Objects.equals(node.get("task_id"), event.get("command_id"))
                            && "deploy".equals(event.get("action"))
                            && Objects.equals(
                                    node.get("target_device_code"), event.get("target_device_code"))
                            && number(node, "task_revision", -1)
                                    == number(event, "task_revision", -2);
            if (valid) {
                commands.receipt(row, (String) event.get("status"), string(event, "reason", ""));
                unlock(device, state, row);
            }
            if (plan != null && plan.distance())
                routeEvent = distance.consume(plan, device, state, event, valid);
            if (plan != null && !plan.distance() && node != null && (valid || routeEvent)) {
                String status = (String) event.get("status");
                for (String prefix : List.of("prepare", "arm", "control"))
                    if (Objects.equals(node.get(prefix + "_id"), event.get("command_id"))) {
                        if (status.equals("completed")) node.put(prefix + "_acked", true);
                        else if (!prefix.equals("arm")
                                && Set.of("rejected", "stopped").contains(status)) {
                            plan.state = "blocked";
                            plan.data.put("reason", string(event, "reason", status));
                        }
                    }
                if (routeEvent) {
                    if (status.equals("completed")) node.put("motion_complete", true);
                    else if (Set.of("rejected", "stopped").contains(status)) {
                        plan.state = "blocked";
                        plan.data.put("reason", string(event, "reason", status));
                    }
                }
            }
            audit.record(
                    "device",
                    state.deviceId,
                    valid || routeEvent ? "device_replay_event" : "device_event_ignored",
                    "device",
                    state.deviceId,
                    null,
                    null,
                    select(
                            event,
                            "event_seq",
                            "command_id",
                            "target_device_code",
                            "task_revision"));
            ack = seq;
        }
        state.status.put("_cloud_events", map("boot", state.bootId, "ack", ack));
        if (plan != null) persist(plan);
        return ack;
    }

    public static void unlock(
            Map<String, Object> device, GatewayState state, Map<String, Object> row) {
        if ("arm".equals(row.get("action"))
                && Objects.equals(row.get("id"), state.status.get("_cloud_app_unlock_command"))
                && Set.of("accepted", "completed").contains(string(row, "status", ""))
                && yes(state.status, "armed")
                && !"local_locked".equals(state.status.get("device_state"))
                && Objects.equals(
                        object(row.get("payload"))
                                .getOrDefault("target_device_code", device.get("device_code")),
                        device.get("device_code")))
            state.status.putAll(
                    map("_cloud_app_estop_locked", false, "_cloud_app_unlock_command", null));
    }

    public Map<String, Object> control(
            Plan plan,
            Map<String, Object> device,
            GatewayState state,
            String action,
            boolean confirmed,
            boolean acceptSkipped,
            boolean positionConfirmed) {
        if (action.equals("stop") && !DONE.contains(plan.state))
            return cancel(plan, device, state, "operator_stopped");
        if (plan.distance() && !Set.of("stop", "verify").contains(action))
            return intervention.control(plan, device, state, action, positionConfirmed);
        if (action.equals("verify")) {
            if (!plan.state.equals("pending_verify")
                    || !confirmed
                    || !acceptSkipped
                            && plan.nodes().stream()
                                    .anyMatch(node -> "skipped_manual".equals(node.get("result"))))
                throw error("verification_required", "动作完成后须人工核验，并明确接受跳过结果");
            for (Map<String, Object> node : plan.nodes())
                node.put("verify", map("state", "pass", "verifiedAt", clock.millis()));
            plan.state = "completed";
            plan.data.put("completedAt", clock.millis());
        } else {
            Map<String, Set<String>> allowed =
                    Map.of(
                            "pause",
                            Set.of("running"),
                            "resume",
                            Set.of("paused"),
                            "retry",
                            Set.of("blocked"),
                            "skip",
                            Set.of("blocked"));
            if (!allowed.getOrDefault(action, Set.of()).contains(plan.state))
                throw error("task_control_not_allowed", "请等待当前操作确认后再控制");
            state.requireOnline(runtime, clock);
            Map<String, Object> node = plan.current();
            if (node.get("task_id") == null) throw error("task_not_started", "目标尚无可控制的路线，请中止并重新规划");
            if (action.equals("skip")
                    && Objects.equals(node.get("target_device_code"), device.get("device_code")))
                throw error("skip_not_allowed", "仅允许跳过异常阻断的从锥桶");
            for (Map<String, Object> pending : commands.active(state.deviceId))
                if ("queued".equals(pending.get("status"))
                        && !"light_test".equals(pending.get("action")))
                    commands.receipt(pending, "cancelled", "task_control_superseded");
            Map<String, Object> row = issue(plan, device, state, node, action);
            node.putAll(
                    map(
                            "control_id",
                            row.get("id"),
                            "control_action",
                            action,
                            "control_acked",
                            false,
                            "motion_complete",
                            false,
                            "task_revision",
                            object(row.get("payload")).get("task_revision")));
            if (action.equals("retry")) node.put("retried", true);
            plan.state = action + "_pending";
        }
        persist(plan);
        return snapshot(plan);
    }

    public Map<String, Object> snapshot(Plan plan) {
        if (plan == null)
            return map(
                    "state", "idle", "nodes", List.of(), "index", 0, "task_id", null, "reason", "");
        Map<String, Object> result = copy(plan.data);
        Set.of(
                        "server_session",
                        "gateway_boot",
                        "actions",
                        "_manual",
                        "_manual_sessions",
                        "pause_status")
                .forEach(result::remove);
        String phase = (String) plan.data.get("task_phase");
        String visible =
                switch (plan.state) {
                    case "pending_verify" -> "awaiting_" + phase + "_verification";
                    case "completed" -> phase + "_verified";
                    default -> plan.state;
                };
        result.putAll(
                map(
                        "deploymentId",
                        plan.id,
                        "state",
                        visible,
                        "task_id",
                        number(plan.data, "index", 0) < plan.nodes().size()
                                ? plan.current().get("task_id")
                                : null));
        return result;
    }
}
