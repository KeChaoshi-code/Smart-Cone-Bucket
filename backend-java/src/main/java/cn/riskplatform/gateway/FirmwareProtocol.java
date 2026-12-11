package cn.riskplatform.gateway;

import static cn.riskplatform.common.Json.*;

import cn.riskplatform.common.*;

import java.util.*;

/** The deployed direct-JSON v1 contract, including firmware extension fields. */
public final class FirmwareProtocol {
    public static final long UINT32 = 4_294_967_295L;
    public static final Set<String> MOTION = Set.of("forward", "backward", "left", "right");
    public static final Set<String> TASK = Set.of("pause", "resume", "retry", "skip", "rejoin");
    public static final Set<String> TERMINAL =
            Set.of("completed", "rejected", "stopped", "expired", "cancelled");
    public static final Set<String> WIRE =
            Set.of(
                    "pwm",
                    "duration_ms",
                    "steps",
                    "hold",
                    "target_device_code",
                    "target_boot_id",
                    "task_revision",
                    "task_phase",
                    "planned_spacing_cm",
                    "task_id",
                    "launch_distance_cm",
                    "slave_task_id",
                    "slave_boot_id",
                    "slave_task_revision",
                    "slave_steps",
                    "slave_pwm",
                    "direction",
                    "position_confirmed");

    private FirmwareProtocol() {}

    public static Map<String, Object> exchange(Map<String, Object> packet) {
        Validation.identity(packet, null);
        Validation.choice(
                packet, "device_type", "master_cone", "master_cone", "triangle", "slave_cone");
        Validation.hex(packet, "boot_id", 16);
        Validation.integer(packet, "request_seq", 1, UINT32);
        Validation.hex(packet, "nonce", 16);
        Map<String, Object> status = object(packet.get("status"));
        Validation.integer(status, "uptime_ms", 0, UINT32);
        Validation.bool(status, "armed");
        Validation.bool(status, "moving");
        Validation.choice(
                status, "action", null, "stopped", "forward", "backward", "left", "right");
        Validation.integer(status, "e1", Integer.MIN_VALUE, Integer.MAX_VALUE);
        Validation.integer(status, "e2", Integer.MIN_VALUE, Integer.MAX_VALUE);
        if (status.get("location") != null) location(object(status.get("location")));
        List<Map<String, Object>> slaves = objects(status.get("slaves"));
        if (slaves.size() > 1) throw ApiException.invalid("当前固件最多上报一只从桶");
        for (Map<String, Object> slave : slaves) {
            Validation.code(slave, "device_code");
            Validation.choice(slave, "device_type", null, "slave_cone");
            Validation.bool(slave, "online");
            if (slave.get("boot_id") != null) Validation.hex(slave, "boot_id", 8);
            if (slave.containsKey("task_revision"))
                Validation.integer(slave, "task_revision", 0, UINT32);
            if (slave.containsKey("armed")) Validation.bool(slave, "armed");
            if (slave.containsKey("moving")) Validation.bool(slave, "moving");
            if (slave.containsKey("task_id")) Validation.text(slave, "task_id", 0, 32, false);
            slave.putIfAbsent("armed", false);
            slave.putIfAbsent("moving", false);
            slave.putIfAbsent("task_id", "");
            slave.putIfAbsent("task_revision", 0);
        }
        status.put("slaves", slaves);
        if (packet.get("event") != null) receipt(object(packet.get("event")), false);
        if (packet.get("events") != null) {
            List<Map<String, Object>> events = objects(packet.get("events"));
            if (events.size() > 2) throw ApiException.invalid("事件批次最多两条");
            events.forEach(event -> receipt(event, true));
        }
        if (packet.containsKey("event_base")) Validation.integer(packet, "event_base", 0, UINT32);
        if (packet.get("binding_code") != null)
            Validation.text(packet, "binding_code", 1, 128, false);
        return packet;
    }

    public static void location(Map<String, Object> location) {
        Validation.number(location, "latitude", -90, 90);
        Validation.number(location, "longitude", -180, 180);
        Validation.time(location, "recorded_at");
        Validation.choice(location, "coordinate_system", "WGS84", "WGS84");
        if (location.containsKey("fix_age_ms"))
            Validation.integer(location, "fix_age_ms", 0, Long.MAX_VALUE);
    }

    private static void receipt(Map<String, Object> event, boolean replay) {
        Validation.fields(
                event,
                replay
                        ? new String[] {
                            "command_id",
                            "action",
                            "status",
                            "reason",
                            "event_seq",
                            "target_device_code",
                            "task_revision"
                        }
                        : new String[] {"command_id", "action", "status", "reason"});
        Validation.hex(event, "command_id", 32);
        Validation.text(event, "action", 0, 32, false);
        Validation.choice(event, "status", null, "accepted", "completed", "rejected", "stopped");
        if (event.containsKey("reason")) Validation.text(event, "reason", 0, 256, false);
        if (replay) {
            Validation.integer(event, "event_seq", 1, UINT32);
            Validation.code(event, "target_device_code");
            Validation.integer(event, "task_revision", 0, UINT32);
        }
    }

    public static List<Map<String, Object>> steps(Object value) {
        return steps(value, true);
    }

    public static List<Map<String, Object>> steps(Object value, boolean enforceBudget) {
        List<Map<String, Object>> steps = objects(value);
        if (steps.isEmpty() || steps.size() > 12) throw ApiException.invalid("路线需要1～12个步骤");
        for (Map<String, Object> step : steps) {
            Validation.fields(step, "action", "value");
            String action =
                    Validation.choice(
                            step, "action", null, "forward", "backward", "left", "right", "wait");
            Validation.integer(
                    step,
                    "value",
                    action.equals("wait") ? 100 : 1,
                    action.equals("wait")
                            ? 10_000
                            : Set.of("left", "right").contains(action) ? 180 : 500);
        }
        if (enforceBudget && budget(steps) > 120_000) throw ApiException.invalid("路线总预算不能超过120秒");
        return steps;
    }

    public static long budget(List<Map<String, Object>> steps) {
        long total = 0;
        for (Map<String, Object> step : steps) {
            long value = number(step, "value", 0);
            String action = (String) step.get("action");
            total +=
                    (action.equals("wait")
                                    ? value
                                    : Math.max(
                                            Set.of("left", "right").contains(action)
                                                    ? 5000
                                                    : 12_000,
                                            value * 120))
                            + 100;
        }
        return total;
    }

    public static Map<String, Object> command(Map<String, Object> input) {
        Validation.fields(
                input,
                "action",
                "pwm",
                "duration_ms",
                "client_id",
                "request_seq",
                "mode",
                "phase",
                "hold_id",
                "steps",
                "target_device_code",
                "task_id",
                "task_phase",
                "task_revision",
                "planned_spacing_cm",
                "launch_distance_cm",
                "slave_steps",
                "slave_pwm",
                "direction",
                "position_confirmed");
        Map<String, Object> body = new LinkedHashMap<>(input);
        String action =
                Validation.choice(
                        body,
                        "action",
                        null,
                        "ping",
                        "arm",
                        "stop",
                        "disarm",
                        "forward",
                        "backward",
                        "left",
                        "right",
                        "reset_encoders",
                        "snapshot",
                        "deploy",
                        "distance_deploy",
                        "pause",
                        "resume",
                        "jog",
                        "retry",
                        "skip",
                        "rejoin");
        Validation.hex(body, "client_id", 32);
        Validation.integer(body, "request_seq", 1, UINT32);
        body.putIfAbsent("pwm", 70);
        body.putIfAbsent("duration_ms", action.equals("jog") ? 200 : 500);
        Validation.integer(body, "pwm", 45, 140);
        Validation.integer(body, "duration_ms", 100, action.equals("jog") ? 500 : 2000);
        if (body.get("target_device_code") != null) Validation.code(body, "target_device_code");
        if (body.get("task_phase") != null)
            Validation.choice(body, "task_phase", null, "deployment", "recovery");
        if (body.get("task_revision") != null) Validation.integer(body, "task_revision", 0, UINT32);
        if (body.get("planned_spacing_cm") != null)
            Validation.integer(body, "planned_spacing_cm", 0, 500);
        if (body.get("mode") != null) {
            Validation.choice(body, "mode", null, "hold");
            String phase = Validation.choice(body, "phase", null, "start", "renew", "end");
            Validation.hex(body, "hold_id", 32);
            if (phase.equals("end") ? !action.equals("stop") : !MOTION.contains(action))
                throw ApiException.invalid("按住控制动作无效");
        } else if (body.get("phase") != null || body.get("hold_id") != null)
            throw ApiException.invalid("按住参数缺少 mode");
        if (Set.of("deploy", "distance_deploy").contains(action)) {
            steps(body.get("steps"));
            if (body.get("mode") != null) throw ApiException.invalid("路线不能使用遥控模式");
        } else if (body.get("steps") != null) throw ApiException.invalid("只有路线支持 steps");
        if (action.equals("distance_deploy")) {
            steps(body.get("slave_steps"));
            long launch = Validation.integer(body, "launch_distance_cm", 1, 500);
            long path =
                    objects(body.get("steps")).stream()
                            .filter(
                                    step ->
                                            Set.of("forward", "backward")
                                                    .contains(step.get("action")))
                            .mapToLong(step -> number(step, "value", 0))
                            .sum();
            if (launch > path) throw ApiException.invalid("主桶先行距离超过路线长度");
            if (body.get("slave_pwm") != null) Validation.integer(body, "slave_pwm", 45, 140);
        } else if (body.get("slave_steps") != null
                || body.get("launch_distance_cm") != null
                || body.get("slave_pwm") != null)
            throw ApiException.invalid("距离字段需要 distance_deploy");
        if (TASK.contains(action) || action.equals("jog")) {
            Validation.hex(body, "task_id", 32);
            if (body.get("mode") != null) throw ApiException.invalid("任务控制不能使用遥控模式");
        } else if (body.get("task_id") != null) throw ApiException.invalid("任务编号仅用于任务控制");
        if (action.equals("jog"))
            Validation.choice(
                    body, "direction", null, "forward", "backward", "left", "right", "stop");
        else if (body.get("direction") != null) throw ApiException.invalid("direction仅用于点动");
        if (body.get("position_confirmed") != null) {
            Validation.bool(body, "position_confirmed");
            if (!action.equals("resume")) throw ApiException.invalid("位置确认仅用于恢复");
        }
        body.values().removeIf(Objects::isNull);
        return body;
    }
}
