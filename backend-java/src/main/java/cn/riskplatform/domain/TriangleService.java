package cn.riskplatform.domain;

import static cn.riskplatform.common.Json.*;

import cn.riskplatform.audit.AuditLog;
import cn.riskplatform.common.*;
import cn.riskplatform.persistence.Database;
import cn.riskplatform.realtime.DomainEvents;
import cn.riskplatform.security.Principal;

import java.time.*;
import java.util.*;

public final class TriangleService {
    private static final String ACTIVE =
            "('created','checking','deploying','deployed','return_requested','returning','paused')";
    private static final String PROJECTION =
            "SELECT"
                + " t.revision,t.id,t.task_code,t.device_id,t.event_id,t.road_scene,t.traffic_direction,t.target_distance_m,t.task_status,t.created_at,t.started_at,t.deployed_at,t.return_requested_at,t.returned_at,t.completed_at,t.failure_reason,ST_AsGeoJSON(t.target_position)::jsonb"
                + " AS target_position,ST_AsGeoJSON(t.actual_position)::jsonb AS"
                + " actual_position,ST_Distance(t.target_position::geography,t.actual_position::geography)"
                + " AS position_error_m,ST_Distance(t.target_position::geography,e.location::geography)"
                + " AS event_target_distance_m FROM triangle_tasks t JOIN events e ON"
                + " e.id=t.event_id";
    private static final Map<String, Set<String>> DEVICE_EDGES =
            Map.of(
                    "deploying",
                    Set.of("checking"),
                    "deployed",
                    Set.of("deploying"),
                    "returning",
                    Set.of("return_requested"),
                    "completed",
                    Set.of("returning"),
                    "rejected",
                    Set.of("checking"),
                    "paused",
                    Set.of("deploying", "deployed", "returning"),
                    "aborted",
                    Set.of(
                            "checking",
                            "deploying",
                            "deployed",
                            "return_requested",
                            "returning",
                            "paused"),
                    "failed",
                    Set.of(
                            "checking",
                            "deploying",
                            "deployed",
                            "return_requested",
                            "returning",
                            "paused"));
    private final Database db;
    private final DeviceRepository devices;
    private final AuditLog audit;
    private final DomainEvents events;
    private final AlarmService alarms;
    private final Clock clock;

    public TriangleService(
            Database db,
            DeviceRepository devices,
            AuditLog audit,
            DomainEvents events,
            AlarmService alarms,
            Clock clock) {
        this.db = db;
        this.devices = devices;
        this.audit = audit;
        this.events = events;
        this.alarms = alarms;
        this.clock = clock;
    }

    public Map<String, Object> get(long id) {
        Map<String, Object> task = db.one(PROJECTION + " WHERE t.id=?", id);
        if (task == null) throw new ApiException(404, "TASK_NOT_FOUND", "三角牌任务不存在");
        return task;
    }

    public List<Map<String, Object>> list(
            Long deviceId, int limit, int offset, boolean activeOnly) {
        String where = " WHERE true";
        List<Object> args = new ArrayList<>();
        if (deviceId != null) {
            where += " AND t.device_id=?";
            args.add(deviceId);
        }
        if (activeOnly) where += " AND t.task_status IN " + ACTIVE;
        args.add(limit);
        args.add(offset);
        return db.rows(
                PROJECTION + where + " ORDER BY t.created_at DESC,t.id DESC LIMIT ? OFFSET ?",
                args.toArray());
    }

    public Map<String, Object> create(Principal user, long deviceId, Map<String, Object> body) {
        user.requireWriter();
        Validation.fields(
                body,
                "task_code",
                "device_id",
                "event_id",
                "road_scene",
                "traffic_direction",
                "target_distance_m",
                "target_longitude",
                "target_latitude");
        String code = Validation.code(body, "task_code"),
                scene = Validation.text(body, "road_scene", 1, 64, true),
                direction = Validation.text(body, "traffic_direction", 1, 128, true);
        long eventId = Validation.integer(body, "event_id", 1, Long.MAX_VALUE);
        double distance = Validation.number(body, "target_distance_m", Double.MIN_VALUE, 10000),
                lng = Validation.number(body, "target_longitude", -180, 180),
                lat = Validation.number(body, "target_latitude", -90, 90);
        return db.transaction(
                () -> {
                    Map<String, Object> device = devices.byId(deviceId, true);
                    if (!"triangle".equals(device.get("device_type")) || !yes(device, "enabled"))
                        throw new ApiException(409, "INVALID_TRIANGLE_DEVICE", "任务需要启用的三角警示牌");
                    Map<String, Object> event =
                            db.one("SELECT * FROM events WHERE id=? FOR UPDATE", eventId);
                    if (event == null) throw new ApiException(404, "EVENT_NOT_FOUND", "道路事件不存在");
                    if (Set.of("closed", "invalid").contains(string(event, "event_status", "")))
                        throw new ApiException(409, "EVENT_TERMINAL", "不能为已结束事件创建任务");
                    long id =
                            number(
                                    db.one(
                                            "INSERT INTO"
                                                + " triangle_tasks(task_code,device_id,event_id,road_scene,traffic_direction,target_distance_m,target_position)"
                                                + " VALUES"
                                                + " (?,?,?,?,?,?,ST_SetSRID(ST_MakePoint(?,?),4326))"
                                                + " RETURNING id",
                                            code,
                                            deviceId,
                                            eventId,
                                            scene,
                                            direction,
                                            distance,
                                            lng,
                                            lat),
                                    "id",
                                    0);
                    Map<String, Object> task = get(id);
                    audit.record(
                            user,
                            "created",
                            "triangle_task",
                            id,
                            eventId,
                            map(
                                    "new_status",
                                    "created",
                                    "device_id",
                                    deviceId,
                                    "revision",
                                    1,
                                    "target_position",
                                    task.get("target_position"),
                                    "target_distance_m",
                                    distance));
                    events.device("triangle_task_created", map("triangle_task", task), deviceId);
                    return task;
                });
    }

    public Map<String, Object> transition(
            Principal user, Long ingestDevice, long id, String action, Map<String, Object> body) {
        if (ingestDevice == null) user.requireWriter();
        else validateConfirmation(body);
        return db.transaction(
                () -> {
                    Map<String, Object> initial = get(id);
                    long deviceId = number(initial, "device_id", 0);
                    if (ingestDevice != null && ingestDevice != deviceId)
                        throw new ApiException(403, "TASK_DEVICE_MISMATCH", "设备不能确认其他设备的任务");
                    Map<String, Object> device = devices.byId(deviceId, true);
                    Map<String, Object> task =
                            db.one(
                                    "SELECT *,ST_X(actual_position) AS"
                                            + " actual_longitude,ST_Y(actual_position) AS"
                                            + " actual_latitude FROM triangle_tasks WHERE id=? FOR"
                                            + " UPDATE",
                                    id);
                    String current = (String) task.get("task_status");
                    long revision = number(task, "revision", 0);
                    Long expected =
                            body.get("expected_revision") == null
                                    ? null
                                    : Validation.integer(
                                            body, "expected_revision", 1, Long.MAX_VALUE);
                    if (ingestDevice != null && current.equals(action)) {
                        if (expected != null && expected != revision && expected != revision - 1)
                            throw conflict("STALE_TASK_REVISION", "重复确认的任务版本已过期");
                        if (body.get("failure_reason") != null
                                && !Objects.equals(
                                        body.get("failure_reason"), task.get("failure_reason")))
                            throw conflict("CONFIRMATION_CONFLICT", "重复确认的异常说明不一致");
                        if (body.get("actual_longitude") != null
                                && (!equalNumber(
                                                task.get("actual_longitude"),
                                                body.get("actual_longitude"))
                                        || !equalNumber(
                                                task.get("actual_latitude"),
                                                body.get("actual_latitude"))))
                            throw conflict("CONFIRMATION_CONFLICT", "重复确认的实际位置不一致");
                        return get(id);
                    }
                    if (expected != null && expected != revision)
                        throw conflict("STALE_TASK_REVISION", "任务已变化，请读取最新状态后再确认");
                    String target;
                    if (ingestDevice != null) {
                        if (!DEVICE_EDGES.getOrDefault(action, Set.of()).contains(current))
                            throw conflict("INVALID_TASK_TRANSITION", "当前任务状态不允许该操作");
                        target = action;
                    } else
                        target =
                                switch (action) {
                                    case "start" -> current.equals("created") ? "checking" : null;
                                    case "request-return" ->
                                            Set.of("deployed", "paused").contains(current)
                                                    ? "return_requested"
                                                    : null;
                                    case "abort" ->
                                            Set.of("created", "checking").contains(current)
                                                    ? "aborted"
                                                    : null;
                                    default -> null;
                                };
                    if (target == null) throw conflict("INVALID_TASK_TRANSITION", "当前任务状态不允许该操作");
                    if (ingestDevice == null && action.equals("start")) {
                        Map<String, Object>
                                event =
                                        db.one(
                                                "SELECT * FROM events WHERE id=? FOR UPDATE",
                                                task.get("event_id")),
                                status = devices.status(deviceId);
                        if (!yes(device, "enabled")
                                || Set.of("closed", "invalid")
                                        .contains(string(event, "event_status", "")))
                            throw conflict("TASK_NOT_STARTABLE", "设备已停用或关联事件已结束");
                        if (!"online".equals(status.get("online_status"))
                                || status.get("last_heartbeat_at") == null
                                || instant(status.get("last_heartbeat_at"))
                                        .isBefore(clock.instant().minusSeconds(120)))
                            throw conflict("DEVICE_OFFLINE", "设备缺少最近两分钟内的在线心跳");
                        if (!(status.get("battery") instanceof Number battery)
                                || battery.doubleValue() < 20)
                            throw conflict("LOW_BATTERY", "启动任务需要设备电量至少20%");
                        setTime(id, "started_at");
                    }
                    if (body.get("actual_longitude") != null)
                        db.execute(
                                "UPDATE triangle_tasks SET"
                                    + " actual_position=ST_SetSRID(ST_MakePoint(?,?),4326) WHERE"
                                    + " id=?",
                                body.get("actual_longitude"),
                                body.get("actual_latitude"),
                                id);
                    if (body.get("failure_reason") != null)
                        db.execute(
                                "UPDATE triangle_tasks SET failure_reason=? WHERE id=?",
                                body.get("failure_reason"),
                                id);
                    if (target.equals("deployed")) setTime(id, "deployed_at");
                    if (target.equals("return_requested")
                            && task.get("return_requested_at") == null)
                        setTime(id, "return_requested_at");
                    if (target.equals("completed")) {
                        setTime(id, "returned_at");
                        setTime(id, "completed_at");
                    }
                    if (Set.of("rejected", "aborted", "failed").contains(target))
                        setTime(id, "completed_at");
                    db.execute(
                            "UPDATE triangle_tasks SET revision=revision+1,task_status=? WHERE"
                                    + " id=?",
                            target,
                            id);
                    Map<String, Object> result = get(id),
                            details =
                                    map(
                                            "old_status",
                                            current,
                                            "new_status",
                                            target,
                                            "device_id",
                                            deviceId,
                                            "revision",
                                            revision + 1,
                                            "actual_position",
                                            body.get("actual_longitude") == null
                                                    ? null
                                                    : map(
                                                            "type",
                                                            "Point",
                                                            "coordinates",
                                                            List.of(
                                                                    body.get("actual_longitude"),
                                                                    body.get("actual_latitude"))));
                    if (ingestDevice == null)
                        audit.record(
                                user,
                                action,
                                "triangle_task",
                                id,
                                number(task, "event_id", 0),
                                details);
                    else
                        audit.record(
                                "device",
                                ingestDevice,
                                action,
                                "triangle_task",
                                id,
                                number(task, "event_id", 0),
                                (String) body.get("failure_reason"),
                                details);
                    alarms.evaluate(device, result);
                    events.device("triangle_task_updated", map("triangle_task", result), deviceId);
                    return result;
                });
    }

    private void setTime(long id, String key) {
        db.execute(
                "UPDATE triangle_tasks SET " + key + "=? WHERE id=?",
                Database.timestamp(clock.instant()),
                id);
    }

    private static ApiException conflict(String code, String message) {
        return new ApiException(409, code, message);
    }

    private static boolean equalNumber(Object left, Object right) {
        return left instanceof Number a
                && right instanceof Number b
                && Double.compare(a.doubleValue(), b.doubleValue()) == 0;
    }

    private static void validateConfirmation(Map<String, Object> body) {
        Validation.fields(
                body,
                "state",
                "expected_revision",
                "actual_longitude",
                "actual_latitude",
                "failure_reason");
        String state =
                Validation.choice(
                        body,
                        "state",
                        null,
                        "deploying",
                        "deployed",
                        "returning",
                        "completed",
                        "rejected",
                        "paused",
                        "aborted",
                        "failed");
        boolean actual = body.get("actual_longitude") != null;
        if (actual != (body.get("actual_latitude") != null)
                || Set.of("deployed", "completed").contains(state) && !actual)
            throw ApiException.invalid("需同时提供实际经纬度，到位与完成状态必须包含实际坐标");
        if (actual) {
            Validation.number(body, "actual_longitude", -180, 180);
            Validation.number(body, "actual_latitude", -90, 90);
        }
        if (Set.of("rejected", "paused", "aborted", "failed").contains(state))
            body.put("failure_reason", Validation.text(body, "failure_reason", 1, 1000, true));
        else if (body.get("failure_reason") != null)
            throw ApiException.invalid("仅异常状态允许failure_reason");
    }
}
