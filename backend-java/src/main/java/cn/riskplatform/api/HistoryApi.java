package cn.riskplatform.api;

import static cn.riskplatform.common.Json.*;

import cn.riskplatform.audit.AuditLog;
import cn.riskplatform.common.*;
import cn.riskplatform.domain.*;
import cn.riskplatform.persistence.Database;
import cn.riskplatform.security.*;

import jakarta.servlet.http.HttpServletRequest;

import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.*;

import java.time.Instant;
import java.util.*;

@RestController
public final class HistoryApi {
    private final Database db;
    private final AuthenticationService auth;
    private final AlarmService alarms;
    private final DeviceAdministration administration;
    private final TriangleService triangles;
    private final EventService incidents;

    public HistoryApi(
            Database db,
            AuthenticationService auth,
            AlarmService alarms,
            DeviceAdministration administration,
            TriangleService triangles,
            EventService incidents) {
        this.db = db;
        this.auth = auth;
        this.alarms = alarms;
        this.administration = administration;
        this.triangles = triangles;
        this.incidents = incidents;
    }

    private static void range(
            HttpServletRequest request, StringBuilder where, List<Object> args, String column) {
        Instant
                start =
                        request.getParameter("start_time") == null
                                ? null
                                : instant(request.getParameter("start_time")),
                end =
                        request.getParameter("end_time") == null
                                ? null
                                : instant(request.getParameter("end_time"));
        if (start != null && end != null && start.isAfter(end))
            throw ApiException.invalid("开始时间不能晚于结束时间");
        if (start != null) {
            where.append(" AND ").append(column).append(">=?");
            args.add(Database.timestamp(start));
        }
        if (end != null) {
            where.append(" AND ").append(column).append("<=?");
            args.add(Database.timestamp(end));
        }
    }

    @GetMapping("/api/v1/alarms")
    public ResponseEntity<byte[]> alarms(HttpServletRequest request) {
        Principal user = Http.user(request, auth, false);
        StringBuilder where = new StringBuilder(" WHERE true");
        List<Object> args = new ArrayList<>();
        if (user.scoped()) {
            long own = auth.boundDevice(user, false);
            where.append(
                    " AND (device_id=? OR cone_operation_id IN (SELECT id FROM cone_operations"
                            + " WHERE master_device_id=?))");
            args.add(own);
            args.add(own);
        }
        for (String key :
                List.of(
                        "status",
                        "alarm_type",
                        "device_id",
                        "event_id",
                        "cone_operation_id",
                        "triangle_task_id"))
            if (request.getParameter(key) != null) {
                String value = request.getParameter(key);
                where.append(" AND ").append(key).append("=?");
                args.add(key.endsWith("_id") ? Validation.id(value) : value);
            }
        range(request, where, args, "created_at");
        args.add(Http.limit(request));
        args.add(Http.offset(request));
        return Http.json(
                AuditLog.safe(
                        db.rows(
                                "SELECT "
                                        + AlarmService.PUBLIC
                                        + " FROM alarms"
                                        + where
                                        + " ORDER BY created_at DESC,id DESC LIMIT ? OFFSET ?",
                                args.toArray())));
    }

    @GetMapping("/api/v1/alarms/{id}")
    public ResponseEntity<byte[]> alarm(HttpServletRequest request, @PathVariable String id) {
        Http.user(request, auth, false);
        return Http.json(AuditLog.safe(alarms.get(Validation.id(id))));
    }

    @PostMapping({
        "/api/v1/alarms/{id}/acknowledge",
        "/api/v1/alarms/{id}/resolve",
        "/api/v1/alarms/{id}/close"
    })
    public ResponseEntity<byte[]> transition(HttpServletRequest request, @PathVariable String id) {
        Principal user = Http.user(request, auth, false);
        return Http.json(
                AuditLog.safe(
                        alarms.transition(
                                user,
                                Validation.id(id),
                                request.getRequestURI()
                                        .substring(request.getRequestURI().lastIndexOf('/') + 1),
                                Http.body(request))));
    }

    @PostMapping("/api/v1/device-ingest/{code}/alarms")
    public ResponseEntity<byte[]> report(HttpServletRequest request, @PathVariable String code) {
        Map<String, Object> body = Http.body(request);
        return Http.json(
                AuditLog.safe(
                        db.transaction(
                                () ->
                                        alarms.report(
                                                administration.ingestDevice(
                                                        code, request.getHeader("Authorization")),
                                                body))));
    }

    @GetMapping("/api/v1/operation-logs")
    public ResponseEntity<byte[]> logs(HttpServletRequest request) {
        Http.user(request, auth, false).requireAdministrator();
        StringBuilder where = new StringBuilder(" WHERE true");
        List<Object> args = new ArrayList<>();
        for (String key :
                List.of("actor_type", "actor_id", "resource_type", "resource_id", "action"))
            if (request.getParameter(key) != null) {
                String value = request.getParameter(key);
                where.append(" AND ").append(key).append("=?");
                args.add(key.endsWith("_id") ? Validation.id(value) : value);
            }
        range(request, where, args, "created_at");
        args.add(Http.limit(request));
        args.add(Http.offset(request));
        return Http.json(
                AuditLog.safe(
                        db.rows(
                                "SELECT"
                                    + " id,actor_type,actor_id,action,resource_type,resource_id,result,description,details,created_at"
                                    + " FROM operation_logs"
                                        + where
                                        + " ORDER BY created_at DESC,id DESC LIMIT ? OFFSET ?",
                                args.toArray())));
    }

    @GetMapping("/api/v1/triangle-tasks/{id}/history")
    public ResponseEntity<byte[]> taskHistory(HttpServletRequest request, @PathVariable String id) {
        Http.user(request, auth, false);
        long taskId = Validation.id(id);
        triangles.get(taskId);
        return Http.json(
                AuditLog.safe(
                        db.rows(
                                "SELECT id,resource_id AS task_id,action,details->>'old_status' AS"
                                    + " old_status,details->>'new_status' AS"
                                    + " new_status,actor_type,actor_id,description,details,created_at"
                                    + " FROM operation_logs WHERE resource_type='triangle_task' AND"
                                    + " resource_id=? AND result='success' ORDER BY created_at,id"
                                    + " LIMIT ? OFFSET ?",
                                taskId,
                                Http.limit(request),
                                Http.offset(request))));
    }

    @GetMapping("/api/v1/events/{id}/timeline")
    public ResponseEntity<byte[]> timeline(HttpServletRequest request, @PathVariable String id) {
        Http.user(request, auth, false);
        long eventId = Validation.id(id);
        incidents.get(eventId, false);
        String sql =
                """
SELECT * FROM (
  SELECT 'event_history:'||h.id AS id,h.event_id,'event' AS type,h.action,h.created_at AS occurred_at,h.id AS source_id,
    NULL::bigint AS device_id,NULL::bigint AS triangle_task_id,NULL::bigint AS cone_operation_id,NULL::bigint AS alarm_id,
    a.actor_type,a.actor_id,h.old_status,h.new_status,h.description,'{}'::jsonb AS details
  FROM event_history h LEFT JOIN operation_logs a ON a.resource_type='event' AND a.event_id=h.event_id AND (a.details->>'event_history_id')::bigint=h.id WHERE h.event_id=?
  UNION ALL
  SELECT 'cone_history:'||h.id,o.event_id,CASE WHEN h.device_id IS NULL THEN 'cone_operation' ELSE 'cone_member' END,h.action,h.created_at,h.id,
    h.device_id,NULL::bigint,h.operation_id,NULL::bigint,h.actor_type,h.actor_id,h.old_status,h.new_status,NULL::text,h.details
  FROM cone_operation_history h JOIN cone_operations o ON o.id=h.operation_id WHERE o.event_id=?
  UNION ALL
  SELECT 'operation_log:'||id,event_id,resource_type,action,created_at,id,(details->>'device_id')::bigint,
    CASE WHEN resource_type='triangle_task' THEN resource_id ELSE (details->>'triangle_task_id')::bigint END,
    (details->>'cone_operation_id')::bigint,CASE WHEN resource_type='alarm' THEN resource_id ELSE NULL::bigint END,
    actor_type,actor_id,details->>'old_status',details->>'new_status',description,details
  FROM operation_logs WHERE event_id=? AND resource_type IN ('triangle_task','alarm') AND result='success' AND action<>'alarm_report'
) timeline ORDER BY occurred_at,id LIMIT ? OFFSET ?
""";
        return Http.json(
                AuditLog.safe(
                        db.rows(
                                sql,
                                eventId,
                                eventId,
                                eventId,
                                Http.limit(request),
                                Http.offset(request))));
    }
}
