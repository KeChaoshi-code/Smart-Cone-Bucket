package cn.riskplatform.gateway;

import static cn.riskplatform.common.Json.*;

import cn.riskplatform.common.*;

import java.math.BigDecimal;
import java.util.*;

/**
 * Complete route compilation and explicitly labelled progress estimates; never timed simulated
 * motion.
 */
public final class DeploymentRoutes {
    private DeploymentRoutes() {}

    public static List<Map<String, Object>> normalize(
            Object turnsValue, Object turnValue, double length) {
        if (turnsValue != null && !(turnsValue instanceof List<?>))
            throw invalidTurn("turns必须为数组或null");
        List<Map<String, Object>> turns = objects(turnsValue);
        if (!turns.isEmpty() && turnValue != null) throw invalidTurn("turn与非空turns不能同时出现");
        if (turns.isEmpty() && turnValue != null) turns = List.of(object(turnValue));
        if (turns.size() > 5) throw invalidTurn("转弯不能超过5处");
        List<Map<String, Object>> result = new ArrayList<>();
        BigDecimal previous = BigDecimal.ZERO, end = BigDecimal.valueOf(length);
        for (Map<String, Object> turn : turns) {
            Validation.fields(turn, "dir", "atM", "deg");
            String direction = Validation.text(turn, "dir", 1, 5, false).toLowerCase(Locale.ROOT);
            if (!Set.of("left", "right").contains(direction))
                throw invalidTurn("转弯dir必须为left或right");
            double distance = Validation.number(turn, "atM", 0, length);
            BigDecimal point = BigDecimal.valueOf(distance);
            if (point.movePointRight(1).stripTrailingZeros().scale() > 0
                    || point.compareTo(previous) <= 0
                    || point.compareTo(end) >= 0) throw invalidTurn("转弯须为0.1米精度，满足0<atM<L并严格递增");
            if (turn.get("deg") != null && Validation.number(turn, "deg", 90, 90) != 90)
                throw invalidTurn("仅支持90度转弯");
            result.add(map("dir", direction, "atM", distance, "deg", 90.0));
            previous = point;
        }
        return result;
    }

    private static ApiException invalidTurn(String message) {
        return new ApiException(400, "invalid_turn", message);
    }

    public static List<Map<String, Object>> stored(Map<String, Object> data) {
        Map<String, Object> metadata =
                data.get("metadata") instanceof Map<?, ?> value ? object(value) : map();
        Object turns = metadata.get("turns");
        return normalize(
                turns,
                turns instanceof List<?> list && !list.isEmpty() ? null : metadata.get("turn"),
                metadata.get("L") instanceof Number length ? length.doubleValue() : 0);
    }

    public static List<Map<String, Object>> route(double metres, List<Map<String, Object>> turns) {
        BigDecimal centimetres = BigDecimal.valueOf(metres).movePointRight(2);
        if (centimetres.signum() <= 0
                || centimetres.stripTrailingZeros().scale() > 0
                || centimetres.compareTo(BigDecimal.valueOf(1_000_000)) > 0)
            throw new ApiException(400, "invalid_params", "目标距离必须为正数且精确到整数厘米");
        int target = centimetres.intValueExact(), previous = 0;
        List<Map<String, Object>> steps = new ArrayList<>();
        for (Map<String, Object> turn : turns) {
            int point =
                    BigDecimal.valueOf(((Number) turn.get("atM")).doubleValue())
                            .movePointRight(2)
                            .intValueExact();
            if (point >= target) break;
            forward(steps, point - previous);
            steps.add(map("action", turn.get("dir"), "value", 90));
            previous = point;
        }
        forward(steps, target - previous);
        if (steps.size() > 12 || FirmwareProtocol.budget(steps) > 120_000)
            throw new ApiException(
                    400, "route_budget_exceeded", "完整路线超出12段或120秒预算，请减少转弯或缩短路线；5次90度转弯最低预算为127.1秒");
        return steps;
    }

    private static void forward(List<Map<String, Object>> steps, int centimetres) {
        while (centimetres > 0) {
            int value = Math.min(500, centimetres);
            steps.add(map("action", "forward", "value", value));
            centimetres -= value;
        }
    }

    private static int[] progress(Map<String, Object> node, Map<String, Object> raw) {
        Object index = raw.get("deployment_step"), percent = raw.get("step_progress_percent");
        if (!CooperationService.matching(node, raw)
                || node.get("task_id") == null
                || !(index instanceof Integer || index instanceof Long)
                || !(percent instanceof Integer || percent instanceof Long)) return null;
        long step = ((Number) index).longValue(), value = ((Number) percent).longValue();
        if (step < 1 || step > objects(node.get("steps")).size() || value < 0 || value > 100)
            return null;
        return new int[] {(int) step, (int) value};
    }

    public record Distance(double travelled, boolean available, String source) {}

    public static Distance distance(Map<String, Object> node, Map<String, Object> raw) {
        double target = node.get("targetM") instanceof Number value ? value.doubleValue() : 0;
        if (target == 0) return new Distance(0, false, "not_available");
        if ("arrived".equals(node.get("result")))
            return new Distance(target, true, "firmware_completed");
        if (node.get("task_id") == null) return new Distance(0, true, "not_started");
        int[] progress = progress(node, raw);
        if (progress == null) return new Distance(0, false, "not_available");
        double centimetres = 0;
        List<Map<String, Object>> steps = objects(node.get("steps"));
        for (int i = 0; i < progress[0]; i++)
            if (Set.of("forward", "backward").contains(steps.get(i).get("action")))
                centimetres +=
                        number(steps.get(i), "value", 0)
                                * (i == progress[0] - 1 ? progress[1] / 100.0 : 1);
        return new Distance(
                round(Math.max(0, Math.min(target, centimetres / 100))),
                true,
                "device_step_progress");
    }

    public static void observe(
            Map<String, Object> data, List<Map<String, Object>> states, long timestamp) {
        if (stored(data).isEmpty()) return;
        List<Map<String, Object>>
                history = objects(data.computeIfAbsent("turn_history", key -> new ArrayList<>())),
                nodes = objects(data.get("nodes"));
        for (int i = 0; i < nodes.size(); i++) {
            Map<String, Object> node = nodes.get(i), raw = states.get(i);
            int[] progress = progress(node, raw);
            List<Map<String, Object>> steps = objects(node.get("steps"));
            int completed =
                    "arrived".equals(node.get("result"))
                            ? steps.size()
                            : progress == null ? 0 : progress[0] - 1 + (progress[1] == 100 ? 1 : 0);
            int known = (int) number(node, "nextTurnIndex", yes(node, "turnApplied") ? 1 : 0),
                    index = 0,
                    cm = 0,
                    heading = 0;
            for (int step = 0; step < steps.size(); step++) {
                Map<String, Object> value = steps.get(step);
                String action = (String) value.get("action");
                if (Set.of("forward", "backward").contains(action))
                    cm += (int) number(value, "value", 0);
                else if (Set.of("left", "right").contains(action)) {
                    index++;
                    heading = Math.floorMod(heading + (action.equals("right") ? 90 : -90), 360);
                    if (step < completed && index > known) {
                        history.add(
                                map(
                                        "seq",
                                        history.size() + 1,
                                        "traceId",
                                        node.get("task_id") + ":turn:" + index,
                                        "type",
                                        "turn",
                                        "from",
                                        node.get("target_device_code"),
                                        "to",
                                        null,
                                        "device_code",
                                        node.get("target_device_code"),
                                        "turnIndex",
                                        index,
                                        "dir",
                                        action,
                                        "atM",
                                        cm / 100.0,
                                        "deg",
                                        90,
                                        "headingDeg",
                                        heading,
                                        "state",
                                        "done",
                                        "at",
                                        timestamp,
                                        "source",
                                        "device_step_progress",
                                        "poseMeasured",
                                        false,
                                        "commandId",
                                        node.get("task_id"),
                                        "taskRevision",
                                        node.get("task_revision")));
                        known = index;
                    }
                }
            }
            node.put("nextTurnIndex", known);
        }
    }

    public static Map<String, Object> pose(Map<String, Object> node, Map<String, Object> raw) {
        if (yes(node, "pose_uncertain")) return null;
        List<Map<String, Object>> steps = objects(node.get("steps"));
        int[] progress =
                node.get("task_id") == null
                        ? new int[] {1, 0}
                        : "arrived".equals(node.get("result"))
                                ? new int[] {steps.size(), 100}
                                : progress(node, raw);
        if (progress == null) return null;
        double x = 0, y = 0, heading = 0;
        for (int index = 0; index < steps.size(); index++) {
            Map<String, Object> step = steps.get(index);
            String action = (String) step.get("action");
            double factor =
                    index < progress[0] - 1
                            ? 1
                            : index == progress[0] - 1 ? progress[1] / 100.0 : 0;
            if (Set.of("left", "right").contains(action))
                heading =
                        (heading
                                        + number(step, "value", 0)
                                                * factor
                                                * (action.equals("right") ? 1 : -1)
                                        + 360)
                                % 360;
            else if (Set.of("forward", "backward").contains(action)) {
                double distance =
                        number(step, "value", 0)
                                / 100.0
                                * factor
                                * (action.equals("forward") ? 1 : -1);
                x += distance * Math.sin(Math.toRadians(heading));
                y += distance * Math.cos(Math.toRadians(heading));
            }
        }
        return map(
                "pos",
                map("x", round(x), "y", round(y)),
                "headingDeg",
                round(heading),
                "poseSource",
                "route_progress_estimate",
                "poseMeasured",
                false,
                "headingReference",
                "deployment_start_assumed_north");
    }

    private static double round(double value) {
        return Math.rint(value * 10000) / 10000;
    }
}
