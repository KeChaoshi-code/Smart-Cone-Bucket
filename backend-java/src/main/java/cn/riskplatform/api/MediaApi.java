package cn.riskplatform.api;

import static cn.riskplatform.common.Json.*;

import cn.riskplatform.common.*;
import cn.riskplatform.config.RuntimeIdentity;
import cn.riskplatform.domain.DeviceRepository;
import cn.riskplatform.gateway.*;
import cn.riskplatform.media.FrameStore;
import cn.riskplatform.persistence.Database;
import cn.riskplatform.security.*;

import jakarta.servlet.http.*;

import org.springframework.http.*;
import org.springframework.web.bind.annotation.*;
import org.springframework.web.servlet.mvc.method.annotation.StreamingResponseBody;

import java.nio.charset.StandardCharsets;
import java.util.*;

@RestController
public final class MediaApi {
    private final Database db;
    private final AuthenticationService auth;
    private final LegacyCryptography crypto;
    private final DeviceRepository devices;
    private final GatewayEngine gateway;
    private final GatewayStore store;
    private final FrameStore frames;
    private final RuntimeIdentity runtime;

    public MediaApi(
            Database db,
            AuthenticationService auth,
            LegacyCryptography crypto,
            DeviceRepository devices,
            GatewayEngine gateway,
            GatewayStore store,
            FrameStore frames,
            RuntimeIdentity runtime) {
        this.db = db;
        this.auth = auth;
        this.crypto = crypto;
        this.devices = devices;
        this.gateway = gateway;
        this.store = store;
        this.frames = frames;
        this.runtime = runtime;
    }

    private String code(HttpServletRequest request) {
        return Validation.identity(
                map(
                        "device_code",
                        request.getParameter("device_code"),
                        "device_id",
                        request.getParameter("device_id")),
                "CONE-M-001");
    }

    private void authorize(
            HttpServletRequest request,
            Map<String, Object> device,
            boolean cookieAllowed,
            boolean appQuery) {
        String header = request.getHeader("Authorization");
        if ((header == null || header.isEmpty())
                && appQuery
                && request.getParameter("token") != null)
            header = "Bearer " + request.getParameter("token");
        if (header != null && header.regionMatches(true, 0, "Bearer ", 0, 7)) {
            Principal user = auth.principal(header, appQuery);
            request.setAttribute("risk.principal", user);
            if (!user.administrator())
                gateway.owned(user, (String) device.get("device_code"), false, false);
            return;
        }
        if (cookieAllowed && request.getCookies() != null)
            for (Cookie cookie : request.getCookies())
                if (cookie.getName().equals("cone_video")) {
                    Map<String, Object> claims = crypto.videoClaims(cookie.getValue());
                    long userId = Long.parseLong((String) claims.get("sub"));
                    Map<String, Object> user = db.one("SELECT * FROM users WHERE id=?", userId);
                    if (number(claims, "device", 0) == number(device, "id", -1)
                            && user != null
                            && yes(user, "enabled")
                            && "admin".equals(user.get("role"))) return;
                    throw new ApiException(401, "invalid_video_session", "视频凭证无效或已过期");
                }
        throw new ApiException(401, "auth_required", "需要登录");
    }

    @PostMapping("/video/session")
    public ResponseEntity<byte[]> session(HttpServletRequest request) {
        Principal user = Http.user(request, auth, false);
        user.requireAdministrator();
        Validation.fields(Http.body(request));
        return session(user, code(request));
    }

    public ResponseEntity<byte[]> session(Principal user, String code) {
        user.requireAdministrator();
        Map<String, Object> device = devices.byCode(code, false);
        return ResponseEntity.ok()
                .contentType(MediaType.APPLICATION_JSON)
                .cacheControl(CacheControl.noStore())
                .header(
                        HttpHeaders.SET_COOKIE,
                        ResponseCookie.from(
                                        "cone_video",
                                        crypto.videoToken(user.id(), number(device, "id", 0)))
                                .path("/video")
                                .httpOnly(true)
                                .sameSite("Strict")
                                .maxAge(3600)
                                .build()
                                .toString())
                .body(
                        bytes(
                                map(
                                        "device_code",
                                        code,
                                        "device_type",
                                        device.get("device_type"),
                                        "expires_in",
                                        3600)));
    }

    @GetMapping("/snapshot/{imageId}.jpg")
    public ResponseEntity<byte[]> image(HttpServletRequest request, @PathVariable String imageId) {
        Map<String, Object> media = media(imageId),
                device = devices.byId(number(media, "device_id", 0), false);
        authorize(request, device, false, false);
        return jpeg((byte[]) media.get("content"), device);
    }

    public Map<String, Object> media(String imageId) {
        Map<String, Object> row =
                imageId.matches("[0-9a-fA-F]{32}")
                        ? db.one("SELECT * FROM gateway_media WHERE id=?", imageId)
                        : null;
        if (row == null) throw new ApiException(404, "snapshot_not_found", "快照不存在");
        return row;
    }

    private ResponseEntity<byte[]> jpeg(byte[] content, Map<String, Object> device) {
        return ResponseEntity.ok()
                .contentType(MediaType.IMAGE_JPEG)
                .cacheControl(CacheControl.noStore())
                .header("X-Device-Code", (String) device.get("device_code"))
                .header("X-Device-Id", (String) device.get("device_code"))
                .header("X-Device-Type", (String) device.get("device_type"))
                .header("X-Content-Type-Options", "nosniff")
                .body(content);
    }

    @GetMapping("/video/stream")
    public ResponseEntity<StreamingResponseBody> stream(
            HttpServletRequest request, HttpServletResponse response) {
        return stream(request, response, code(request), false);
    }

    public ResponseEntity<StreamingResponseBody> stream(
            HttpServletRequest request, HttpServletResponse response, String code, boolean app) {
        Map<String, Object> device = devices.byCode(code, false);
        authorize(request, device, !app, app);
        long id = number(device, "id", 0);
        requireEnabled(id);
        String generation = frames.generation(id), boundary = app ? "frame" : "cone-video";
        StreamingResponseBody body =
                output -> {
                    // Spring may suppress OutputStream.flush(); flush the servlet for live frames.
                    response.flushBuffer();
                    long sequence = 0;
                    while (!Thread.currentThread().isInterrupted()) {
                        try {
                            if (!generation.equals(frames.generation(id))) break;
                            Map<String, Object> current = devices.byId(id, false);
                            if (!yes(current, "enabled")) break;
                            authorize(request, current, !app, app);
                            requireEnabled(id);
                        } catch (RuntimeException failure) {
                            break;
                        }
                        FrameStore.Frame frame = frames.latest(id, true);
                        if (frame != null && frame.sequence != sequence) {
                            byte[] jpeg = frame.jpeg();
                            sequence = frame.sequence;
                            output.write(
                                    ("--"
                                                    + boundary
                                                    + "\r\n"
                                                    + "Content-Type: image/jpeg\r\n"
                                                    + "Content-Length: "
                                                    + jpeg.length
                                                    + "\r\nX-Frame-Sequence: "
                                                    + sequence
                                                    + "\r\n\r\n")
                                            .getBytes(StandardCharsets.US_ASCII));
                            output.write(jpeg);
                            output.write("\r\n".getBytes(StandardCharsets.US_ASCII));
                            output.flush();
                            response.flushBuffer();
                        }
                        try {
                            Thread.sleep(250);
                        } catch (InterruptedException interrupted) {
                            Thread.currentThread().interrupt();
                            break;
                        }
                    }
                    output.write(("--" + boundary + "--\r\n").getBytes(StandardCharsets.US_ASCII));
                };
        return ResponseEntity.ok()
                .contentType(
                        MediaType.parseMediaType("multipart/x-mixed-replace; boundary=" + boundary))
                .cacheControl(CacheControl.noStore())
                .header("X-Accel-Buffering", "no")
                .header("X-Device-Code", code)
                .header("X-Device-Id", code)
                .header("X-Device-Type", (String) device.get("device_type"))
                .body(body);
    }

    private void requireEnabled(long id) {
        GatewayState state = store.find(id);
        if (state == null
                || !state.videoEnabled
                || !runtime.serverSession().equals(state.serverSession))
            throw new ApiException(409, "video_not_enabled", "请先开启视频预览");
    }

    public ResponseEntity<byte[]> current(HttpServletRequest request, String code) {
        Map<String, Object> device = devices.byCode(code, false);
        authorize(request, device, false, true);
        requireEnabled(number(device, "id", 0));
        FrameStore.Frame frame = frames.latest(number(device, "id", 0), true);
        if (frame == null) throw new ApiException(503, "frame_unavailable", "尚无可用的新鲜视频帧");
        return jpeg(frame.jpeg(), device);
    }
}
