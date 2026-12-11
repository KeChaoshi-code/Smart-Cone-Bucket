package cn.riskplatform.gateway;

import static cn.riskplatform.common.Json.*;
import static cn.riskplatform.gateway.CooperationService.*;

import cn.riskplatform.common.*;
import cn.riskplatform.persistence.Database;
import cn.riskplatform.security.LegacyCryptography;

import java.time.*;
import java.util.*;

/** Firmware owns distance triggering. The server observes matching parent/child receipts. */
final class DistanceCoordinator {
    private final Database db;
    private final TargetProtocol targets;
    private final CommandQueue commands;
    private final CooperationService cooperation;
    private final InterventionService intervention;
    private final Clock clock;

    DistanceCoordinator(
            Database db,
            TargetProtocol targets,
            CommandQueue commands,
            CooperationService cooperation,
            InterventionService intervention,
            Clock clock) {
        this.db = db;
        this.targets = targets;
        this.commands = commands;
        this.cooperation = cooperation;
        this.intervention = intervention;
        this.clock = clock;
    }

    void prepareOrDispatch(Plan plan, Map<String, Object> device, GatewayState state) {
        for (int i = 0; i < plan.nodes().size(); i++) {
            Map<String, Object> node = plan.nodes().get(i),
                    raw =
                            targets.status(
                                    device, state, (String) node.get("target_device_code"), true);
            if (!Objects.equals(node.get("boot_id"), i == 0 ? state.bootId : raw.get("boot_id")))
                throw error("deployment_session_changed", "目标已重启，请重新创建计划");
            requireParked(raw);
            if (yes(raw, "armed")) {
                if (!yes(plan.data, "auto_prepare"))
                    throw error("deployment_not_ready", "距离协同由主桶自动启用两车，请先禁用控制");
                node.putAll(
                        map(
                                "prepare_id",
                                cooperation.issue(plan, device, state, node, "disarm").get("id"),
                                "prepare_acked",
                                false));
                plan.data.put("preparing_target", i);
                plan.state = "preparing";
                return;
            }
            if (!Boolean.FALSE.equals(raw.get("armed")))
                throw error("deployment_not_ready", "目标控制状态未知");
        }
        Map<String, Object> master = plan.nodes().getFirst(), slave = plan.nodes().get(1);
        String parentId = LegacyCryptography.identifier(),
                childId = LegacyCryptography.identifier();
        Map<String, Object> parent =
                commands.create(
                        device,
                        state,
                        plan.userId,
                        "distance_deploy",
                        map(
                                "pwm",
                                master.getOrDefault("pwm", 70),
                                "steps",
                                master.get("steps"),
                                "task_phase",
                                plan.data.get("task_phase"),
                                "launch_distance_cm",
                                plan.data.get("launch_distance_cm"),
                                "slave_steps",
                                slave.get("steps"),
                                "slave_pwm",
                                slave.getOrDefault("pwm", 70),
                                "slave_task_id",
                                childId,
                                "_slave_code",
                                slave.get("target_device_code")),
                        parentId,
                        6);
        Map<String, Object> parentPayload = object(parent.get("payload"));
        Map<String, Object> childPayload =
                map(
                        "_embedded_parent",
                        parentId,
                        "target_device_code",
                        slave.get("target_device_code"),
                        "target_boot_id",
                        parentPayload.get("slave_boot_id"),
                        "task_revision",
                        parentPayload.get("slave_task_revision"),
                        "steps",
                        slave.get("steps"),
                        "pwm",
                        slave.getOrDefault("pwm", 70),
                        "duration_ms",
                        500,
                        "task_phase",
                        plan.data.get("task_phase"));
        db.execute(
                "INSERT INTO"
                    + " gateway_commands(id,device_id,user_id,boot_id,seq,action,status,receipts,created_at,expires_at,payload)"
                    + " VALUES (?,?,?,?,?,'deploy','queued','[]'::jsonb,?,?,?::jsonb)",
                childId,
                state.deviceId,
                plan.userId,
                state.bootId,
                parent.get("seq"),
                Database.timestamp(clock.instant()),
                Database.timestamp(clock.instant().plusSeconds(250)),
                write(childPayload));
        master.putAll(
                map(
                        "task_id",
                        parentId,
                        "task_revision",
                        parentPayload.get("task_revision"),
                        "result",
                        "waiting"));
        appendCommand(master, parentId);
        slave.putAll(
                map(
                        "task_id",
                        childId,
                        "task_revision",
                        parentPayload.get("slave_task_revision"),
                        "result",
                        "waiting"));
        appendCommand(slave, childId);
        plan.data.putAll(map("group_command_id", parentId, "distance_state", "queued", "index", 0));
        plan.data.remove("preparing_target");
        plan.state = "arming";
    }

    boolean consume(
            Plan plan,
            Map<String, Object> device,
            GatewayState state,
            Map<String, Object> event,
            boolean valid) {
        if (intervention.consume(plan, event, valid)) return true;
        if (!valid && !"deploy".equals(event.get("action"))) return false;
        for (Map<String, Object> node : plan.nodes()) {
            if (!Objects.equals(node.get("target_device_code"), event.get("target_device_code")))
                continue;
            String status = (String) event.get("status");
            if (valid && Objects.equals(node.get("prepare_id"), event.get("command_id"))) {
                if (status.equals("completed")) node.put("prepare_acked", true);
                else if (Set.of("rejected", "stopped").contains(status))
                    plan.data.put("failure", string(event, "reason", status));
                return true;
            }
            if (!Objects.equals(node.get("task_id"), event.get("command_id"))
                    || number(node, "task_revision", -1) != number(event, "task_revision", -2))
                continue;
            if ("deploy".equals(event.get("action"))) {
                if (status.equals("completed")) node.put("motion_complete", true);
                else if (status.equals("accepted")) node.put("result", "running");
                else if (Set.of("rejected", "stopped").contains(status))
                    plan.data.put("failure", string(event, "reason", status));
                return true;
            }
            if (valid
                    && "distance_deploy".equals(event.get("action"))
                    && Objects.equals(node.get("target_device_code"), device.get("device_code"))) {
                if (status.equals("completed")) plan.data.put("group_complete", true);
                else if (Set.of("rejected", "stopped").contains(status))
                    plan.data.put("failure", string(event, "reason", status));
                return true;
            }
        }
        return false;
    }

    private void abort(Plan plan, Map<String, Object> device, GatewayState state, String reason) {
        commands.cancel(state.deviceId, reason, true);
        if (plan.data.get("stop_command_id") == null)
            plan.data.put(
                    "stop_command_id",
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
                                            device.get("device_code")))
                            .get("id"));
        closePermissions(plan);
        plan.state = "aborted";
        plan.data.putAll(map("reason", reason, "distance_state", "aborted"));
        cooperation.persist(plan);
    }

    void advance(Plan plan, Map<String, Object> device, GatewayState state) {
        if (plan.state.equals("pending_verify")) return;
        List<Map<String, Object>> raw = new ArrayList<>();
        try {
            for (Map<String, Object> node : plan.nodes())
                raw.add(
                        targets.status(
                                device, state, (String) node.get("target_device_code"), true));
        } catch (ApiException error) {
            abort(plan, device, state, "target_offline");
            return;
        }
        for (int i = 0; i < raw.size(); i++)
            if (!Objects.equals(
                    plan.nodes().get(i).get("boot_id"),
                    i == 0 ? state.bootId : raw.get(i).get("boot_id"))) {
                abort(plan, device, state, "target_restarted");
                return;
            }
        if (yes(plan.data, "startup_suspended")) return;
        if (plan.state.equals("preparing")) {
            int index = (int) number(plan.data, "preparing_target", 0);
            Map<String, Object> node = plan.nodes().get(index), status = raw.get(index);
            String result = commands.effective(commands.get(node.get("prepare_id")));
            if (plan.data.get("failure") != null
                    || Set.of("expired", "rejected", "cancelled", "stopped").contains(result)) {
                abort(plan, device, state, string(plan.data, "failure", "preparation_failed"));
                return;
            }
            if (yes(node, "prepare_acked")
                    && Boolean.FALSE.equals(status.get("armed"))
                    && parked(status)) {
                try {
                    prepareOrDispatch(plan, device, state);
                } catch (ApiException error) {
                    abort(plan, device, state, error.code());
                    return;
                }
            }
            cooperation.persist(plan);
            return;
        }
        Map<String, Object> parent = commands.get(plan.data.get("group_command_id"));
        if (parent == null) return;
        if (plan.data.get("failure") != null
                || Set.of("expired", "rejected", "cancelled", "stopped")
                        .contains(commands.effective(parent))) {
            abort(
                    plan,
                    device,
                    state,
                    string(plan.data, "failure", "command_" + commands.effective(parent)));
            return;
        }
        Map<String, Object> report = targets.groupReport(state);
        boolean identity =
                Objects.equals(report.get("command_id"), parent.get("id"))
                        && Objects.equals(
                                report.get("slave_task_id"), plan.nodes().get(1).get("task_id"));
        if (!identity) {
            if (yes(plan.data, "distance_observed"))
                abort(plan, device, state, "group_identity_changed");
            return;
        }
        plan.data.put("distance_observed", true);
        String phase = string(report, "state", "");
        if (phase.equals("aborted")) {
            abort(plan, device, state, string(report, "reason", "device_aborted"));
            return;
        }
        if (!TargetProtocol.DISTANCE_ACTIVE.contains(phase) && !phase.equals("completed")) return;
        plan.data.putAll(
                map(
                        "distance_state",
                        phase,
                        "follower_triggered",
                        yes(report, "follower_triggered"),
                        "pause_ready",
                        yes(report, "pause_ready"),
                        "manual_active",
                        yes(report, "manual_active")));
        if (report.get("leader_travelled_cm") instanceof Number travelled
                && travelled.doubleValue() >= 0
                && travelled.doubleValue() <= 1_000_000)
            plan.data.put("leader_travelled_cm", travelled);
        for (int i = 0; i < raw.size(); i++) {
            Map<String, Object> node = plan.nodes().get(i), status = raw.get(i);
            if (!matching(node, status)) continue;
            if (Set.of("failed", "cancelled", "skipped")
                    .contains(string(status, "deployment_state", ""))) {
                abort(plan, device, state, "member_route_failed");
                return;
            }
            if (yes(status, "moving") && !Set.of("pausing", "paused", "resuming").contains(phase))
                node.put("result", "running");
            if (yes(node, "motion_complete")
                    && "deployed".equals(status.get("deployment_state"))
                    && parked(status)
                    && Boolean.FALSE.equals(status.get("armed"))) node.put("result", "arrived");
        }
        Map<String, Object> control = commands.get(plan.data.get("group_control_id"));
        boolean failedControl =
                control != null
                        && Set.of("expired", "rejected", "stopped", "cancelled")
                                .contains(commands.effective(control));
        if (failedControl && string(plan.data, "intervention_error", "").isEmpty())
            plan.data.put("intervention_error", "control_" + commands.effective(control));
        String controlAction = string(plan.data, "group_control_action", "pause");
        if (phase.equals("paused")) {
            plan.state = yes(report, "pause_ready") ? "paused" : "pause_pending";
            if (control != null
                    && controlAction.equals("pause")
                    && Set.of("queued", "accepted").contains(string(control, "status", ""))
                    && !yes(plan.data, "group_control_acked")) plan.state = "pause_pending";
            if (control != null && controlAction.equals("resume") && !failedControl)
                plan.state = "resume_pending";
        } else if (phase.equals("pausing")) plan.state = "pause_pending";
        else if (phase.equals("resuming")) plan.state = "resume_pending";
        else if (control != null
                && !failedControl
                && (controlAction.equals("pause") || !yes(plan.data, "group_control_acked")))
            plan.state = controlAction + "_pending";
        else plan.state = phase.equals("preparing") ? "arming" : "running";
        if (phase.equals("paused") && plan.data.get("pause_status") == null) {
            Map<String, Object> initial = map();
            for (int i = 0; i < raw.size(); i++)
                initial.put(
                        (String) plan.nodes().get(i).get("target_device_code"), copy(raw.get(i)));
            plan.data.put("pause_status", initial);
        }
        if (!Set.of("paused", "pausing", "resuming").contains(phase)
                && plan.state.equals("running")) {
            plan.data.remove("pause_status");
            if (controlAction.equals("resume") && yes(plan.data, "group_control_acked")) {
                plan.data.put("manual_used", false);
                if (control != null && yes(object(control.get("payload")), "position_confirmed"))
                    plan.nodes().forEach(node -> node.put("pose_uncertain", false));
            }
        }
        plan.data.put("index", "arrived".equals(plan.nodes().getFirst().get("result")) ? 1 : 0);
        boolean stopped = true;
        for (int i = 0; i < raw.size(); i++)
            stopped &=
                    matching(plan.nodes().get(i), raw.get(i))
                            && "deployed".equals(raw.get(i).get("deployment_state"))
                            && parked(raw.get(i))
                            && Boolean.FALSE.equals(raw.get(i).get("armed"));
        if (phase.equals("completed") && yes(plan.data, "group_complete") && stopped) {
            for (Map<String, Object> node : plan.nodes()) {
                node.put("result", "arrived");
                commands.receipt(
                        commands.get(node.get("task_id")),
                        "completed",
                        "parent_confirmed_both_routes_complete");
            }
            plan.state = "pending_verify";
            plan.data.put("index", plan.nodes().size());
        }
        DeploymentRoutes.observe(plan.data, raw, clock.millis());
        cooperation.persist(plan);
        intervention.tick(plan, device, state);
    }
}
