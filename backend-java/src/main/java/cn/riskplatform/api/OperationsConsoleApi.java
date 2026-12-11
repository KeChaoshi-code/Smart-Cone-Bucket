package cn.riskplatform.api;

import static cn.riskplatform.common.Json.*;

import cn.riskplatform.common.*;
import cn.riskplatform.config.RuntimeIdentity;
import cn.riskplatform.domain.*;
import cn.riskplatform.persistence.Database;
import cn.riskplatform.security.*;

import jakarta.servlet.http.HttpServletRequest;

import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.*;

import java.time.*;
import java.util.*;

@RestController
public final class OperationsConsoleApi {
    private final AuthenticationService auth;
    private final Database db;
    private final MediaApi media;
    private final EventService events;
    private final RuntimeIdentity runtime;
    private final Clock clock;

    public OperationsConsoleApi(
            AuthenticationService auth,
            Database db,
            MediaApi media,
            EventService events,
            RuntimeIdentity runtime,
            Clock clock) {
        this.auth = auth;
        this.db = db;
        this.media = media;
        this.events = events;
        this.runtime = runtime;
        this.clock = clock;
    }

    private Principal admin(HttpServletRequest request) {
        Principal user = Http.user(request, auth, false);
        user.requireAdministrator();
        return user;
    }

    @PostMapping("/api/v1/gateway/devices/{code}/video-session")
    public ResponseEntity<byte[]> session(HttpServletRequest request, @PathVariable String code) {
        Principal user = admin(request);
        Validation.fields(Http.body(request));
        return media.session(user, code);
    }

    @GetMapping("/api/v1/gateway/media/{imageId}.jpg")
    public ResponseEntity<byte[]> image(HttpServletRequest request, @PathVariable String imageId) {
        admin(request);
        return Http.jpeg((byte[]) media.media(imageId).get("content"));
    }

    @GetMapping("/api/v1/gateway/records")
    public ResponseEntity<byte[]> records(HttpServletRequest request) {
        admin(request);
        List<Object> args = new ArrayList<>();
        String where = "";
        if (request.getParameter("code") != null) {
            where = " WHERE d.device_code=?";
            args.add(request.getParameter("code"));
        }
        args.add(Http.limit(request));
        List<Map<String, Object>> result = new ArrayList<>();
        for (Map<String, Object> row :
                db.rows(
                        "SELECT r.*,d.device_code FROM app_records r LEFT JOIN devices d ON"
                                + " d.id=r.device_id"
                                + where
                                + " ORDER BY r.created_at DESC LIMIT ?",
                        args.toArray())) {
            Map<String, Object> item = copy(object(row.get("payload")));
            if (row.get("device_code") != null)
                item.putAll(
                        map(
                                "device_code",
                                row.get("device_code"),
                                "deviceId",
                                row.get("device_code")));
            item.putAll(
                    map(
                            "id",
                            row.get("external_id"),
                            "recordId",
                            row.get("id"),
                            "uploaded",
                            true,
                            "createdAt",
                            instant(row.get("created_at")).toEpochMilli(),
                            "eventId",
                            row.get("event_id"),
                            "url",
                            row.get("media_id") == null
                                    ? null
                                    : "/api/v1/media/" + row.get("media_id") + ".jpg",
                            "kind",
                            row.get("kind"),
                            "user_id",
                            row.get("user_id")));
            result.add(item);
        }
        return Http.json(result);
    }

    @GetMapping("/api/v1/gateway/overview")
    public ResponseEntity<byte[]> overview(HttpServletRequest request) {
        admin(request);
        Instant now = clock.instant(), start = now.minus(Duration.ofDays(30));
        String supported =
                "SELECT id FROM devices WHERE enabled=true AND device_type<>'slave_cone'";
        Map<String, Object> routes =
                counts(
                        db.rows(
                                "SELECT CASE WHEN status='queued' AND expires_at<=? THEN 'expired'"
                                    + " ELSE status END AS kind,count(*) AS count FROM"
                                    + " gateway_commands WHERE action='deploy' AND created_at>=?"
                                    + " AND created_at<=? GROUP BY kind",
                                Database.timestamp(now),
                                Database.timestamp(start),
                                Database.timestamp(now)));
        Map<String, Object> records =
                counts(
                        db.rows(
                                "SELECT kind,count(*) AS count FROM app_records WHERE created_at>=?"
                                        + " AND created_at<=? GROUP BY kind",
                                Database.timestamp(start),
                                Database.timestamp(now)));
        Map<String, Object> incidents =
                counts(
                        db.rows(
                                "SELECT event_status AS kind,count(*) AS count FROM events WHERE id"
                                    + " IN (SELECT event_id FROM app_records WHERE media_id IS NOT"
                                    + " NULL) AND created_at>=? AND created_at<=? AND"
                                    + " event_status<>'invalid' GROUP BY event_status",
                                Database.timestamp(start),
                                Database.timestamp(now)));
        return Http.json(
                map(
                        "as_of",
                        now,
                        "window_start",
                        start,
                        "devices",
                        map(
                                "enabled",
                                db.count(
                                        "SELECT count(*) FROM devices WHERE id IN ("
                                                + supported
                                                + ")"),
                                "contacted",
                                db.count(
                                        "SELECT count(*) FROM gateway_devices WHERE device_id IN ("
                                                + supported
                                                + ") AND last_seen_at IS NOT NULL"),
                                "online",
                                db.count(
                                        "SELECT count(*) FROM gateway_devices WHERE device_id IN ("
                                                + supported
                                                + ") AND server_session=? AND last_seen_at>=? AND"
                                                + " last_seen_at<=?",
                                        runtime.serverSession(),
                                        Database.timestamp(now.minusSeconds(8)),
                                        Database.timestamp(now)),
                                "bound",
                                db.count(
                                        "SELECT count(DISTINCT device_id) FROM device_bindings"
                                                + " WHERE device_id IN ("
                                                + supported
                                                + ") AND binding_status='active'")),
                        "routes",
                        map("total", sum(routes), "by_status", routes),
                        "app_records",
                        map(
                                "task",
                                records.getOrDefault("task", 0),
                                "snapshot",
                                records.getOrDefault("snapshot", 0),
                                "feedback",
                                records.getOrDefault("feedback", 0)),
                        "evidence_events",
                        map("total", sum(incidents), "by_status", incidents)));
    }

    private static Map<String, Object> counts(List<Map<String, Object>> rows) {
        Map<String, Object> result = map();
        for (Map<String, Object> row : rows) result.put((String) row.get("kind"), row.get("count"));
        return result;
    }

    private static long sum(Map<String, Object> values) {
        return values.values().stream().mapToLong(value -> ((Number) value).longValue()).sum();
    }

    @GetMapping("/api/v1/events/{id}/evidence")
    public ResponseEntity<byte[]> evidence(HttpServletRequest request, @PathVariable String id) {
        Http.user(request, auth, false);
        long eventId = Validation.id(id);
        events.get(eventId, false);
        List<Map<String, Object>> items =
                db.rows(
                        "SELECT r.id AS record_id,d.device_code,r.created_at AS"
                                + " received_at,m.sha256 FROM app_records r JOIN devices d ON"
                                + " d.id=r.device_id JOIN gateway_media m ON m.id=r.media_id WHERE"
                                + " r.event_id=? ORDER BY r.created_at DESC,r.id DESC LIMIT 50",
                        eventId);
        for (Map<String, Object> item : items)
            item.put(
                    "image_url",
                    "/api/v1/events/" + eventId + "/evidence/" + item.get("record_id") + ".jpg");
        return Http.json(
                map(
                        "total",
                        db.count(
                                "SELECT count(*) FROM app_records WHERE event_id=? AND media_id IS"
                                        + " NOT NULL",
                                eventId),
                        "items",
                        items));
    }

    @GetMapping("/api/v1/events/{id}/evidence/{recordId}.jpg")
    public ResponseEntity<byte[]> evidenceImage(
            HttpServletRequest request, @PathVariable String id, @PathVariable String recordId) {
        Http.user(request, auth, false);
        long eventId = Validation.id(id);
        events.get(eventId, false);
        Map<String, Object> image =
                db.one(
                        "SELECT m.content FROM gateway_media m JOIN app_records r ON"
                                + " r.media_id=m.id WHERE r.id=? AND r.event_id=?",
                        Validation.id(recordId),
                        eventId);
        if (image == null) throw new ApiException(404, "EVIDENCE_NOT_FOUND", "该事件没有此图片证据");
        return Http.jpeg((byte[]) image.get("content"));
    }
}
