package cn.riskplatform.domain;

import static cn.riskplatform.common.Json.*;

import cn.riskplatform.audit.AuditLog;
import cn.riskplatform.common.*;
import cn.riskplatform.persistence.Database;
import cn.riskplatform.realtime.DomainEvents;

import java.time.*;
import java.util.*;

/** Bookkeeping of confirmed local work. This module never queues motor commands. */
public final class ConeOperations {
    public record Actor(String type, long id) {}

    public static final Set<String>
            ACTIVE = Set.of("created", "grouping", "ready", "active", "returning", "paused"),
            TERMINAL = Set.of("completed", "failed", "aborted"),
            EXCEPTIONS = Set.of("offline", "tilted", "displaced", "follow_lost", "failed");
    static final Set<String> CONFIGURABLE = Set.of("created", "grouping");
    private static final String[] OP_FIELDS = {
        "id",
        "operation_code",
        "name",
        "event_id",
        "master_device_id",
        "operation_status",
        "revision",
        "default_follow_spacing_m",
        "speed_limit_mps",
        "layout_label",
        "paused_from",
        "failure_reason",
        "created_at",
        "updated_at",
        "started_at",
        "active_at",
        "returning_at",
        "completed_at",
        "geometry_recorded_at"
    };
    private static final String[] MEMBER_FIELDS = {
        "id",
        "operation_id",
        "device_id",
        "role",
        "sequence_no",
        "follow_spacing_m",
        "device_operation_status",
        "revision",
        "parked_at",
        "parked_recorded_at",
        "rejoined_at",
        "returned_at",
        "report_recorded_at",
        "report_received_at",
        "communication_quality",
        "position_accuracy",
        "failure_reason",
        "created_at",
        "updated_at",
        "control_mode",
        "control_link_status",
        "follow_link_status",
        "actual_follow_spacing_m"
    };
    private final Database db;
    private final DeviceRepository devices;
    private final AuditLog audit;
    private final DomainEvents events;
    private final Clock clock;

    public ConeOperations(
            Database db,
            DeviceRepository devices,
            AuditLog audit,
            DomainEvents events,
            Clock clock) {
        this.db = db;
        this.devices = devices;
        this.audit = audit;
        this.events = events;
        this.clock = clock;
    }

    public Map<String, Object> operation(long id, boolean lock) {
        Map<String, Object> row =
                db.one(
                        "SELECT * FROM cone_operations WHERE id=?" + (lock ? " FOR UPDATE" : ""),
                        id);
        if (row == null) throw new ApiException(404, "CONE_OPERATION_NOT_FOUND", "锥桶作业不存在");
        return row;
    }

    public List<Map<String, Object>> members(long id) {
        return db.rows(
                "SELECT * FROM cone_operation_devices WHERE operation_id=? ORDER BY sequence_no",
                id);
    }

    public Map<String, Object> lockHardware(long id) {
        Map<String, Object> device = devices.byId(id, true);
        for (Map<String, Object> plan :
                db.rows(
                        "SELECT data FROM cooperation_plans WHERE state NOT IN"
                                + " ('completed','aborted','cancelled')"))
            if (objects(object(plan.get("data")).get("nodes")).stream()
                    .anyMatch(
                            node ->
                                    Objects.equals(
                                            node.get("target_device_code"),
                                            device.get("device_code"))))
                throw failure("CONE_DEVICE_OCCUPIED", "设备已参与App/Web协同布设任务");
        return device;
    }

    static void requireDevice(Map<String, Object> device, String role) {
        if (!yes(device, "enabled")
                || !(role.equals("master") ? "master_cone" : "slave_cone")
                        .equals(device.get("device_type")))
            throw failure("INVALID_CONE_DEVICE", "编组需要对应主从类型且已启用的锥桶");
    }

    static ApiException failure(String code, String message) {
        return new ApiException(409, code, message);
    }

    static long revision(Map<String, Object> body) {
        return Validation.integer(body, "expected_revision", 1, Long.MAX_VALUE);
    }

    static void checkRevision(Map<String, Object> row, long expected, boolean retry) {
        long current = number(row, "revision", 0);
        if (expected != current && !(retry && expected == current - 1))
            throw failure("STALE_CONE_REVISION", "作业或成员已变化，请读取最新版本后再提交");
    }

    void history(
            Map<String, Object> operation,
            Actor actor,
            String action,
            Long deviceId,
            String old,
            String next,
            String confirmation,
            Map<String, Object> details) {
        db.execute(
                "INSERT INTO"
                    + " cone_operation_history(operation_id,device_id,actor_type,actor_id,action,old_status,new_status,confirmation_id,details)"
                    + " VALUES (?,?,?,?,?,?,?,?,?::jsonb)",
                operation.get("id"),
                deviceId,
                actor.type,
                actor.id,
                action,
                old,
                next,
                confirmation,
                write(details));
        Map<String, Object> logged =
                map("device_id", deviceId, "old_status", old, "new_status", next);
        logged.putAll(details);
        audit.record(
                actor.type,
                actor.id,
                action,
                "cone_operation",
                number(operation, "id", 0),
                number(operation, "event_id", 0),
                null,
                logged);
    }

    Map<String, Object> finish(long id, boolean increment, String event) {
        if (increment)
            db.execute(
                    "UPDATE cone_operations SET revision=revision+1,updated_at=clock_timestamp()"
                            + " WHERE id=?",
                    id);
        Map<String, Object> result = get(id);
        events.device(event, map("cone_operation", result), number(result, "master_device_id", 0));
        return result;
    }

    public List<Map<String, Object>> publicOperations(List<Long> ids) {
        if (ids.isEmpty()) return List.of();
        String placeholders = String.join(",", Collections.nCopies(ids.size(), "?"));
        List<Map<String, Object>> rows =
                db.rows(
                        "SELECT o.*,ST_AsGeoJSON(o.actual_geometry)::jsonb AS"
                            + " geometry_json,COALESCE((SELECT"
                            + " jsonb_agg(to_jsonb(m)||jsonb_build_object('parked_position',ST_AsGeoJSON(m.parked_position)::jsonb)"
                            + " ORDER BY m.sequence_no) FROM cone_operation_devices m WHERE"
                            + " m.operation_id=o.id),'[]'::jsonb) AS member_json FROM"
                            + " cone_operations o WHERE o.id IN ("
                                + placeholders
                                + ")",
                        ids.toArray());
        Map<Long, Map<String, Object>> index = new HashMap<>();
        for (Map<String, Object> row : rows) {
            Map<String, Object> result = select(row, OP_FIELDS);
            result.put("actual_geometry", row.get("geometry_json"));
            List<Map<String, Object>> members = new ArrayList<>();
            for (Map<String, Object> member : objects(row.get("member_json"))) {
                Map<String, Object> item = select(member, MEMBER_FIELDS);
                item.put("parked_position", member.get("parked_position"));
                item.put(
                        "effective_follow_spacing_m",
                        "slave".equals(member.get("role"))
                                ? member.getOrDefault(
                                        "follow_spacing_m", row.get("default_follow_spacing_m"))
                                : null);
                if ("slave".equals(member.get("role")) && member.get("follow_spacing_m") == null)
                    item.put("effective_follow_spacing_m", row.get("default_follow_spacing_m"));
                members.add(item);
            }
            result.put("members", members);
            index.put(number(row, "id", 0), result);
        }
        return ids.stream().map(index::get).filter(Objects::nonNull).toList();
    }

    public Map<String, Object> get(long id) {
        List<Map<String, Object>> result = publicOperations(List.of(id));
        if (result.isEmpty()) throw new ApiException(404, "CONE_OPERATION_NOT_FOUND", "锥桶作业不存在");
        return result.getFirst();
    }

    public Map<String, Object> create(Actor actor, long masterId, Map<String, Object> body) {
        Validation.fields(
                body,
                "operation_code",
                "name",
                "event_id",
                "master_device_id",
                "default_follow_spacing_m",
                "speed_limit_mps",
                "layout_label");
        String code = Validation.code(body, "operation_code"),
                name = Validation.text(body, "name", 1, 128, true);
        long eventId = Validation.integer(body, "event_id", 1, Long.MAX_VALUE);
        double
                spacing =
                        body.containsKey("default_follow_spacing_m")
                                ? Validation.number(body, "default_follow_spacing_m", .3, 20)
                                : 1.5,
                speed =
                        body.containsKey("speed_limit_mps")
                                ? Validation.number(body, "speed_limit_mps", .05, 1)
                                : .5;
        layout(body);
        return db.transaction(
                () -> {
                    Map<String, Object> master = lockHardware(masterId);
                    requireDevice(master, "master");
                    requireFree(masterId);
                    Map<String, Object> event =
                            db.one("SELECT * FROM events WHERE id=? FOR UPDATE", eventId);
                    if (event == null) throw new ApiException(404, "EVENT_NOT_FOUND", "道路事件不存在");
                    requireEvent(event);
                    Map<String, Object> operation =
                            db.one(
                                    "INSERT INTO"
                                        + " cone_operations(operation_code,name,event_id,master_device_id,default_follow_spacing_m,speed_limit_mps,layout_label)"
                                        + " VALUES (?,?,?,?,?,?,?) RETURNING *",
                                    code,
                                    name,
                                    eventId,
                                    masterId,
                                    spacing,
                                    speed,
                                    body.get("layout_label"));
                    long id = number(operation, "id", 0);
                    db.execute(
                            "INSERT INTO"
                                + " cone_operation_devices(operation_id,operation_status,master_device_id,device_id,role,sequence_no)"
                                + " VALUES (?,'created',?,?,'master',0)",
                            id,
                            masterId,
                            masterId);
                    history(
                            operation,
                            actor,
                            "created",
                            null,
                            null,
                            "created",
                            null,
                            map("default_follow_spacing_m", spacing, "speed_limit_mps", speed));
                    return finish(id, false, "cone_operation_created");
                });
    }

    private void requireFree(long id) {
        if (db.count(
                        "SELECT count(*) FROM cone_operation_devices WHERE device_id=? AND"
                                + " operation_status IN"
                                + " ('created','grouping','ready','active','returning','paused')",
                        id)
                > 0) throw failure("CONE_DEVICE_OCCUPIED", "锥桶已参与其他活动作业");
    }

    private static void requireEvent(Map<String, Object> event) {
        if (Set.of("closed", "invalid").contains(event.get("event_status")))
            throw failure("EVENT_TERMINAL", "关联事件已结束");
    }

    private static void layout(Map<String, Object> body) {
        if (body.get("layout_label") != null)
            Validation.choice(
                    body, "layout_label", null, "linear", "taper", "enclosure", "irregular");
    }

    public Map<String, Object> patch(Actor actor, long id, Map<String, Object> body) {
        Validation.fields(
                body,
                "expected_revision",
                "name",
                "default_follow_spacing_m",
                "speed_limit_mps",
                "layout_label");
        long expected = revision(body);
        if (body.size() < 2) throw ApiException.invalid("需要提供修改字段");
        if (body.containsKey("name")) body.put("name", Validation.text(body, "name", 1, 128, true));
        if (body.containsKey("default_follow_spacing_m"))
            Validation.number(body, "default_follow_spacing_m", .3, 20);
        if (body.containsKey("speed_limit_mps")) Validation.number(body, "speed_limit_mps", .05, 1);
        layout(body);
        return db.transaction(
                () -> {
                    Map<String, Object> operation = operation(id, true);
                    checkRevision(operation, expected, false);
                    if (TERMINAL.contains(operation.get("operation_status")))
                        throw failure("CONE_OPERATION_TERMINAL", "已结束作业不能修改");
                    boolean config =
                            body.containsKey("default_follow_spacing_m")
                                    || body.containsKey("speed_limit_mps");
                    if (config && !CONFIGURABLE.contains(operation.get("operation_status")))
                        throw failure("CONE_GROUP_FROZEN", "就绪后不能改编组间距或速度限值");
                    Map<String, Object> details = copy(body);
                    details.remove("expected_revision");
                    details.forEach(
                            (key, value) ->
                                    db.execute(
                                            "UPDATE cone_operations SET " + key + "=? WHERE id=?",
                                            value,
                                            id));
                    if (config)
                        db.execute(
                                "UPDATE cone_operation_devices SET"
                                    + " report_received_at=NULL,last_report_fingerprint=NULL,revision=revision+1,updated_at=clock_timestamp()"
                                    + " WHERE operation_id=?",
                                id);
                    if (body.containsKey("layout_label")) rebuildGeometry(operation(id, false));
                    history(operation, actor, "updated", null, null, null, null, details);
                    return finish(id, true, "cone_operation_updated");
                });
    }

    public Map<String, Object> assign(Actor actor, long id, Map<String, Object> body) {
        Validation.fields(
                body, "expected_revision", "device_id", "role", "sequence_no", "follow_spacing_m");
        long expected = revision(body),
                deviceId = Validation.integer(body, "device_id", 1, Long.MAX_VALUE),
                sequence = Validation.integer(body, "sequence_no", 0, 63);
        String role = Validation.choice(body, "role", null, "master", "slave");
        if (body.get("follow_spacing_m") != null)
            Validation.number(body, "follow_spacing_m", .3, 20);
        if (role.equals("master") && (sequence != 0 || body.get("follow_spacing_m") != null)
                || role.equals("slave") && sequence == 0)
            throw ApiException.invalid("主桶须为0号且无跟随间距，从桶须从1号开始");
        return db.transaction(
                () -> {
                    Map<String, Object> operation = operation(id, true);
                    checkRevision(operation, expected, false);
                    configurable(operation);
                    long master = number(operation, "master_device_id", 0);
                    for (long hardware : new TreeSet<>(List.of(master, deviceId)))
                        lockHardware(hardware);
                    requireDevice(devices.byId(deviceId, false), role);
                    List<Map<String, Object>> members = members(id);
                    Map<String, Object> current =
                            members.stream()
                                    .filter(row -> number(row, "device_id", 0) == deviceId)
                                    .findFirst()
                                    .orElse(null);
                    if (current == null) requireFree(deviceId);
                    if (role.equals("master")) {
                        if (current == null) {
                            db.execute(
                                    "DELETE FROM cone_operation_devices WHERE operation_id=? AND"
                                            + " role='master'",
                                    id);
                            db.execute(
                                    "UPDATE cone_operations SET master_device_id=? WHERE id=?",
                                    deviceId,
                                    id);
                            db.execute(
                                    "INSERT INTO"
                                        + " cone_operation_devices(operation_id,operation_status,master_device_id,device_id,role,sequence_no)"
                                        + " VALUES (?,?,?,?,'master',0)",
                                    id,
                                    operation.get("operation_status"),
                                    deviceId,
                                    deviceId);
                        } else if (!"master".equals(current.get("role")))
                            throw failure("CONE_ROLE_CONFLICT", "从锥桶不能直接改为主锥桶");
                    } else {
                        List<Map<String, Object>> slaves =
                                new ArrayList<>(
                                        members.stream()
                                                .filter(
                                                        row ->
                                                                "slave".equals(row.get("role"))
                                                                        && number(
                                                                                        row,
                                                                                        "device_id",
                                                                                        0)
                                                                                != deviceId)
                                                .toList());
                        if (slaves.size() >= 63 || sequence > slaves.size() + 1)
                            throw new ApiException(422, "INVALID_CONE_SEQUENCE", "从锥桶顺序必须连续且最多63台");
                        if (current == null)
                            current =
                                    db.one(
                                            "INSERT INTO"
                                                + " cone_operation_devices(operation_id,operation_status,master_device_id,device_id,role,sequence_no)"
                                                + " VALUES (?,?,?,?,'slave',?) RETURNING *",
                                            id,
                                            operation.get("operation_status"),
                                            master,
                                            deviceId,
                                            sequence);
                        if (!"slave".equals(current.get("role")))
                            throw failure("CONE_ROLE_CONFLICT", "主锥桶不能加入从锥桶队列");
                        slaves.add((int) sequence - 1, current);
                        for (int i = 0; i < slaves.size(); i++)
                            db.execute(
                                    "UPDATE cone_operation_devices SET"
                                        + " sequence_no=?,revision=revision+1,updated_at=clock_timestamp()"
                                        + " WHERE id=?",
                                    i + 1,
                                    slaves.get(i).get("id"));
                        db.execute(
                                "UPDATE cone_operation_devices SET follow_spacing_m=? WHERE id=?",
                                body.get("follow_spacing_m"),
                                current.get("id"));
                    }
                    db.execute(
                            "UPDATE cone_operation_devices SET"
                                    + " report_received_at=NULL,last_report_fingerprint=NULL WHERE"
                                    + " operation_id=?",
                            id);
                    history(
                            operation,
                            actor,
                            "device-assigned",
                            deviceId,
                            null,
                            null,
                            null,
                            map(
                                    "role",
                                    role,
                                    "sequence_no",
                                    sequence,
                                    "follow_spacing_m",
                                    body.get("follow_spacing_m")));
                    return finish(id, true, "cone_operation_updated");
                });
    }

    private static void configurable(Map<String, Object> operation) {
        if (!CONFIGURABLE.contains(operation.get("operation_status")))
            throw failure("CONE_GROUP_FROZEN", "只能在创建或编组阶段调整设备");
    }

    public Map<String, Object> remove(
            Actor actor, long id, long deviceId, Map<String, Object> body) {
        actionBody(body);
        return db.transaction(
                () -> {
                    Map<String, Object> operation = operation(id, true);
                    checkRevision(operation, revision(body), false);
                    configurable(operation);
                    Map<String, Object> member =
                            db.one(
                                    "SELECT * FROM cone_operation_devices WHERE operation_id=? AND"
                                            + " device_id=?",
                                    id,
                                    deviceId);
                    if (member == null)
                        throw new ApiException(404, "CONE_MEMBER_NOT_FOUND", "设备不属于本作业");
                    if ("master".equals(member.get("role")))
                        throw failure("MASTER_REQUIRED", "不能移除唯一主锥桶，请先明确替换主锥桶");
                    lockHardware(deviceId);
                    db.execute("DELETE FROM cone_operation_devices WHERE id=?", member.get("id"));
                    List<Map<String, Object>> rows = members(id);
                    int index = 0;
                    for (Map<String, Object> row : rows)
                        if ("slave".equals(row.get("role")))
                            db.execute(
                                    "UPDATE cone_operation_devices SET"
                                        + " sequence_no=?,revision=revision+1,updated_at=clock_timestamp()"
                                        + " WHERE id=?",
                                    ++index,
                                    row.get("id"));
                    db.execute(
                            "UPDATE cone_operation_devices SET"
                                    + " report_received_at=NULL,last_report_fingerprint=NULL WHERE"
                                    + " operation_id=?",
                            id);
                    history(operation, actor, "device-removed", deviceId, null, null, null, map());
                    return finish(id, true, "cone_operation_updated");
                });
    }

    static void actionBody(Map<String, Object> body) {
        Validation.fields(body, "expected_revision", "local_result_confirmed", "reason");
        revision(body);
        if (!Validation.bool(body, "local_result_confirmed"))
            throw ApiException.invalid("必须明确确认现场本地结果");
        if (body.get("reason") != null)
            body.put("reason", Validation.text(body, "reason", 1, 1000, true));
    }

    public Map<String, Object> transition(
            Actor actor, long id, String action, Map<String, Object> body) {
        actionBody(body);
        return db.transaction(
                () -> {
                    Map<String, Object> operation = operation(id, true);
                    checkRevision(operation, revision(body), false);
                    String current = (String) operation.get("operation_status"),
                            target = next(current, action, (String) operation.get("paused_from"));
                    List<Map<String, Object>> members = members(id);
                    if (Set.of("grouping", "ready", "active").contains(target)) {
                        if (members.size() < 2)
                            throw failure("CONE_GROUP_INCOMPLETE", "需要一个主锥桶及连续排序的从锥桶");
                        for (int i = 0; i < members.size(); i++)
                            if (number(members.get(i), "sequence_no", -1) != i)
                                throw failure("CONE_GROUP_INCOMPLETE", "从锥桶编号须连续");
                        List<Map<String, Object>> sorted = new ArrayList<>(members);
                        sorted.sort(Comparator.comparingLong(row -> number(row, "device_id", 0)));
                        for (Map<String, Object> row : sorted)
                            requireDevice(
                                    lockHardware(number(row, "device_id", 0)),
                                    (String) row.get("role"));
                        requireEvent(
                                db.one(
                                        "SELECT * FROM events WHERE id=? FOR UPDATE",
                                        operation.get("event_id")));
                    }
                    if (Set.of("mark-ready", "start").contains(action))
                        for (Map<String, Object> row : members) {
                            if (!"assigned".equals(row.get("device_operation_status"))
                                    || row.get("report_received_at") == null
                                    || operation.get("started_at") == null
                                    || instant(row.get("report_received_at"))
                                            .isBefore(instant(operation.get("started_at")))
                                    || instant(row.get("report_received_at"))
                                            .isBefore(clock.instant().minusSeconds(120)))
                                throw failure("CONE_MEMBERS_NOT_READY", "设备须在本次编组期间完成有效状态同步");
                            freshPosition(number(row, "device_id", 0), null);
                        }
                    if (target.equals("completed")
                            && members.stream()
                                    .anyMatch(
                                            row ->
                                                    !"returned"
                                                            .equals(
                                                                    row.get(
                                                                            "device_operation_status"))))
                        throw failure("CONE_NOT_RETURNED", "主从设备尚未全部确认回收完成");
                    if (Set.of("pause", "fail").contains(action) && body.get("reason") == null)
                        throw new ApiException(422, "CONE_REASON_REQUIRED", "暂停或失败需要说明现场原因");
                    if (target.equals("returning") && operation.get("returning_at") == null)
                        rebuildGeometry(operation);
                    db.execute(
                            "UPDATE cone_operations SET paused_from=?,failure_reason=? WHERE id=?",
                            target.equals("paused")
                                    ? current
                                    : current.equals("paused")
                                            ? null
                                            : operation.get("paused_from"),
                            body.get("reason"),
                            id);
                    if (action.equals("start-grouping")) setTime(id, "started_at");
                    if (action.equals("start") && operation.get("active_at") == null)
                        setTime(id, "active_at");
                    if (target.equals("returning") && operation.get("returning_at") == null)
                        setTime(id, "returning_at");
                    if (TERMINAL.contains(target)) setTime(id, "completed_at");
                    db.execute(
                            "UPDATE cone_operations SET operation_status=? WHERE id=?", target, id);
                    history(
                            operation,
                            actor,
                            action,
                            null,
                            current,
                            target,
                            null,
                            map("local_result_confirmed", true, "reason", body.get("reason")));
                    return finish(id, true, "cone_operation_updated");
                });
    }

    private static String next(String current, String action, String paused) {
        if (action.equals("abort") && ACTIVE.contains(current)) return "aborted";
        if (action.equals("fail") && ACTIVE.contains(current) && !current.equals("created"))
            return "failed";
        if (action.equals("pause")
                && Set.of("grouping", "ready", "active", "returning").contains(current))
            return "paused";
        if (action.equals("resume")
                && current.equals("paused")
                && paused != null
                && Set.of("grouping", "ready", "active", "returning").contains(paused))
            return paused;
        if (action.equals("start-return") && current.equals("paused")) return "returning";
        String[] edge =
                Map.of(
                                "start-grouping",
                                new String[] {"created", "grouping"},
                                "mark-ready",
                                new String[] {"grouping", "ready"},
                                "start",
                                new String[] {"ready", "active"},
                                "start-return",
                                new String[] {"active", "returning"},
                                "complete",
                                new String[] {"returning", "completed"})
                        .get(action);
        if (edge != null && edge[0].equals(current)) return edge[1];
        throw failure("INVALID_CONE_TRANSITION", "当前作业状态不允许该操作");
    }

    private void setTime(long id, String key) {
        db.execute(
                "UPDATE cone_operations SET " + key + "=? WHERE id=?",
                Database.timestamp(clock.instant()),
                id);
    }

    Map<String, Object> freshPosition(long id, Object expected) {
        Map<String, Object> status = devices.status(id);
        if (status.get("current_position") == null
                || status.get("position_recorded_at") == null
                || status.get("last_heartbeat_at") == null)
            throw failure("CONE_POSITION_REQUIRED", "确认需要设备最近实际位置");
        if (instant(status.get("last_heartbeat_at")).isBefore(clock.instant().minusSeconds(120))
                || instant(status.get("position_recorded_at"))
                        .isBefore(clock.instant().minusSeconds(120))
                || instant(status.get("position_recorded_at"))
                        .isAfter(clock.instant().plusSeconds(300)))
            throw failure("CONE_POSITION_STALE", "设备实际位置超过两分钟，请先同步现场位置");
        if (expected != null
                && !instant(expected).equals(instant(status.get("position_recorded_at"))))
            throw failure("CONE_POSITION_CHANGED", "设备位置已变化，请读取最新位置后确认");
        return status;
    }

    void rebuildGeometry(Map<String, Object> operation) {
        if (operation.get("returning_at") != null
                || !Set.of("created", "grouping", "ready", "active", "paused")
                        .contains(operation.get("operation_status"))) return;
        long id = number(operation, "id", 0);
        boolean enclosure = "enclosure".equals(operation.get("layout_label")), closed = false;
        if (enclosure && operation.get("started_at") != null) {
            Map<String, Object> track =
                    db.one(
                            "WITH points AS (SELECT position,recorded_at,id FROM device_positions"
                                + " WHERE device_id=? AND recorded_at>=? AND recorded_at<=? ORDER"
                                + " BY recorded_at,id LIMIT 1001), first_point AS (SELECT position"
                                + " FROM points ORDER BY recorded_at,id LIMIT 1), last_point AS"
                                + " (SELECT position FROM points ORDER BY recorded_at DESC,id DESC"
                                + " LIMIT 1) SELECT count(*) AS count,count(DISTINCT"
                                + " ST_AsEWKT(position)) AS unique_points,ST_Distance((SELECT"
                                + " position FROM first_point)::geography,(SELECT position FROM"
                                + " last_point)::geography) AS"
                                + " closing,max(ST_Distance(position::geography,(SELECT position"
                                + " FROM first_point)::geography)) AS span FROM points",
                            operation.get("master_device_id"),
                            Database.timestamp(instant(operation.get("started_at"))),
                            Database.timestamp(clock.instant()));
            closed =
                    number(track, "count", 0) >= 3
                            && number(track, "count", 0) <= 1000
                            && number(track, "unique_points", 0) >= 3
                            && track.get("closing") instanceof Number distance
                            && distance.doubleValue() <= 2
                            && track.get("span") instanceof Number span
                            && span.doubleValue() >= 5;
        }
        db.execute(
                "WITH parked AS (SELECT parked_position,sequence_no FROM cone_operation_devices"
                    + " WHERE operation_id=? AND device_operation_status='parked' AND"
                    + " parked_position IS NOT NULL), measured AS (SELECT count(*) AS"
                    + " n,count(DISTINCT ST_AsEWKT(parked_position)) AS"
                    + " unique_points,ST_MakeLine(parked_position ORDER BY sequence_no) AS line"
                    + " FROM parked), candidates AS (SELECT line,CASE WHEN ? AND n>=3 AND"
                    + " unique_points>=3 THEN ST_MakePolygon(ST_AddPoint(line,ST_StartPoint(line)))"
                    + " ELSE NULL END AS polygon FROM measured WHERE n>=2 AND unique_points>=2),"
                    + " valid AS (SELECT CASE WHEN polygon IS NOT NULL AND ST_IsValid(polygon) AND"
                    + " ST_IsSimple(polygon) AND NOT ST_IsEmpty(polygon) THEN polygon WHEN"
                    + " ST_IsValid(line) AND ST_IsSimple(line) AND NOT ST_IsEmpty(line) THEN line"
                    + " ELSE NULL END AS shape FROM candidates) UPDATE cone_operations SET"
                    + " actual_geometry=(SELECT shape FROM"
                    + " valid),geometry_recorded_at=?,updated_at=clock_timestamp() WHERE id=?",
                id,
                enclosure && closed,
                Database.timestamp(clock.instant()),
                id);
    }
}
