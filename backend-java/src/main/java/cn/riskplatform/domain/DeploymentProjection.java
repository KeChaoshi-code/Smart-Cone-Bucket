package cn.riskplatform.domain;

import static cn.riskplatform.common.Json.*;

import cn.riskplatform.common.*;
import cn.riskplatform.config.RuntimeIdentity;
import cn.riskplatform.gateway.*;
import cn.riskplatform.persistence.Database;
import cn.riskplatform.security.LegacyCryptography;

import java.time.*;
import java.util.*;

/** A read model built from device reports, recorded delivery and immutable receipts. */
public final class DeploymentProjection {
    private final Database db;
    private final DeviceRepository devices;
    private final GatewayStore store;
    private final TargetProtocol targets;
    private final CommandQueue commands;
    private final CooperationService cooperation;
    private final LegacyCryptography crypto;
    private final RuntimeIdentity runtime;
    private final Clock clock;

    public DeploymentProjection(
            Database db,
            DeviceRepository devices,
            GatewayStore store,
            TargetProtocol targets,
            CommandQueue commands,
            CooperationService cooperation,
            LegacyCryptography crypto,
            RuntimeIdentity runtime,
            Clock clock) {
        this.db = db;
        this.devices = devices;
        this.store = store;
        this.targets = targets;
        this.commands = commands;
        this.cooperation = cooperation;
        this.crypto = crypto;
        this.runtime = runtime;
        this.clock = clock;
    }

    public Map<String, Object> command(Map<String, Object> row) {
        if (row == null)
            return map(
                    "state",
                    "not_sent",
                    "commandId",
                    null,
                    "sentAt",
                    null,
                    "ackedAt",
                    null,
                    "reason",
                    null);
        Map<String, Object> accepted =
                objects(row.get("receipts")).stream()
                        .filter(
                                receipt ->
                                        Set.of("accepted", "completed")
                                                .contains(receipt.get("status")))
                        .findFirst()
                        .orElse(null);
        List<Map<String, Object>> receipts = objects(row.get("receipts"));
        Object stamp = object(row.get("payload")).get("_delivered_at");
        return map(
                "state",
                Set.of("accepted", "completed").contains(row.get("status"))
                        ? "acked"
                        : commands.effective(row),
                "deviceStatus",
                commands.effective(row),
                "commandId",
                row.get("id"),
                "sentAt",
                stamp == null ? null : instant(stamp).toEpochMilli(),
                "ackedAt",
                accepted == null ? null : instant(accepted.get("at")).toEpochMilli(),
                "reason",
                receipts.isEmpty() || string(receipts.getLast(), "reason", "").isEmpty()
                        ? null
                        : receipts.getLast().get("reason"));
    }

    public Map<String, Object> snapshot(CooperationService.Plan plan) {
        Map<String, Object> master = devices.byId(plan.gatewayId, false);
        GatewayState state = store.find(plan.gatewayId);
        if (state == null) throw new ApiException(409, "deployment_session_changed", "任务设备会话不存在");
        Map<String, Object> data = plan.data,
                group = targets.groupReport(state),
                metadata = data.get("metadata") instanceof Map<?, ?> value ? object(value) : map(),
                lease = data.get("_manual") instanceof Map<?, ?> value ? object(value) : map();
        boolean distance = plan.distance(),
                manual = distance && targets.interventionSupported(state),
                reveal =
                        db.count(
                                        "SELECT count(*) FROM device_bindings WHERE user_id=? AND"
                                                + " device_id=? AND binding_status='active'",
                                        plan.userId,
                                        plan.gatewayId)
                                > 0;
        List<Map<String, Object>> turns = DeploymentRoutes.stored(data),
                members = new ArrayList<>(),
                chain = new ArrayList<>();
        Set<Object> commandIds = new LinkedHashSet<>();
        for (Map<String, Object> node : plan.nodes()) {
            if (node.get("command_ids") instanceof List<?> ids) commandIds.addAll(ids);
            for (String key : List.of("arm_id", "task_id", "control_id", "prepare_id"))
                if (node.get(key) != null) commandIds.add(node.get(key));
        }
        Map<Object, Map<String, Object>> commandRows = commands.getMany(commandIds);
        Map<Object, Map<String, Object>> registeredDevices = new HashMap<>();
        List<Object> codes =
                plan.nodes().stream()
                        .map(node -> node.get("target_device_code"))
                        .distinct()
                        .toList();
        if (!codes.isEmpty())
            for (Map<String, Object> row :
                    db.rows(
                            "SELECT * FROM devices WHERE device_code IN ("
                                    + String.join(",", Collections.nCopies(codes.size(), "?"))
                                    + ")",
                            codes.toArray())) registeredDevices.put(row.get("device_code"), row);
        for (int index = 0; index < plan.nodes().size(); index++) {
            Map<String, Object> node = plan.nodes().get(index);
            String code = (String) node.get("target_device_code");
            boolean leader = code.equals(master.get("device_code"));
            Map<String, Object> registered = registeredDevices.get(code), raw = map();
            if (reveal)
                try {
                    raw = targets.status(master, state, code, false);
                } catch (ApiException ignored) {
                }
            boolean online =
                    reveal
                            && state.online(clock)
                            && runtime.serverSession().equals(state.serverSession)
                            && (leader || yes(raw, "online"));
            Map<String, Object> progressRaw = raw;
            if (distance
                    && data.get("pause_status") instanceof Map<?, ?> paused
                    && paused.get(code) instanceof Map<?, ?> snapshot)
                progressRaw = object(snapshot);
            DeploymentRoutes.Distance travelled = DeploymentRoutes.distance(node, progressRaw);
            if (distance
                    && index == 0
                    && yes(data, "distance_observed")
                    && data.get("leader_travelled_cm") instanceof Number cm)
                travelled =
                        new DeploymentRoutes.Distance(
                                Math.rint(
                                                Math.min(
                                                                ((Number)
                                                                                node.getOrDefault(
                                                                                        "targetM",
                                                                                        0))
                                                                        .doubleValue(),
                                                                Math.max(0, cm.doubleValue() / 100))
                                                        * 10000)
                                        / 10000,
                                true,
                                "encoder_path_estimate");
            String result = string(node, "result", ""),
                    phase =
                            result.equals("skipped_manual")
                                    ? "skipped_manual"
                                    : result.equals("arrived")
                                            ? "arrived"
                                            : node.get("task_id") != null
                                                    ? string(raw, "deployment_state", "not_started")
                                                    : "not_started";
            if (plan.state.equals("paused")
                    && "paused".equals(raw.get("deployment_state"))
                    && Boolean.FALSE.equals(raw.get("moving"))) phase = "stopped";
            boolean motion =
                    yes(raw, "manual_active")
                            || distance
                                    && "paused".equals(group.get("state"))
                                    && yes(raw, "moving");
            Map<String, Object> route = commandRows.get(node.get("task_id")),
                    control = commandRows.get(node.getOrDefault("arm_id", node.get("prepare_id")));
            Map<String, Object> member =
                    map(
                            "device_code",
                            code,
                            "role",
                            leader ? "master" : "slave",
                            "device_type",
                            registered == null ? null : registered.get("device_type"),
                            "binding_code",
                            registered == null || !reveal || raw.isEmpty()
                                    ? null
                                    : crypto.decryptBinding(
                                            code,
                                            (String) registered.get("binding_code_ciphertext")),
                            "name",
                            registered == null ? code : registered.get("name"),
                            "order",
                            index,
                            "online",
                            online,
                            "targetM",
                            node.getOrDefault("targetM", 0),
                            "traveledM",
                            travelled.travelled(),
                            "traveledMAvailable",
                            travelled.available(),
                            "traveledMSource",
                            travelled.source(),
                            "poseAvailable",
                            false,
                            "poseMeasured",
                            false,
                            "nextTurnIndex",
                            node.getOrDefault("nextTurnIndex", yes(node, "turnApplied") ? 1 : 0),
                            "manualActive",
                            motion
                                    || cooperation.intervention().remaining(lease) > 0
                                            && code.equals(lease.get("code")),
                            "manualSupported",
                            manual,
                            "manualMotionActive",
                            motion,
                            "phase",
                            phase,
                            "startState",
                            phase,
                            "arrived",
                            result.equals("arrived"),
                            "skip",
                            node.get("skip"),
                            "verify",
                            node.getOrDefault("verify", map("state", "not_done")),
                            "revision",
                            data.get("revision"),
                            "stepProgressPercent",
                            raw.get("step_progress_percent"),
                            "startCommand",
                            command(route == null ? control : route),
                            "report",
                            map(
                                    "state",
                                    "not_applicable",
                                    "seq",
                                    0,
                                    "sentAt",
                                    null,
                                    "ackedAt",
                                    null),
                            "trigger",
                            distance && index > 0
                                    ? map(
                                            "type",
                                            "leader_path_distance",
                                            "thresholdM",
                                            ((Number) data.get("launch_distance_cm")).doubleValue()
                                                    / 100,
                                            "triggered",
                                            yes(data, "follower_triggered"))
                                    : null,
                            "reachedInterval",
                            distance && index > 0 ? yes(data, "follower_triggered") : null,
                            "anomaly",
                            string(data, "reason", "").isEmpty() ? null : data.get("reason"));
            if (!turns.isEmpty()) {
                Map<String, Object> poseNode = copy(node);
                poseNode.putIfAbsent("pose_uncertain", yes(data, "manual_used"));
                Map<String, Object> pose = DeploymentRoutes.pose(poseNode, progressRaw);
                if (pose != null) {
                    member.putAll(pose);
                    member.put("poseAvailable", true);
                } else
                    member.put(
                            "poseSource",
                            yes(poseNode, "pose_uncertain")
                                    ? "unknown_after_manual_intervention"
                                    : "device_progress_unavailable");
            }
            members.add(member);
            LinkedHashSet<Object> ids =
                    new LinkedHashSet<>(
                            node.get("command_ids") instanceof List<?> list ? list : List.of());
            for (String key : List.of("arm_id", "task_id", "control_id"))
                if (node.get(key) != null) ids.add(node.get(key));
            for (Object id : ids) {
                Map<String, Object> row = commandRows.get(id);
                if (row == null) continue;
                Map<String, Object> evidence = command(row);
                String type =
                        "deploy".equals(row.get("action")) ? "start" : (String) row.get("action");
                chain.add(
                        map(
                                "seq",
                                row.get("seq"),
                                "type",
                                type,
                                "from",
                                "server",
                                "to",
                                code,
                                "device_code",
                                code,
                                "commandId",
                                id,
                                "cause",
                                type,
                                "state",
                                evidence.get("state"),
                                "at",
                                evidence.get("sentAt") == null
                                        ? instant(row.get("created_at")).toEpochMilli()
                                        : evidence.get("sentAt"),
                                "sentAt",
                                evidence.get("sentAt"),
                                "ackedAt",
                                evidence.get("ackedAt"),
                                "reason",
                                evidence.get("reason")));
            }
        }
        chain.addAll(objects(data.get("turn_history")));
        for (Map<String, Object> entry : objects(data.get("manual_history"))) {
            Map<String, Object> item = copy(entry);
            item.putAll(
                    map(
                            "seq",
                            0,
                            "from",
                            "app",
                            "to",
                            entry.get("device_code"),
                            "state",
                            "recorded"));
            chain.add(item);
        }
        chain.sort(Comparator.comparingLong(item -> number(item, "at", 0)));
        boolean skipped =
                plan.nodes().stream().anyMatch(node -> "skipped_manual".equals(node.get("result")));
        long index = number(data, "index", 0);
        Map<String, Object> result =
                map(
                        "deploymentId",
                        plan.id,
                        "eventId",
                        null,
                        "name",
                        metadata.getOrDefault("name", ""),
                        "lane",
                        metadata.get("lane"),
                        "state",
                        Map.of(
                                        "preparing",
                                        "starting",
                                        "arming",
                                        "starting",
                                        "pause_pending",
                                        "pausing",
                                        "resume_pending",
                                        "resuming",
                                        "retry_pending",
                                        "retrying")
                                .getOrDefault(plan.state, plan.state),
                        "result",
                        plan.state.equals("completed")
                                ? skipped ? "completed_with_exception" : "completed"
                                : null,
                        "executionMode",
                        data.getOrDefault("executionMode", "sequential"),
                        "capabilities",
                        map(
                                "pause",
                                !distance || manual,
                                "resume",
                                !distance || manual,
                                "manual",
                                manual,
                                "pose",
                                false,
                                "poseEstimate",
                                !turns.isEmpty(),
                                "multiTurn",
                                true),
                        "pauseReady",
                        distance ? yes(group, "pause_ready") : plan.state.equals("paused"),
                        "manualActive",
                        yes(group, "manual_active")
                                || cooperation.intervention().remaining(lease) > 0,
                        "resumeRequiresPositionConfirmation",
                        yes(group, "manual_used") || yes(data, "manual_used"),
                        "interventionError",
                        string(data, "intervention_error", "").isEmpty()
                                ? null
                                : data.get("intervention_error"),
                        "manualUnavailableReason",
                        manual ? null : "请同时升级主从桶至r8并上报人工干预能力；位姿暂不可用",
                        "distanceCooperation",
                        distance
                                ? map(
                                        "state",
                                        data.getOrDefault("distance_state", "idle"),
                                        "launchDistanceM",
                                        ((Number) data.get("launch_distance_cm")).doubleValue()
                                                / 100,
                                        "leaderTraveledM",
                                        ((Number) data.getOrDefault("leader_travelled_cm", 0))
                                                        .doubleValue()
                                                / 100,
                                        "followerTriggered",
                                        yes(data, "follower_triggered"),
                                        "distanceSource",
                                        "encoder_path_estimate")
                                : null,
                        "params",
                        map(
                                "L",
                                metadata.get("L"),
                                "d",
                                metadata.get("d"),
                                "N",
                                Math.max(0, members.size() - 1),
                                "unit",
                                "m",
                                "turns",
                                turns,
                                "turn",
                                turns.size() == 1 ? turns.getFirst() : null),
                        "devices",
                        members,
                        "revision",
                        data.get("revision"),
                        "chain",
                        map(
                                "mode",
                                distance ? "leader_path_distance" : "completion_and_stopped",
                                "steps",
                                chain,
                                "nextExpected",
                                index < members.size()
                                        ? map(
                                                "type",
                                                "completion",
                                                "device_code",
                                                members.get((int) index).get("device_code"),
                                                "deviceCode",
                                                members.get((int) index).get("device_code"))
                                        : null),
                        "master_code",
                        master.get("device_code"),
                        "hasSkip",
                        skipped,
                        "L",
                        metadata.get("L"),
                        "d",
                        metadata.get("d"),
                        "N",
                        Math.max(0, members.size() - 1),
                        "anomalies",
                        string(data, "reason", "").isEmpty()
                                ? List.of()
                                : List.of(data.get("reason")),
                        "warnings",
                        distance
                                ? List.of(
                                        manual
                                                ? "r8人工点动冻结自动路线进度；实测位姿未知，恢复前须明确确认位置朝向"
                                                : "r7仅支持整组停止后重新规划，人工干预须同时升级主从桶至r8")
                                : List.of("顺序接力：前一台路线完成并确认停车后启动下一台；d仅用于目标距离计算，不是实测间距或触发阈值"),
                        "poseEstimateNotice",
                        turns.isEmpty()
                                ? null
                                : "pos/headingDeg为路线进度示意估算，非实测；起始方向假设为北，人工调整后必须重新确认");
        result.putAll(select(data, "createdAt", "startedAt", "updatedAt", "completedAt"));
        return result;
    }
}
