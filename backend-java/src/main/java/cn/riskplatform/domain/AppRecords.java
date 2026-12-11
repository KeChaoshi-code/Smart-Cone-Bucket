package cn.riskplatform.domain;

import static cn.riskplatform.common.Json.*;

import cn.riskplatform.audit.AuditLog;
import cn.riskplatform.common.*;
import cn.riskplatform.config.RuntimeIdentity;
import cn.riskplatform.gateway.*;
import cn.riskplatform.media.FrameStore;
import cn.riskplatform.persistence.Database;
import cn.riskplatform.security.*;

import java.io.ByteArrayOutputStream;
import java.time.*;
import java.util.*;

public final class AppRecords {
    public record Stored(Map<String, Object> record, boolean created) {}

    private final Database db;
    private final GatewayEngine gateway;
    private final EventService events;
    private final AuditLog audit;
    private final FrameStore frames;
    private final GatewayStore gateways;
    private final RuntimeIdentity runtime;
    private final Clock clock;

    public AppRecords(
            Database db,
            GatewayEngine gateway,
            EventService events,
            AuditLog audit,
            FrameStore frames,
            GatewayStore gateways,
            RuntimeIdentity runtime,
            Clock clock) {
        this.db = db;
        this.gateway = gateway;
        this.events = events;
        this.audit = audit;
        this.frames = frames;
        this.gateways = gateways;
        this.runtime = runtime;
        this.clock = clock;
    }

    static Object lane(Map<String, Object> value) {
        if (value.get("lane") == null) return null;
        long lane = Validation.integer(value, "lane", 0, 8);
        return lane == 0 ? null : lane;
    }

    public Stored store(
            Principal user,
            String kind,
            Map<String, Object> input,
            String idempotency,
            byte[] suppliedJpeg) {
        Map<String, Object> value = copy(input);
        for (String key : List.of("startedAt", "finishedAt", "capturedAt"))
            if (value.containsKey(key)) Validation.integer(value, key, 0, 253402300799999L);
        for (String key : List.of("targetM", "traveledM"))
            if (value.containsKey(key)) Validation.number(value, key, 0, 1_000_000);
        if (kind.equals("task")
                && value.get("startedAt") != null
                && number(value, "finishedAt", 0) > 0
                && number(value, "finishedAt", 0) < number(value, "startedAt", 0))
            throw ApiException.invalid("finishedAt不能早于startedAt");
        String external =
                idempotency != null && !idempotency.isEmpty()
                        ? idempotency
                        : value.containsKey("id")
                                ? Validation.text(value, "id", 1, 128, false)
                                : LegacyCryptography.identifier();
        if (external.isEmpty() || external.length() > 128)
            throw ApiException.invalid("记录id或Idempotency-Key无效");
        ByteArrayOutputStream bytes = new ByteArrayOutputStream();
        bytes.writeBytes(compactAscii(value).getBytes(java.nio.charset.StandardCharsets.US_ASCII));
        if (suppliedJpeg != null) bytes.writeBytes(suppliedJpeg);
        String fingerprint = LegacyCryptography.sha256(bytes.toByteArray());
        return db.transaction(
                () -> {
                    db.one("SELECT id FROM users WHERE id=? FOR UPDATE", user.id());
                    Map<String, Object> existing =
                            db.one(
                                    "SELECT * FROM app_records WHERE user_id=? AND kind=? AND"
                                            + " external_id=?",
                                    user.id(),
                                    kind,
                                    external);
                    if (existing != null) {
                        if (!fingerprint.equals(existing.get("fingerprint")))
                            throw new ApiException(409, "idempotency_conflict", "同一记录标识的内容不一致");
                        return new Stored(project(existing), false);
                    }
                    Map<String, Object> device = null;
                    Long deviceId = null, eventId = null;
                    String mediaId = null;
                    if (!Set.of("feedback", "warning").contains(kind)) {
                        device = gateway.owned(user, Validation.identity(value, null), false, true);
                        deviceId = number(device, "id", 0);
                        lane(value);
                    }
                    if (kind.equals("feedback")) {
                        String text = string(value, "content", string(value, "message", ""));
                        if (text.isEmpty() || text.codePointCount(0, text.length()) > 10000)
                            throw ApiException.invalid("反馈需要content或message");
                    }
                    if (kind.equals("warning")) {
                        Object lane = lane(value);
                        String title = Validation.text(value, "title", 1, 200, false);
                        if (!(value.get("eventLabel") instanceof String))
                            throw ApiException.invalid("预警需要eventLabel");
                        Map<String, Object> snapshot =
                                value.get("snapshotId") instanceof String identity
                                        ? find(user, "snapshot", identity)
                                        : null;
                        Coordinates.Point point;
                        if (value.get("lat") == null
                                && value.get("lng") == null
                                && snapshot != null
                                && snapshot.get("event_id") != null) {
                            Map<String, Object> source =
                                    db.one(
                                            "SELECT ST_X(location) AS lng,ST_Y(location) AS lat"
                                                    + " FROM events WHERE id=?",
                                            snapshot.get("event_id"));
                            point =
                                    new Coordinates.Point(
                                            ((Number) source.get("lng")).doubleValue(),
                                            ((Number) source.get("lat")).doubleValue());
                        } else point = point(value);
                        Map<String, Object> incident =
                                events.createWorkerReport(
                                        user,
                                        map(
                                                "latitude",
                                                point.latitude(),
                                                "longitude",
                                                point.longitude(),
                                                "lane",
                                                lane,
                                                "title",
                                                title,
                                                "description",
                                                value.get("description"),
                                                "event_type",
                                                "road_maintenance"));
                        eventId = number(incident, "id", 0);
                        if (snapshot != null) {
                            deviceId =
                                    snapshot.get("device_id") instanceof Number id
                                            ? id.longValue()
                                            : null;
                            mediaId = (String) snapshot.get("media_id");
                        }
                    }
                    if (kind.equals("snapshot")) {
                        byte[] jpeg = suppliedJpeg;
                        Map<String, Object> sourceLocation = null;
                        if (jpeg == null) {
                            FrameStore.Frame frame = frames.latest(deviceId, false);
                            if (frame != null
                                    && Duration.between(frame.at, clock.instant()).toMillis()
                                                    + frame.sourceAgeMs
                                            <= 10000) {
                                jpeg = frame.jpeg();
                                if (frame.metadata().get("location") instanceof Map<?, ?> location)
                                    sourceLocation = object(location);
                            } else {
                                Map<String, Object> media =
                                        db.one(
                                                "SELECT * FROM gateway_media WHERE device_id=?"
                                                        + " ORDER BY created_at DESC LIMIT 1",
                                                deviceId);
                                if (media == null
                                        || instant(media.get("created_at"))
                                                .isBefore(clock.instant().minusSeconds(10)))
                                    throw new ApiException(
                                            409,
                                            "camera_frame_unavailable",
                                            "没有真实相机帧，请先开启预览或完成设备拍照");
                                jpeg = (byte[]) media.get("content");
                                if (object(media.get("image_metadata")).get("location")
                                        instanceof Map<?, ?> location)
                                    sourceLocation = object(location);
                            }
                        }
                        if (jpeg.length < 4
                                || (jpeg[0] & 255) != 255
                                || (jpeg[1] & 255) != 216
                                || (jpeg[jpeg.length - 2] & 255) != 255
                                || (jpeg[jpeg.length - 1] & 255) != 217)
                            throw new ApiException(400, "invalid_image", "快照必须是JPEG图片");
                        mediaId = LegacyCryptography.identifier();
                        db.execute(
                                "INSERT INTO"
                                    + " gateway_media(id,device_id,content,sha256,image_metadata,created_at)"
                                    + " VALUES (?,?,?,?,?::jsonb,?)",
                                mediaId,
                                deviceId,
                                jpeg,
                                LegacyCryptography.sha256(jpeg),
                                write(value),
                                Database.timestamp(clock.instant()));
                        Coordinates.Point point =
                                value.get("lat") != null || value.get("lng") != null
                                        ? point(value)
                                        : sourceLocation == null
                                                ? null
                                                : new Coordinates.Point(
                                                        Validation.number(
                                                                sourceLocation,
                                                                "longitude",
                                                                -180,
                                                                180),
                                                        Validation.number(
                                                                sourceLocation,
                                                                "latitude",
                                                                -90,
                                                                90));
                        if (point != null) {
                            String title =
                                    "作业人员上报："
                                            + string(
                                                    value,
                                                    "taskName",
                                                    string(value, "eventLabel", "现场快照"));
                            if (title.codePointCount(0, title.length()) > 200)
                                title = title.substring(0, title.offsetByCodePoints(0, 200));
                            eventId =
                                    number(
                                            events.createWorkerReport(
                                                    user,
                                                    map(
                                                            "latitude",
                                                            point.latitude(),
                                                            "longitude",
                                                            point.longitude(),
                                                            "lane",
                                                            lane(value),
                                                            "event_type",
                                                            "road_maintenance",
                                                            "title",
                                                            title)),
                                            "id",
                                            0);
                        }
                    }
                    if (kind.equals("task")) {
                        Object commandId = value.getOrDefault("commandId", value.get("command_id"));
                        if (commandId != null
                                && db.count(
                                                "SELECT count(*) FROM gateway_commands WHERE id=?"
                                                        + " AND device_id=? AND user_id=?",
                                                commandId,
                                                deviceId,
                                                user.id())
                                        == 0)
                            throw new ApiException(403, "command_not_owned", "任务记录的指令不属于当前用户设备");
                    }
                    Map<String, Object> row =
                            db.one(
                                    "INSERT INTO"
                                        + " app_records(external_id,user_id,device_id,event_id,media_id,kind,payload,fingerprint)"
                                        + " VALUES (?,?,?,?,?,?,?::jsonb,?) RETURNING *",
                                    external,
                                    user.id(),
                                    deviceId,
                                    eventId,
                                    mediaId,
                                    kind,
                                    write(value),
                                    fingerprint);
                    audit.record(
                            user,
                            "app_" + kind + "_uploaded",
                            kind,
                            null,
                            null,
                            map(
                                    "external_id",
                                    external,
                                    "device_id",
                                    device == null ? null : device.get("id")));
                    return new Stored(project(row), true);
                });
    }

    private static Coordinates.Point point(Map<String, Object> value) {
        return Coordinates.toWgs84(
                Validation.number(value, "lng", -180, 180),
                Validation.number(value, "lat", -90, 90));
    }

    public Map<String, Object> find(Principal user, String kind, String identity) {
        String prefix = kind.equals("task") ? "srv-" : "snap-";
        Map<String, Object> row;
        if (identity.startsWith(prefix)
                && identity.substring(prefix.length()).matches("[0-9]{1,19}"))
            row =
                    db.one(
                            "SELECT * FROM app_records WHERE user_id=? AND kind=? AND id=?",
                            user.id(),
                            kind,
                            Validation.id(identity.substring(prefix.length())));
        else
            row =
                    db.one(
                            "SELECT * FROM app_records WHERE user_id=? AND kind=? AND"
                                    + " external_id=?",
                            user.id(),
                            kind,
                            identity);
        if (row == null) throw new ApiException(404, "not_found", "记录不存在或不属于当前账号");
        return row;
    }

    public Map<String, Object> project(Map<String, Object> row) {
        Map<String, Object> value = copy(object(row.get("payload")));
        String kind = (String) row.get("kind"),
                prefix =
                        Map.of(
                                        "task",
                                        "srv",
                                        "snapshot",
                                        "snap",
                                        "feedback",
                                        "fb",
                                        "warning",
                                        "warn")
                                .get(kind);
        long at = instant(row.get("created_at")).toEpochMilli();
        if (row.get("device_id") != null) {
            Map<String, Object> device =
                    db.one("SELECT device_code FROM devices WHERE id=?", row.get("device_id"));
            value.putAll(
                    map(
                            "device_code",
                            device.get("device_code"),
                            "deviceId",
                            device.get("device_code")));
        }
        value.putAll(
                map(
                        "id",
                        prefix + "-" + row.get("id"),
                        "clientId",
                        row.get("external_id"),
                        "recordId",
                        row.get("id"),
                        "uploaded",
                        true,
                        "createdAt",
                        at,
                        "receivedAt",
                        at,
                        "eventId",
                        row.get("event_id"),
                        "url",
                        row.get("media_id") == null
                                ? null
                                : "/api/v1/media/" + row.get("media_id") + ".jpg",
                        "lane",
                        lane(value)));
        if (kind.equals("task")) {
            for (String key :
                    List.of(
                            "name",
                            "kind",
                            "mode",
                            "deviceResultNote",
                            "verifyNote",
                            "abnormalNote",
                            "deviceResult",
                            "verifyResult")) value.putIfAbsent(key, null);
            for (String key : List.of("startedAt", "finishedAt", "targetM", "traveledM"))
                value.putIfAbsent(key, 0);
            value.putIfAbsent("segments", List.of());
            value.put(
                    "eventNo", row.get("event_id") == null ? null : row.get("event_id").toString());
        } else if (kind.equals("snapshot")) {
            value.putAll(
                    map(
                            "hasImage",
                            row.get("media_id") != null,
                            "placeholder",
                            false,
                            "riskId",
                            row.get("event_id") == null ? null : row.get("event_id").toString()));
            for (String key : List.of("taskName", "eventLabel", "note"))
                value.putIfAbsent(key, null);
            value.putIfAbsent("capturedAt", 0);
        } else if (kind.equals("warning")) {
            Map<String, Object> event =
                    row.get("event_id") == null
                            ? null
                            : db.one(
                                    "SELECT event_status,updated_at FROM events WHERE id=?",
                                    row.get("event_id"));
            boolean published = event != null && "active".equals(event.get("event_status"));
            value.putAll(
                    map(
                            "publishedAt",
                            published ? instant(event.get("updated_at")).toEpochMilli() : 0,
                            "channels",
                            published ? List.of("nav_event") : List.of(),
                            "status",
                            event == null ? "pending" : event.get("event_status"),
                            "riskId",
                            row.get("event_id") == null ? null : row.get("event_id").toString()));
        }
        return value;
    }

    public Map<String, Object> list(
            Principal user,
            String kind,
            int page,
            int size,
            String code,
            Long start,
            Long end,
            Integer offset) {
        if (start != null && end != null && start > end) throw ApiException.invalid("from不能晚于to");
        String key = kind.equals("task") ? "startedAt" : "capturedAt",
                timestamp =
                        "CASE WHEN r.payload->>'"
                                + key
                                + "' ~ '^[0-9]{1,15}$' THEN (r.payload->>'"
                                + key
                                + "')::bigint ELSE extract(epoch FROM r.created_at)*1000 END";
        String where = " WHERE r.user_id=? AND r.kind=?";
        List<Object> args = new ArrayList<>(List.of(user.id(), kind));
        if (code != null) {
            where += " AND d.device_code=?";
            args.add(code);
        }
        if (start != null) {
            where += " AND (" + timestamp + ")>=?";
            args.add(start);
        }
        if (end != null) {
            where += " AND (" + timestamp + ")<=?";
            args.add(end);
        }
        long total =
                db.count(
                        "SELECT count(*) FROM app_records r LEFT JOIN devices d ON d.id=r.device_id"
                                + where,
                        args.toArray());
        args.add(size);
        args.add(offset == null ? (long) (page - 1) * size : offset.longValue());
        return map(
                "items",
                db
                        .rows(
                                "SELECT r.* FROM app_records r LEFT JOIN devices d ON"
                                        + " d.id=r.device_id"
                                        + where
                                        + " ORDER BY r.created_at DESC,r.id DESC LIMIT ? OFFSET ?",
                                args.toArray())
                        .stream()
                        .map(this::project)
                        .toList(),
                "page",
                page,
                "size",
                size,
                "total",
                total);
    }

    public List<Map<String, Object>> risks(Principal user, Double lat, Double lng, double radius) {
        if ((lat == null) != (lng == null)) throw ApiException.invalid("lat与lng必须同时提供");
        List<Object> args =
                new ArrayList<>(List.of(user.id(), Database.timestamp(clock.instant())));
        String where =
                " WHERE (e.event_status='active' OR e.event_status='pending' AND e.id IN (SELECT"
                        + " event_id FROM app_records WHERE user_id=? AND kind IN"
                        + " ('snapshot','warning'))) AND (e.expire_at IS NULL OR e.expire_at>?)";
        if (lat != null) {
            Coordinates.Point point = Coordinates.toWgs84(lng, lat);
            where +=
                    " AND ST_DWithin(e.location::geography,ST_SetSRID(ST_MakePoint(?,?),4326)::geography,?)";
            args.add(point.longitude());
            args.add(point.latitude());
            args.add(radius * 1000);
        }
        List<Map<String, Object>> result = new ArrayList<>();
        for (Map<String, Object> event :
                db.rows(
                        "SELECT e.*,ST_X(e.location) AS lng,ST_Y(e.location) AS lat FROM events e"
                                + where
                                + " ORDER BY e.created_at DESC,e.id DESC LIMIT 200",
                        args.toArray())) {
            Coordinates.Point point =
                    Coordinates.toGcj02(
                            ((Number) event.get("lng")).doubleValue(),
                            ((Number) event.get("lat")).doubleValue());
            Map<String, Object> record =
                    db.one(
                            "SELECT * FROM app_records WHERE event_id=? AND kind IN"
                                    + " ('snapshot','warning') ORDER BY created_at DESC LIMIT 1",
                            event.get("id"));
            String
                    image =
                            record == null || record.get("media_id") == null
                                    ? null
                                    : "/api/v1/media/" + record.get("media_id") + ".jpg",
                    video = null;
            long created = instant(event.get("created_at")).toEpochMilli();
            if (record != null && record.get("device_id") instanceof Number deviceId) {
                FrameStore.Frame frame = frames.latest(deviceId.longValue(), true);
                GatewayState state = gateways.find(deviceId.longValue());
                Map<String, Object> own =
                        db.one(
                                "SELECT d.device_code FROM devices d JOIN device_bindings b ON"
                                        + " b.device_id=d.id WHERE d.id=? AND d.enabled=true AND"
                                        + " b.user_id=? AND b.binding_status='active'",
                                deviceId.longValue(),
                                user.id());
                if (own != null
                        && frame != null
                        && Duration.between(frame.at, clock.instant()).toMillis()
                                        + frame.sourceAgeMs
                                <= 2000
                        && state != null
                        && state.online(clock)
                        && runtime.serverSession().equals(state.serverSession)
                        && yes(state.status, "video_capable")
                        && yes(state.status, "camera_online"))
                    video = "/api/v1/device/video/stream?device_code=" + own.get("device_code");
            }
            result.add(
                    map(
                            "id",
                            event.get("id").toString(),
                            "title",
                            event.get("title"),
                            "description",
                            event.get("description"),
                            "lat",
                            point.latitude(),
                            "lng",
                            point.longitude(),
                            "type",
                            Map.of(
                                            "vehicle_breakdown",
                                            "breakdown",
                                            "road_maintenance",
                                            "construction",
                                            "facility_repair",
                                            "construction",
                                            "temporary_construction",
                                            "construction")
                                    .getOrDefault((String) event.get("event_type"), "other"),
                            "occurredAt",
                            record == null
                                    ? created
                                    : object(record.get("payload"))
                                            .getOrDefault("capturedAt", created),
                            "hasPhoto",
                            image != null,
                            "hasVideo",
                            video != null,
                            "photoUrls",
                            image == null ? List.of() : List.of(image),
                            "videoUrl",
                            video,
                            "lane",
                            event.get("lane"),
                            "source",
                            event.get("source"),
                            "status",
                            event.get("event_status"),
                            "severity",
                            event.get("severity"),
                            "timestamp",
                            created,
                            "createdAt",
                            created,
                            "imageUrl",
                            image,
                            "confirmed",
                            "active".equals(event.get("event_status"))));
        }
        return result;
    }
}
