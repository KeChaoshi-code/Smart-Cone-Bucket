package cn.riskplatform.domain;

import static cn.riskplatform.common.Json.*;

import cn.riskplatform.audit.AuditLog;
import cn.riskplatform.common.*;
import cn.riskplatform.persistence.Database;
import cn.riskplatform.realtime.DomainEvents;
import cn.riskplatform.security.*;

import java.time.*;
import java.time.format.DateTimeFormatter;
import java.util.*;

public final class EventService {
    private static final String PROJECTION =
            "id,event_code,event_type,event_status,title,description,road_name,road_direction,lane,severity,confidence,source,created_at,updated_at,expire_at,closed_at,ST_AsGeoJSON(location)::jsonb"
                + " AS location,ST_AsGeoJSON(geometry)::jsonb AS geometry";
    private static final Map<String, String> NAMES =
            Map.of(
                    "vehicle_breakdown",
                    "车辆故障",
                    "traffic_accident",
                    "交通事故",
                    "road_maintenance",
                    "道路养护",
                    "facility_repair",
                    "设施抢修",
                    "temporary_construction",
                    "临时施工",
                    "other",
                    "其他事件");
    private static final Set<String> OPTIONAL =
            Set.of("description", "road_name", "road_direction", "lane", "confidence", "expire_at");
    private final Database db;
    private final AuditLog audit;
    private final Clock clock;
    private final DomainEvents events;

    public EventService(Database db, AuditLog audit, Clock clock, DomainEvents events) {
        this.db = db;
        this.audit = audit;
        this.clock = clock;
        this.events = events;
    }

    public List<Map<String, Object>> list(int limit, int offset, String state, String query) {
        StringBuilder sql = new StringBuilder("SELECT " + PROJECTION + " FROM events WHERE true");
        List<Object> args = new ArrayList<>();
        if (state != null) {
            validateState(state);
            sql.append(" AND event_status=?");
            args.add(state);
        }
        if (query != null) {
            if (query.length() > 120) throw ApiException.invalid("搜索关键词过长");
            for (String word : query.strip().split("\\s+")) {
                if (word.isEmpty()) continue;
                sql.append(
                        " AND (event_code ILIKE ? ESCAPE '\\' OR title ILIKE ? ESCAPE '\\' OR"
                            + " road_name ILIKE ? ESCAPE '\\' OR description ILIKE ? ESCAPE '\\' OR"
                            + " event_type ILIKE ? ESCAPE '\\')");
                String match =
                        "%"
                                + word.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
                                + "%";
                for (int i = 0; i < 5; i++) args.add(match);
            }
        }
        sql.append(" ORDER BY created_at DESC,id DESC LIMIT ? OFFSET ?");
        args.add(limit);
        args.add(offset);
        return db.rows(sql.toString(), args.toArray());
    }

    public Map<String, Object> get(long id, boolean history) {
        Map<String, Object> event = db.one("SELECT " + PROJECTION + " FROM events WHERE id=?", id);
        if (event == null) throw new ApiException(404, "EVENT_NOT_FOUND", "事件不存在");
        if (history)
            event.put(
                    "event_history",
                    db.rows(
                            "SELECT id,event_id,action,old_status,new_status,description,created_at"
                                + " FROM event_history WHERE event_id=? ORDER BY created_at DESC,id"
                                + " DESC LIMIT 100",
                            id));
        return event;
    }

    private Map<String, Object> lock(long id) {
        Map<String, Object> event =
                db.one(
                        "SELECT id,event_status,event_type,road_name FROM events WHERE id=? FOR"
                                + " UPDATE",
                        id);
        if (event == null) throw new ApiException(404, "EVENT_NOT_FOUND", "事件不存在");
        return event;
    }

    public Map<String, Object> create(Principal user, Map<String, Object> body) {
        user.requireWriter();
        return insert(user, body);
    }

    Map<String, Object> createWorkerReport(Principal user, Map<String, Object> body) {
        if (!"app".equals(user.clientType())) throw new ApiException(403, "FORBIDDEN", "需要App身份");
        Map<String, Object> report = copy(body);
        report.put("source", "worker");
        return insert(user, report);
    }

    private Map<String, Object> insert(Principal user, Map<String, Object> body) {
        Validation.fields(
                body,
                "event_code",
                "event_type",
                "title",
                "description",
                "latitude",
                "longitude",
                "road_name",
                "road_direction",
                "lane",
                "severity",
                "confidence",
                "source",
                "expire_at");
        String type =
                Validation.choice(body, "event_type", null, NAMES.keySet().toArray(String[]::new));
        String code =
                body.containsKey("event_code")
                        ? Validation.code(body, "event_code")
                        : "EVT-"
                                + DateTimeFormatter.ofPattern("uuuuMMdd-HHmmss")
                                        .withZone(ZoneOffset.UTC)
                                        .format(clock.instant())
                                + "-"
                                + LegacyCryptography.identifier()
                                        .substring(0, 16)
                                        .toUpperCase(Locale.ROOT);
        String title =
                body.get("title") == null
                        ? summary(type, (String) body.get("road_name"))
                        : Validation.text(body, "title", 1, 200, true);
        double longitude = Validation.number(body, "longitude", -180, 180),
                latitude = Validation.number(body, "latitude", -90, 90);
        validateOptional(body);
        String severity =
                Validation.choice(body, "severity", "medium", "low", "medium", "high", "critical");
        String source =
                body.containsKey("source")
                        ? Validation.text(body, "source", 1, 64, false)
                        : "manual";
        return db.transaction(
                () -> {
                    Map<String, Object> row =
                            db.one(
                                    "INSERT INTO"
                                        + " events(event_code,event_type,event_status,title,description,location,road_name,road_direction,lane,severity,confidence,source,expire_at)"
                                        + " VALUES"
                                        + " (?,?,'pending',?,?,ST_SetSRID(ST_MakePoint(?,?),4326),?,?,?,?,?,?,?)"
                                        + " RETURNING id",
                                    code,
                                    type,
                                    title,
                                    body.get("description"),
                                    longitude,
                                    latitude,
                                    body.get("road_name"),
                                    body.get("road_direction"),
                                    body.get("lane"),
                                    severity,
                                    body.get("confidence"),
                                    source,
                                    body.get("expire_at") == null
                                            ? null
                                            : Database.timestamp(instant(body.get("expire_at"))));
                    long id = number(row, "id", 0);
                    long historyId = history(id, "created", null, "pending", "管理端创建事件");
                    audit.record(
                            user,
                            "created",
                            "event",
                            id,
                            id,
                            map("new_status", "pending", "event_history_id", historyId));
                    Map<String, Object> result = get(id, true);
                    events.global("event_created", map("event", result));
                    return result;
                });
    }

    public Map<String, Object> patch(Principal user, long id, Map<String, Object> body) {
        user.requireWriter();
        Validation.fields(
                body,
                "event_type",
                "title",
                "description",
                "latitude",
                "longitude",
                "road_name",
                "road_direction",
                "lane",
                "severity",
                "confidence",
                "expire_at");
        if (body.isEmpty()) throw ApiException.invalid("请至少提供一个字段");
        for (String key : body.keySet())
            if (body.get(key) == null && !OPTIONAL.contains(key))
                throw ApiException.invalid("必要字段不能为 null");
        if (body.containsKey("latitude") != body.containsKey("longitude"))
            throw ApiException.invalid("经纬度必须同时提供");
        if (body.containsKey("latitude")) {
            Validation.number(body, "latitude", -90, 90);
            Validation.number(body, "longitude", -180, 180);
        }
        if (body.containsKey("event_type"))
            Validation.choice(body, "event_type", null, NAMES.keySet().toArray(String[]::new));
        if (body.containsKey("severity"))
            Validation.choice(body, "severity", null, "low", "medium", "high", "critical");
        if (body.containsKey("title")) Validation.text(body, "title", 1, 200, true);
        validateOptional(body);
        return db.transaction(
                () -> {
                    Map<String, Object> current = lock(id);
                    if (Set.of("closed", "invalid").contains(current.get("event_status")))
                        throw new ApiException(409, "EVENT_TERMINAL", "已结束事件不能修改");
                    Map<String, Object> changes = new LinkedHashMap<>(body);
                    if (!changes.containsKey("title")
                            && (changes.containsKey("event_type")
                                    || changes.containsKey("road_name")))
                        changes.put(
                                "title",
                                summary(
                                        (String)
                                                changes.getOrDefault(
                                                        "event_type", current.get("event_type")),
                                        (String)
                                                changes.getOrDefault(
                                                        "road_name", current.get("road_name"))));
                    List<String> assignments = new ArrayList<>();
                    List<Object> values = new ArrayList<>();
                    for (String key : changes.keySet()) {
                        if (Set.of("latitude", "longitude").contains(key)) continue;
                        assignments.add(key + "=?");
                        values.add(
                                key.equals("expire_at") && changes.get(key) != null
                                        ? Database.timestamp(instant(changes.get(key)))
                                        : changes.get(key));
                    }
                    if (changes.containsKey("latitude")) {
                        assignments.add("location=ST_SetSRID(ST_MakePoint(?,?),4326)");
                        values.add(changes.get("longitude"));
                        values.add(changes.get("latitude"));
                    }
                    assignments.add("updated_at=clock_timestamp()");
                    values.add(id);
                    db.execute(
                            "UPDATE events SET " + String.join(",", assignments) + " WHERE id=?",
                            values.toArray());
                    long historyId =
                            history(
                                    id,
                                    "updated",
                                    (String) current.get("event_status"),
                                    (String) current.get("event_status"),
                                    "管理端修改事件信息");
                    audit.record(
                            user,
                            "updated",
                            "event",
                            id,
                            id,
                            map("fields", body.keySet(), "event_history_id", historyId));
                    Map<String, Object> result = get(id, true);
                    events.global("event_updated", map("event", result));
                    return result;
                });
    }

    public Map<String, Object> transition(
            Principal user, long id, String action, String description) {
        user.requireWriter();
        return db.transaction(
                () -> {
                    Map<String, Object> current = lock(id);
                    String state = (String) current.get("event_status"),
                            target =
                                    switch (action) {
                                        case "activate" ->
                                                state.equals("pending") ? "active" : null;
                                        case "request-close" ->
                                                state.equals("active") ? "closing" : null;
                                        case "close" -> state.equals("closing") ? "closed" : null;
                                        case "invalidate" ->
                                                Set.of("pending", "active", "closing")
                                                                .contains(state)
                                                        ? "invalid"
                                                        : null;
                                        default -> null;
                                    };
                    if (target == null)
                        throw new ApiException(409, "ILLEGAL_EVENT_TRANSITION", "事件状态不允许此操作");
                    db.execute(
                            "UPDATE events SET"
                                + " event_status=?,updated_at=clock_timestamp(),closed_at=CASE WHEN"
                                + " ? IN ('closed','invalid') THEN clock_timestamp() ELSE closed_at"
                                + " END WHERE id=?",
                            target,
                            target,
                            id);
                    long historyId = history(id, action, state, target, description);
                    audit.record(
                            user,
                            action,
                            "event",
                            id,
                            id,
                            map(
                                    "old_status",
                                    state,
                                    "new_status",
                                    target,
                                    "event_history_id",
                                    historyId));
                    Map<String, Object> result = get(id, true);
                    events.global("event_status_changed", map("event", result));
                    return result;
                });
    }

    public List<Map<String, Object>> history(long id, int limit, int offset) {
        get(id, false);
        return db.rows(
                "SELECT id,event_id,action,old_status,new_status,description,created_at FROM"
                        + " event_history WHERE event_id=? ORDER BY created_at,id LIMIT ? OFFSET ?",
                id,
                limit,
                offset);
    }

    private long history(long id, String action, String oldState, String next, String description) {
        return number(
                db.one(
                        "INSERT INTO"
                            + " event_history(event_id,action,old_status,new_status,description)"
                            + " VALUES (?,?,?,?,?) RETURNING id",
                        id,
                        action,
                        oldState,
                        next,
                        description),
                "id",
                0);
    }

    private static void validateOptional(Map<String, Object> body) {
        for (String key : List.of("description", "road_name", "road_direction"))
            if (body.get(key) != null)
                Validation.text(
                        body,
                        key,
                        0,
                        key.equals("description") ? 10_000 : key.equals("road_name") ? 200 : 64,
                        false);
        if (body.get("lane") != null) Validation.integer(body, "lane", 1, 8);
        if (body.get("confidence") != null) Validation.number(body, "confidence", 0, 1);
        if (body.get("expire_at") != null) Validation.time(body, "expire_at");
    }

    private static void validateState(String state) {
        if (!Set.of("pending", "active", "closing", "closed", "invalid").contains(state))
            throw ApiException.invalid("事件状态无效");
    }

    private static String summary(String type, String road) {
        String value =
                NAMES.getOrDefault(type, "道路事件")
                        + (road == null || road.isBlank() ? "" : " · " + road.strip());
        return value.substring(0, Math.min(200, value.length()));
    }
}
