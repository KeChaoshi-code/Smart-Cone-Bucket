package cn.riskplatform.domain;

import static cn.riskplatform.common.Json.*;

import cn.riskplatform.audit.AuditLog;
import cn.riskplatform.common.*;
import cn.riskplatform.config.PlatformSettings;
import cn.riskplatform.persistence.Database;
import cn.riskplatform.realtime.DomainEvents;
import cn.riskplatform.security.*;

import java.time.*;
import java.util.*;

/** Evidence-driven alarm state, independent of movement and incident lifecycle. */
public final class AlarmService {
    public static final String PUBLIC =
            "id,alarm_code,alarm_type,severity,device_id,event_id,cone_operation_id,triangle_task_id,status,revision,title,description,details,observed_at,created_at,updated_at,acknowledged_at,resolved_at,closed_at";
    private static final String ACTIVE =
            "('created','grouping','ready','active','returning','paused')";
    private static final Map<String, String> TITLES =
            Map.ofEntries(
                    Map.entry("device_offline", "设备离线"),
                    Map.entry("low_battery", "设备低电量"),
                    Map.entry("position_abnormal", "定位异常"),
                    Map.entry("communication_error", "设备通信异常"),
                    Map.entry("sensor_error", "传感器异常"),
                    Map.entry("triangle_task_failed", "三角牌任务失败"),
                    Map.entry("triangle_out_of_area", "三角牌越界"),
                    Map.entry("triangle_return_failed", "三角牌回收失败"),
                    Map.entry("master_cone_offline", "主锥桶离线"),
                    Map.entry("slave_cone_offline", "从锥桶离线"),
                    Map.entry("cone_tilted", "锥桶倾倒"),
                    Map.entry("cone_displaced", "锥桶偏移"),
                    Map.entry("master_control_link_lost", "现场主控链路丢失"),
                    Map.entry("slave_follow_lost", "从锥桶跟随丢失"),
                    Map.entry("follow_distance_abnormal", "实际跟随间距异常"),
                    Map.entry("cone_rejoin_failed", "从锥桶重新入队失败"));

    public record Observation(
            String kind, Boolean active, String source, Instant at, Map<String, Object> evidence) {}

    private final Database db;
    private final DeviceRepository devices;
    private final AuditLog audit;
    private final DomainEvents events;
    private final Clock clock;
    private final double batteryRecovery, accuracyLimit, followTolerance;

    public AlarmService(
            Database db,
            DeviceRepository devices,
            AuditLog audit,
            DomainEvents events,
            Clock clock,
            PlatformSettings settings) {
        this.db = db;
        this.devices = devices;
        this.audit = audit;
        this.events = events;
        this.clock = clock;
        batteryRecovery = policy(settings, "ALARM_BATTERY_RECOVERY", 25);
        accuracyLimit = policy(settings, "ALARM_POSITION_ACCURACY_M", 10);
        followTolerance = policy(settings, "ALARM_FOLLOW_TOLERANCE_M", 1);
        if (batteryRecovery < 20 || batteryRecovery > 100)
            throw new IllegalArgumentException("Invalid alarm recovery configuration");
    }

    private static double policy(PlatformSettings settings, String name, double fallback) {
        try {
            double result = Double.parseDouble(settings.get(name, "" + fallback));
            if (Double.isFinite(result) && result > 0) return result;
        } catch (NumberFormatException ignored) {
        }
        throw new IllegalArgumentException("Invalid alarm policy configuration");
    }

    public static boolean fresh(Object sampled, Instant now) {
        if (sampled == null) return false;
        long age = Duration.between(instant(sampled), now).toMillis();
        return age >= -300_000 && age <= 120_000;
    }

    public Map<String, Object> get(long id) {
        Map<String, Object> row = db.one("SELECT " + PUBLIC + " FROM alarms WHERE id=?", id);
        if (row == null) throw new ApiException(404, "ALARM_NOT_FOUND", "告警不存在");
        return object(AuditLog.safe(row));
    }

    private static String condition(long deviceId, String kind, Map<String, Object> context) {
        return LegacyCryptography.sha256(
                write(
                        Arrays.asList(
                                deviceId,
                                kind,
                                context.get("event_id"),
                                context.get("cone_operation_id"),
                                context.get("triangle_task_id"))));
    }

    private static Boolean aggregate(Map<String, Object> evidence) {
        boolean unknown = evidence.isEmpty();
        for (Object entry : evidence.values()) {
            Object value = object(entry).get("active");
            if (Boolean.TRUE.equals(value)) return true;
            if (value == null) unknown = true;
        }
        return unknown ? null : false;
    }

    public Map<String, Object> apply(
            Map<String, Object> device,
            Observation observation,
            Map<String, Object> context,
            boolean strict,
            String description) {
        long deviceId = number(device, "id", 0);
        String key = condition(deviceId, observation.kind, context);
        Map<String, Object> row =
                db.one("SELECT * FROM alarms WHERE condition_key=? ORDER BY id DESC LIMIT 1", key);
        Map<String, Object> evidence =
                row == null
                        ? new LinkedHashMap<>()
                        : new LinkedHashMap<>(
                                object(row.get("details")).get("evidence") instanceof Map<?, ?> old
                                        ? object(old)
                                        : Map.of());
        Map<String, Object> previous =
                evidence.get(observation.source) instanceof Map<?, ?> old ? object(old) : null;
        if (previous != null && observation.at.isBefore(instant(previous.get("observed_at")))) {
            if (strict) throw new ApiException(409, "STALE_ALARM_REPORT", "旧异常采样不能覆盖更新证据");
            return row;
        }
        boolean created =
                row == null
                        || Set.of("resolved", "closed").contains(row.get("status"))
                                && Boolean.TRUE.equals(observation.active);
        if (created && !Boolean.TRUE.equals(observation.active)) return row;
        if (!created && "closed".equals(row.get("status"))) return row;
        if (!created && previous == null && !Boolean.TRUE.equals(observation.active)) return row;
        if (created) {
            evidence.clear();
            previous = null;
        }
        Map<String, Object> entry =
                map("active", observation.active, "observed_at", observation.at.toString());
        entry.putAll(observation.evidence);
        evidence.put(observation.source, AuditLog.safe(entry));
        Boolean active = aggregate(evidence);
        String oldState = created ? null : (String) row.get("status");
        String state =
                created
                        ? "open"
                        : !Boolean.TRUE.equals(active)
                                        && active != null
                                        && Set.of("open", "acknowledged").contains(oldState)
                                ? "resolved"
                                : oldState;
        Map<String, Object> compared = new LinkedHashMap<>(entry);
        compared.remove("observed_at");
        Map<String, Object> oldCompared = previous == null ? null : new LinkedHashMap<>(previous);
        if (oldCompared != null) oldCompared.remove("observed_at");
        boolean meaningful =
                created
                        || !Objects.equals(compared, oldCompared)
                        || !Objects.equals(oldState, state);
        if (created) {
            String severity =
                    Set.of(
                                            "cone_tilted",
                                            "cone_displaced",
                                            "triangle_out_of_area",
                                            "master_control_link_lost")
                                    .contains(observation.kind)
                            ? "high"
                            : "medium";
            row =
                    db.one(
                            "INSERT INTO"
                                + " alarms(alarm_code,alarm_type,severity,device_id,event_id,cone_operation_id,triangle_task_id,status,revision,title,description,details,observed_at,condition_key,condition_active,condition_observed_at)"
                                + " VALUES (?,?,?,?,?,?,?,'open',1,?,?,?::jsonb,?,?,?,?) RETURNING"
                                + " *",
                            "Alarm-" + LegacyCryptography.identifier().substring(0, 24),
                            observation.kind,
                            severity,
                            deviceId,
                            context.get("event_id"),
                            context.get("cone_operation_id"),
                            context.get("triangle_task_id"),
                            TITLES.get(observation.kind),
                            AuditLog.safe(description),
                            write(map("evidence", evidence)),
                            Database.timestamp(observation.at),
                            key,
                            active,
                            Database.timestamp(observation.at));
        } else {
            db.execute(
                    "UPDATE alarms SET"
                        + " status=?,details=?::jsonb,condition_active=?,condition_observed_at=GREATEST(condition_observed_at,?),revision=revision+?,updated_at=CASE"
                        + " WHEN ? THEN clock_timestamp() ELSE updated_at END,resolved_at=CASE WHEN"
                        + " ?='resolved' AND status<>'resolved' THEN clock_timestamp() ELSE"
                        + " resolved_at END WHERE id=?",
                    state,
                    write(map("evidence", evidence)),
                    active,
                    Database.timestamp(observation.at),
                    meaningful ? 1 : 0,
                    meaningful,
                    state,
                    row.get("id"));
        }
        long id = number(row, "id", 0);
        if (meaningful) {
            Map<String, Object> value = get(id);
            if (created || !Objects.equals(state, oldState))
                audit.record(
                        null,
                        created ? "alarm_created" : "alarm_resolved",
                        "alarm",
                        id,
                        context.get("event_id") instanceof Number number
                                ? number.longValue()
                                : null,
                        map(
                                "old_status",
                                oldState,
                                "new_status",
                                state,
                                "device_id",
                                deviceId,
                                "cone_operation_id",
                                context.get("cone_operation_id"),
                                "triangle_task_id",
                                context.get("triangle_task_id"),
                                "alarm_type",
                                observation.kind));
            events.device(
                    created ? "alarm_created" : "alarm_updated", map("alarm", value), deviceId);
        }
        return db.one("SELECT * FROM alarms WHERE id=?", id);
    }

    public void evaluate(Map<String, Object> device) {
        evaluate(device, null);
    }

    public void evaluate(Map<String, Object> device, Map<String, Object> explicitTask) {
        long id = number(device, "id", 0);
        Instant now = clock.instant();
        Map<String, Object> status = devices.status(id), context = new LinkedHashMap<>();
        Map<String, Object> member =
                db.one(
                        "SELECT m.*,o.event_id,o.default_follow_spacing_m FROM"
                            + " cone_operation_devices m JOIN cone_operations o ON"
                            + " o.id=m.operation_id WHERE m.device_id=? AND o.operation_status IN "
                                + ACTIVE
                                + " LIMIT 1",
                        id);
        Map<String, Object> task =
                explicitTask != null
                        ? explicitTask
                        : member == null
                                ? db.one(
                                        "SELECT * FROM triangle_tasks WHERE device_id=? AND"
                                            + " task_status IN"
                                            + " ('created','checking','deploying','deployed','return_requested','returning','paused')"
                                            + " LIMIT 1",
                                        id)
                                : null;
        if (member != null) {
            context.put("event_id", member.get("event_id"));
            context.put("cone_operation_id", member.get("operation_id"));
        } else if (task != null) {
            context.put("event_id", task.get("event_id"));
            context.put("triangle_task_id", task.get("id"));
        }
        List<Observation> observations = observations(device, status, member, task, now);
        if (status.get("last_heartbeat_at") != null)
            db.execute(
                    "UPDATE device_status SET online_status=?,updated_at=CASE WHEN online_status<>?"
                            + " THEN clock_timestamp() ELSE updated_at END WHERE device_id=?",
                    fresh(status.get("last_heartbeat_at"), now) ? "online" : "offline",
                    fresh(status.get("last_heartbeat_at"), now) ? "online" : "offline",
                    id);
        for (Observation observation : observations) {
            apply(device, observation, context, false, null);
            if (Set.of("heartbeat", "battery", "position", "status-warning")
                    .contains(observation.source)) {
                for (Map<String, Object> pending :
                        db.rows(
                                "SELECT * FROM alarms WHERE device_id=? AND alarm_type=? AND status"
                                        + " IN ('open','acknowledged')",
                                id,
                                observation.kind)) {
                    if (!pending.get("condition_key")
                                    .equals(condition(id, observation.kind, context))
                            && object(object(pending.get("details")).get("evidence"))
                                    .containsKey(observation.source))
                        apply(
                                device,
                                observation,
                                select(
                                        pending,
                                        "event_id",
                                        "cone_operation_id",
                                        "triangle_task_id"),
                                false,
                                null);
                }
            }
        }
    }

    private List<Observation> observations(
            Map<String, Object> device,
            Map<String, Object> status,
            Map<String, Object> member,
            Map<String, Object> task,
            Instant now) {
        List<Observation> result = new ArrayList<>();
        String category = (String) device.get("device_type");
        Object heartbeat = status.get("last_heartbeat_at");
        String offline =
                category.equals("master_cone")
                        ? "master_cone_offline"
                        : category.equals("slave_cone") ? "slave_cone_offline" : "device_offline";
        result.add(
                observe(
                        offline,
                        heartbeat == null
                                ? null
                                : Duration.between(instant(heartbeat), now).toMillis() > 120_000,
                        "heartbeat",
                        now,
                        map(
                                "threshold",
                                120.0,
                                "last_heartbeat_at",
                                heartbeat == null ? null : pythonTime(instant(heartbeat)))));
        Number battery =
                fresh(heartbeat, now) && status.get("battery") instanceof Number value
                        ? value
                        : null;
        Boolean low =
                battery == null
                                || battery.doubleValue() >= 20
                                        && battery.doubleValue() < batteryRecovery
                        ? null
                        : battery.doubleValue() < 20;
        result.add(
                observe(
                        "low_battery",
                        low,
                        "battery",
                        now,
                        map(
                                "measured_value",
                                battery,
                                "threshold",
                                20.0,
                                "recovery_threshold",
                                batteryRecovery,
                                "unit",
                                "%")));
        Object recorded = status.get("position_recorded_at");
        Number accuracy = status.get("position_accuracy") instanceof Number value ? value : null;
        Boolean abnormal =
                recorded == null
                        ? null
                        : !fresh(recorded, now)
                                || accuracy != null && accuracy.doubleValue() > accuracyLimit;
        if (recorded != null && fresh(recorded, now) && accuracy == null) abnormal = null;
        result.add(
                observe(
                        "position_abnormal",
                        abnormal,
                        "position",
                        now,
                        map("threshold", accuracyLimit, "measured_value", accuracy, "unit", "m")));
        for (String kind :
                List.of(
                        "communication_error",
                        "sensor_error",
                        "cone_tilted",
                        "cone_displaced",
                        "master_control_link_lost",
                        "slave_follow_lost")) {
            if (kind.startsWith("cone_") && category.equals("triangle")
                    || kind.equals("master_control_link_lost") && !category.equals("master_cone")
                    || kind.equals("slave_follow_lost") && !category.equals("slave_cone")) continue;
            boolean reported =
                    kind.equals(status.get("warning_state"))
                            || kind.equals(status.get("health_status"));
            if (reported && fresh(heartbeat, now))
                result.add(observe(kind, true, "status-warning", now, Map.of()));
            else if ("none".equals(status.get("warning_state"))
                    && "normal".equals(status.get("health_status"))
                    && fresh(heartbeat, now))
                result.add(observe(kind, false, "status-warning", now, Map.of()));
        }
        if (member != null) {
            boolean valid =
                    fresh(member.get("report_recorded_at"), now)
                            && fresh(member.get("report_received_at"), now);
            Instant at =
                    member.get("report_recorded_at") == null
                            ? now
                            : instant(member.get("report_recorded_at"));
            for (String state : List.of("tilted", "displaced", "follow_lost")) {
                String kind = state.equals("follow_lost") ? "slave_follow_lost" : "cone_" + state;
                if (kind.equals("slave_follow_lost") && !"slave".equals(member.get("role")))
                    continue;
                result.add(
                        observe(
                                kind,
                                valid ? state.equals(member.get("device_operation_status")) : null,
                                "member",
                                at,
                                map("member_state", member.get("device_operation_status"))));
            }
            String linkKey =
                    "master".equals(member.get("role"))
                            ? "control_link_status"
                            : "follow_link_status";
            Object link = member.get(linkKey);
            result.add(
                    observe(
                            linkKey.equals("control_link_status")
                                    ? "master_control_link_lost"
                                    : "slave_follow_lost",
                            valid && ("lost".equals(link) || "connected".equals(link))
                                    ? "lost".equals(link)
                                    : null,
                            linkKey.equals("control_link_status") ? "control-link" : "follow-link",
                            at,
                            Map.of()));
            if ("slave".equals(member.get("role"))) {
                Number measured =
                        member.get("actual_follow_spacing_m") instanceof Number value
                                ? value
                                : null;
                Number expected =
                        member.get("follow_spacing_m") instanceof Number value
                                ? value
                                : (Number) member.get("default_follow_spacing_m");
                result.add(
                        observe(
                                "follow_distance_abnormal",
                                valid && measured != null && expected != null
                                        ? Math.abs(measured.doubleValue() - expected.doubleValue())
                                                > followTolerance
                                        : null,
                                "spacing",
                                at,
                                map(
                                        "measured_value",
                                        measured,
                                        "expected_spacing_m",
                                        expected,
                                        "threshold",
                                        followTolerance,
                                        "unit",
                                        "m")));
            }
        }
        if (task != null && "failed".equals(task.get("task_status"))) {
            result.add(
                    observe(
                            "triangle_task_failed",
                            true,
                            "task",
                            now,
                            map("task_status", "failed")));
            if (task.get("return_requested_at") != null)
                result.add(
                        observe(
                                "triangle_return_failed",
                                true,
                                "task",
                                now,
                                map("task_status", "failed")));
        }
        return result;
    }

    private static Observation observe(
            String kind, Boolean active, String source, Instant at, Map<String, Object> evidence) {
        Map<String, Object> values = new LinkedHashMap<>(evidence);
        values.put("rule_version", "phase8-v1");
        return new Observation(kind, active, source, at, values);
    }

    public Map<String, Object> report(Map<String, Object> device, Map<String, Object> body) {
        Validation.fields(
                body,
                "sample_id",
                "alarm_type",
                "active",
                "observed_at",
                "event_id",
                "cone_operation_id",
                "triangle_task_id",
                "description");
        String sample = Validation.code(body, "sample_id"),
                kind =
                        Validation.choice(
                                body, "alarm_type", null, TITLES.keySet().toArray(String[]::new));
        boolean active = Validation.bool(body, "active");
        Instant sampled = Validation.time(body, "observed_at");
        long deviceId = number(device, "id", 0);
        if (sampled.isAfter(clock.instant().plusSeconds(300)))
            throw new ApiException(422, "FUTURE_ALARM_TIME", "异常采样时间超出允许偏差");
        for (String key : List.of("event_id", "cone_operation_id", "triangle_task_id"))
            if (body.get(key) != null) Validation.integer(body, key, 1, Long.MAX_VALUE);
        if (body.get("description") != null) Validation.text(body, "description", 0, 1000, false);
        if (body.get("cone_operation_id") != null && body.get("triangle_task_id") != null)
            throw ApiException.invalid("仅允许关联一种任务域");
        Map<String, Object> values =
                select(
                        body,
                        "sample_id",
                        "alarm_type",
                        "active",
                        "observed_at",
                        "event_id",
                        "cone_operation_id",
                        "triangle_task_id",
                        "description");
        values.put("observed_at", pythonTime(sampled));
        String key = LegacyCryptography.sha256(deviceId + ":" + sample),
                fingerprint = LegacyCryptography.sha256(canonical(values));
        Map<String, Object> previous =
                db.one(
                        "SELECT resource_id,payload_fingerprint FROM operation_logs WHERE"
                                + " idempotency_key=?",
                        key);
        if (previous != null) {
            if (!fingerprint.equals(previous.get("payload_fingerprint")))
                throw new ApiException(409, "ALARM_REPORT_CONFLICT", "采样编号已用于不同异常报告");
            return get(number(previous, "resource_id", 0));
        }
        if (Set.of(
                        "device_offline",
                        "master_cone_offline",
                        "slave_cone_offline",
                        "low_battery",
                        "follow_distance_abnormal")
                .contains(kind))
            throw new ApiException(422, "RULE_ALARM_REQUIRED", "该告警须由云端规则与有效测量产生");
        Map<String, Object> context =
                select(body, "event_id", "cone_operation_id", "triangle_task_id");
        Map<String, Object> associated = null;
        if (body.get("cone_operation_id") != null) {
            associated =
                    db.one(
                            "SELECT o.event_id FROM cone_operations o JOIN cone_operation_devices m"
                                    + " ON m.operation_id=o.id WHERE o.id=? AND m.device_id=?",
                            body.get("cone_operation_id"),
                            deviceId);
            if (associated == null)
                throw new ApiException(403, "CONE_DEVICE_MISMATCH", "设备不能报告其他作业的异常");
        } else if (body.get("triangle_task_id") != null) {
            associated =
                    db.one(
                            "SELECT event_id FROM triangle_tasks WHERE id=? AND device_id=?",
                            body.get("triangle_task_id"),
                            deviceId);
            if (associated == null)
                throw new ApiException(403, "TASK_DEVICE_MISMATCH", "设备不能报告其他任务的异常");
        } else if (body.get("event_id") != null
                && db.count(
                                "SELECT count(*) FROM (SELECT id FROM triangle_tasks WHERE"
                                    + " device_id=? AND event_id=? UNION ALL SELECT m.id FROM"
                                    + " cone_operation_devices m JOIN cone_operations o ON"
                                    + " o.id=m.operation_id WHERE m.device_id=? AND o.event_id=?)"
                                    + " a",
                                deviceId,
                                body.get("event_id"),
                                deviceId,
                                body.get("event_id"))
                        == 0) throw new ApiException(403, "ALARM_EVENT_MISMATCH", "设备与该事件无关联");
        if (associated != null) {
            if (body.get("event_id") != null
                    && number(body, "event_id", -1) != number(associated, "event_id", -2))
                throw new ApiException(409, "ALARM_EVENT_MISMATCH", "事件关联与任务不一致");
            context.put("event_id", associated.get("event_id"));
        }
        String category = (String) device.get("device_type");
        if (kind.startsWith("triangle_") && !category.equals("triangle")
                || Set.of("cone_tilted", "cone_displaced", "cone_rejoin_failed").contains(kind)
                        && category.equals("triangle")
                || kind.equals("master_control_link_lost") && !category.equals("master_cone")
                || kind.equals("slave_follow_lost") && !category.equals("slave_cone"))
            throw new ApiException(422, "INVALID_ALARM_DEVICE", "异常类型与设备类型不一致");
        if (!active && !fresh(sampled, clock.instant()))
            throw new ApiException(422, "STALE_ALARM_RECOVERY", "过期采样不能证明条件已解除");
        Map<String, Object> row =
                apply(
                        device,
                        observe(kind, active, "device-report", sampled, map()),
                        context,
                        true,
                        (String) body.get("description"));
        if (row == null) throw new ApiException(404, "ALARM_NOT_FOUND", "尚无对应异常记录");
        if (!active) {
            Map<String, Object> evidence = object(object(row.get("details")).get("evidence"));
            for (Map.Entry<String, Object> entry : new ArrayList<>(evidence.entrySet())) {
                if (!Set.of("task", "member", "control-link", "follow-link", "status-warning")
                        .contains(entry.getKey())) continue;
                Map<String, Object> proof = copy(object(entry.getValue()));
                if (sampled.isBefore(instant(proof.get("observed_at")))) continue;
                proof.remove("active");
                proof.remove("observed_at");
                proof.put("recovery_evidence", "explicit-device-report");
                row =
                        apply(
                                device,
                                new Observation(kind, false, entry.getKey(), sampled, proof),
                                context,
                                false,
                                null);
            }
        }
        db.execute(
                "INSERT INTO"
                    + " operation_logs(actor_type,actor_id,action,resource_type,resource_id,event_id,result,details,idempotency_key,payload_fingerprint)"
                    + " VALUES ('device',?,'alarm_report','alarm',?,?,'success',?::jsonb,?,?)",
                deviceId,
                row.get("id"),
                row.get("event_id"),
                write(map("alarm_type", kind, "active", active)),
                key,
                fingerprint);
        return get(number(row, "id", 0));
    }

    public Map<String, Object> transition(
            Principal user, long id, String action, Map<String, Object> body) {
        user.requireWriter();
        Validation.fields(body, "expected_revision", "description");
        long revision = Validation.integer(body, "expected_revision", 1, Long.MAX_VALUE);
        if (body.get("description") != null) Validation.text(body, "description", 0, 1000, false);
        return db.transaction(
                () -> {
                    Map<String, Object> initial = get(id);
                    devices.byId(number(initial, "device_id", 0), true);
                    Map<String, Object> row =
                            db.one("SELECT * FROM alarms WHERE id=? FOR UPDATE", id);
                    if (number(row, "revision", 0) != revision)
                        throw new ApiException(409, "STALE_ALARM_REVISION", "告警已变化，请刷新后重试");
                    String target =
                            Map.of(
                                            "acknowledge",
                                            "acknowledged",
                                            "resolve",
                                            "resolved",
                                            "close",
                                            "closed")
                                    .get(action);
                    if (Objects.equals(row.get("status"), target)) return get(id);
                    Set<String> allowed =
                            switch (action) {
                                case "acknowledge" -> Set.of("open");
                                case "resolve" -> Set.of("open", "acknowledged");
                                case "close" -> Set.of("resolved");
                                default -> Set.of();
                            };
                    if (!allowed.contains(row.get("status")))
                        throw new ApiException(409, "INVALID_ALARM_TRANSITION", "告警状态不允许此操作");
                    if (action.equals("resolve")
                            && (!Boolean.FALSE.equals(row.get("condition_active"))
                                    || !fresh(row.get("condition_observed_at"), clock.instant())))
                        throw new ApiException(
                                409, "ALARM_CONDITION_ACTIVE", "缺少有效恢复证据，确认说明不能代替现场恢复");
                    String field =
                            action.equals("acknowledge")
                                    ? "acknowledged_at"
                                    : action.equals("resolve") ? "resolved_at" : "closed_at";
                    db.execute(
                            "UPDATE alarms SET"
                                    + " status=?,revision=revision+1,updated_at=clock_timestamp(),"
                                    + field
                                    + "=clock_timestamp() WHERE id=?",
                            target,
                            id);
                    audit.record(
                            user,
                            "alarm_" + action,
                            "alarm",
                            id,
                            row.get("event_id") instanceof Number event ? event.longValue() : null,
                            map(
                                    "old_status",
                                    row.get("status"),
                                    "new_status",
                                    target,
                                    "device_id",
                                    row.get("device_id"),
                                    "cone_operation_id",
                                    row.get("cone_operation_id"),
                                    "triangle_task_id",
                                    row.get("triangle_task_id"),
                                    "alarm_type",
                                    row.get("alarm_type")));
                    Map<String, Object> result = get(id);
                    events.device(
                            "alarm_updated", map("alarm", result), number(row, "device_id", 0));
                    return result;
                });
    }
}
