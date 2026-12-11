package cn.riskplatform.api;

import cn.riskplatform.common.*;
import cn.riskplatform.domain.*;
import cn.riskplatform.persistence.Database;
import cn.riskplatform.security.*;

import jakarta.servlet.http.HttpServletRequest;

import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.*;

import java.util.*;

@RestController
public final class TriangleApi {
    private final TriangleService tasks;
    private final AuthenticationService auth;
    private final DeviceAdministration administration;
    private final Database db;

    public TriangleApi(
            TriangleService tasks,
            AuthenticationService auth,
            DeviceAdministration administration,
            Database db) {
        this.tasks = tasks;
        this.auth = auth;
        this.administration = administration;
        this.db = db;
    }

    @GetMapping("/api/v1/triangle-tasks")
    public ResponseEntity<byte[]> list(HttpServletRequest request) {
        Principal user = Http.user(request, auth, false);
        return Http.json(
                tasks.list(
                        user.scoped() ? auth.boundDevice(user, false) : null,
                        Http.limit(request),
                        Http.offset(request),
                        false));
    }

    @PostMapping("/api/v1/triangle-tasks")
    public ResponseEntity<byte[]> create(HttpServletRequest request) {
        Principal user = Http.user(request, auth, false);
        Map<String, Object> body = Http.body(request);
        return Http.json(
                201,
                db.transaction(
                        () -> {
                            long deviceId =
                                    user.scoped()
                                            ? auth.boundDevice(user, true)
                                            : Validation.integer(
                                                    body, "device_id", 1, Long.MAX_VALUE);
                            if (user.scoped()
                                    && body.get("device_id") != null
                                    && Json.number(body, "device_id", 0) != deviceId)
                                throw new ApiException(
                                        403, "DEVICE_NOT_BOUND_TO_USER", "不能为其他设备创建任务");
                            return tasks.create(user, deviceId, body);
                        }));
    }

    @GetMapping("/api/v1/triangle-tasks/{id}")
    public ResponseEntity<byte[]> get(HttpServletRequest request, @PathVariable String id) {
        Http.user(request, auth, false);
        return Http.json(tasks.get(Validation.id(id)));
    }

    @PostMapping({
        "/api/v1/triangle-tasks/{id}/start",
        "/api/v1/triangle-tasks/{id}/request-return",
        "/api/v1/triangle-tasks/{id}/abort"
    })
    public ResponseEntity<byte[]> transition(HttpServletRequest request, @PathVariable String id) {
        Principal user = Http.user(request, auth, false);
        String action =
                request.getRequestURI().substring(request.getRequestURI().lastIndexOf('/') + 1);
        return Http.json(tasks.transition(user, null, Validation.id(id), action, Json.map()));
    }

    @PostMapping("/api/v1/device-ingest/{code}/triangle-tasks/{id}/confirm")
    public ResponseEntity<byte[]> confirm(
            HttpServletRequest request, @PathVariable String code, @PathVariable String id) {
        Map<String, Object> body = Http.body(request);
        return Http.json(
                db.transaction(
                        () -> {
                            Map<String, Object> device =
                                    administration.ingestDevice(
                                            code, request.getHeader("Authorization"));
                            return tasks.transition(
                                    null,
                                    Json.number(device, "id", 0),
                                    Validation.id(id),
                                    (String) body.get("state"),
                                    body);
                        }));
    }

    @GetMapping("/api/v1/device-ingest/{code}/triangle-tasks")
    public ResponseEntity<byte[]> own(HttpServletRequest request, @PathVariable String code) {
        return Http.json(
                db.transaction(
                        () -> {
                            Map<String, Object> device =
                                    administration.ingestDevice(
                                            code, request.getHeader("Authorization"));
                            return tasks.list(
                                    Json.number(device, "id", 0),
                                    Http.limit(request),
                                    Http.offset(request),
                                    "true".equals(request.getParameter("active_only")));
                        }));
    }
}
