package cn.riskplatform.domain;

import static cn.riskplatform.common.Json.*;

import cn.riskplatform.common.*;
import cn.riskplatform.config.RuntimeIdentity;
import cn.riskplatform.gateway.*;
import cn.riskplatform.persistence.Database;
import cn.riskplatform.security.*;

import java.time.*;
import java.util.*;

/** App aliases are maintained at the boundary; measurements and ownership remain authoritative. */
public final class AppDeviceService {
    private final Database db;
    private final GatewayEngine gateway;
    private final GatewayStore store;
    private final TargetProtocol targets;
    private final CooperationService cooperation;
    private final CommandQueue commands;
    private final DeviceRepository devices;
    private final PositionStore positions;
    private final BindingService bindings;
    private final LegacyCryptography crypto;
    private final RuntimeIdentity runtime;
    private final Clock clock;

    public AppDeviceService(
            Database db,
            GatewayEngine gateway,
            GatewayStore store,
            TargetProtocol targets,
            CooperationService cooperation,
            CommandQueue commands,
            DeviceRepository devices,
            PositionStore positions,
            BindingService bindings,
            LegacyCryptography crypto,
            RuntimeIdentity runtime,
            Clock clock) {
        this.db = db;
        this.gateway = gateway;
        this.store = store;
        this.targets = targets;
        this.cooperation = cooperation;
        this.commands = commands;
        this.devices = devices;
        this.positions = positions;
        this.bindings = bindings;
        this.crypto = crypto;
        this.runtime = runtime;
        this.clock = clock;
    }

    private static long milliseconds(Object value) {
        return value == null ? 0 : instant(value).toEpochMilli();
    }

    public Map<String, Object> info(Map<String, Object> device) {
        long id = number(device, "id", 0);
        String code = (String) device.get("device_code"),
                category = (String) device.get("device_type");
        Map<String, Object>
                hardware =
                        db.one(
                                "SELECT "
                                        + DeviceRepository.STATUS
                                        + " FROM device_status WHERE device_id=?",
                                id),
                binding =
                        db.one(
                                "SELECT * FROM device_bindings WHERE device_id=? AND"
                                        + " binding_status='active'",
                                id);
        GatewayState state = store.find(id);
        Map<String, Object> raw = state == null ? map() : state.status;
        String secret = crypto.decryptBinding(code, (String) device.get("binding_code_ciphertext"));
        boolean online =
                state != null
                        && state.online(clock)
                        && runtime.serverSession().equals(state.serverSession);
        Map<String, Object> capabilities =
                map(
                        "gps",
                        yes(raw, "gps_capable") || raw.get("location") instanceof Map<?, ?>,
                        "cooperation",
                        category.equals("master_cone") && yes(raw, "cooperation_capable"),
                        "pause",
                        yes(raw, "pause_capable"),
                        "eventReplay",
                        yes(raw, "event_replay_capable"),
                        "camera",
                        yes(raw, "video_capable"),
                        "battery",
                        hardware != null && hardware.get("battery") != null,
                        "tilt",
                        yes(raw, "tilt_capable"),
                        "obstacle",
                        yes(raw, "obstacle_capable"));
        return map(
                "id",
                code,
                "deviceId",
                code,
                "device_code",
                code,
                "name",
                device.get("name"),
                "type",
                category,
                "device_type",
                category,
                "binding_code",
                secret,
                "binding_code_configured",
                device.get("binding_code_hash") != null,
                "binding_code_available",
                secret != null,
                "set_id",
                null,
                "master_code",
                null,
                "deviceType",
                category.equals("triangle") ? "triangle" : "cone",
                "role",
                category.equals("master_cone")
                        ? "master"
                        : category.equals("slave_cone") ? "slave" : null,
                "fw",
                raw.getOrDefault("fw", raw.get("firmware_version")),
                "sn",
                raw.get("sn"),
                "bound",
                binding != null,
                "boundAt",
                binding == null ? 0 : milliseconds(binding.get("created_at")),
                "lastSeenAt",
                state == null || state.lastSeen == null ? 0 : state.lastSeen.toEpochMilli(),
                "online",
                online,
                "started",
                yes(raw, "armed"),
                "available",
                yes(device, "enabled") && online,
                "batteryPercent",
                hardware == null || !(hardware.get("battery") instanceof Number battery)
                        ? null
                        : Math.rint(battery.doubleValue()),
                "capabilities",
                capabilities,
                "battery",
                hardware == null ? null : hardware.get("battery"),
                "enabled",
                device.get("enabled"),
                "position",
                hardware == null ? null : positions.current(id),
                "videoUrl",
                "/api/v1/device/video/stream?device_code=" + code);
    }

    private Map<String, Object> summary(
            Map<String, Object> master,
            GatewayState state,
            Map<String, Object> device,
            Map<String, Object> raw) {
        Map<String, Object> result = info(device);
        long id = number(device, "id", 0);
        boolean leader = id == number(master, "id", -1);
        CooperationService.Plan plan = cooperation.active(state.deviceId);
        boolean occupied =
                plan != null
                        && plan.nodes().stream()
                                .anyMatch(
                                        node ->
                                                Objects.equals(
                                                        node.get("target_device_code"),
                                                        device.get("device_code")));
        boolean online =
                state.online(clock)
                        && runtime.serverSession().equals(state.serverSession)
                        && (leader || yes(raw, "online"));
        String set = "set-" + master.get("device_code"),
                masterCode = leader ? null : (String) master.get("device_code");
        boolean distance =
                "master_cone".equals(master.get("device_type"))
                        && yes(state.status, "distance_cooperation_capable");
        result.putAll(
                map(
                        "setId",
                        set,
                        "set_id",
                        set,
                        "masterCode",
                        masterCode,
                        "master_code",
                        masterCode,
                        "bound",
                        leader ? result.get("bound") : true,
                        "online",
                        online,
                        "started",
                        yes(raw, "armed"),
                        "occupied",
                        occupied,
                        "occupiedByEvent",
                        null,
                        "activeTaskId",
                        occupied ? plan.id : null,
                        "estopLocked",
                        yes(raw, "quarantined") || yes(state.status, "_cloud_app_estop_locked"),
                        "available",
                        online
                                && !occupied
                                && result.get("binding_code") != null
                                && Boolean.FALSE.equals(raw.get("armed"))
                                && Boolean.FALSE.equals(raw.get("moving"))
                                && !yes(raw, "quarantined")
                                && !yes(raw, "snapshot_busy")
                                && !Arrays.asList(null, "unknown", "deploying", "paused")
                                        .contains(
                                                raw.getOrDefault(
                                                        "task_state",
                                                        raw.getOrDefault(
                                                                "state",
                                                                raw.get("deployment_state")))),
                        "lastSeenAt",
                        online ? state.lastSeen.toEpochMilli() : 0));
        object(result.get("capabilities"))
                .putAll(
                        map(
                                "cooperation",
                                targets.capable(master, state),
                                "distanceCooperation",
                                distance,
                                "deploymentManual",
                                distance && targets.interventionSupported(state)));
        result.put(
                "deploymentLimits",
                map(
                        "maxDevices",
                        2,
                        "maxSlaves",
                        1,
                        "maxSteps",
                        12,
                        "routeBudgetMs",
                        120000,
                        "triggerMode",
                        distance ? "leader_path_distance" : "completion_and_stopped",
                        "maxLaunchDistanceM",
                        distance ? 5 : null,
                        "maxTurns",
                        4,
                        "maxTurnPlanEntries",
                        5,
                        "turnDegrees",
                        90,
                        "turnPrecisionM",
                        .1,
                        "minBudgetForFiveTurnsMs",
                        127100));
        return result;
    }

    public List<Map<String, Object>> summaries(Principal user) {
        List<Map<String, Object>> result = new ArrayList<>();
        for (Map<String, Object> master :
                db.rows(
                        "SELECT d.* FROM devices d JOIN device_bindings b ON b.device_id=d.id WHERE"
                            + " b.user_id=? AND b.binding_status='active' AND d.enabled=true ORDER"
                            + " BY d.id",
                        user.id())) {
            GatewayState state = store.find(number(master, "id", 0));
            if (state == null || "triangle".equals(master.get("device_type"))) {
                result.add(info(master));
                continue;
            }
            result.add(summary(master, state, master, state.status));
            if (!targets.capable(master, state)) continue;
            for (Map<String, Object> raw : objects(state.status.get("slaves"))) {
                Map<String, Object> slave =
                        db.one(
                                "SELECT * FROM devices WHERE device_code=? AND"
                                        + " device_type='slave_cone' AND enabled=true",
                                raw.get("device_code"));
                if (slave != null) result.add(summary(master, state, slave, raw));
            }
        }
        return result;
    }

    public Map<String, Object> bind(Principal user, Map<String, Object> body) {
        Validation.fields(
                body, "username", "password", "device_code", "binding_code", "device_type");
        String code = Validation.code(body, "device_code"),
                secret = Validation.text(body, "binding_code", 1, 128, false);
        return db.transaction(
                () -> {
                    Map<String, Object> owner =
                            db.one("SELECT * FROM users WHERE id=? FOR UPDATE", user.id());
                    if ((body.get("username") != null || body.get("password") != null)
                            && (!Objects.equals(owner.get("username"), body.get("username"))
                                    || !LegacyCryptography.verifyPassword(
                                            (String) body.get("password"),
                                            (String) owner.get("password_hash"))))
                        throw new ApiException(401, "identity_mismatch", "账号密码与登录身份不一致");
                    Map<String, Object> device = devices.byCode(code, true);
                    if ("slave_cone".equals(device.get("device_type")))
                        throw new ApiException(
                                409, "slave_managed_by_master", "从桶通过已绑定主桶的成员关系管理，请先绑定主桶");
                    Map<String, Object> binding =
                            db.one(
                                    "SELECT * FROM device_bindings WHERE device_id=? AND user_id=?"
                                            + " AND binding_status='active'",
                                    device.get("id"),
                                    user.id());
                    long bindingId;
                    if (binding != null) bindingId = number(binding, "id", 0);
                    else {
                        if (body.get("device_type") != null
                                && !Objects.equals(
                                        body.get("device_type"), device.get("device_type"))
                                && !("triangle".equals(body.get("device_type"))
                                        && "master_cone".equals(device.get("device_type"))))
                            throw ApiException.invalid("设备类型与登记信息不一致");
                        if (device.get("binding_code_hash") == null)
                            throw new ApiException(400, "binding_code_not_configured", "设备尚未配置绑定码");
                        try {
                            bindingId = number(bindings.bind(user, code, secret), "binding_id", 0);
                        } catch (ApiException error) {
                            if (error.code().equals("INVALID_BINDING_CODE"))
                                throw new ApiException(400, "invalid_binding_code", "绑定码无效");
                            if (Set.of("DEVICE_ALREADY_BOUND", "USER_ALREADY_BOUND")
                                    .contains(error.code()))
                                throw new ApiException(409, "already_bound", "设备或用户已有绑定");
                            throw error;
                        }
                    }
                    if (device.get("binding_code_ciphertext") == null
                            && LegacyCryptography.verifyPassword(
                                    secret, (String) device.get("binding_code_hash"))) {
                        String ciphertext = crypto.encryptBinding(code, secret);
                        db.execute(
                                "UPDATE devices SET binding_code_ciphertext=? WHERE id=?",
                                ciphertext,
                                device.get("id"));
                        device.put("binding_code_ciphertext", ciphertext);
                    }
                    return map(
                            "bindingId",
                            bindingId,
                            "binding_id",
                            bindingId,
                            "device",
                            info(device),
                            "device_code",
                            code,
                            "deviceId",
                            code,
                            "status",
                            "bound");
                });
    }

    public Map<String, Object> latestTask(long id) {
        return db.one(
                "SELECT c.* FROM gateway_commands c JOIN devices d ON d.id=c.device_id WHERE"
                    + " c.device_id=? AND NOT jsonb_exists(c.payload,'_embedded_parent') AND"
                    + " (c.payload->>'target_device_code' IS NULL OR"
                    + " c.payload->>'target_device_code'=d.device_code) AND (c.action IN"
                    + " ('deploy','distance_deploy') OR c.action='arm' AND"
                    + " jsonb_exists(c.payload->'_app','next_steps') OR"
                    + " c.payload->'_app'->>'manual_task'='true') ORDER BY c.created_at DESC,c.seq"
                    + " DESC LIMIT 1",
                id);
    }

    public Map<String, Object> status(Principal user, String code) {
        Map<String, Object> device = gateway.owned(user, code, false, false),
                snap = gateway.snapshot(device),
                raw = snap.get("status") instanceof Map<?, ?> value ? object(value) : map();
        long id = number(device, "id", 0);
        Map<String, Object>
                hardware =
                        db.one(
                                "SELECT "
                                        + DeviceRepository.STATUS
                                        + " FROM device_status WHERE device_id=?",
                                id),
                position = hardware == null ? null : positions.current(id),
                task = latestTask(id);
        Map<String, Object> taskInfo = taskInfo(task, raw);
        Map<String, Object> gps = null;
        if (raw.get("location") instanceof Map<?, ?> location) {
            Map<String, Object> fix = object(location);
            gps = copy(fix);
            gps.putAll(
                    map(
                            "lat",
                            fix.get("latitude"),
                            "lng",
                            fix.get("longitude"),
                            "acc",
                            fix.getOrDefault("accuracy_m", 0),
                            "speed",
                            fix.getOrDefault("speed_mps", 0),
                            "heading",
                            fix.getOrDefault("heading", 0),
                            "state",
                            "fixed",
                            "at",
                            milliseconds(fix.get("recorded_at"))));
        }
        if (position != null && hardware.get("position_recorded_at") != null) {
            Instant sampled = instant(hardware.get("position_recorded_at"));
            long age = Duration.between(sampled, clock.instant()).toMillis();
            if (age >= -300000
                    && age <= 5000
                    && (gps == null || sampled.toEpochMilli() > number(gps, "at", 0))) {
                gps = copy(position);
                gps.putAll(
                        map(
                                "lat",
                                position.get("latitude"),
                                "lng",
                                position.get("longitude"),
                                "acc",
                                position.get("position_accuracy"),
                                "state",
                                "fixed",
                                "at",
                                sampled.toEpochMilli()));
            }
        }
        GatewayState state = store.find(id);
        boolean
                locked =
                        state != null && yes(state.status, "_cloud_app_estop_locked")
                                || "local_locked".equals(raw.get("device_state")),
                moving = yes(raw, "moving") && yes(snap, "online");
        Map<String, Object> odo =
                map(
                        "leftPulse",
                        raw.getOrDefault("e1", 0),
                        "rightPulse",
                        raw.getOrDefault("e2", 0),
                        "diffPulse",
                        number(raw, "e1", 0) - number(raw, "e2", 0),
                        "traveledM",
                        0,
                        "speedMps",
                        0);
        if (raw.get("odo") instanceof Map<?, ?> value) odo.putAll(object(value));
        Map<String, Object> result = copy(raw);
        result.putAll(snap);
        result.putAll(
                map(
                        "deviceId",
                        code,
                        "battery",
                        hardware == null ? null : hardware.get("battery"),
                        "fw",
                        raw.getOrDefault("fw", raw.get("firmware_version")),
                        "odo",
                        odo,
                        "batteryPercent",
                        hardware == null || !(hardware.get("battery") instanceof Number battery)
                                ? null
                                : Math.rint(battery.doubleValue()),
                        "tilt",
                        raw.get("tilt"),
                        "obstacle",
                        raw.get("obstacle"),
                        "ts",
                        raw.getOrDefault("ts", 0),
                        "estopLocked",
                        locked,
                        "motion",
                        moving ? "moving" : "idle",
                        "mode",
                        locked
                                ? "safe_stop"
                                : "running".equals(taskInfo.get("state"))
                                        ? "manual".equals(taskInfo.get("kind")) ? "manual" : "auto"
                                        : moving ? "manual" : "standby",
                        "stopSource",
                        !yes(snap, "online") ? "link_loss" : locked ? "estop" : "none",
                        "light",
                        raw.get("light"),
                        "gps",
                        gps,
                        "position",
                        position,
                        "task",
                        taskInfo,
                        "videoUrl",
                        "/api/v1/device/video/stream?device_code=" + code));
        return result;
    }

    private Map<String, Object> taskInfo(Map<String, Object> task, Map<String, Object> raw) {
        if (task == null)
            return map(
                    "state",
                    "idle",
                    "source",
                    "app",
                    "targetM",
                    0,
                    "traveledM",
                    0,
                    "heading",
                    0,
                    "segments",
                    List.of());
        Map<String, Object> payload = object(task.get("payload")),
                meta = payload.get("_app") instanceof Map<?, ?> value ? object(value) : map();
        boolean matches = Objects.equals(raw.get("deployment_id"), task.get("id"));
        long
                total =
                        matches
                                ? Math.max(0, number(raw, "deployment_total", 0))
                                : objects(payload.get("steps")).size(),
                step = matches ? Math.max(0, number(raw, "deployment_step", 0)) : 0;
        boolean awaiting =
                "completed".equals(task.get("status"))
                        && meta.get("remaining_segments") instanceof List<?> remaining
                        && !remaining.isEmpty()
                        && !yes(meta, "cancelled");
        String commandStatus = commands.effective(task),
                status =
                        awaiting
                                ? "awaiting_confirm"
                                : Map.of(
                                                "queued",
                                                "pending",
                                                "accepted",
                                                "running",
                                                "completed",
                                                "done",
                                                "rejected",
                                                "failed",
                                                "stopped",
                                                "cancelled",
                                                "expired",
                                                "failed",
                                                "cancelled",
                                                "cancelled")
                                        .getOrDefault(commandStatus, commandStatus);
        if ("arm".equals(task.get("action")) && Set.of("running", "done").contains(status))
            status = "pending";
        if (yes(meta, "cancelled")) status = "cancelled";
        else if (yes(meta, "manual_task"))
            status = Set.of("expired", "rejected").contains(commandStatus) ? "failed" : "running";
        long completed = "completed".equals(task.get("status")) ? total : Math.max(0, step - 1);
        Map<String, Object> result =
                map(
                        "id",
                        meta.getOrDefault("id", task.get("id")),
                        "commandId",
                        task.get("id"),
                        "status",
                        status,
                        "commandStatus",
                        commandStatus,
                        "lane",
                        meta.get("lane"),
                        "kind",
                        meta.get("kind"),
                        "step",
                        step,
                        "total",
                        total,
                        "segmentIndex",
                        meta.get("segment_index"),
                        "segmentTotal",
                        meta.get("segment_total"),
                        "progress",
                        total > 0 && matches ? Math.min(1.0, completed / (double) total) : null,
                        "state",
                        Set.of("pending", "awaiting_confirm").contains(status)
                                ? "running"
                                : status.equals("cancelled") ? "canceled" : status,
                        "source",
                        "app",
                        "targetM",
                        meta.getOrDefault("targetM", 0),
                        "traveledM",
                        0,
                        "heading",
                        0,
                        "resultNote",
                        null);
        List<Map<String, Object>> segments = new ArrayList<>(),
                source = objects(meta.get("segments"));
        List<?> spans = meta.get("segment_spans") instanceof List<?> list ? list : List.of();
        long current = number(meta, "segment_index", 1) - 1;
        for (int index = 0; index < source.size(); index++) {
            List<?> span =
                    index < spans.size() ? (List<?>) spans.get(index) : List.of(index, index + 1);
            long begin = ((Number) span.get(0)).longValue(),
                    end = ((Number) span.get(1)).longValue();
            boolean sequential = "segment_confirm".equals(meta.get("requested_mode")),
                    done =
                            sequential
                                    ? index < current
                                            || index == current
                                                    && "completed".equals(task.get("status"))
                                    : "completed".equals(task.get("status")) || completed >= end;
            boolean
                    running =
                            sequential
                                    ? index == current
                                            && Set.of("running", "pending").contains(status)
                                    : matches
                                            && begin < step
                                            && step <= end
                                            && status.equals("running"),
                    waiting = sequential && awaiting && index == current + 1;
            String state =
                    done ? "done" : waiting ? "waiting_confirm" : running ? "running" : "pending";
            if (!done && Set.of("cancelled", "failed").contains(status))
                state = status.equals("cancelled") ? "skipped" : "failed";
            Map<String, Object> segment = copy(source.get(index));
            segment.putAll(map("state", state, "progress", done ? 1 : 0));
            segments.add(segment);
        }
        result.put("segments", segments);
        Map<String, Object> completion =
                db.one(
                        "SELECT status FROM gateway_commands WHERE device_id=? AND"
                            + " payload->'_app'->>'completion_of'=? ORDER BY created_at DESC,seq"
                            + " DESC LIMIT 1",
                        task.get("device_id"),
                        task.get("id"));
        if (completion != null && "completed".equals(completion.get("status")))
            result.putAll(map("state", "done", "resultNote", "user_confirmed"));
        return result;
    }
}
