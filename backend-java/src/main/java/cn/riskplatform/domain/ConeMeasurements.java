package cn.riskplatform.domain;

import static cn.riskplatform.common.Json.*;
import static cn.riskplatform.domain.ConeOperations.*;

import cn.riskplatform.common.*;
import cn.riskplatform.persistence.Database;
import cn.riskplatform.security.LegacyCryptography;

import java.time.*;
import java.util.*;

/** Authenticated, revisioned observations and explicit parking/rejoin proofs. */
public final class ConeMeasurements {
    private static final String[] STATUS_FIELDS = {
        "operation_id",
        "expected_revision",
        "device_operation_status",
        "sequence_no",
        "follow_spacing_m",
        "communication_quality",
        "position_accuracy",
        "recorded_at",
        "failure_reason",
        "control_mode",
        "control_link_status",
        "follow_link_status",
        "actual_follow_spacing_m"
    };
    private final Database db;
    private final ConeOperations operations;
    private final DeviceAdministration administration;
    private final AlarmService alarms;
    private final Clock clock;

    public ConeMeasurements(
            Database db,
            ConeOperations operations,
            DeviceAdministration administration,
            AlarmService alarms,
            Clock clock) {
        this.db = db;
        this.operations = operations;
        this.administration = administration;
        this.alarms = alarms;
        this.clock = clock;
    }

    public Map<String, Object> confirm(
            Actor actor, long id, long deviceId, String action, Map<String, Object> body) {
        Validation.fields(
                body,
                "expected_revision",
                "confirmation_id",
                "local_result_confirmed",
                "position_recorded_at");
        long expected = revision(body);
        String confirmation = Validation.code(body, "confirmation_id");
        if (!Validation.bool(body, "local_result_confirmed"))
            throw ApiException.invalid("必须明确确认本地结果");
        if (body.get("position_recorded_at") != null) Validation.time(body, "position_recorded_at");
        Map<String, Object> proof =
                select(body, "confirmation_id", "local_result_confirmed", "position_recorded_at");
        if (body.get("position_recorded_at") != null)
            proof.put(
                    "position_recorded_at", pythonTime(instant(body.get("position_recorded_at"))));
        String fingerprint = LegacyCryptography.sha256(canonical(proof));
        return db.transaction(
                () -> {
                    Map<String, Object> operation = operations.operation(id, true),
                            previous =
                                    db.one(
                                            "SELECT * FROM cone_operation_history WHERE"
                                                    + " operation_id=? AND confirmation_id=?",
                                            id,
                                            confirmation);
                    if (previous != null) {
                        if (number(previous, "device_id", 0) != deviceId
                                || !action.equals(previous.get("action"))
                                || !actor.type().equals(previous.get("actor_type"))
                                || actor.id() != number(previous, "actor_id", 0)
                                || !fingerprint.equals(
                                        object(previous.get("details")).get("fingerprint")))
                            throw failure("CONE_CONFIRMATION_CONFLICT", "确认编号已用于不同操作或结果");
                        return operations.get(id);
                    }
                    Map<String, Object> member = member(id, deviceId);
                    if (!"slave".equals(member.get("role")))
                        throw failure("SLAVE_CONFIRMATION_REQUIRED", "驻车与重新入队只适用于从锥桶");
                    checkRevision(member, expected, false);
                    requireDevice(operations.lockHardware(deviceId), "slave");
                    String old = (String) member.get("device_operation_status"), target;
                    if (action.equals("park-confirmed")) {
                        if (!"active".equals(operation.get("operation_status"))
                                || !Set.of("following", "parked", "tilted", "displaced")
                                        .contains(old))
                            throw failure("INVALID_PARK_CONFIRMATION", "只能同步活动作业中的本地驻车结果");
                        operations.freshPosition(deviceId, body.get("position_recorded_at"));
                        target = "parked";
                        db.execute(
                                "UPDATE cone_operation_devices m SET"
                                    + " parked_position=s.current_position,parked_recorded_at=s.position_recorded_at,parked_at=?"
                                    + " FROM device_status s WHERE m.id=? AND"
                                    + " s.device_id=m.device_id",
                                Database.timestamp(clock.instant()),
                                member.get("id"));
                    } else {
                        if (!"returning".equals(operation.get("operation_status"))
                                || !old.equals("parked"))
                            throw failure("INVALID_REJOIN_CONFIRMATION", "回收阶段只有已驻车从桶可重新入队");
                        operations.freshPosition(deviceId, body.get("position_recorded_at"));
                        target = "rejoining";
                        db.execute(
                                "UPDATE cone_operation_devices SET rejoined_at=? WHERE id=?",
                                Database.timestamp(clock.instant()),
                                member.get("id"));
                    }
                    db.execute(
                            "UPDATE cone_operation_devices SET"
                                + " device_operation_status=?,failure_reason=NULL,state_before_exception=NULL,last_report_fingerprint=NULL,revision=revision+1,updated_at=clock_timestamp()"
                                + " WHERE id=?",
                            target,
                            member.get("id"));
                    operations.rebuildGeometry(operation);
                    Map<String, Object> point =
                            db.one(
                                    "SELECT ST_X(parked_position) AS x,ST_Y(parked_position) AS"
                                        + " y,parked_recorded_at FROM cone_operation_devices WHERE"
                                        + " id=?",
                                    member.get("id"));
                    operations.history(
                            operation,
                            actor,
                            action,
                            deviceId,
                            old,
                            target,
                            confirmation,
                            map(
                                    "fingerprint",
                                    fingerprint,
                                    "local_result_confirmed",
                                    true,
                                    "parked_coordinates",
                                    Arrays.asList(point.get("x"), point.get("y")),
                                    "position_recorded_at",
                                    point.get("parked_recorded_at") == null
                                            ? null
                                            : pythonTime(
                                                    instant(point.get("parked_recorded_at")))));
                    return operations.finish(id, true, "cone_operation_updated");
                });
    }

    private Map<String, Object> member(long operationId, long deviceId) {
        Map<String, Object> member =
                db.one(
                        "SELECT * FROM cone_operation_devices WHERE operation_id=? AND device_id=?",
                        operationId,
                        deviceId);
        if (member == null) throw new ApiException(403, "CONE_DEVICE_MISMATCH", "设备不属于本作业");
        return member;
    }

    public Map<String, Object> report(String code, String authorization, Map<String, Object> body) {
        Validation.fields(body, STATUS_FIELDS);
        long id = Validation.integer(body, "operation_id", 1, Long.MAX_VALUE),
                expected = revision(body);
        String target =
                Validation.choice(
                        body,
                        "device_operation_status",
                        null,
                        "assigned",
                        "following",
                        "parked",
                        "rejoining",
                        "returning",
                        "returned",
                        "offline",
                        "tilted",
                        "displaced",
                        "follow_lost",
                        "failed");
        Instant sampled = Validation.time(body, "recorded_at");
        if (EXCEPTIONS.contains(target))
            body.put("failure_reason", Validation.text(body, "failure_reason", 1, 1000, true));
        else if (body.get("failure_reason") != null) throw ApiException.invalid("仅异常状态需要异常说明");
        if (body.get("sequence_no") != null) Validation.integer(body, "sequence_no", 0, 63);
        for (String field :
                List.of(
                        "follow_spacing_m",
                        "communication_quality",
                        "position_accuracy",
                        "actual_follow_spacing_m"))
            if (body.get(field) != null)
                body.put(
                        field,
                        Validation.number(
                                body,
                                field,
                                field.equals("follow_spacing_m") ? .3 : 0,
                                field.equals("follow_spacing_m")
                                        ? 20
                                        : field.equals("communication_quality")
                                                ? 1
                                                : Double.MAX_VALUE));
        if (body.get("control_mode") != null)
            Validation.choice(body, "control_mode", null, "manual_app", "idle");
        for (String field : List.of("control_link_status", "follow_link_status"))
            if (body.get(field) != null)
                Validation.choice(body, field, null, "connected", "lost", "unknown");
        Map<String, Object> values = select(body, STATUS_FIELDS);
        values.remove("expected_revision");
        values.put("recorded_at", pythonTime(sampled));
        for (String key :
                List.of(
                        "control_mode",
                        "control_link_status",
                        "follow_link_status",
                        "actual_follow_spacing_m")) if (values.get(key) == null) values.remove(key);
        String fingerprint = LegacyCryptography.sha256(canonical(values));
        return db.transaction(
                () -> {
                    Map<String, Object>
                            initialDevice = administration.ingestDevice(code, authorization, false),
                            operation = operations.operation(id, true);
                    long deviceId = number(initialDevice, "id", 0);
                    operations.lockHardware(deviceId);
                    Map<String, Object> device = administration.ingestDevice(code, authorization),
                            member = member(id, deviceId);
                    if (fingerprint.equals(member.get("last_report_fingerprint"))
                            && target.equals(member.get("device_operation_status"))) {
                        checkRevision(member, expected, true);
                        return operations.get(id);
                    }
                    checkRevision(member, expected, false);
                    if (sampled.isAfter(clock.instant().plusSeconds(300)))
                        throw new ApiException(422, "FUTURE_REPORT_TIME", "状态采集时间超过允许偏差");
                    if (member.get("report_recorded_at") != null
                            && !sampled.isAfter(instant(member.get("report_recorded_at"))))
                        throw failure("STALE_CONE_REPORT", "旧采集时间不能覆盖较新的成员状态");
                    boolean leader = "master".equals(member.get("role"));
                    if (leader
                                    && (body.get("follow_link_status") != null
                                            || body.get("actual_follow_spacing_m") != null)
                            || !leader
                                    && (body.get("control_mode") != null
                                            || body.get("control_link_status") != null))
                        throw new ApiException(
                                422, "INVALID_CONE_MEASUREMENT", "主从设备不能上报对方专属控制或跟随测量");
                    double spacing =
                            ((Number)
                                            (member.get("follow_spacing_m") == null
                                                    ? operation.get("default_follow_spacing_m")
                                                    : member.get("follow_spacing_m")))
                                    .doubleValue();
                    if (body.get("sequence_no") != null
                                    && number(body, "sequence_no", -1)
                                            != number(member, "sequence_no", -2)
                            || body.get("follow_spacing_m") instanceof Number value
                                    && (leader
                                            || Double.compare(value.doubleValue(), spacing) != 0))
                        throw failure("CONE_CONFIGURATION_MISMATCH", "上报顺序或间距与已登记编组不一致");
                    String old = (String) member.get("device_operation_status");
                    nextMember(
                            old,
                            target,
                            (String) operation.get("operation_status"),
                            (String) member.get("state_before_exception"));
                    if (target.equals("parked")) {
                        if (leader) throw failure("SLAVE_CONFIRMATION_REQUIRED", "主锥桶不使用从桶驻车状态");
                        operations.freshPosition(deviceId, null);
                        if (member.get("parked_position") == null)
                            throw failure("PARK_EVIDENCE_REQUIRED", "缺少此前实际驻车确认");
                        Map<String, Object> difference =
                                db.one(
                                        "SELECT"
                                            + " ST_Distance(s.current_position::geography,m.parked_position::geography)"
                                            + " AS metres FROM device_status s JOIN"
                                            + " cone_operation_devices m ON m.device_id=s.device_id"
                                            + " WHERE m.id=?",
                                        member.get("id"));
                        if (((Number) difference.get("metres")).doubleValue() > 2)
                            throw failure("PARK_POSITION_CHANGED", "恢复驻车前须回到确认点两米内或重新人工确认");
                    }
                    String recovery =
                            EXCEPTIONS.contains(target)
                                    ? EXCEPTIONS.contains(old)
                                            ? (String) member.get("state_before_exception")
                                            : old
                                    : null;
                    db.execute(
                            "UPDATE cone_operation_devices SET"
                                + " device_operation_status=?,failure_reason=?,state_before_exception=?,report_recorded_at=?,report_received_at=?,communication_quality=?,position_accuracy=?,control_mode=?,control_link_status=?,follow_link_status=?,actual_follow_spacing_m=?,last_report_fingerprint=?,revision=revision+1,updated_at=clock_timestamp()"
                                + " WHERE id=?",
                            target,
                            body.get("failure_reason"),
                            recovery,
                            Database.timestamp(sampled),
                            Database.timestamp(clock.instant()),
                            body.get("communication_quality"),
                            body.get("position_accuracy"),
                            body.get("control_mode"),
                            body.get("control_link_status"),
                            body.get("follow_link_status"),
                            body.get("actual_follow_spacing_m"),
                            fingerprint,
                            member.get("id"));
                    String previousMode = string(member, "control_mode", ""),
                            mode = string(body, "control_mode", "");
                    if (mode.equals("manual_app") && !previousMode.equals("manual_app")
                            || mode.equals("idle") && previousMode.equals("manual_app"))
                        operations.history(
                                operation,
                                new Actor("device", deviceId),
                                mode.equals("manual_app")
                                        ? "control_session_started"
                                        : "control_session_ended",
                                deviceId,
                                null,
                                null,
                                null,
                                map("control_mode", mode));
                    if (target.equals("returned") && member.get("returned_at") == null) {
                        operations.freshPosition(deviceId, null);
                        db.execute(
                                "UPDATE cone_operation_devices SET returned_at=? WHERE id=?",
                                Database.timestamp(clock.instant()),
                                member.get("id"));
                    }
                    operations.rebuildGeometry(operation);
                    if (!old.equals(target))
                        operations.history(
                                operation,
                                new Actor("device", deviceId),
                                "member-status",
                                deviceId,
                                old,
                                target,
                                null,
                                map("reason", body.get("failure_reason")));
                    alarms.evaluate(device);
                    return operations.finish(id, true, "cone_operation_updated");
                });
    }

    private static void nextMember(
            String current, String target, String operation, String recovery) {
        if (TERMINAL.contains(operation)) throw failure("INVALID_CONE_MEMBER_TRANSITION", "作业已结束");
        if (EXCEPTIONS.contains(target)) return;
        String previous = EXCEPTIONS.contains(current) ? recovery : current;
        Set<String> allowed =
                switch (target) {
                    case "assigned" -> Set.of("created", "grouping", "ready");
                    case "following" -> Set.of("active", "returning");
                    case "parked" -> Set.of("active", "paused");
                    case "rejoining", "returning", "returned" -> Set.of("returning");
                    default -> Set.of();
                };
        if (allowed.contains(operation)
                && (target.equals(current)
                        || EXCEPTIONS.contains(current) && target.equals(previous)
                        || previous != null
                                && Set.of(
                                                "assigned:following",
                                                "following:returning",
                                                "rejoining:following",
                                                "rejoining:returning",
                                                "returning:returned")
                                        .contains(previous + ":" + target))) return;
        throw failure("INVALID_CONE_MEMBER_TRANSITION", "成员状态不允许该同步，驻车与入队须专用确认");
    }
}
