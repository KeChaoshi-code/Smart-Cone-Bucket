package cn.riskplatform.domain;

import static cn.riskplatform.common.Json.*;

import cn.riskplatform.common.*;
import cn.riskplatform.config.RuntimeIdentity;
import cn.riskplatform.gateway.*;
import cn.riskplatform.persistence.Database;
import cn.riskplatform.security.*;

import java.time.Clock;
import java.util.*;

/** Translate existing App actions without inventing route, motor or recovery capability. */
public final class AppCommands {
    private final Database db;
    private final GatewayEngine gateway;
    private final GatewayStore store;
    private final AppDeviceService app;
    private final CommandQueue commands;
    private final RuntimeIdentity runtime;
    private final Clock clock;

    public AppCommands(
            Database db,
            GatewayEngine gateway,
            GatewayStore store,
            AppDeviceService app,
            CommandQueue commands,
            RuntimeIdentity runtime,
            Clock clock) {
        this.db = db;
        this.gateway = gateway;
        this.store = store;
        this.app = app;
        this.commands = commands;
        this.runtime = runtime;
        this.clock = clock;
    }

    private static Map<String, Object> context(Map<String, Object> command) {
        if (command == null) return map();
        Map<String, Object> payload = object(command.get("payload"));
        return payload.get("_app") instanceof Map<?, ?> value ? object(value) : map();
    }

    private static ApiException denied(String code, String message) {
        return new ApiException(409, code, message);
    }

    public Map<String, Object> execute(Principal user, Map<String, Object> input) {
        Map<String, Object> value = copy(input);
        String code = Validation.identity(value, null);
        for (String key : List.of("type", "kind", "mode", "light", "dir", "direction", "action"))
            if (value.get(key) instanceof String text)
                value.put(key, text.toLowerCase(Locale.ROOT));
        String type = Validation.text(value, "type", 1, 64, false);
        return db.transaction(
                () -> {
                    if (Set.of("move", "manual_stop").contains(type))
                        for (Map<String, Object> plan :
                                db.rows(
                                        "SELECT gateway_id,data FROM cooperation_plans WHERE state"
                                                + " NOT IN ('completed','aborted','cancelled')"))
                            if (objects(object(plan.get("data")).get("nodes")).stream()
                                    .anyMatch(
                                            node -> code.equals(node.get("target_device_code")))) {
                                String master =
                                        (String)
                                                db.one(
                                                                "SELECT device_code FROM devices"
                                                                        + " WHERE id=?",
                                                                plan.get("gateway_id"))
                                                        .get("device_code");
                                gateway.owned(user, master, false, true);
                                throw denied("deployment_managed", "设备由布设任务管理，请使用布设接口");
                            }
                    Map<String, Object> device = gateway.owned(user, code, false, true);
                    GatewayState state = store.get(number(device, "id", 0));
                    state.requireOnline(runtime, clock);
                    List<Map<String, Object>> history = commands.history(state.deviceId);
                    Map<String, Object> task = app.latestTask(state.deviceId),
                            taskMeta = context(task);
                    boolean locked =
                            yes(state.status, "_cloud_app_estop_locked")
                                    || "local_locked".equals(state.status.get("device_state"));
                    if (locked
                            && Set.of("move", "task_start", "recover", "segment_confirm")
                                    .contains(type)) throw denied("estop_locked", "设备安全停止锁定中，请先解锁");
                    if (type.equals("resume") && !locked) throw denied("not_locked", "设备未处于急停锁定中");
                    boolean unfinished =
                            task != null
                                    && !yes(taskMeta, "cancelled")
                                    && (yes(taskMeta, "manual_task")
                                            || Set.of("queued", "accepted")
                                                    .contains(commands.effective(task))
                                            || "completed".equals(task.get("status"))
                                                    && taskMeta.get("remaining_segments")
                                                            instanceof List<?> remaining
                                                    && !remaining.isEmpty());
                    if (Set.of("task_cancel", "task_complete").contains(type)
                            && (task == null
                                    || !Set.of("queued", "accepted", "completed")
                                                    .contains(commands.effective(task))
                                            && !yes(taskMeta, "manual_task")
                                    || yes(taskMeta, "cancelled")))
                        throw denied("no_task", "没有可取消或确认的任务");
                    if (type.equals("task_start") && unfinished)
                        throw denied("task_running", "已有任务正在执行或等待确认");
                    if (type.equals("task_cancel") && !unfinished)
                        throw denied("no_task", "没有运行中或等待确认的任务");
                    if (type.equals("odo_reset")
                            && (unfinished
                                    || state.hold != null
                                    || yes(state.status, "moving")
                                    || locked
                                            && history.stream()
                                                    .anyMatch(
                                                            row ->
                                                                    "disarm"
                                                                                    .equals(
                                                                                            row.get(
                                                                                                    "action"))
                                                                            && Set.of(
                                                                                            "queued",
                                                                                            "accepted")
                                                                                    .contains(
                                                                                            row.get(
                                                                                                    "status")))))
                        throw denied("busy", "请先停车并结束任务，等待设备确认安全停止后再清零里程");
                    if (type.equals("move") && unfinished && !yes(taskMeta, "manual_task")
                            || type.equals("manual_stop")
                                    && (unfinished && !yes(taskMeta, "manual_task")
                                            || "deploying"
                                                    .equals(state.status.get("deployment_state"))))
                        throw denied("unsupported_manual_pause", "当前固件不支持自动任务中暂停微调续跑，请先stop取消任务");
                    String client = string(value, "client_id", string(value, "clientId", null));
                    Object sequence = value.getOrDefault("request_seq", value.get("requestSeq"));
                    if (client == null) {
                        client =
                                LegacyCryptography.sha256(
                                                "app:"
                                                        + user.id()
                                                        + ":"
                                                        + (user.sessionId() == null
                                                                ? "legacy"
                                                                : user.sessionId()))
                                        .substring(0, 32);
                        Map<String, Object> previous =
                                state.clients.get(client) instanceof Map<?, ?> old
                                        ? object(old)
                                        : map();
                        sequence = number(previous, "seq", 0) + 1;
                    }
                    Map<String, Object>
                            packet =
                                    map(
                                            "client_id",
                                            client,
                                            "request_seq",
                                            sequence,
                                            "pwm",
                                            value.getOrDefault("pwm", 70),
                                            "duration_ms",
                                            value.getOrDefault(
                                                    "durationMs",
                                                    value.getOrDefault("duration_ms", 500))),
                            metadata = map();
                    if (type.equals("move")) {
                        String action =
                                string(
                                        value,
                                        "dir",
                                        string(value, "direction", string(value, "action", "")));
                        action =
                                Map.of("fwd", "forward", "back", "backward")
                                        .getOrDefault(action, action);
                        if (!FirmwareProtocol.MOTION.contains(action))
                            throw ApiException.invalid("move需要有效direction");
                        packet.put("action", action);
                        if (!yes(state.status, "armed")) {
                            Map<String, Object>
                                    motion =
                                            select(
                                                    FirmwareProtocol.command(packet),
                                                    "action",
                                                    "pwm",
                                                    "duration_ms"),
                                    pending = null;
                            for (Map<String, Object> row : history)
                                if ("arm".equals(row.get("action"))
                                        && number(row, "user_id", 0) == user.id()
                                        && "queued".equals(row.get("status"))
                                        && instant(row.get("expires_at")).isAfter(clock.instant())
                                        && context(row).get("next_motion") != null
                                        && client.equals(context(row).get("motion_client"))
                                        && !yes(context(row), "cancelled")) {
                                    pending = row;
                                    break;
                                }
                            if (pending != null) {
                                gateway.validateClient(state, user, packet);
                                Map<String, Object> payload = object(pending.get("payload"));
                                object(payload.get("_app")).put("next_motion", motion);
                                commands.updatePayload(pending, payload);
                                state.clients.put(
                                        client, map("seq", sequence, "user_id", user.id()));
                                store.save(state);
                                return map(
                                        "accepted",
                                        true,
                                        "cmdId",
                                        pending.get("id"),
                                        "commandId",
                                        pending.get("id"),
                                        "device_code",
                                        code);
                            }
                            metadata.putAll(map("next_motion", motion, "motion_client", client));
                            if (yes(taskMeta, "manual_task") && !yes(taskMeta, "cancelled"))
                                for (String key :
                                        List.of(
                                                "manual_task",
                                                "id",
                                                "kind",
                                                "lane",
                                                "targetM",
                                                "segments"))
                                    if (taskMeta.containsKey(key))
                                        metadata.put(key, taskMeta.get(key));
                            packet.put("action", "arm");
                        }
                    } else if (Set.of(
                                    "stop",
                                    "manual_stop",
                                    "task_complete",
                                    "task_cancel",
                                    "estop",
                                    "resume",
                                    "odo_reset")
                            .contains(type)) {
                        packet.put(
                                "action",
                                Map.of(
                                                "manual_stop",
                                                "stop",
                                                "task_complete",
                                                "stop",
                                                "task_cancel",
                                                "stop",
                                                "estop",
                                                "disarm",
                                                "resume",
                                                "arm",
                                                "odo_reset",
                                                "reset_encoders")
                                        .getOrDefault(type, type));
                        metadata.put("app_action", type);
                        if (type.equals("task_complete"))
                            metadata.put("completion_of", task.get("id"));
                    } else if (type.equals("light")) {
                        if (value.containsKey("mode"))
                            throw denied("unsupported_light_mode", "当前固件仅支持灯光自检及自动灯效");
                        Map<String, Object> result = gateway.lighting(user, code, false);
                        result.putAll(
                                map(
                                        "accepted",
                                        true,
                                        "cmdId",
                                        result.get("command_id"),
                                        "commandId",
                                        result.get("command_id")));
                        return result;
                    } else if (Set.of("task_start", "recover", "segment_confirm").contains(type)) {
                        String actualType =
                                type.equals("task_start") && "recover".equals(value.get("kind"))
                                        ? "recover"
                                        : type;
                        metadata = prepareRoute(user, device, state, actualType, value, packet);
                    } else throw denied("unsupported_command", "当前设备协议不支持此命令");
                    Map<String, Object> result = gateway.queue(user, code, packet, false, metadata);
                    result.putAll(
                            map(
                                    "cmdId",
                                    result.get("command_id"),
                                    "commandId",
                                    result.get("command_id"),
                                    "accepted",
                                    true,
                                    "device_code",
                                    code,
                                    "deviceId",
                                    code));
                    return result;
                });
    }

    private Map<String, Object> prepareRoute(
            Principal user,
            Map<String, Object> device,
            GatewayState state,
            String type,
            Map<String, Object> value,
            Map<String, Object> packet) {
        Map<String, Object> previous = null, inherited = map();
        if (type.equals("task_start") && value.get("mode") != null)
            Validation.choice(value, "mode", null, "auto", "segment_confirm");
        if (value.get("light") != null)
            Validation.choice(value, "light", null, "off", "on", "blink");
        if (type.equals("segment_confirm")) {
            previous =
                    db.one(
                            "SELECT * FROM gateway_commands WHERE device_id=? AND action='deploy'"
                                    + " ORDER BY created_at DESC,seq DESC LIMIT 1",
                            state.deviceId);
            inherited = context(previous);
            if (previous == null
                    || number(previous, "user_id", 0) != user.id()
                    || !"completed".equals(previous.get("status"))
                    || !(inherited.get("remaining_segments") instanceof List<?> remaining)
                    || remaining.isEmpty()
                    || yes(inherited, "cancelled"))
                throw denied("segment_not_awaiting_confirmation", "当前没有等待确认的下一段");
            if (value.get("taskId") != null
                    && !Objects.equals(value.get("taskId"), inherited.get("id")))
                throw denied("task_identity_mismatch", "确认的任务与当前任务不一致");
        }
        Map<String, Object> laneValue =
                map("lane", value.getOrDefault("lane", inherited.get("lane")));
        if (type.equals("recover") && laneValue.get("lane") == null) {
            Map<String, Object> completed = completed(state.deviceId);
            laneValue.put("lane", context(completed).get("lane"));
        }
        Object lane = AppRecords.lane(laneValue);
        if (type.equals("task_start") && "manual".equals(value.get("kind"))) {
            packet.put("action", yes(state.status, "armed") ? "ping" : "arm");
            return map(
                    "id",
                    identity(value),
                    "kind",
                    "manual",
                    "manual_task",
                    true,
                    "lane",
                    lane,
                    "targetM",
                    0,
                    "segments",
                    List.of());
        }
        if (type.equals("task_start") && "one_touch".equals(value.get("kind")))
            throw denied("unsupported_task_plan", "固件不支持独立灯光倒计时生命周期，请使用fixed_distance或标准steps");
        Object steps = value.get("steps");
        List<Map<String, Object>> flat = null;
        List<Object> remaining = new ArrayList<>();
        if (type.equals("task_start") && "fixed_distance".equals(value.get("kind"))) {
            steps = fixed(value, !"segment_confirm".equals(value.get("mode")));
            flat =
                    value.get("segments") instanceof List<?> list && !list.isEmpty()
                            ? objects(list)
                            : List.of(map("action", "fwd", "value", value.get("targetM")));
        }
        if (type.equals("segment_confirm")) {
            List<?> batches = (List<?>) inherited.get("remaining_segments");
            steps = batches.getFirst();
            remaining.addAll(batches.subList(1, batches.size()));
        } else if (flat != null && "segment_confirm".equals(value.get("mode"))) {
            List<List<Map<String, Object>>> batches =
                    flat.stream()
                            .map(segment -> fixed(map("segments", List.of(segment)), true))
                            .toList();
            steps = batches.getFirst();
            remaining.addAll(batches.subList(1, batches.size()));
        } else if (type.equals("task_start")
                && Set.of("segmented", "segments", "segmented_route")
                        .contains(string(value, "kind", ""))) {
            List<?> batches =
                    value.get("segments") instanceof List<?> segments
                            ? segments
                            : steps instanceof List<?> list
                                    ? list.stream().map(List::of).toList()
                                    : List.of();
            if (batches.isEmpty() || batches.size() > 12)
                throw ApiException.invalid("分段任务需要1～12个steps数组");
            List<List<Map<String, Object>>> validated =
                    batches.stream().map(AppCommands::route).toList();
            steps = validated.getFirst();
            remaining.addAll(validated.subList(1, validated.size()));
        }
        if (type.equals("recover")) {
            previous = completed(state.deviceId);
            if (previous == null || objects(object(previous.get("payload")).get("steps")).isEmpty())
                throw denied("recovery_route_unavailable", "没有已完成且可反向回收的路线");
            if (yes(context(previous), "recover"))
                throw denied("already_home", "上一条回收路线已完成，请勿重复回收");
            if (steps == null) {
                List<Map<String, Object>> original =
                        objects(object(previous.get("payload")).get("steps"));
                if (db.count(
                                        "SELECT count(*) FROM gateway_commands WHERE device_id=?"
                                            + " AND action IN ('forward','backward','left','right')"
                                            + " AND created_at>?",
                                        state.deviceId,
                                        Database.timestamp(instant(previous.get("created_at"))))
                                > 0
                        || original.stream()
                                .anyMatch(
                                        step ->
                                                Set.of("left", "right")
                                                        .contains(step.get("action"))))
                    throw denied("recovery_route_required", "布设后手动位移或枢轴转弯不能精确倒放，请提供经现场确认的回收steps");
                List<Map<String, Object>> inverse = new ArrayList<>();
                for (Map<String, Object> step : original.reversed())
                    inverse.add(
                            map(
                                    "action",
                                    Map.of(
                                                    "forward",
                                                    "backward",
                                                    "backward",
                                                    "forward",
                                                    "wait",
                                                    "wait")
                                            .get(step.get("action")),
                                    "value",
                                    step.get("value")));
                steps = inverse;
            }
        } else if (steps == null && "fixed_distance".equals(value.get("kind")))
            steps = fixed(value, true);
        if (!(steps instanceof List<?> list) || list.isEmpty() || list.size() > 12)
            throw denied("unsupported_task_plan", "固件需要1～12段明确steps，不能根据未知路线编造任务");
        List<Map<String, Object>> route = route(steps);
        Map<String, Object> metadata =
                map(
                        "id",
                        inherited.getOrDefault("id", identity(value)),
                        "kind",
                        inherited.getOrDefault(
                                "kind",
                                value.getOrDefault(
                                        "kind",
                                        type.equals("recover") ? "recover" : "custom_route")),
                        "lane",
                        lane,
                        "recover",
                        type.equals("recover"),
                        "remaining_segments",
                        remaining,
                        "segment_index",
                        number(inherited, "segment_index", 0) + 1,
                        "segment_total",
                        inherited.getOrDefault("segment_total", remaining.size() + 1));
        for (String key :
                List.of(
                        "segments",
                        "segment_spans",
                        "targetM",
                        "requested_mode",
                        "requested_light"))
            if (inherited.containsKey(key)) metadata.put(key, inherited.get(key));
        if (flat != null) {
            List<Map<String, Object>> segments = new ArrayList<>();
            List<List<Integer>> spans = new ArrayList<>();
            int cursor = 0;
            double total = 0;
            for (Map<String, Object> segment : flat) {
                Map<String, Object> item = copy(segment);
                item.put("action", item.get("action").toString().toLowerCase(Locale.ROOT));
                segments.add(item);
                if (Set.of("fwd", "forward").contains(item.get("action")))
                    total += ((Number) item.get("value")).doubleValue();
                int count = fixed(map("segments", List.of(item)), false).size();
                spans.add(List.of(cursor, cursor + count));
                cursor += count;
            }
            metadata.putAll(map("segments", segments, "targetM", total, "segment_spans", spans));
        }
        for (String key : List.of("mode", "light"))
            if (value.get(key) instanceof String text) metadata.put("requested_" + key, text);
        if (type.equals("segment_confirm")) {
            Map<String, Object> payload = object(previous.get("payload"));
            object(payload.get("_app")).put("remaining_segments", List.of());
            commands.updatePayload(previous, payload);
        }
        if (yes(state.status, "armed")) packet.putAll(map("action", "deploy", "steps", route));
        else {
            packet.put("action", "arm");
            metadata.put("next_steps", route);
        }
        return metadata;
    }

    private Map<String, Object> completed(long id) {
        return db.one(
                "SELECT * FROM gateway_commands WHERE device_id=? AND action='deploy' AND"
                        + " status='completed' ORDER BY created_at DESC,seq DESC LIMIT 1",
                id);
    }

    private static String identity(Map<String, Object> value) {
        String id =
                value.get("id") == null
                        ? LegacyCryptography.identifier()
                        : value.get("id").toString();
        return id.substring(0, Math.min(128, id.length()));
    }

    public static List<Map<String, Object>> fixed(Map<String, Object> value, boolean budget) {
        if (!value.containsKey("segments")
                || value.get("segments") instanceof List<?> list && list.isEmpty()) {
            if (value.get("steps") != null) throw ApiException.invalid("targetM不能与标准steps混用");
            return distance(value.get("targetM"), 100);
        }
        if (value.get("steps") != null) throw ApiException.invalid("米制segments不能与steps混用");
        List<Map<String, Object>> segments = objects(value.get("segments"));
        if (segments.isEmpty() || segments.size() > 10)
            throw ApiException.invalid("fixed_distance需要1～10项平面segments");
        List<Map<String, Object>> result = new ArrayList<>();
        long cm = 0;
        for (Map<String, Object> segment : segments) {
            Validation.fields(segment, "action", "value");
            String action =
                    Validation.text(segment, "action", 1, 16, false).toLowerCase(Locale.ROOT);
            if (Set.of("fwd", "forward").contains(action)) {
                List<Map<String, Object>> steps = distance(segment.get("value"), 50);
                cm += steps.stream().mapToLong(step -> number(step, "value", 0)).sum();
                result.addAll(steps);
            } else if (action.equals("turn")) {
                double angle = Validation.number(segment, "value", -180, 180);
                if (Math.abs(angle) < 5 || angle != Math.rint(angle))
                    throw ApiException.invalid("turn须为±5～180度整数");
                result.add(
                        map(
                                "action",
                                angle < 0 ? "left" : "right",
                                "value",
                                (int) Math.abs(angle)));
            } else throw ApiException.invalid("米制segments仅支持fwd/forward或turn");
        }
        if (value.get("targetM") != null
                && (long) Math.rint(Validation.number(value, "targetM", 0, 200) * 100) != cm)
            throw ApiException.invalid("targetM与segments总距离不一致");
        if (cm > 20000) throw ApiException.invalid("多段前进总距离不能超过200米");
        if (budget && (result.size() > 12 || FirmwareProtocol.budget(result) > 120000)) {
            String seconds =
                    java.math.BigDecimal.valueOf(FirmwareProtocol.budget(result), 3)
                            .stripTrailingZeros()
                            .toPlainString();
            throw denied(
                    "route_exceeds_firmware_budget",
                    "任务距离已成功解析；转换后共"
                            + result.size()
                            + "步，固件时长预算"
                            + seconds
                            + "秒，超过单条路线12步或120秒限制。请缩短距离，或使用分段任务逐段确认执行");
        }
        return result;
    }

    private static List<Map<String, Object>> route(Object value) {
        List<Map<String, Object>> steps = FirmwareProtocol.steps(value, false);
        if (FirmwareProtocol.budget(steps) > 120000)
            throw denied("route_exceeds_firmware_budget", "当前固件整条路线时长预算不能超过 120 秒");
        return steps;
    }

    private static List<Map<String, Object>> distance(Object value, int maximum) {
        double metres = Validation.number(map("value", value), "value", Double.MIN_VALUE, maximum);
        long cm = (long) Math.rint(metres * 100);
        if (cm < 1) throw ApiException.invalid("目标距离小于固件1cm分辨率");
        List<Map<String, Object>> steps = new ArrayList<>();
        while (cm > 0) {
            long amount = Math.min(cm, 500);
            steps.add(map("action", "forward", "value", amount));
            cm -= amount;
        }
        return steps;
    }
}
