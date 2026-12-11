package cn.riskplatform.api;

import cn.riskplatform.common.*;
import cn.riskplatform.security.*;

import jakarta.servlet.http.HttpServletRequest;

import org.springframework.http.*;

import java.io.IOException;
import java.util.Map;

public final class Http {
    private Http() {}

    public static ResponseEntity<byte[]> json(Object value) {
        return json(200, value);
    }

    public static ResponseEntity<byte[]> json(int status, Object value) {
        return ResponseEntity.status(status)
                .contentType(MediaType.APPLICATION_JSON)
                .cacheControl(CacheControl.noStore())
                .body(Json.bytes(value));
    }

    public static ResponseEntity<byte[]> empty() {
        return ResponseEntity.noContent().cacheControl(CacheControl.noStore()).build();
    }

    public static ResponseEntity<byte[]> jpeg(byte[] bytes) {
        return ResponseEntity.ok()
                .contentType(MediaType.IMAGE_JPEG)
                .cacheControl(CacheControl.noStore())
                .header("X-Content-Type-Options", "nosniff")
                .body(bytes);
    }

    public static Map<String, Object> body(HttpServletRequest request) {
        return body(request, 65_536);
    }

    public static Map<String, Object> body(HttpServletRequest request, int maximum) {
        try {
            byte[] bytes = request.getInputStream().readNBytes(maximum + 1);
            if (bytes.length > maximum) throw ApiException.invalid("请求体超过协议上限");
            Map<String, Object> body = Json.object(bytes);
            Object identity = body.getOrDefault("device_code", body.get("device_id"));
            if (identity instanceof String) request.setAttribute("risk.device_code", identity);
            if (body.get("device_type") instanceof String kind)
                request.setAttribute("risk.device_type", kind);
            return body;
        } catch (IOException ignored) {
            throw ApiException.invalid("读取请求体失败");
        }
    }

    public static Principal user(
            HttpServletRequest request, AuthenticationService auth, boolean app) {
        Principal user = auth.principal(request.getHeader("Authorization"), app);
        if (!app) auth.authorizeManagement(user, request.getRequestURI(), request.getMethod());
        request.setAttribute("risk.principal", user);
        return user;
    }

    public static int queryInt(
            HttpServletRequest request, String key, int fallback, int min, int max) {
        String raw = request.getParameter(key);
        if (raw == null) return fallback;
        try {
            int result = Integer.parseInt(raw);
            if (result >= min && result <= max) return result;
        } catch (NumberFormatException ignored) {
        }
        throw new ApiException(422, "VALIDATION_ERROR", "查询参数超出范围：" + key);
    }

    public static int limit(HttpServletRequest request) {
        return queryInt(request, "limit", 50, 1, 200);
    }

    public static int offset(HttpServletRequest request) {
        return queryInt(request, "offset", 0, 0, 100_000);
    }
}
