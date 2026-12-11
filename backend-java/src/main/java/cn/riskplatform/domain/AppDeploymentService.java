package cn.riskplatform.domain;

import static cn.riskplatform.common.Json.*;

import cn.riskplatform.common.*;
import cn.riskplatform.gateway.*;
import cn.riskplatform.persistence.Database;
import cn.riskplatform.security.*;

import java.math.BigDecimal;
import java.time.Clock;
import java.util.*;

public final class AppDeploymentService {
    public record Response(int status, Map<String, Object> body) {}

    private record Context(
            CooperationService.Plan plan, Map<String, Object> device, GatewayState state) {}

    private static final String[] ACTION_FIELDS = {
        "commandId",
        "requestId",
        "skipRequestId",
        "device_code",
        "deviceCode",
        "device_type",
        "confirmed",
        "position_confirmed",
        "positionConfirmed",
        "precheck",
        "confirmations",
        "reason",
        "note",
        "type",
        "stepSeq",
        "originalCommandId",
        "reportId",
        "disposition",
        "result",
        "revision"
    };
    private final Database db;
    private final GatewayEngine gateway;
    private final GatewayStore store;
    private final TargetProtocol targets;
    private final DeviceRepository devices;
    private final CooperationService cooperation;
    private final DeploymentProjection projection;
    private final LegacyCryptography crypto;
    private final Clock clock;

    public AppDeploymentService(
            Database db,
            GatewayEngine gateway,
            GatewayStore store,
            TargetProtocol targets,
            DeviceRepository devices,
            CooperationService cooperation,
            DeploymentProjection projection,
            LegacyCryptography crypto,
            Clock clock) {
        this.db = db;
        this.gateway = gateway;
        this.store = store;
        this.targets = targets;
        this.devices = devices;
        this.cooperation = cooperation;
        this.projection = projection;
        this.crypto = crypto;
        this.clock = clock;
    }

    private Context owned(Principal user, String id) {
        CooperationService.Plan initial = cooperation.get(id);
        if (initial == null || initial.userId != user.id())
            throw new ApiException(404, "deployment_not_found", "布设任务不存在");
        Map<String, Object> device =
                gateway.owned(
                        user,
                        (String) devices.byId(initial.gatewayId, false).get("device_code"),
                        false,
                        true);
        return new Context(cooperation.get(id), device, store.get(initial.gatewayId));
    }

    private void credentials(
            Map<String, Object> device, Map<String, Object> supplied, String expected) {
        Validation.fields(
                supplied,
                expected.equals("slave_cone")
                        ? new String[] {"device_code", "device_type", "binding_code", "order"}
                        : new String[] {"device_code", "device_type", "binding_code"});
        if (!expected.equals(supplied.get("device_type"))
                || !expected.equals(device.get("device_type")))
            throw ApiException.invalid("设备类型与对应主从角色不一致");
        if (device.get("binding_code_hash") == null)
            throw new ApiException(400, "binding_code_not_configured", "设备尚未配置绑定码，请管理员逐台设置");
        String secret = Validation.text(supplied, "binding_code", 1, 128, false);
        if (!LegacyCryptography.verifyPassword(secret, (String) device.get("binding_code_hash")))
            throw new ApiException(400, "invalid_binding_code", "设备绑定码不正确");
        if (device.get("binding_code_ciphertext") == null)
            db.execute(
                    "UPDATE devices SET binding_code_ciphertext=? WHERE id=?",
                    crypto.encryptBinding((String) device.get("device_code"), secret),
                    device.get("id"));
    }

    public Map<String, Object> create(Principal user, Map<String, Object> body) {
        Validation.fields(
                body,
                "clientRequestId",
                "name",
                "lane",
                "master",
                "slaves",
                "L",
                "d",
                "note",
                "executionMode",
                "turns",
                "turn");
        String requestId = Validation.text(body, "clientRequestId", 1, 128, false),
                name = Validation.text(body, "name", 1, 128, false),
                note =
                        body.containsKey("note")
                                ? Validation.text(body, "note", 0, 2000, false)
                                : "";
        long lane = Validation.integer(body, "lane", 1, 8);
        double length = Validation.number(body, "L", Double.MIN_VALUE, 10000),
                spacing = Validation.number(body, "d", Double.MIN_VALUE, 10000);
        List<Map<String, Object>> slaves = objects(body.get("slaves")),
                turns = DeploymentRoutes.normalize(body.get("turns"), body.get("turn"), length);
        Map<String, Object> suppliedMaster = object(body.get("master"));
        if (slaves.size() > 1)
            throw new ApiException(409, "deployment_capacity_exceeded", "当前r8设备协议仅支持一主一从");
        if (length < slaves.size() * spacing) throw ApiException.invalid("L必须不小于从桶数乘以d");
        String requestedMode =
                Validation.choice(body, "executionMode", "auto", "auto", "sequential", "distance");
        return db.transaction(
                () -> {
                    Map<String, Object> master =
                            gateway.owned(
                                    user,
                                    Validation.code(suppliedMaster, "device_code"),
                                    false,
                                    true);
                    credentials(master, suppliedMaster, "master_cone");
                    GatewayState state = store.get(number(master, "id", 0));
                    List<Map<String, Object>> nodes = new ArrayList<>();
                    nodes.add(
                            map(
                                    "target_device_code",
                                    master.get("device_code"),
                                    "steps",
                                    DeploymentRoutes.route(length, turns),
                                    "pwm",
                                    70,
                                    "planned_spacing_cm",
                                    0,
                                    "targetM",
                                    length));
                    for (Map<String, Object> supplied : slaves) {
                        String code = Validation.code(supplied, "device_code");
                        Validation.integer(supplied, "order", 1, 1);
                        targets.status(master, state, code, false);
                        Map<String, Object> device = devices.byCode(code, true);
                        credentials(device, supplied, "slave_cone");
                        double target =
                                BigDecimal.valueOf(length)
                                        .subtract(BigDecimal.valueOf(spacing))
                                        .doubleValue();
                        nodes.add(
                                map(
                                        "target_device_code",
                                        code,
                                        "steps",
                                        DeploymentRoutes.route(target, turns),
                                        "pwm",
                                        70,
                                        "planned_spacing_cm",
                                        0,
                                        "targetM",
                                        target));
                    }
                    String mode = requestedMode;
                    if (mode.equals("auto")) {
                        Map<String, Object> previous =
                                db.one(
                                        "SELECT data FROM cooperation_plans WHERE user_id=? AND"
                                                + " request_id=?",
                                        user.id(),
                                        requestId);
                        mode =
                                previous == null
                                        ? !slaves.isEmpty()
                                                        && yes(
                                                                state.status,
                                                                "distance_cooperation_capable")
                                                ? "distance"
                                                : "sequential"
                                        : string(
                                                object(previous.get("data")),
                                                "executionMode",
                                                "sequential");
                    }
                    Long launch = null;
                    if (mode.equals("distance")) {
                        BigDecimal cm = BigDecimal.valueOf(spacing).movePointRight(2);
                        if (cm.stripTrailingZeros().scale() > 0
                                || cm.compareTo(BigDecimal.ONE) < 0
                                || cm.compareTo(BigDecimal.valueOf(500)) > 0)
                            throw new ApiException(
                                    400, "invalid_launch_distance", "距离协同d须为0.01～5米且精确到厘米");
                        launch = cm.longValueExact();
                    }
                    Map<String, Object> metadata =
                            map(
                                    "name",
                                    name,
                                    "lane",
                                    lane,
                                    "L",
                                    length,
                                    "d",
                                    spacing,
                                    "note",
                                    note,
                                    "turns",
                                    turns,
                                    "turn",
                                    turns.size() == 1 ? turns.getFirst() : null);
                    CooperationService.Plan plan =
                            cooperation.create(
                                    user,
                                    master,
                                    state,
                                    requestId,
                                    nodes,
                                    "deployment",
                                    metadata,
                                    false,
                                    mode,
                                    launch);
                    return projection.snapshot(plan);
                });
    }

    public Map<String, Object> get(Principal user, String id) {
        return db.transaction(() -> projection.snapshot(owned(user, id).plan));
    }

    public Map<String, Object> list(Principal user, String state, int page, int size) {
        String where = " WHERE user_id=?";
        List<Object> args = new ArrayList<>(List.of(user.id()));
        if ("active".equals(state))
            where += " AND state NOT IN ('completed','aborted','cancelled')";
        else if (state != null) {
            where += " AND state=?";
            args.add(state);
        }
        long total = db.count("SELECT count(*) FROM cooperation_plans" + where, args.toArray());
        args.add(size);
        args.add((long) (page - 1) * size);
        return map(
                "items",
                db
                        .rows(
                                "SELECT id FROM cooperation_plans"
                                        + where
                                        + " ORDER BY created_at DESC LIMIT ? OFFSET ?",
                                args.toArray())
                        .stream()
                        .map(row -> projection.snapshot(cooperation.get((String) row.get("id"))))
                        .toList(),
                "page",
                page,
                "size",
                size,
                "total",
                total);
    }

    public void delete(Principal user, String id) {
        db.transaction(
                () -> {
                    Context context = owned(user, id);
                    if (!context.plan.state.equals("ready"))
                        throw new ApiException(409, "deployment_not_ready", "仅待启动任务可以取消");
                    context.plan.state = "cancelled";
                    cooperation.persist(context.plan);
                    return null;
                });
    }

    public Response action(Principal user, String id, String action, Map<String, Object> input) {
        if (!Set.of("start", "pause", "resume", "abort", "retry", "skip", "verify", "complete")
                .contains(action)) throw new ApiException(404, "unknown_action", "操作不存在");
        Validation.fields(input, ACTION_FIELDS);
        Map<String, Object> value = select(input, ACTION_FIELDS);
        value.values().removeIf(Objects::isNull);
        for (String key : List.of("revision", "stepSeq"))
            if (value.containsKey(key))
                Validation.integer(value, key, key.equals("revision") ? 1 : 0, Long.MAX_VALUE);
        for (String key :
                List.of(
                        "commandId",
                        "requestId",
                        "skipRequestId",
                        "device_type",
                        "reason",
                        "note",
                        "type",
                        "originalCommandId",
                        "reportId",
                        "disposition",
                        "result"))
            if (value.containsKey(key)) {
                int maximum =
                        Set.of("reason", "note").contains(key)
                                ? 2000
                                : key.equals("reportId")
                                        ? 256
                                        : key.equals("result")
                                                ? 16
                                                : Set.of("type", "device_type").contains(key)
                                                        ? 32
                                                        : key.equals("disposition") ? 64 : 128;
                Validation.text(
                        value,
                        key,
                        Set.of("reason", "note", "type", "device_type", "result").contains(key)
                                ? 0
                                : 1,
                        maximum,
                        false);
            }
        for (String key : List.of("confirmed", "position_confirmed", "positionConfirmed"))
            if (value.containsKey(key)) Validation.bool(value, key);
        for (String key : List.of("precheck", "confirmations"))
            if (value.containsKey(key))
                object(value.get(key))
                        .forEach(
                                (field, bool) -> {
                                    if (!(bool instanceof Boolean))
                                        throw ApiException.invalid("确认项须为布尔值");
                                });
        return db.transaction(
                () -> {
                    Context context = owned(user, id);
                    CooperationService.Plan plan = context.plan;
                    Map<String, Object> device = context.device;
                    GatewayState state = context.state;
                    if (Set.of("retry", "skip", "verify").contains(action)) {
                        String code =
                                Validation.identity(
                                        map(
                                                "device_code",
                                                value.get("device_code"),
                                                "deviceId",
                                                value.get("deviceCode")),
                                        null);
                        if (plan.nodes().stream()
                                .noneMatch(node -> code.equals(node.get("target_device_code"))))
                            throw new ApiException(409, "task_identity_mismatch", "设备不属于当前布设任务");
                        String type =
                                code.equals(device.get("device_code"))
                                        ? "master_cone"
                                        : "slave_cone";
                        if (!type.equals(value.getOrDefault("device_type", type)))
                            throw ApiException.invalid("操作设备类别与任务成员不一致");
                        value.remove("deviceCode");
                        value.putAll(map("device_code", code, "device_type", type));
                    }
                    String key =
                            string(
                                    value,
                                    "commandId",
                                    string(
                                            value,
                                            "requestId",
                                            string(value, "skipRequestId", null)));
                    if (!Set.of("verify", "pause").contains(action)
                            && (key == null || key.isEmpty() || key.length() > 128))
                        throw ApiException.invalid("操作需要有效幂等请求编号");
                    String digest =
                            LegacyCryptography.sha256(
                                    compactAscii(map("action", action, "value", value)));
                    Map<String, Object> actions =
                            object(plan.data.computeIfAbsent("actions", unused -> map()));
                    if (key != null && actions.get(key) instanceof Map<?, ?> previous) {
                        if (!digest.equals(previous.get("digest")))
                            throw new ApiException(409, "idempotency_conflict", "同一请求编号内容不一致");
                        if (action.equals("pause"))
                            cooperation.intervention().close(plan, device, state, "manual_stop");
                        Map<String, Object> cached =
                                action.equals("pause")
                                        ? projection.snapshot(plan)
                                        : copy(object(previous.get("response")));
                        for (Map<String, Object> member : objects(cached.get("devices"))) {
                            Map<String, Object> registered =
                                    devices.byCode((String) member.get("device_code"), false);
                            member.put(
                                    "binding_code",
                                    crypto.decryptBinding(
                                            (String) registered.get("device_code"),
                                            (String) registered.get("binding_code_ciphertext")));
                        }
                        store.save(state);
                        return new Response(action.equals("complete") ? 200 : 202, cached);
                    }
                    if (action.equals("start")) {
                        Map<String, Object> checks =
                                value.get("precheck") instanceof Map<?, ?> check
                                        ? object(check)
                                        : map();
                        if (!yes(value, "confirmed")
                                || !all(
                                        checks,
                                        "startLineConfirmed",
                                        "orderConfirmed",
                                        "safetyConfirmed"))
                            throw new ApiException(400, "precheck_required", "启动前须确认起点、设备顺序与现场安全");
                        cooperation.start(plan, device, state);
                    } else if (action.equals("verify")) {
                        if (!plan.state.equals("pending_verify")
                                || number(value, "revision", -1)
                                        != number(plan.data, "revision", 0))
                            throw new ApiException(409, "stale_revision", "请在动作结束后读取最新revision再核验");
                        Map<String, Object> node =
                                plan.nodes().stream()
                                        .filter(
                                                member ->
                                                        Objects.equals(
                                                                member.get("target_device_code"),
                                                                value.get("device_code")))
                                        .findFirst()
                                        .orElseThrow();
                        String result = Validation.choice(value, "result", null, "pass", "fail");
                        node.put(
                                "verify",
                                map(
                                        "state",
                                        result,
                                        "note",
                                        string(value, "note", ""),
                                        "verifiedAt",
                                        clock.millis()));
                        cooperation.persist(plan);
                    } else if (action.equals("complete")) {
                        if (!plan.state.equals("pending_verify")
                                || plan.nodes().stream()
                                        .anyMatch(
                                                node ->
                                                        !"pass"
                                                                .equals(
                                                                        object(node.get("verify"))
                                                                                .get("state"))))
                            throw new ApiException(409, "not_all_verified", "需完成全部设备或跳过处置核验");
                        plan.data.put("completedAt", clock.millis());
                        plan.state = "completed";
                        cooperation.persist(plan);
                    } else if (action.equals("pause")
                            && (CooperationService.DONE.contains(plan.state)
                                    || Set.of("ready", "paused", "pending_verify", "blocked")
                                            .contains(plan.state)))
                        cooperation.intervention().close(plan, device, state, "manual_stop");
                    else if (action.equals("pause")
                            && Set.of("preparing", "arming").contains(plan.state)
                            && !plan.distance()) cooperation.pauseStartup(plan, device, state);
                    else if (action.equals("resume")
                            && yes(plan.data, "startup_suspended")
                            && !plan.distance()) {
                        if (!yes(value, "confirmed")) throw ApiException.invalid("恢复前须确认现场安全");
                        cooperation.resumeStartup(plan, device, state);
                    } else {
                        if (action.equals("resume") && !yes(value, "confirmed"))
                            throw new ApiException(400, "confirmation_required", "恢复前须确认现场安全");
                        if (Set.of("retry", "skip").contains(action)) {
                            Map<String, Object> node = plan.current();
                            if (!Objects.equals(
                                    value.get("device_code"), node.get("target_device_code")))
                                throw new ApiException(
                                        409, "task_identity_mismatch", "操作目标不是当前阻断设备");
                            if (action.equals("retry")) {
                                if ("report".equals(value.get("type")))
                                    throw new ApiException(
                                            409,
                                            "report_retry_not_supported",
                                            "本版按完成停车接力，不支持间距报告重试");
                                if (!"start_command".equals(value.get("type"))
                                        || !Arrays.asList(
                                                        node.get("task_id"),
                                                        node.get("control_id"),
                                                        node.get("arm_id"))
                                                .contains(value.get("originalCommandId")))
                                    throw new ApiException(
                                            409, "task_identity_mismatch", "重试需引用当前步骤的原指令");
                            } else {
                                Map<String, Object> checks =
                                        value.get("confirmations") instanceof Map<?, ?> check
                                                ? object(check)
                                                : map();
                                if (string(value, "reason", "").isEmpty()
                                        || string(value, "disposition", "").isEmpty()
                                        || !all(
                                                checks,
                                                "deviceStoppedOrRemoved",
                                                "nextPathSafe",
                                                "understandException"))
                                    throw new ApiException(
                                            400, "skip_confirmation_required", "跳过需要处置方式和三项现场安全确认");
                                plan.data.put("skipEvidence", copy(value));
                            }
                        }
                        if (value.containsKey("position_confirmed")
                                && value.containsKey("positionConfirmed")
                                && !Objects.equals(
                                        value.get("position_confirmed"),
                                        value.get("positionConfirmed")))
                            throw ApiException.invalid("位置确认字段不一致");
                        cooperation.control(
                                plan,
                                device,
                                state,
                                action.equals("abort") ? "stop" : action,
                                false,
                                false,
                                yes(value, "position_confirmed")
                                        || yes(value, "positionConfirmed"));
                    }
                    Map<String, Object> result = projection.snapshot(plan);
                    if (action.equals("start"))
                        result.put(
                                "commandId",
                                plan.data.getOrDefault(
                                        "group_command_id", plan.nodes().getFirst().get("arm_id")));
                    if (action.equals("verify"))
                        result.put(
                                "verify",
                                plan.nodes().stream()
                                        .filter(
                                                node ->
                                                        Objects.equals(
                                                                node.get("target_device_code"),
                                                                value.get("device_code")))
                                        .findFirst()
                                        .orElseThrow()
                                        .get("verify"));
                    if (key != null) {
                        Map<String, Object> cached = copy(result);
                        objects(cached.get("devices"))
                                .forEach(member -> member.remove("binding_code"));
                        actions = object(plan.data.computeIfAbsent("actions", unused -> map()));
                        actions.put(key, map("digest", digest, "response", cached));
                        db.execute(
                                "UPDATE cooperation_plans SET data=?::jsonb WHERE id=?",
                                write(plan.data),
                                plan.id);
                    }
                    store.save(state);
                    return new Response(
                            Set.of("verify", "complete").contains(action) ? 200 : 202, result);
                });
    }

    private static boolean all(Map<String, Object> body, String... keys) {
        return Arrays.stream(keys).allMatch(key -> yes(body, key));
    }

    public Map<String, Object> manual(
            Principal user, String id, String action, Map<String, Object> body) {
        Validation.fields(
                body, "commandId", "sessionId", "seq", "device_code", "device_type", "dir");
        Validation.text(body, "commandId", 1, 128, false);
        if (!Set.of("move", "stop").contains(action))
            throw new ApiException(404, "unknown_action", "操作不存在");
        if (action.equals("move"))
            Validation.choice(body, "dir", null, "fwd", "back", "left", "right");
        return db.transaction(
                () -> {
                    Context context = owned(user, id);
                    CooperationService.Plan plan = context.plan;
                    String code = Validation.code(body, "device_code");
                    Map<String, Object> node =
                            plan.nodes().stream()
                                    .filter(member -> code.equals(member.get("target_device_code")))
                                    .findFirst()
                                    .orElseThrow(
                                            () ->
                                                    new ApiException(
                                                            404, "not_found", "设备不属于当前布设任务"));
                    String expected =
                            code.equals(context.device.get("device_code"))
                                    ? "master_cone"
                                    : "slave_cone";
                    if (!expected.equals(body.get("device_type")))
                        throw ApiException.invalid("设备类别与任务记录不一致");
                    boolean ignored =
                            cooperation
                                    .intervention()
                                    .manual(plan, context.device, context.state, action, body);
                    Map<String, Object>
                            raw = targets.status(context.device, context.state, code, false),
                            lease =
                                    plan.data.get("_manual") instanceof Map<?, ?> value
                                            ? object(value)
                                            : map();
                    Map<String, Object> progressRaw =
                            plan.data.get("pause_status") instanceof Map<?, ?> paused
                                            && paused.get(code) instanceof Map<?, ?> snapshot
                                    ? object(snapshot)
                                    : raw;
                    double travelled = DeploymentRoutes.distance(node, progressRaw).travelled();
                    if (code.equals(context.device.get("device_code"))
                            && yes(plan.data, "distance_observed"))
                        travelled =
                                Math.min(
                                        ((Number) node.getOrDefault("targetM", 0)).doubleValue(),
                                        Math.max(
                                                0,
                                                ((Number)
                                                                        plan.data.getOrDefault(
                                                                                "leader_travelled_cm",
                                                                                0))
                                                                .doubleValue()
                                                        / 100));
                    boolean motion =
                            yes(raw, "manual_active")
                                    || "paused"
                                                    .equals(
                                                            targets.groupReport(context.state)
                                                                    .get("state"))
                                            && yes(raw, "moving");
                    store.save(context.state);
                    return map(
                            "deploymentId",
                            plan.id,
                            "state",
                            Map.of("pause_pending", "pausing", "resume_pending", "resuming")
                                    .getOrDefault(plan.state, plan.state),
                            "device_code",
                            code,
                            "traveledM",
                            travelled,
                            "targetM",
                            node.getOrDefault("targetM", 0),
                            "phase",
                            plan.state.equals("paused")
                                    ? "stopped"
                                    : raw.getOrDefault("deployment_state", "not_started"),
                            "poseAvailable",
                            false,
                            "manualActive",
                            motion
                                    || cooperation.intervention().remaining(lease) > 0
                                            && code.equals(lease.get("code")),
                            "manualSupported",
                            plan.distance() && targets.interventionSupported(context.state),
                            "manualMotionActive",
                            motion,
                            "ignored",
                            ignored);
                });
    }
}
