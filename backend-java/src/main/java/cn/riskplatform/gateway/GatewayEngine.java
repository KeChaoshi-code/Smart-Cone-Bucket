package cn.riskplatform.gateway;

import static cn.riskplatform.common.Json.*;
import static cn.riskplatform.gateway.CooperationService.error;

import cn.riskplatform.audit.AuditLog;
import cn.riskplatform.common.*;
import cn.riskplatform.config.RuntimeIdentity;
import cn.riskplatform.domain.*;
import cn.riskplatform.media.FrameStore;
import cn.riskplatform.media.UdpVideoReceiver;
import cn.riskplatform.media.VideoTelemetry;
import cn.riskplatform.persistence.Database;
import cn.riskplatform.realtime.DomainEvents;
import cn.riskplatform.security.*;

import java.time.*;
import java.util.*;

/** One transaction per exchange/control request, serialized on the registered device. */
public final class GatewayEngine {
    public record Identity(Map<String, Object> device, GatewayState state, boolean ready) {}

    private final Database db;
    private final DeviceRepository devices;
    private final GatewayStore store;
    private final TargetProtocol targets;
    private final CommandQueue commands;
    private final CooperationService cooperation;
    private final RuntimeIdentity runtime;
    private final LegacyCryptography crypto;
    private final Clock clock;
    private final AuditLog audit;
    private final DomainEvents events;
    private final PositionStore positions;
    private final AlarmService alarms;
    private final FrameStore frames;
    private final UdpVideoReceiver udpVideo;
    private final VideoTelemetry telemetry;

    public GatewayEngine(
            Database db,
            DeviceRepository devices,
            GatewayStore store,
            TargetProtocol targets,
            CommandQueue commands,
            CooperationService cooperation,
            RuntimeIdentity runtime,
            LegacyCryptography crypto,
            Clock clock,
            AuditLog audit,
            DomainEvents events,
            PositionStore positions,
            AlarmService alarms,
            FrameStore frames,
            UdpVideoReceiver udpVideo,
            VideoTelemetry telemetry) {
        this.db = db;
        this.devices = devices;
        this.store = store;
        this.targets = targets;
        this.commands = commands;
        this.cooperation = cooperation;
        this.runtime = runtime;
        this.crypto = crypto;
        this.clock = clock;
        this.audit = audit;
        this.events = events;
        this.positions = positions;
        this.alarms = alarms;
        this.frames = frames;
        this.udpVideo = udpVideo;
        this.telemetry = telemetry;
    }

    public Map<String, Object> owned(Principal user, String code, boolean global, boolean lock) {
        if (lock && !global) db.one("SELECT id FROM users WHERE id=? FOR UPDATE", user.id());
        Map<String, Object> device = devices.byCode(code, lock);
        if (!yes(device, "enabled")) throw new ApiException(403, "device_disabled", "设备已禁用");
        if (!global
                && db.count(
                                "SELECT count(*) FROM device_bindings WHERE user_id=? AND"
                                        + " device_id=? AND binding_status='active'",
                                user.id(),
                                device.get("id"))
                        == 0) throw new ApiException(403, "device_not_bound", "设备未绑定当前用户");
        return device;
    }

    public Identity prepareIdentity(Map<String, Object> packet, boolean exchange) {
        String code = Validation.identity(packet, "CONE-M-001");
        Map<String, Object> device = devices.byCode(code, true);
        if (!yes(device, "enabled")) throw new ApiException(403, "device_disabled", "设备已禁用");
        if (!Objects.equals(
                        device.get("device_type"),
                        packet.getOrDefault("device_type", "master_cone"))
                || "slave_cone".equals(device.get("device_type")))
            throw ApiException.invalid("设备类型与登记信息不一致，或缺少从车直连接入协议");
        GatewayState state = store.get(number(device, "id", 0));
        String boot = (String) packet.get("boot_id");
        boolean serverChanged = !runtime.serverSession().equals(state.serverSession),
                bootChanged = !Objects.equals(state.bootId, boot);
        if (!exchange && (serverChanged || bootChanged || state.lastSeen == null))
            throw new ApiException(400, "exchange_required", "请先完成状态交换");
        if (state.retiredBoots.contains(boot))
            throw new ApiException(400, "retired_boot", "旧启动会话已失效");
        if (exchange && (serverChanged || bootChanged)) {
            cooperation.stopPlan(state.deviceId, "device_or_server_restarted");
            if (bootChanged && state.bootId != null) {
                state.retiredBoots.add(state.bootId);
                while (state.retiredBoots.size() > 32) state.retiredBoots.removeFirst();
            }
            commands.cancel(state.deviceId, "device_or_server_restarted", false);
            commands.cancelFuture(state.deviceId, false);
            db.execute("DELETE FROM gateway_uploads WHERE device_id=?", state.deviceId);
            state.hold = null;
            state.videoEnabled = false;
            state.clients.clear();
            state.serverSession = runtime.serverSession();
            state.bootId = boot;
            if (bootChanged) {
                state.requestSequence = 0;
                state.commandSequence = 0;
            }
            db.afterCommit(() -> frames.clear(state.deviceId));
        }
        long seq = number(packet, "request_seq", 0);
        if (seq <= state.requestSequence)
            throw new ApiException(400, "replayed_request", "设备请求序号重复或乱序");
        state.requestSequence = seq;
        state.lastSeen = clock.instant();
        return new Identity(device, state, !serverChanged && !bootChanged);
    }

    public Map<String, Object> exchange(Map<String, Object> packet) {
        FirmwareProtocol.exchange(packet);
        return db.transaction(
                () -> {
                    Identity identity = prepareIdentity(packet, true);
                    Map<String, Object> device = identity.device();
                    GatewayState state = identity.state();
                    Map<String, Object> status = copy(object(packet.get("status")));
                    status.keySet().removeIf(key -> key.startsWith("_cloud_"));
                    state.status.forEach(
                            (key, value) -> {
                                if (key.startsWith("_cloud_")) status.put(key, value);
                            });
                    status.putIfAbsent("_cloud_app_estop_locked", false);
                    status.putIfAbsent("_cloud_app_unlock_command", null);
                    status.put("_cloud_session_ready", identity.ready());
                    if (status.get("location") instanceof Map<?, ?> location
                            && number(object(location), "fix_age_ms", 0) > 5000)
                        status.put("location", null);
                    state.status = status;
                    commands.expire(device, state);
                    long ack =
                            packet.get("events") == null
                                    ? 0
                                    : cooperation.events(
                                            device,
                                            state,
                                            objects(packet.get("events")),
                                            number(packet, "event_base", 0));
                    if (state.hold != null && !yes(status, "armed")) {
                        commands.receipt(
                                commands.get(state.hold.get("command_id")),
                                "stopped",
                                "device_disarmed");
                        state.hold = null;
                    }
                    if (packet.get("event") instanceof Map<?, ?> value
                            && packet.get("events") == null) {
                        Map<String, Object> event = object(value),
                                row = commands.get(event.get("command_id"));
                        if (row == null
                                || number(row, "device_id", 0) != state.deviceId
                                || !state.bootId.equals(row.get("boot_id"))
                                || !Objects.equals(row.get("action"), event.get("action")))
                            throw new ApiException(
                                    400, "unknown_command_receipt", "回执指令不属于该设备当前启动会话");
                        commands.receipt(
                                row, (String) event.get("status"), string(event, "reason", ""));
                        CooperationService.unlock(device, state, row);
                        audit.record(
                                "device",
                                state.deviceId,
                                "device_command_receipt",
                                "device",
                                state.deviceId,
                                null,
                                null,
                                map(
                                        "command_id",
                                        row.get("id"),
                                        "action",
                                        row.get("action"),
                                        "status",
                                        row.get("status")));
                    }
                    if (status.get("lighting") instanceof Map<?, ?> value) {
                        Map<String, Object> light = object(value),
                                row = commands.get(light.get("test_id"));
                        String phase = string(light, "test_status", "");
                        if (row != null
                                && number(row, "device_id", 0) == state.deviceId
                                && state.bootId.equals(row.get("boot_id"))
                                && "light_test".equals(row.get("action"))
                                && Set.of("running", "completed", "rejected", "interrupted")
                                        .contains(phase))
                            commands.receipt(
                                    row,
                                    switch (phase) {
                                        case "running" -> "accepted";
                                        case "interrupted" -> "rejected";
                                        default -> phase;
                                    },
                                    phase);
                    }
                    if (packet.get("events") == null
                            && status.get("deployment_id") instanceof String taskId
                            && taskId.length() == 32) {
                        Map<String, Object> row = commands.get(taskId);
                        String mapped =
                                Map.of(
                                                "deployed",
                                                "completed",
                                                "failed",
                                                "rejected",
                                                "cancelled",
                                                "stopped")
                                        .get(string(status, "deployment_state", ""));
                        if (mapped != null
                                && row != null
                                && number(row, "device_id", 0) == state.deviceId
                                && state.bootId.equals(row.get("boot_id"))
                                && "deploy".equals(row.get("action")))
                            commands.receipt(row, mapped, string(status, "deployment_state", ""));
                    }
                    if (identity.ready() && yes(status, "armed") && !yes(status, "moving"))
                        advanceAppParents(device, state);
                    if (identity.ready()) cooperation.advance(device, state);
                    devices.ensureStatus(state.deviceId);
                    String work =
                            string(
                                    status,
                                    "work_status",
                                    string(status, "deployment_state", "unknown"));
                    if (work.isEmpty()) work = "unknown";
                    work = work.substring(0, Math.min(32, work.length()));
                    db.execute(
                            "UPDATE device_status SET"
                                + " online_status='online',last_heartbeat_at=?,work_status=?,updated_at=clock_timestamp()"
                                + " WHERE device_id=?",
                            Database.timestamp(clock.instant()),
                            work,
                            state.deviceId);
                    if (Set.of("fault", "local_locked")
                            .contains(string(status, "device_state", "")))
                        db.execute(
                                "UPDATE device_status SET health_status=? WHERE device_id=?",
                                status.get("device_state"),
                                state.deviceId);
                    if (status.get("battery") instanceof Number battery
                            && battery.doubleValue() >= 0
                            && battery.doubleValue() <= 100)
                        db.execute(
                                "UPDATE device_status SET battery=? WHERE device_id=?",
                                battery.doubleValue(),
                                state.deviceId);
                    if (status.get("location") instanceof Map<?, ?> value) {
                        Map<String, Object> location = object(value);
                        Instant measured = instant(location.get("recorded_at"));
                        if (measured.isAfter(clock.instant().plusSeconds(300)))
                            throw new ApiException(400, "future_location", "定位时间超过允许的时钟偏差");
                        Map<String, Object> hardware = devices.status(state.deviceId);
                        if (hardware.get("position_recorded_at") == null
                                || measured.isAfter(instant(hardware.get("position_recorded_at"))))
                            positions.save(
                                    state.deviceId,
                                    new PositionSample(
                                            ((Number) location.get("longitude")).doubleValue(),
                                            ((Number) location.get("latitude")).doubleValue(),
                                            measured,
                                            null,
                                            null,
                                            null));
                    }
                    alarms.evaluate(device);
                    Map<String, Object> command = null, lighting = null;
                    for (Map<String, Object> row : commands.active(state.deviceId)) {
                        Map<String, Object> payload = object(row.get("payload"));
                        String action = (String) row.get("action");
                        if (!"queued".equals(row.get("status"))
                                || payload.get("_embedded_parent") != null
                                || yes(payload, "_suspended")
                                || FirmwareProtocol.MOTION.contains(action) && state.hold != null)
                            continue;
                        long valid =
                                Math.min(
                                        6000,
                                        Duration.between(
                                                        clock.instant(),
                                                        instant(row.get("expires_at")))
                                                .toMillis());
                        if (valid <= 0) continue;
                        if (action.equals("light_test") && lighting == null)
                            lighting =
                                    map(
                                            "command_id",
                                            row.get("id"),
                                            "boot_id",
                                            state.bootId,
                                            "action",
                                            action,
                                            "valid_for_ms",
                                            valid);
                        else if (!action.equals("light_test") && command == null) {
                            command =
                                    map(
                                            "command_id",
                                            row.get("id"),
                                            "seq",
                                            row.get("seq"),
                                            "boot_id",
                                            state.bootId,
                                            "action",
                                            action);
                            command.putAll(wire(payload));
                            command.put("valid_for_ms", valid);
                        }
                    }
                    if (state.hold != null && command == null) {
                        if (state.commandSequence >= FirmwareProtocol.UINT32)
                            throw error("command_sequence_exhausted", "指令序号已耗尽，请重启设备");
                        long valid =
                                Math.max(
                                        0,
                                        Math.min(1500, (long) (state.holdRemaining(clock) * 1000)));
                        state.commandSequence++;
                        Map<String, Object> row = commands.get(state.hold.get("command_id"));
                        db.execute(
                                "UPDATE gateway_commands SET seq=? WHERE id=?",
                                state.commandSequence,
                                row.get("id"));
                        command =
                                map(
                                        "command_id",
                                        row.get("id"),
                                        "seq",
                                        state.commandSequence,
                                        "boot_id",
                                        state.bootId,
                                        "action",
                                        state.hold.get("action"),
                                        "hold",
                                        true,
                                        "pwm",
                                        state.hold.get("pwm"),
                                        "duration_ms",
                                        valid,
                                        "valid_for_ms",
                                        valid);
                        if (targets.capable(device, state))
                            command.putAll(
                                    map(
                                            "target_device_code",
                                            device.get("device_code"),
                                            "task_revision",
                                            status.getOrDefault("task_revision", 0)));
                    }
                    if (command != null) {
                        Map<String, Object> row = commands.get(command.get("command_id")),
                                payload = object(row.get("payload"));
                        if (payload.get("_delivered_at") == null) {
                            payload.put("_delivered_at", pythonTime(clock.instant()));
                            commands.updatePayload(row, payload);
                        }
                    }
                    Map<String, Object> result =
                            map(
                                    "v",
                                    1,
                                    "server_session",
                                    runtime.serverSession(),
                                    "boot_id",
                                    state.bootId,
                                    "request_seq",
                                    packet.get("request_seq"),
                                    "nonce",
                                    packet.get("nonce"),
                                    "command",
                                    command,
                                    "lighting_command",
                                    lighting,
                                    "video",
                                    map(
                                            "enabled",
                                            state.videoEnabled,
                                            "frame_interval_ms",
                                            "udp".equals(status.get("video_transport"))
                                                    ? 100
                                                    : 1000),
                                    "device_code",
                                    device.get("device_code"),
                                    "device_type",
                                    device.get("device_type"),
                                    "event_ack",
                                    ack,
                                    "binding",
                                    devices.bindingState(state.deviceId));
                    if (bytes(result).length > 4096)
                        throw new ApiException(400, "response_too_large", "设备响应超过固件读取上限");
                    provisionCode(device, state, packet);
                    store.save(state);
                    syncVideo(device, state);
                    events.device(
                            "device_status_updated",
                            map("status", devices.status(state.deviceId)),
                            state.deviceId);
                    return result;
                });
    }

    private void syncVideo(Map<String, Object> device, GatewayState state) {
        boolean eligible =
                yes(device, "enabled")
                        && "master_cone".equals(device.get("device_type"))
                        && runtime.serverSession().equals(state.serverSession)
                        && yes(state.status, "_cloud_session_ready")
                        && yes(state.status, "video_capable")
                        && yes(state.status, "camera_online")
                        && state.videoEnabled;
        String code = (String) device.get("device_code"),
                boot = state.bootId == null ? "" : state.bootId;
        long id = state.deviceId;
        Instant heartbeat = state.lastSeen;
        db.afterCommit(
                () ->
                        udpVideo.sync(
                                code,
                                id,
                                boot,
                                eligible,
                                heartbeat == null
                                        ? 0
                                        : 8
                                                - Duration.between(heartbeat, clock.instant())
                                                                .toNanos()
                                                        / 1e9,
                                heartbeat == null ? 0 : heartbeat.toEpochMilli()));
    }

    private void provisionCode(
            Map<String, Object> device, GatewayState state, Map<String, Object> packet) {
        if (!(packet.get("binding_code") instanceof String code)) return;
        if (device.get("binding_code_hash") == null) {
            db.execute(
                    "UPDATE devices SET"
                        + " binding_code_hash=?,binding_code_ciphertext=?,updated_at=clock_timestamp()"
                        + " WHERE id=?",
                    LegacyCryptography.passwordHash(code),
                    crypto.encryptBinding((String) device.get("device_code"), code),
                    state.deviceId);
            audit.record(
                    "device",
                    state.deviceId,
                    "binding_code_initialized",
                    "device",
                    state.deviceId,
                    null,
                    null,
                    map("source", "device_exchange"));
        } else if (device.get("binding_code_ciphertext") == null
                && !Objects.equals(
                        state.status.get("_cloud_binding_secret_checked"),
                        device.get("binding_code_hash"))) {
            if (LegacyCryptography.verifyPassword(code, (String) device.get("binding_code_hash")))
                db.execute(
                        "UPDATE devices SET binding_code_ciphertext=? WHERE id=?",
                        crypto.encryptBinding((String) device.get("device_code"), code),
                        state.deviceId);
            state.status.put("_cloud_binding_secret_checked", device.get("binding_code_hash"));
        }
    }

    private void advanceAppParents(Map<String, Object> device, GatewayState state) {
        for (Map<String, Object> parent : commands.history(state.deviceId)) {
            Map<String, Object> payload = object(parent.get("payload")),
                    app = payload.get("_app") instanceof Map<?, ?> value ? object(value) : map();
            if (!state.bootId.equals(parent.get("boot_id"))
                    || !"arm".equals(parent.get("action"))
                    || !Set.of("accepted", "completed").contains(string(parent, "status", ""))
                    || !instant(parent.get("expires_at")).isAfter(clock.instant())
                    || app.get("next_sent") != null
                    || yes(app, "cancelled")) continue;
            Map<String, Object> child = null;
            if (app.get("next_steps") instanceof List<?> steps && !steps.isEmpty()) {
                Map<String, Object> context = copy(app);
                context.remove("next_steps");
                child =
                        commands.create(
                                device,
                                state,
                                number(parent, "user_id", 0),
                                "deploy",
                                map(
                                        "pwm",
                                        payload.getOrDefault("pwm", 70),
                                        "duration_ms",
                                        500,
                                        "steps",
                                        steps,
                                        "_app",
                                        context));
            } else if (app.get("next_motion") instanceof Map<?, ?> motion
                    && !yes(state.status, "_cloud_app_estop_locked"))
                child =
                        commands.create(
                                device,
                                state,
                                number(parent, "user_id", 0),
                                (String) motion.get("action"),
                                select(object(motion), "pwm", "duration_ms"));
            if (child != null) {
                app.put("next_sent", child.get("id"));
                commands.updatePayload(parent, payload);
            }
        }
    }

    public static Map<String, Object> wire(Map<String, Object> values) {
        Map<String, Object> result = map();
        values.forEach(
                (key, value) -> {
                    if (FirmwareProtocol.WIRE.contains(key)) result.put(key, value);
                });
        return result;
    }

    private Map<String, Object> videoInfo(Map<String, Object> device, GatewayState state) {
        String code = (String) device.get("device_code");
        Map<String, Object> result =
                frames.info(
                        number(device, "id", 0),
                        state != null
                                && state.videoEnabled
                                && runtime.serverSession().equals(state.serverSession),
                        state == null ? "http" : string(state.status, "video_transport", "http"));
        result.putAll(udpVideo.info(code));
        result.put("app_udp", telemetry.appInfo(code));
        return result;
    }

    public void validateClient(GatewayState state, Principal user, Map<String, Object> request) {
        Map<String, Object> old =
                state.clients.get(request.get("client_id")) instanceof Map<?, ?> value
                        ? object(value)
                        : null;
        if (old != null && number(old, "user_id", 0) != user.id())
            throw new ApiException(403, "control_session_owner_mismatch", "控制端标识已属于其他用户");
        if (old != null && number(request, "request_seq", 0) <= number(old, "seq", 0))
            throw new ApiException(400, "stale_operator_request", "控制端请求序号已过期");
        if (old == null && state.clients.size() >= 128)
            throw new ApiException(400, "too_many_control_sessions", "控制会话数量达到上限");
    }

    private void client(GatewayState state, Principal user, Map<String, Object> request) {
        state.clients.put(
                (String) request.get("client_id"),
                map("seq", request.get("request_seq"), "user_id", user.id()));
    }

    private Map<String, Object> finish(
            Map<String, Object> device, GatewayState state, Map<String, Object> result) {
        result.putAll(
                map(
                        "device_code",
                        device.get("device_code"),
                        "device_type",
                        device.get("device_type")));
        store.save(state);
        events.device(
                "gateway_command_updated",
                map("device_id", state.deviceId, "result", result),
                state.deviceId);
        return result;
    }

    public Map<String, Object> queue(
            Principal user,
            String code,
            Map<String, Object> input,
            boolean global,
            Map<String, Object> context) {
        Map<String, Object> request = FirmwareProtocol.command(input);
        return db.transaction(
                () -> {
                    Map<String, Object> device = owned(user, code, global, true);
                    GatewayState state = store.get(number(device, "id", 0));
                    String action = (String) request.get("action");
                    CooperationService.Plan plan = cooperation.active(state.deviceId);
                    if (plan != null && Set.of("stop", "disarm").contains(action)) {
                        validateClient(state, user, request);
                        Map<String, Object>
                                stopped =
                                        cooperation.cancel(plan, device, state, "operator_stopped"),
                                delivery = object(stopped.get("stop_request"));
                        client(state, user, request);
                        return finish(
                                device,
                                state,
                                map(
                                        "action",
                                        "disarm",
                                        "command_id",
                                        delivery.get("command_id"),
                                        "status",
                                        delivery.get("command_id") == null ? "cancelled" : "queued",
                                        "task_cancelled",
                                        true,
                                        "cooperation",
                                        stopped,
                                        "stop_request",
                                        delivery));
                    }
                    state.requireOnline(runtime, clock);
                    commands.expire(device, state);
                    if (action.equals("distance_deploy"))
                        return distanceQueue(user, device, state, request);
                    validateClient(state, user, request);
                    if (plan != null
                            && plan.distance()
                            && Set.of("pause", "resume", "jog").contains(action))
                        return interventionQueue(user, device, state, plan, request);
                    if (targets.distanceActive(state)
                            && !Set.of("stop", "disarm", "ping").contains(action))
                        throw error("distance_cooperation_in_progress", "距离协同运行中，仅支持整组停车和链路测试");
                    if (targets.distanceActive(state) && Set.of("stop", "disarm").contains(action))
                        request.put("target_device_code", code);
                    String target = string(request, "target_device_code", code);
                    if (!Set.of("stop", "disarm", "ping").contains(action)) {
                        if (!target.equals(code)) targets.status(device, state, target, true);
                        Map<String, Object> registered = devices.byCode(target, true);
                        if (db.count(
                                        "SELECT count(*) FROM cone_operation_devices WHERE"
                                            + " device_id=? AND operation_status IN"
                                            + " ('created','grouping','ready','active','returning','paused')",
                                        registered.get("id"))
                                > 0) throw error("device_occupied", "设备已被既有锥桶作业占用");
                        for (Map<String, Object> other :
                                db.rows(
                                        "SELECT data FROM cooperation_plans WHERE gateway_id<>? AND"
                                            + " state NOT IN ('completed','aborted','cancelled')",
                                        state.deviceId))
                            if (objects(object(other.get("data")).get("nodes")).stream()
                                    .anyMatch(
                                            node -> target.equals(node.get("target_device_code"))))
                                throw error("device_occupied", "目标已被其他主桶接力计划占用");
                    }
                    if (plan != null && !action.equals("ping"))
                        throw error("cooperation_in_progress", "设备已被协同布设占用，请使用接力任务控制");
                    if (!target.equals(code) || FirmwareProtocol.TASK.contains(action))
                        return targetQueue(user, device, state, request);
                    if (action.equals("stop") && yes(state.status, "_cloud_app_estop_locked"))
                        action = "disarm";
                    boolean deploying =
                            Set.of("deploying", "paused")
                                    .contains(string(state.status, "deployment_state", ""));
                    for (Map<String, Object> row : commands.active(state.deviceId)) {
                        Map<String, Object> payload = object(row.get("payload")),
                                app =
                                        payload.get("_app") instanceof Map<?, ?> value
                                                ? object(value)
                                                : map();
                        deploying |=
                                "deploy".equals(row.get("action"))
                                        || app.get("next_steps") != null
                                                && app.get("next_sent") == null
                                                && !yes(app, "cancelled");
                    }
                    if (deploying && !Set.of("stop", "disarm").contains(action))
                        throw new ApiException(400, "deployment_in_progress", "路线待执行或正在执行，仅可停车或禁用");
                    if (FirmwareProtocol.MOTION.contains(action) || action.equals("deploy")) {
                        if (yes(state.status, "_cloud_app_estop_locked"))
                            throw error("estop_locked", "设备安全停止锁定中，请先启用解锁");
                        if (!yes(state.status, "armed"))
                            throw new ApiException(400, "device_not_armed", "请先启用设备");
                        if (yes(state.status, "snapshot_busy"))
                            throw new ApiException(
                                    400, "snapshot_upload_in_progress", "快照上传中，禁止运动");
                    }
                    if (action.equals("deploy")
                            && (!yes(state.status, "deployment_capable")
                                    || yes(state.status, "moving")
                                    || state.hold != null))
                        throw new ApiException(400, "deployment_not_ready", "设备不支持路线、仍在运动或按住遥控未结束");
                    if (action.equals("snapshot")
                            && (yes(state.status, "armed")
                                    || yes(state.status, "moving")
                                    || yes(state.status, "snapshot_busy")
                                    || state.hold != null))
                        throw new ApiException(400, "disarm_before_snapshot", "请先停车并禁用控制，再拍照");
                    if (action.equals("arm")
                            && (yes(state.status, "snapshot_busy")
                                    || "local_locked".equals(state.status.get("device_state"))))
                        throw new ApiException(400, "device_not_ready", "快照忙或设备本地锁定");
                    if (action.equals("reset_encoders") && yes(state.status, "moving"))
                        throw new ApiException(400, "stop_before_reset", "请先停车再清零编码器");
                    Map<String, Object> row, result;
                    if ("hold".equals(request.get("mode")) && !"end".equals(request.get("phase"))) {
                        if (!yes(state.status, "hold_capable"))
                            throw new ApiException(400, "hold_not_supported", "设备固件不支持按住控制");
                        if ("start".equals(request.get("phase"))) {
                            if (state.hold != null)
                                throw new ApiException(400, "hold_already_active", "请先结束已有按住控制");
                            commands.cancel(state.deviceId, "hold_started", true);
                            row =
                                    commands.create(
                                            device,
                                            state,
                                            user.id(),
                                            action,
                                            map(
                                                    "pwm",
                                                    request.get("pwm"),
                                                    "duration_ms",
                                                    1500,
                                                    "hold",
                                                    true),
                                            null,
                                            1.5);
                            state.hold =
                                    map(
                                            "client_id",
                                            request.get("client_id"),
                                            "user_id",
                                            user.id(),
                                            "hold_id",
                                            request.get("hold_id"),
                                            "command_id",
                                            row.get("id"),
                                            "action",
                                            action,
                                            "pwm",
                                            request.get("pwm"));
                        } else {
                            if (state.hold == null
                                    || !Objects.equals(
                                            state.hold.get("client_id"), request.get("client_id"))
                                    || !Objects.equals(
                                            state.hold.get("hold_id"), request.get("hold_id"))
                                    || !action.equals(state.hold.get("action")))
                                throw new ApiException(
                                        400, "hold_expired_or_released", "按住控制已结束或超时");
                            row = commands.get(state.hold.get("command_id"));
                            db.execute(
                                    "UPDATE gateway_commands SET expires_at=? WHERE id=?",
                                    Database.timestamp(clock.instant().plusMillis(1500)),
                                    row.get("id"));
                        }
                        state.hold.putAll(
                                map(
                                        "pwm",
                                        request.get("pwm"),
                                        "deadline",
                                        clock.millis() / 1000.0 + 1.5,
                                        "monotonic_deadline",
                                        System.nanoTime() / 1e9 + 1.5));
                        result =
                                map(
                                        "command_id",
                                        row.get("id"),
                                        "action",
                                        action,
                                        "status",
                                        "holding",
                                        "lease_ms",
                                        1500);
                    } else {
                        if ("hold".equals(request.get("mode"))
                                && state.hold != null
                                && (!Objects.equals(
                                                state.hold.get("client_id"),
                                                request.get("client_id"))
                                        || !Objects.equals(
                                                state.hold.get("hold_id"), request.get("hold_id"))))
                            throw new ApiException(400, "different_hold_active", "其他按住控制仍在进行");
                        state.hold = null;
                        if (Set.of("stop", "disarm").contains(action))
                            commands.cancelFuture(
                                    state.deviceId,
                                    context != null
                                            && "manual_stop".equals(context.get("app_action")));
                        commands.cancel(state.deviceId, "superseded", true);
                        row = commands.create(device, state, user.id(), action, wire(request));
                        result =
                                map(
                                        "command_id",
                                        row.get("id"),
                                        "action",
                                        action,
                                        "status",
                                        "queued",
                                        "at",
                                        row.get("created_at"));
                    }
                    if (context != null) {
                        Map<String, Object> payload = object(row.get("payload"));
                        payload.put("_app", context);
                        commands.updatePayload(row, payload);
                    }
                    if (action.equals("disarm"))
                        state.status.putAll(
                                map(
                                        "_cloud_app_estop_locked",
                                        true,
                                        "_cloud_app_unlock_command",
                                        null));
                    else if (action.equals("arm") && yes(state.status, "_cloud_app_estop_locked"))
                        state.status.put("_cloud_app_unlock_command", row.get("id"));
                    client(state, user, request);
                    return finish(device, state, result);
                });
    }

    private Map<String, Object> targetQueue(
            Principal user,
            Map<String, Object> device,
            GatewayState state,
            Map<String, Object> request) {
        String action = (String) request.get("action");
        Map<String, Object> raw =
                targets.status(
                        device,
                        state,
                        string(request, "target_device_code", (String) device.get("device_code")),
                        true);
        if (Set.of("deploying", "paused").contains(string(raw, "deployment_state", ""))
                && !FirmwareProtocol.TASK.contains(action)
                && !Set.of("stop", "disarm", "ping").contains(action))
            throw error("deployment_in_progress", "路线执行或暂停中，禁止插入普通控制");
        if (action.equals("deploy")
                && (!yes(raw, "armed") || !Boolean.FALSE.equals(raw.get("moving"))))
            throw error("deployment_not_ready", "请先启用目标设备并确认停车");
        if (Set.of("stop", "disarm").contains(action)) {
            commands.cancel(state.deviceId, "target_stopped", true);
            state.hold = null;
            commands.cancelFuture(state.deviceId, false);
        } else if (commands.active(state.deviceId).stream()
                .anyMatch(
                        row ->
                                "queued".equals(row.get("status"))
                                        && !"light_test".equals(row.get("action"))))
            throw error("command_pending", "已有指令等待接收");
        Map<String, Object> row = commands.create(device, state, user.id(), action, wire(request));
        client(state, user, request);
        return finish(
                device,
                state,
                map(
                        "target_device_code",
                        object(row.get("payload")).get("target_device_code"),
                        "command_id",
                        row.get("id"),
                        "action",
                        action,
                        "status",
                        "queued",
                        "at",
                        row.get("created_at")));
    }

    private Map<String, Object> distanceQueue(
            Principal user,
            Map<String, Object> device,
            GatewayState state,
            Map<String, Object> request) {
        List<Map<String, Object>> slaves = objects(state.status.get("slaves"));
        if (slaves.size() != 1) throw error("unknown_slave", "距离协同需要一只已上报的从桶");
        if (request.get("target_device_code") != null
                && !Objects.equals(request.get("target_device_code"), device.get("device_code")))
            throw ApiException.invalid("distance_deploy 的目标必须为主桶");
        String key = "distance:" + request.get("client_id") + ":" + request.get("request_seq");
        Map<String, Object> previous =
                db.one(
                        "SELECT id FROM cooperation_plans WHERE user_id=? AND request_id=?",
                        user.id(),
                        key);
        if (previous == null) validateClient(state, user, request);
        else if (state.clients.get(request.get("client_id")) instanceof Map<?, ?> client
                && number(object(client), "user_id", 0) != user.id())
            throw new ApiException(403, "control_session_owner_mismatch", "控制会话归属不匹配");
        List<Map<String, Object>> nodes =
                List.of(
                        map(
                                "target_device_code",
                                device.get("device_code"),
                                "pwm",
                                request.get("pwm"),
                                "steps",
                                request.get("steps")),
                        map(
                                "target_device_code",
                                slaves.getFirst().get("device_code"),
                                "pwm",
                                request.getOrDefault("slave_pwm", request.get("pwm")),
                                "steps",
                                request.get("slave_steps")));
        CooperationService.Plan plan =
                cooperation.create(
                        user,
                        device,
                        state,
                        key,
                        nodes,
                        string(request, "task_phase", "deployment"),
                        map(),
                        false,
                        "distance",
                        number(request, "launch_distance_cm", 0));
        if (plan.state.equals("ready")) cooperation.start(plan, device, state);
        Map<String, Object> old =
                state.clients.get(request.get("client_id")) instanceof Map<?, ?> value
                        ? object(value)
                        : map();
        state.clients.put(
                (String) request.get("client_id"),
                map(
                        "seq",
                        Math.max(number(request, "request_seq", 0), number(old, "seq", 0)),
                        "user_id",
                        user.id()));
        Map<String, Object> row = commands.get(plan.data.get("group_command_id"));
        return finish(
                device,
                state,
                map(
                        "command_id",
                        row.get("id"),
                        "action",
                        row.get("action"),
                        "status",
                        commands.effective(row),
                        "deploymentId",
                        plan.id,
                        "executionMode",
                        "distance"));
    }

    private Map<String, Object> interventionQueue(
            Principal user,
            Map<String, Object> device,
            GatewayState state,
            CooperationService.Plan plan,
            Map<String, Object> request) {
        InterventionService intervention = cooperation.intervention();
        String action = (String) request.get("action");
        Map<String, Object> row;
        if (!Objects.equals(request.get("task_id"), plan.data.get("group_command_id")))
            throw error("intervention_task_mismatch", "请引用当前整组父任务ID");
        if (Set.of("pause", "resume").contains(action)) {
            if (!Objects.equals(
                    targets.groupReport(state).get("command_id"),
                    plan.data.get("group_command_id")))
                throw error("task_not_started", "请等待设备接收父任务");
            if (request.get("target_device_code") != null
                    && !Objects.equals(
                            request.get("target_device_code"), device.get("device_code")))
                throw error("intervention_task_mismatch", "整组操作目标必须为主桶");
            intervention.control(plan, device, state, action, yes(request, "position_confirmed"));
            row = commands.get(plan.data.get("group_control_id"));
        } else if ("stop".equals(request.get("direction"))) {
            intervention.close(plan, device, state, "manual_stop");
            List<Map<String, Object>> active = intervention.inFlight(plan);
            String target =
                    active.isEmpty()
                            ? string(
                                    request,
                                    "target_device_code",
                                    (String) device.get("device_code"))
                            : (String)
                                    object(active.getFirst().get("payload"))
                                            .get("target_device_code");
            row = intervention.stopPulses(plan, device, state, target);
            if (row == null)
                row = intervention.issueJog(plan, device, state, target, "stop", 200, 70, 6);
        } else {
            Map<String, Object> lease =
                    plan.data.get("_manual") instanceof Map<?, ?> value ? object(value) : map();
            if (intervention.remaining(lease) > 0) throw error("manual_busy", "App手动会话仍有效，请先停止会话");
            row =
                    intervention.issueJog(
                            plan,
                            device,
                            state,
                            string(
                                    request,
                                    "target_device_code",
                                    (String) device.get("device_code")),
                            (String) request.get("direction"),
                            (int) number(request, "duration_ms", 200),
                            (int) number(request, "pwm", 70),
                            6);
        }
        client(state, user, request);
        return finish(
                device,
                state,
                map(
                        "command_id",
                        row.get("id"),
                        "action",
                        row.get("action"),
                        "status",
                        commands.effective(row)));
    }

    public Map<String, Object> snapshot(Map<String, Object> device) {
        long id = number(device, "id", 0);
        GatewayState state = store.find(id);
        List<Map<String, Object>> history = commands.history(id);
        Map<String, Object> pending = null, lighting = null;
        for (Map<String, Object> row : history)
            if ("queued".equals(row.get("status"))
                    && instant(row.get("expires_at")).isAfter(clock.instant())) {
                if (lighting == null && "light_test".equals(row.get("action"))) lighting = row;
                else if (pending == null
                        && !"light_test".equals(row.get("action"))
                        && object(row.get("payload")).get("_embedded_parent") == null)
                    pending = row;
            }
        Map<String, Object> binding = devices.bindingState(id);
        binding.put(
                "device_acknowledged",
                state != null
                        && runtime.serverSession().equals(state.serverSession)
                        && state.status.get("binding_id") instanceof Number acknowledged
                        && binding.get("binding_id") instanceof Number expected
                        && acknowledged.longValue() == expected.longValue());
        Map<String, Object> status = state == null ? null : copy(state.status);
        if (status != null) status.keySet().removeIf(key -> key.startsWith("_cloud_"));
        Map<String, Object> media =
                db.one(
                        "SELECT id,device_id,sha256,image_metadata,created_at FROM gateway_media"
                                + " WHERE device_id=? ORDER BY created_at DESC LIMIT 1",
                        id);
        Map<String, Object> upload =
                db.one(
                        "SELECT octet_length(content) AS received_bytes,total_bytes FROM"
                                + " gateway_uploads WHERE device_id=? AND kind='snapshot' AND"
                                + " updated_at>?",
                        id,
                        Database.timestamp(clock.instant().minusSeconds(120)));
        return map(
                "device_code",
                device.get("device_code"),
                "device_type",
                device.get("device_type"),
                "online",
                state != null
                        && state.online(clock)
                        && runtime.serverSession().equals(state.serverSession),
                "cooperation",
                cooperation.snapshot(cooperation.latest(id)),
                "event_ack",
                state == null
                        ? 0
                        : number(
                                state.status.get("_cloud_events") instanceof Map<?, ?> value
                                        ? object(value)
                                        : map(),
                                "ack",
                                0),
                "binding",
                binding,
                "binding_code_configured",
                device.get("binding_code_hash") != null,
                "age_s",
                state == null || state.lastSeen == null
                        ? null
                        : Math.round(
                                        Math.max(
                                                        0,
                                                        Duration.between(
                                                                        state.lastSeen,
                                                                        clock.instant())
                                                                .toMillis())
                                                / 10.0)
                                / 100.0,
                "status",
                status,
                "pending",
                commands.publicCommand(pending),
                "lighting_pending",
                commands.publicCommand(lighting),
                "hold",
                state != null && state.hold != null && state.holdRemaining(clock) > 0
                        ? select(state.hold, "action", "hold_id")
                        : null,
                "snapshot",
                publicMedia(media),
                "upload",
                upload,
                "video",
                videoInfo(device, state),
                "history",
                history.stream().map(commands::publicCommand).toList());
    }

    public static Map<String, Object> publicMedia(Map<String, Object> row) {
        return row == null
                ? null
                : map(
                        "image_id",
                        row.get("id"),
                        "sha256",
                        row.get("sha256"),
                        "at",
                        row.get("created_at"),
                        "metadata",
                        row.get("image_metadata"));
    }

    public Map<String, Object> lighting(Principal user, String code, boolean global) {
        return db.transaction(
                () -> {
                    Map<String, Object> device = owned(user, code, global, true);
                    GatewayState state = store.get(number(device, "id", 0));
                    state.requireOnline(runtime, clock);
                    commands.expire(device, state);
                    if (!yes(state.status, "lamp_capable")
                            || yes(state.status, "armed")
                            || yes(state.status, "moving")
                            || yes(state.status, "snapshot_busy")
                            || state.hold != null)
                        throw new ApiException(400, "lighting_not_ready", "灯光自检需要支持灯光、已停车且禁用的在线设备");
                    Map<String, Object> row =
                            commands.active(state.deviceId).stream()
                                    .filter(value -> "light_test".equals(value.get("action")))
                                    .findFirst()
                                    .orElseGet(
                                            () ->
                                                    commands.create(
                                                            device,
                                                            state,
                                                            user.id(),
                                                            "light_test",
                                                            map()));
                    store.save(state);
                    return map(
                            "device_code",
                            code,
                            "device_type",
                            device.get("device_type"),
                            "command_id",
                            row.get("id"),
                            "status",
                            row.get("status"));
                });
    }

    public Map<String, Object> video(Principal user, String code, boolean enabled, boolean global) {
        return db.transaction(
                () -> {
                    Map<String, Object> device = owned(user, code, global, true);
                    GatewayState state = store.get(number(device, "id", 0));
                    if (enabled) {
                        state.requireOnline(runtime, clock);
                        if (!yes(state.status, "video_capable")
                                || !yes(state.status, "camera_online"))
                            throw new ApiException(400, "camera_unavailable", "设备未上报视频能力或相机离线");
                    }
                    boolean changed = state.videoEnabled != enabled;
                    state.videoEnabled = enabled;
                    store.save(state);
                    audit.record(
                            user,
                            enabled ? "video_started" : "video_stopped",
                            "device",
                            state.deviceId,
                            null,
                            map());
                    if (changed) db.afterCommit(() -> frames.clear(state.deviceId));
                    syncVideo(device, state);
                    return map(
                            "device_code",
                            code,
                            "device_type",
                            device.get("device_type"),
                            "enabled",
                            enabled);
                });
    }
}
