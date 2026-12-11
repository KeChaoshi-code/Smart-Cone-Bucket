package cn.riskplatform.api;

import static cn.riskplatform.common.Json.*;

import cn.riskplatform.common.*;
import cn.riskplatform.domain.*;
import cn.riskplatform.persistence.Database;
import cn.riskplatform.security.*;

import jakarta.servlet.http.*;

import org.springframework.http.*;
import org.springframework.web.bind.annotation.*;

import java.nio.*;
import java.nio.charset.*;
import java.util.*;

@RestController
public final class AppRecordsApi {
    private record SnapshotBody(Map<String, Object> value, byte[] jpeg) {}

    private final AuthenticationService auth;
    private final AppRecords records;
    private final AppDeviceApi urls;
    private final Database db;
    private final MediaApi media;

    public AppRecordsApi(
            AuthenticationService auth,
            AppRecords records,
            AppDeviceApi urls,
            Database db,
            MediaApi media) {
        this.auth = auth;
        this.records = records;
        this.urls = urls;
        this.db = db;
        this.media = media;
    }

    @PostMapping({"/api/v1/tasks", "/api/v1/snapshots", "/api/v1/warnings", "/api/v1/feedback"})
    public ResponseEntity<byte[]> upload(HttpServletRequest request) {
        Principal user = Http.user(request, auth, true);
        String
                path =
                        request.getRequestURI()
                                .substring(request.getRequestURI().lastIndexOf('/') + 1),
                kind =
                        Map.of(
                                        "tasks",
                                        "task",
                                        "snapshots",
                                        "snapshot",
                                        "warnings",
                                        "warning",
                                        "feedback",
                                        "feedback")
                                .get(path);
        SnapshotBody body =
                kind.equals("snapshot")
                        ? snapshotBody(request)
                        : new SnapshotBody(Http.body(request), null);
        AppRecords.Stored result =
                records.store(
                        user, kind, body.value, request.getHeader("Idempotency-Key"), body.jpeg);
        return Http.json(
                result.created() || kind.equals("feedback") ? 201 : 200,
                urls.urls(result.record(), request));
    }

    @GetMapping({"/api/v1/tasks", "/api/v1/snapshots"})
    public ResponseEntity<byte[]> list(HttpServletRequest request) {
        Principal user = Http.user(request, auth, true);
        String kind = request.getRequestURI().endsWith("/tasks") ? "task" : "snapshot";
        return Http.json(
                urls.urls(
                        records.list(
                                user,
                                kind,
                                Http.queryInt(request, "page", 1, 1, 100000),
                                request.getParameter("limit") == null
                                        ? Http.queryInt(request, "size", 20, 1, 200)
                                        : Http.limit(request),
                                request.getParameter("device_code"),
                                milliseconds(request, "from"),
                                milliseconds(request, "to"),
                                kind.equals("task") && request.getParameter("offset") != null
                                        ? Http.offset(request)
                                        : null),
                        request));
    }

    private static Long milliseconds(HttpServletRequest request, String name) {
        if (request.getParameter(name) == null) return null;
        try {
            long value = Long.parseLong(request.getParameter(name));
            if (value >= 0 && value <= 253402300799999L) return value;
        } catch (NumberFormatException ignored) {
        }
        throw new ApiException(422, "VALIDATION_ERROR", "毫秒时间戳超出范围");
    }

    @GetMapping("/api/v1/tasks/{identity}")
    public ResponseEntity<byte[]> task(HttpServletRequest request, @PathVariable String identity) {
        Principal user = Http.user(request, auth, true);
        return Http.json(urls.urls(records.project(records.find(user, "task", identity)), request));
    }

    @GetMapping("/api/v1/risks")
    public ResponseEntity<byte[]> risks(HttpServletRequest request) {
        Principal user = Http.user(request, auth, true);
        Double lat = queryNumber(request, "lat", -90, 90),
                lng = queryNumber(request, "lng", -180, 180),
                radius = queryNumber(request, "radiusKm", Double.MIN_VALUE, 100);
        return Http.json(
                urls.urls(
                        map("risks", records.risks(user, lat, lng, radius == null ? 2 : radius)),
                        request));
    }

    private static Double queryNumber(
            HttpServletRequest request, String key, double min, double max) {
        if (request.getParameter(key) == null) return null;
        try {
            double value = Double.parseDouble(request.getParameter(key));
            if (Double.isFinite(value) && value >= min && value <= max) return value;
        } catch (NumberFormatException ignored) {
        }
        throw new ApiException(422, "VALIDATION_ERROR", "查询数值超出范围");
    }

    @GetMapping("/api/v1/media/{imageId}.jpg")
    public ResponseEntity<byte[]> image(HttpServletRequest request, @PathVariable String imageId) {
        String header = request.getHeader("Authorization");
        if (header == null && request.getParameter("token") != null)
            header = "Bearer " + request.getParameter("token");
        Principal user = auth.principal(header, true);
        Map<String, Object> image = media.media(imageId),
                device =
                        db.one(
                                "SELECT device_code,device_type FROM devices WHERE id=?",
                                image.get("device_id"));
        boolean
                own =
                        db.count(
                                        "SELECT count(*) FROM app_records WHERE media_id=? AND"
                                                + " user_id=?",
                                        imageId,
                                        user.id())
                                > 0,
                published =
                        db.count(
                                        "SELECT count(*) FROM app_records r JOIN events e ON"
                                            + " e.id=r.event_id WHERE r.media_id=? AND"
                                            + " e.event_status='active' AND (e.expire_at IS NULL OR"
                                            + " e.expire_at>clock_timestamp())",
                                        imageId)
                                > 0;
        if (!own
                && !published
                && db.count(
                                "SELECT count(*) FROM device_bindings b JOIN devices d ON"
                                    + " d.id=b.device_id WHERE b.device_id=? AND b.user_id=? AND"
                                    + " b.binding_status='active' AND d.enabled=true",
                                image.get("device_id"),
                                user.id())
                        == 0) throw new ApiException(403, "device_not_bound", "图片不属于当前用户设备或已发布事件");
        return ResponseEntity.ok()
                .contentType(MediaType.IMAGE_JPEG)
                .cacheControl(CacheControl.noStore())
                .header("X-Device-Code", (String) device.get("device_code"))
                .header("X-Device-Id", (String) device.get("device_code"))
                .header("X-Device-Type", (String) device.get("device_type"))
                .body((byte[]) image.get("content"));
    }

    private SnapshotBody snapshotBody(HttpServletRequest request) {
        String type = request.getContentType();
        if (type == null || !type.toLowerCase(Locale.ROOT).startsWith("multipart/form-data"))
            return new SnapshotBody(Http.body(request), null);
        try {
            Collection<Part> parts = request.getParts();
            if (parts.size() > 32) throw ApiException.invalid("表单字段过多");
            Map<String, Object> value = map();
            Map<String, Object> imageSummary = null;
            byte[] jpeg = null;
            long total = 0;
            for (Part part : parts) {
                total += part.getSize();
                if (total > 1048576) throw ApiException.invalid("表单超过1MiB");
                byte[] content = part.getInputStream().readNBytes(524289);
                if (content.length > 524288) throw ApiException.invalid("字段或图片超过512KiB");
                if (part.getSubmittedFileName() != null
                        || part.getContentType() != null
                                && part.getContentType().startsWith("image/")) {
                    if (jpeg != null) throw ApiException.invalid("只允许一张JPEG图片");
                    jpeg = content;
                    imageSummary =
                            map(
                                    "bytes",
                                    content.length,
                                    "content_type",
                                    part.getContentType(),
                                    "filename",
                                    part.getSubmittedFileName());
                } else {
                    String key = part.getName(),
                            text =
                                    StandardCharsets.UTF_8
                                            .newDecoder()
                                            .onMalformedInput(CodingErrorAction.REPORT)
                                            .onUnmappableCharacter(CodingErrorAction.REPORT)
                                            .decode(ByteBuffer.wrap(content))
                                            .toString();
                    if (text.indexOf('\ufffd') >= 0) throw ApiException.invalid("表单文本编码无效");
                    if (key.equals("metadata")) value.putAll(object(content));
                    else if (Set.of("lane", "capturedAt").contains(key))
                        value.put(key, Long.parseLong(text));
                    else if (Set.of("lat", "lng").contains(key))
                        value.put(
                                key,
                                text.isBlank() || text.strip().equalsIgnoreCase("null")
                                        ? null
                                        : Double.parseDouble(text));
                    else value.put(key, text);
                }
            }
            request.setAttribute(
                    "risk.trace.document", map("fields", copy(value), "image", imageSummary));
            return new SnapshotBody(value, jpeg);
        } catch (ApiException error) {
            throw error;
        } catch (Exception error) {
            throw ApiException.invalid("multipart正文或字段格式无效");
        }
    }
}
