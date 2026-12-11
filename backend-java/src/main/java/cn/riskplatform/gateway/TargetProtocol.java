package cn.riskplatform.gateway;

import static cn.riskplatform.common.Json.*;

import cn.riskplatform.common.*;
import cn.riskplatform.domain.DeviceRepository;
import cn.riskplatform.persistence.Database;

import java.util.*;

/** Target epochs and capabilities are checked before a command is persisted. */
public final class TargetProtocol {
    public static final Set<String> DISTANCE_ACTIVE =
            Set.of(
                    "preparing",
                    "leader_running",
                    "follower_starting",
                    "both_running",
                    "pausing",
                    "paused",
                    "resuming");
    private final Database db;
    private final DeviceRepository devices;

    public TargetProtocol(Database db, DeviceRepository devices) {
        this.db = db;
        this.devices = devices;
    }

    public boolean capable(Map<String, Object> device, GatewayState state) {
        return "master_cone".equals(device.get("device_type"))
                && yes(state.status, "cooperation_capable");
    }

    public boolean distanceActive(GatewayState state) {
        return state.status.get("distance_cooperation") instanceof Map<?, ?> report
                && DISTANCE_ACTIVE.contains(string(object(report), "state", ""));
    }

    public Map<String, Object> status(
            Map<String, Object> device, GatewayState state, String code, boolean require) {
        if (code == null || code.equals(device.get("device_code"))) return state.status;
        if (!capable(device, state))
            throw new ApiException(400, "cooperation_not_supported", "只有支持协同协议的主锥桶可以转发从桶指令");
        Map<String, Object> raw =
                objects(state.status.get("slaves")).stream()
                        .filter(slave -> code.equals(slave.get("device_code")))
                        .findFirst()
                        .orElse(null);
        Map<String, Object> registered =
                db.one("SELECT id,enabled,device_type FROM devices WHERE device_code=?", code);
        if (raw == null
                || registered == null
                || !yes(registered, "enabled")
                || !"slave_cone".equals(registered.get("device_type"))
                || !"slave_cone".equals(raw.get("device_type")))
            throw new ApiException(403, "unknown_slave", "目标不是该主锥桶上报的已登记从锥桶");
        if (require
                && (!yes(raw, "online")
                        || !(raw.get("boot_id") instanceof String boot)
                        || !boot.matches("[0-9a-fA-F]{8}")))
            throw new ApiException(409, "slave_offline", "从锥桶离线或尚未上报启动编号");
        Map<String, Object> result = new LinkedHashMap<>(raw);
        result.put("deployment_id", raw.getOrDefault("task_id", ""));
        result.put(
                "deployment_state",
                raw.getOrDefault("task_state", raw.getOrDefault("state", "unknown")));
        result.put("deployment_step", raw.getOrDefault("step", 0));
        result.put("deployment_total", raw.getOrDefault("total", 0));
        return result;
    }

    public Map<String, Object> payload(
            Map<String, Object> device,
            GatewayState state,
            String action,
            Map<String, Object> input) {
        Map<String, Object> values = new LinkedHashMap<>(input);
        if (action.equals("distance_deploy")) return distancePayload(device, state, values);
        if (Set.of("pause", "resume", "jog").contains(action)) {
            Map<String, Object> plan =
                    db.one(
                            "SELECT * FROM cooperation_plans WHERE gateway_id=? AND state NOT IN"
                                + " ('completed','aborted','cancelled') ORDER BY created_at DESC"
                                + " LIMIT 1",
                            state.deviceId);
            if (plan != null && "distance".equals(object(plan.get("data")).get("executionMode")))
                return interventionPayload(device, state, plan, action, values);
            if (action.equals("jog"))
                throw new ApiException(409, "intervention_task_mismatch", "点动仅用于已确认暂停的距离协同父任务");
        }
        String code = string(values, "target_device_code", (String) device.get("device_code"));
        if ((!code.equals(device.get("device_code")) || FirmwareProtocol.TASK.contains(action))
                && !capable(device, state))
            throw new ApiException(409, "cooperation_not_supported", "设备类型或固件不支持主从任务控制");
        if (!capable(device, state)) return values;
        Map<String, Object> raw = status(device, state, code, true);
        if (yes(state.status, "_cloud_app_estop_locked")
                && Set.of("deploy", "retry", "resume").contains(action))
            throw new ApiException(409, "estop_locked", "网关急停锁定中，请先启用主桶解锁");
        if (!code.equals(device.get("device_code"))
                && (FirmwareProtocol.MOTION.contains(action)
                        || Set.of("reset_encoders", "snapshot").contains(action)
                        || yes(values, "hold")))
            throw new ApiException(409, "slave_action_not_supported", "从锥桶只支持启停、路线和任务控制");
        if (yes(raw, "quarantined") && Set.of("arm", "deploy", "resume", "retry").contains(action))
            throw new ApiException(409, "target_quarantined", "设备已隔离，请先停车并解除隔离");
        values.put("target_device_code", code);
        if (!code.equals(device.get("device_code")))
            values.put("target_boot_id", raw.get("boot_id"));
        long revision = revision(raw.getOrDefault("task_revision", 0));
        if (Set.of("deploy", "retry", "skip", "rejoin").contains(action)) {
            Map<String, Object> versions =
                    state.status.get("_cloud_target_revisions") instanceof Map<?, ?> old
                            ? new LinkedHashMap<>(object(old))
                            : new LinkedHashMap<>();
            revision = Math.max(revision, revision(versions.getOrDefault(code, 0))) + 1;
            if (revision > FirmwareProtocol.UINT32)
                throw new ApiException(409, "task_revision_exhausted", "路线版本已耗尽，需要重新配置设备");
            versions.put(code, revision);
            state.status.put("_cloud_target_revisions", versions);
        }
        values.put("task_revision", revision);
        if (FirmwareProtocol.TASK.contains(action)) {
            if (values.get("task_id") == null
                    || "".equals(values.get("task_id"))
                    || !Objects.equals(values.get("task_id"), raw.get("deployment_id")))
                throw new ApiException(409, "task_identity_mismatch", "任务编号与目标当前路线不一致");
            Set<String> allowed =
                    switch (action) {
                        case "pause" -> Set.of("deploying");
                        case "resume" -> Set.of("paused");
                        case "retry" -> Set.of("failed");
                        case "skip" -> Set.of("failed", "paused", "deploying");
                        case "rejoin" -> Set.of("skipped", "idle", "cancelled");
                        default -> Set.of();
                    };
            if (!allowed.contains(string(raw, "deployment_state", ""))
                    || action.equals("rejoin") && (yes(raw, "moving") || yes(raw, "armed")))
                throw new ApiException(409, "task_control_not_allowed", "当前路线状态不允许此操作");
            if (Set.of("pause", "resume").contains(action)
                    && raw.get("task_paused") == null
                    && !yes(state.status, "pause_capable"))
                throw new ApiException(409, "pause_not_supported", "固件未上报暂停续跑能力");
        }
        if (action.equals("deploy")) {
            values.putIfAbsent("task_phase", "deployment");
            values.putIfAbsent("planned_spacing_cm", 0);
        }
        return values;
    }

    private static long revision(Object value) {
        try {
            return Validation.integer(
                    map("revision", value), "revision", 0, FirmwareProtocol.UINT32);
        } catch (ApiException ignored) {
            throw new ApiException(409, "invalid_task_revision", "设备路线版本无效");
        }
    }

    public void validateDistance(
            Map<String, Object> device,
            GatewayState state,
            List<Map<String, Object>> nodes,
            long launch) {
        if (!"master_cone".equals(device.get("device_type"))
                || !yes(state.status, "distance_cooperation_capable"))
            throw new ApiException(
                    409,
                    "distance_cooperation_not_supported",
                    "主桶固件尚未支持distance_deploy，请升级r7或使用顺序接力");
        if (nodes.size() != 2
                || !Objects.equals(
                        nodes.get(0).get("target_device_code"), device.get("device_code"))
                || Objects.equals(
                        nodes.get(1).get("target_device_code"), device.get("device_code")))
            throw ApiException.invalid("距离协同必须依次包含当前主桶和其上报的一只从桶");
        long path =
                objects(nodes.getFirst().get("steps")).stream()
                        .filter(step -> Set.of("forward", "backward").contains(step.get("action")))
                        .mapToLong(step -> number(step, "value", 0))
                        .sum();
        if (launch < 1 || launch > 500 || launch > path)
            throw new ApiException(400, "invalid_launch_distance", "主桶先行距离超出有效路线范围");
        status(device, state, (String) nodes.get(1).get("target_device_code"), true);
        if (distanceActive(state))
            throw new ApiException(
                    409, "distance_cooperation_in_progress", "设备仍在执行或停止距离协同，请等待整组停车确认");
    }

    private Map<String, Object> distancePayload(
            Map<String, Object> device, GatewayState state, Map<String, Object> values) {
        String slaveCode = (String) values.remove("_slave_code"),
                masterCode = (String) device.get("device_code");
        if (slaveCode == null || slaveCode.equals(masterCode))
            throw ApiException.invalid("距离协同缺少有效从桶");
        List<Map<String, Object>> nodes =
                List.of(
                        map("target_device_code", masterCode, "steps", values.get("steps")),
                        map("target_device_code", slaveCode, "steps", values.get("slave_steps")));
        validateDistance(device, state, nodes, number(values, "launch_distance_cm", 0));
        if (yes(state.status, "_cloud_app_estop_locked"))
            throw new ApiException(409, "estop_locked", "急停锁定中，请先明确启用解锁");
        Map<String, Object> versions =
                state.status.get("_cloud_target_revisions") instanceof Map<?, ?> old
                        ? new LinkedHashMap<>(object(old))
                        : new LinkedHashMap<>();
        long[] revisions = new long[2];
        for (int i = 0; i < nodes.size(); i++) {
            String code = (String) nodes.get(i).get("target_device_code");
            Map<String, Object> raw = status(device, state, code, true);
            if (!Boolean.FALSE.equals(raw.get("armed"))
                    || !Boolean.FALSE.equals(raw.get("moving"))
                    || yes(raw, "quarantined")
                    || yes(raw, "snapshot_busy")
                    || "local_locked".equals(raw.get("device_state"))
                    || Arrays.asList(null, "unknown", "deploying", "paused")
                            .contains(raw.get("deployment_state")))
                throw new ApiException(409, "deployment_not_ready", "距离协同下发前两车须在线、停车禁用且无活动路线");
            long next =
                    Math.max(
                                    revision(raw.getOrDefault("task_revision", 0)),
                                    revision(versions.getOrDefault(code, 0)))
                            + 1;
            if (next > FirmwareProtocol.UINT32)
                throw new ApiException(409, "task_revision_exhausted", "路线版本已耗尽，请重新配置设备");
            revisions[i] = next;
            versions.put(code, next);
        }
        state.status.put("_cloud_target_revisions", versions);
        values.putAll(
                map(
                        "target_device_code",
                        masterCode,
                        "task_revision",
                        revisions[0],
                        "slave_task_revision",
                        revisions[1],
                        "slave_boot_id",
                        status(device, state, slaveCode, true).get("boot_id"),
                        "hold",
                        false,
                        "duration_ms",
                        500));
        return values;
    }

    public boolean interventionSupported(GatewayState state) {
        List<Map<String, Object>> slaves = objects(state.status.get("slaves"));
        return yes(state.status, "manual_intervention_capable")
                && slaves.size() == 1
                && yes(slaves.getFirst(), "intervention_capable");
    }

    public Map<String, Object> groupReport(GatewayState state) {
        return state.status.get("distance_cooperation") instanceof Map<?, ?> report
                ? object(report)
                : Map.of();
    }

    public void requirePaused(
            Map<String, Object> device, GatewayState state, Map<String, Object> data) {
        Map<String, Object> group = groupReport(state);
        if (!Objects.equals(group.get("command_id"), data.get("group_command_id")))
            throw new ApiException(409, "intervention_task_mismatch", "设备当前父任务与布设任务不一致");
        if (!"paused".equals(group.get("state")) || !yes(group, "pause_ready"))
            throw new ApiException(409, "wait_for_group_paused", "请等待整组暂停及两车停车确认");
        if (yes(group, "manual_active"))
            throw new ApiException(409, "another_jog_active", "请先结束当前点动并等待停车回执");
        for (Map<String, Object> node : objects(data.get("nodes"))) {
            Map<String, Object> raw =
                    status(device, state, (String) node.get("target_device_code"), true);
            if (!Boolean.FALSE.equals(raw.get("moving")) || yes(raw, "manual_active"))
                throw new ApiException(409, "another_jog_active", "请先结束当前点动并等待停车回执");
        }
    }

    private Map<String, Object> interventionPayload(
            Map<String, Object> device,
            GatewayState state,
            Map<String, Object> plan,
            String action,
            Map<String, Object> values) {
        if (!interventionSupported(state))
            throw new ApiException(
                    409,
                    action.equals("jog")
                            ? "manual_control_not_supported"
                            : "distance_control_not_supported",
                    "需同时升级主从桶至 r8 / ESP-NOW v7，并上报两端人工干预能力");
        Map<String, Object> data = object(plan.get("data")), group = groupReport(state);
        Map<String, Object> parent =
                data.get("group_command_id") == null
                        ? null
                        : db.one(
                                "SELECT * FROM gateway_commands WHERE id=?",
                                data.get("group_command_id"));
        if (parent == null
                || !Objects.equals(parent.get("boot_id"), state.bootId)
                || !Objects.equals(group.get("command_id"), parent.get("id"))
                || !Objects.equals(
                        values.getOrDefault("task_id", parent.get("id")), parent.get("id")))
            throw new ApiException(409, "intervention_task_mismatch", "人工干预必须引用当前距离协同父任务");
        if (yes(state.status, "_cloud_app_estop_locked"))
            throw new ApiException(409, "estop_locked", "急停锁定中，不能恢复或点动");
        String code = string(values, "target_device_code", (String) device.get("device_code"));
        List<Map<String, Object>> nodes = objects(data.get("nodes"));
        if (nodes.stream().noneMatch(node -> code.equals(node.get("target_device_code")))
                || !action.equals("jog") && !code.equals(device.get("device_code")))
            throw new ApiException(409, "intervention_task_mismatch", "整组控制须为主桶，点动目标须为任务成员");
        for (Map<String, Object> node : nodes) {
            Map<String, Object> raw =
                    status(device, state, (String) node.get("target_device_code"), true);
            if (!Objects.equals(
                    node.get("boot_id"),
                    node.get("target_device_code").equals(device.get("device_code"))
                            ? state.bootId
                            : raw.get("boot_id")))
                throw new ApiException(409, "deployment_session_changed", "任务成员已重启，请重新规划");
            if (yes(raw, "quarantined")
                    || "local_locked".equals(raw.get("device_state"))
                    || (number(raw, "flags", 0) & 128) != 0)
                throw new ApiException(409, "target_quarantined", "任务成员已隔离或本地停止锁定");
        }
        if (action.equals("pause")) {
            if (!Set.of("preparing", "leader_running", "follower_starting", "both_running")
                    .contains(string(group, "state", "")))
                throw new ApiException(409, "task_control_not_allowed", "当前整组状态不允许暂停");
        } else if (action.equals("resume")) {
            requirePaused(device, state, data);
            if (db.count(
                            "SELECT count(*) FROM gateway_commands WHERE device_id=? AND"
                                    + " action='jog' AND status IN ('queued','accepted') AND"
                                    + " payload->>'task_id'=?",
                            state.deviceId,
                            data.get("group_command_id"))
                    > 0) throw new ApiException(409, "stop_jog_before_resume", "请停止人工会话并等待点动回执后恢复");
            if ((yes(group, "manual_used") || yes(data, "manual_used"))
                    && !yes(values, "position_confirmed"))
                throw new ApiException(
                        409, "confirm_position_before_resume", "请明确确认两车位置与朝向适合继续剩余路线");
        } else if (!"stop".equals(values.get("direction"))) {
            if (!"paused".equals(plan.get("state")))
                throw new ApiException(409, "wait_for_group_paused", "暂停或恢复握手尚未结束");
            requirePaused(device, state, data);
            if (db.count(
                            "SELECT count(*) FROM gateway_commands WHERE device_id=? AND"
                                    + " action='jog' AND status IN ('queued','accepted') AND"
                                    + " payload->>'task_id'=?",
                            state.deviceId,
                            data.get("group_command_id"))
                    > 0) throw new ApiException(409, "command_in_flight", "上一条点动尚未完成，请等待设备回执");
        } else if (!"paused".equals(group.get("state")))
            throw new ApiException(409, "wait_for_group_paused", "停止点动只用于当前暂停中的父任务");
        values.putAll(
                map(
                        "task_id",
                        parent.get("id"),
                        "task_revision",
                        object(parent.get("payload")).get("task_revision"),
                        "target_device_code",
                        code,
                        "hold",
                        false,
                        "duration_ms",
                        action.equals("jog") ? values.getOrDefault("duration_ms", 200) : 500));
        if (!code.equals(device.get("device_code")))
            values.put("target_boot_id", status(device, state, code, true).get("boot_id"));
        return values;
    }
}
