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

import java.time.*;
import java.util.*;

@RestController
public final class ConeApi {
    private final Database db;
    private final ConeOperations operations;
    private final ConeMeasurements measurements;
    private final AuthenticationService auth;
    private final DeviceRepository devices;
    private final DeviceAdministration administration;
    private final Clock clock;

    public ConeApi(
            Database db,
            ConeOperations operations,
            ConeMeasurements measurements,
            AuthenticationService auth,
            DeviceRepository devices,
            DeviceAdministration administration,
            Clock clock) {
        this.db = db;
        this.operations = operations;
        this.measurements = measurements;
        this.auth = auth;
        this.devices = devices;
        this.administration = administration;
        this.clock = clock;
    }

    private ConeOperations.Actor writer(HttpServletRequest request) {
        Principal user = Http.user(request, auth, false);
        user.requireWriter();
        return new ConeOperations.Actor("web", user.id());
    }

    @GetMapping("/api/v1/cone-operations")
    public ResponseEntity<byte[]> list(HttpServletRequest request) {
        Principal user = Http.user(request, auth, false);
        List<Object> args = new ArrayList<>();
        String where = "";
        if (user.scoped()) {
            where = " WHERE master_device_id=?";
            args.add(auth.boundDevice(user, false));
        }
        args.add(Http.limit(request));
        args.add(Http.offset(request));
        return Http.json(
                operations.publicOperations(
                        db
                                .rows(
                                        "SELECT id FROM cone_operations"
                                                + where
                                                + " ORDER BY created_at DESC,id DESC LIMIT ? OFFSET"
                                                + " ?",
                                        args.toArray())
                                .stream()
                                .map(row -> number(row, "id", 0))
                                .toList()));
    }

    @PostMapping("/api/v1/cone-operations")
    public ResponseEntity<byte[]> create(HttpServletRequest request) {
        Principal user = Http.user(request, auth, false);
        user.requireWriter();
        Map<String, Object> body = Http.body(request);
        return Http.json(
                201,
                db.transaction(
                        () -> {
                            long master =
                                    user.scoped()
                                            ? auth.boundDevice(user, true)
                                            : Validation.integer(
                                                    body, "master_device_id", 1, Long.MAX_VALUE);
                            if (user.scoped()
                                    && body.get("master_device_id") != null
                                    && number(body, "master_device_id", 0) != master)
                                throw new ApiException(
                                        403, "DEVICE_NOT_BOUND_TO_USER", "不能为其他主锥桶创建作业");
                            return operations.create(
                                    new ConeOperations.Actor("web", user.id()), master, body);
                        }));
    }

    @GetMapping("/api/v1/cone-operations/{id}")
    public ResponseEntity<byte[]> get(HttpServletRequest request, @PathVariable String id) {
        Http.user(request, auth, false);
        return Http.json(operations.get(Validation.id(id)));
    }

    @PatchMapping("/api/v1/cone-operations/{id}")
    public ResponseEntity<byte[]> patch(HttpServletRequest request, @PathVariable String id) {
        return Http.json(operations.patch(writer(request), Validation.id(id), Http.body(request)));
    }

    @PostMapping({
        "/api/v1/cone-operations/{id}/start-grouping",
        "/api/v1/cone-operations/{id}/mark-ready",
        "/api/v1/cone-operations/{id}/start",
        "/api/v1/cone-operations/{id}/start-return",
        "/api/v1/cone-operations/{id}/complete",
        "/api/v1/cone-operations/{id}/abort",
        "/api/v1/cone-operations/{id}/pause",
        "/api/v1/cone-operations/{id}/resume",
        "/api/v1/cone-operations/{id}/fail"
    })
    public ResponseEntity<byte[]> transition(HttpServletRequest request, @PathVariable String id) {
        return Http.json(
                operations.transition(
                        writer(request),
                        Validation.id(id),
                        request.getRequestURI()
                                .substring(request.getRequestURI().lastIndexOf('/') + 1),
                        Http.body(request)));
    }

    @PostMapping("/api/v1/cone-operations/{id}/devices")
    public ResponseEntity<byte[]> assign(HttpServletRequest request, @PathVariable String id) {
        Principal user = Http.user(request, auth, false);
        user.requireWriter();
        Map<String, Object> body = Http.body(request);
        if (user.scoped()
                && "master".equals(body.get("role"))
                && number(body, "device_id", 0) != auth.boundDevice(user, false))
            throw new ApiException(403, "DEVICE_NOT_BOUND_TO_USER", "不能将其他主锥桶编入自己的作业");
        return Http.json(
                operations.assign(
                        new ConeOperations.Actor("web", user.id()), Validation.id(id), body));
    }

    @DeleteMapping("/api/v1/cone-operations/{id}/devices/{deviceId}")
    public ResponseEntity<byte[]> remove(
            HttpServletRequest request, @PathVariable String id, @PathVariable String deviceId) {
        return Http.json(
                operations.remove(
                        writer(request),
                        Validation.id(id),
                        Validation.id(deviceId),
                        Http.body(request)));
    }

    @PostMapping({
        "/api/v1/cone-operations/{id}/devices/{deviceId}/park-confirmation",
        "/api/v1/cone-operations/{id}/devices/{deviceId}/rejoin-confirmation"
    })
    public ResponseEntity<byte[]> confirm(
            HttpServletRequest request, @PathVariable String id, @PathVariable String deviceId) {
        long operationId = Validation.id(id), hardwareId = Validation.id(deviceId);
        Map<String, Object> body = Http.body(request);
        String action =
                request.getRequestURI().endsWith("/park-confirmation")
                        ? "park-confirmed"
                        : "rejoin-confirmed";
        return Http.json(
                db.transaction(
                        () -> {
                            String authorization = request.getHeader("Authorization");
                            ConeOperations.Actor actor;
                            if (authorization != null
                                    && authorization.regionMatches(
                                            true, 0, "Bearer rip_device_", 0, 18)) {
                                String code =
                                        (String) devices.byId(hardwareId, false).get("device_code");
                                administration.ingestDevice(code, authorization, false);
                                operations.operation(operationId, true);
                                operations.lockHardware(hardwareId);
                                administration.ingestDevice(code, authorization);
                                actor = new ConeOperations.Actor("device", hardwareId);
                            } else {
                                Principal user = Http.user(request, auth, false);
                                user.requireWriter();
                                if (user.scoped()) auth.boundDevice(user, true);
                                actor = new ConeOperations.Actor("web", user.id());
                            }
                            return measurements.confirm(
                                    actor, operationId, hardwareId, action, body);
                        }));
    }

    @PostMapping("/api/v1/device-ingest/{code}/cone-operation-status")
    public ResponseEntity<byte[]> report(HttpServletRequest request, @PathVariable String code) {
        return Http.json(
                measurements.report(code, request.getHeader("Authorization"), Http.body(request)));
    }

    @GetMapping("/api/v1/device-ingest/{code}/cone-operations")
    public ResponseEntity<byte[]> own(HttpServletRequest request, @PathVariable String code) {
        return Http.json(
                db.transaction(
                        () -> {
                            Map<String, Object> device =
                                    administration.ingestDevice(
                                            code, request.getHeader("Authorization"));
                            String active =
                                    "true".equals(request.getParameter("active_only"))
                                            ? " AND o.operation_status IN"
                                                  + " ('created','grouping','ready','active','returning','paused')"
                                            : "";
                            return operations.publicOperations(
                                    db
                                            .rows(
                                                    "SELECT o.id FROM cone_operations o JOIN"
                                                        + " cone_operation_devices m ON"
                                                        + " m.operation_id=o.id WHERE m.device_id=?"
                                                            + active
                                                            + " ORDER BY o.id DESC LIMIT ? OFFSET"
                                                            + " ?",
                                                    device.get("id"),
                                                    Http.limit(request),
                                                    Http.offset(request))
                                            .stream()
                                            .map(row -> number(row, "id", 0))
                                            .toList());
                        }));
    }

    @GetMapping("/api/v1/cone-operations/{id}/master-track")
    public ResponseEntity<byte[]> track(HttpServletRequest request, @PathVariable String id) {
        Http.user(request, auth, false);
        Map<String, Object> operation = operations.operation(Validation.id(id), false);
        if (operation.get("started_at") == null) return Http.json(List.of());
        Instant start = instant(operation.get("started_at")),
                end =
                        operation.get("completed_at") == null
                                ? clock.instant()
                                : instant(operation.get("completed_at"));
        Instant
                requestedStart =
                        request.getParameter("start_time") == null
                                ? null
                                : instant(request.getParameter("start_time")),
                requestedEnd =
                        request.getParameter("end_time") == null
                                ? null
                                : instant(request.getParameter("end_time"));
        if (requestedStart != null && requestedEnd != null && requestedStart.isAfter(requestedEnd))
            throw ApiException.invalid("开始时间不能晚于结束时间");
        if (requestedStart != null && requestedStart.isAfter(start)) start = requestedStart;
        if (requestedEnd != null && requestedEnd.isBefore(end)) end = requestedEnd;
        if (end.isAfter(clock.instant())) end = clock.instant();
        List<Map<String, Object>> points =
                db.rows(
                        "SELECT "
                                + DeviceRepository.POSITION
                                + " FROM device_positions WHERE device_id=? AND recorded_at>=? AND"
                                + " recorded_at<=? ORDER BY recorded_at DESC,id DESC LIMIT ?",
                        operation.get("master_device_id"),
                        Database.timestamp(start),
                        Database.timestamp(end),
                        Http.queryInt(request, "limit", 1000, 1, 1000));
        Collections.reverse(points);
        return Http.json(points);
    }

    @GetMapping("/api/v1/cone-operations/{id}/history")
    public ResponseEntity<byte[]> history(HttpServletRequest request, @PathVariable String id) {
        Http.user(request, auth, false);
        long operation = Validation.id(id);
        operations.operation(operation, false);
        return Http.json(
                AuditLog.safe(
                        db.rows(
                                "SELECT"
                                    + " id,operation_id,device_id,actor_type,actor_id,action,old_status,new_status,confirmation_id,details,created_at"
                                    + " FROM cone_operation_history WHERE operation_id=? ORDER BY"
                                    + " created_at,id LIMIT ? OFFSET ?",
                                operation,
                                Http.limit(request),
                                Http.offset(request))));
    }
}
