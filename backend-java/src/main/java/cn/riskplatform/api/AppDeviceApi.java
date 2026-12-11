package cn.riskplatform.api;

import static cn.riskplatform.common.Json.*;

import cn.riskplatform.common.*;
import cn.riskplatform.config.PlatformSettings;
import cn.riskplatform.domain.*;
import cn.riskplatform.gateway.*;
import cn.riskplatform.persistence.Database;
import cn.riskplatform.security.*;

import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;

import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.*;
import org.springframework.web.servlet.mvc.method.annotation.StreamingResponseBody;

import java.net.URI;
import java.util.*;

@RestController
public final class AppDeviceApi {
    private final AuthenticationService auth;
    private final AppDeviceService app;
    private final BindingService bindings;
    private final GatewayEngine gateway;
    private final Database db;
    private final MediaApi media;
    private final PlatformSettings settings;

    public AppDeviceApi(
            AuthenticationService auth,
            AppDeviceService app,
            BindingService bindings,
            GatewayEngine gateway,
            Database db,
            MediaApi media,
            PlatformSettings settings) {
        this.auth = auth;
        this.app = app;
        this.bindings = bindings;
        this.gateway = gateway;
        this.db = db;
        this.media = media;
        this.settings = settings;
    }

    private String code(HttpServletRequest request) {
        return Validation.identity(
                map(
                        "device_code",
                        request.getParameter("device_code"),
                        "deviceId",
                        request.getParameter("deviceId")),
                null);
    }

    public Object urls(Object value, HttpServletRequest request) {
        String base =
                settings.get(
                                "PUBLIC_GATEWAY_URL",
                                request.getScheme()
                                        + "://"
                                        + request.getServerName()
                                        + ":"
                                        + request.getServerPort())
                        .replaceAll("/+$", "");
        return urls(value, base);
    }

    private Object urls(Object value, String base) {
        if (value instanceof List<?> list)
            return list.stream().map(item -> urls(item, base)).toList();
        if (!(value instanceof Map<?, ?> source)) return value;
        Map<String, Object> result = map();
        source.forEach(
                (rawKey, item) -> {
                    String key = (String) rawKey;
                    if (key.equals("photoUrls") && item instanceof List<?> list)
                        result.put(
                                key,
                                list.stream()
                                        .map(
                                                url ->
                                                        url instanceof String text
                                                                        && text.startsWith("/")
                                                                ? base + text
                                                                : url)
                                        .toList());
                    else if (Set.of("url", "imageUrl", "videoUrl").contains(key)
                            && item instanceof String text
                            && text.startsWith("/")) {
                        String url = base + text;
                        if (key.equals("videoUrl")
                                && text.startsWith("/api/v1/device/video/stream?")) {
                            URI parsed = URI.create(url);
                            url =
                                    "udp://"
                                            + parsed.getRawAuthority()
                                            + parsed.getRawPath()
                                            + "?"
                                            + parsed.getRawQuery();
                        }
                        result.put(key, url);
                    } else result.put(key, urls(item, base));
                });
        return result;
    }

    @GetMapping("/api/v1/devices")
    public ResponseEntity<byte[]> devices(HttpServletRequest request) {
        Principal user = Http.user(request, auth, true);
        List<Map<String, Object>> records = app.summaries(user);
        String role = request.getParameter("role"), type = request.getParameter("device_type");
        if (role != null) {
            Validation.choice(map("role", role), "role", null, "master", "slave");
            records = records.stream().filter(row -> role.equals(row.get("role"))).toList();
        }
        if (type != null) {
            Validation.choice(
                    map("type", type), "type", null, "master_cone", "slave_cone", "triangle");
            records = records.stream().filter(row -> type.equals(row.get("device_type"))).toList();
        }
        if ("true".equals(request.getParameter("available_for_deployment")))
            records =
                    records.stream()
                            .filter(
                                    row ->
                                            Set.of("master_cone", "slave_cone")
                                                            .contains(row.get("device_type"))
                                                    && yes(
                                                            object(row.get("capabilities")),
                                                            "cooperation")
                                                    && yes(row, "available")
                                                    && !yes(row, "occupied"))
                            .toList();
        return Http.json(urls(map("devices", records), request));
    }

    @GetMapping("/api/v1/devices/{code}")
    public ResponseEntity<byte[]> device(HttpServletRequest request, @PathVariable String code) {
        Principal user = Http.user(request, auth, true);
        Map<String, Object> result =
                app.summaries(user).stream()
                        .filter(row -> code.equals(row.get("device_code")))
                        .findFirst()
                        .orElse(null);
        if (result == null) {
            gateway.owned(user, code, false, false);
            throw new ApiException(404, "unknown_device", "设备不存在");
        }
        return Http.json(urls(result, request));
    }

    @PostMapping({"/api/v1/devices/bind", "/api/v1/devices/{code}/bind"})
    public ResponseEntity<byte[]> bind(
            HttpServletRequest request, @PathVariable(required = false) String code) {
        Principal user = Http.user(request, auth, true);
        Map<String, Object> body = Http.body(request);
        if (code != null) {
            if (body.get("device_code") != null && !code.equals(body.get("device_code")))
                throw ApiException.invalid("路径与正文设备编号不一致");
            body.put("device_code", code);
        }
        return Http.json(201, urls(app.bind(user, body), request));
    }

    @DeleteMapping({"/api/v1/devices/{code}", "/api/v1/devices/{code}/bind"})
    public ResponseEntity<byte[]> unbind(HttpServletRequest request, @PathVariable String code) {
        Principal user = Http.user(request, auth, true);
        db.transaction(
                () -> {
                    Map<String, Object> device = gateway.owned(user, code, false, true),
                            binding =
                                    db.one(
                                            "SELECT id FROM device_bindings WHERE device_id=? AND"
                                                    + " user_id=? AND binding_status='active'",
                                            device.get("id"),
                                            user.id());
                    bindings.unbind(user, number(binding, "id", 0));
                    return null;
                });
        return Http.empty();
    }

    @GetMapping("/api/v1/device/status")
    public ResponseEntity<byte[]> status(HttpServletRequest request) {
        return Http.json(urls(app.status(Http.user(request, auth, true), code(request)), request));
    }

    @GetMapping("/api/v1/device-sets")
    public ResponseEntity<byte[]> sets(HttpServletRequest request) {
        Principal user = Http.user(request, auth, true);
        String code = request.getParameter("master_code");
        Map<String, Object> master = gateway.owned(user, code, false, false);
        List<Map<String, Object>> records = app.summaries(user);
        Map<String, Object> lead =
                records.stream()
                        .filter(row -> code.equals(row.get("device_code")))
                        .findFirst()
                        .orElseThrow();
        if (!yes(object(lead.get("capabilities")), "cooperation"))
            throw new ApiException(409, "cooperation_not_supported", "三角架或旧版主桶不支持套装协同");
        List<Map<String, Object>> slaves = new ArrayList<>();
        for (Map<String, Object> row : records)
            if (code.equals(row.get("masterCode"))) {
                Map<String, Object> item = copy(row);
                item.put("order", slaves.size() + 1);
                slaves.add(item);
            }
        return Http.json(
                urls(
                        map(
                                "set_id",
                                "set-" + code,
                                "setId",
                                "set-" + code,
                                "master",
                                lead,
                                "slaves",
                                slaves),
                        request));
    }

    @GetMapping("/api/v1/warnings")
    public ResponseEntity<byte[]> warnings(HttpServletRequest request) {
        Principal user = Http.user(request, auth, true);
        return Http.json(
                db.rows(
                        "SELECT a.id::text AS id,a.title,a.description AS message,a.alarm_type AS"
                            + " type,a.severity,e.lane,(extract(epoch FROM"
                            + " a.created_at)*1000)::bigint AS timestamp FROM alarms a LEFT JOIN"
                            + " events e ON e.id=a.event_id WHERE a.device_id IN (SELECT device_id"
                            + " FROM device_bindings WHERE user_id=? AND binding_status='active')"
                            + " AND a.status IN ('open','acknowledged') ORDER BY a.created_at DESC"
                            + " LIMIT ?",
                        user.id(),
                        Http.limit(request)));
    }

    @GetMapping("/api/v1/app/version")
    public ResponseEntity<byte[]> version() {
        String version = settings.get("APP_LATEST_VERSION", "1.0");
        return Http.json(
                map(
                        "latestVersion",
                        version,
                        "versionName",
                        version,
                        "versionCode",
                        1,
                        "url",
                        "",
                        "releaseNote",
                        "接口服务可用；未配置 App 安装包分发",
                        "updateAvailable",
                        false,
                        "forceUpdate",
                        false,
                        "downloadUrl",
                        null,
                        "configured",
                        false));
    }

    @PostMapping("/api/v1/device/video/{action}")
    public ResponseEntity<byte[]> video(HttpServletRequest request, @PathVariable String action) {
        Principal user = Http.user(request, auth, true);
        if (!Set.of("start", "stop").contains(action))
            throw new ApiException(404, "unknown_action", "操作不存在");
        return Http.json(
                urls(gateway.video(user, code(request), action.equals("start"), false), request));
    }

    @GetMapping("/api/v1/device/video/stream")
    public ResponseEntity<StreamingResponseBody> stream(
            HttpServletRequest request, HttpServletResponse response) {
        return media.stream(request, response, code(request), true);
    }

    @GetMapping("/api/v1/device/video/snapshot.jpg")
    public ResponseEntity<byte[]> frame(HttpServletRequest request) {
        return media.current(request, code(request));
    }
}
