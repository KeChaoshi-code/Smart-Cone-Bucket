package cn.riskplatform.api;

import static cn.riskplatform.common.Json.map;

import cn.riskplatform.common.*;

import jakarta.servlet.http.HttpServletRequest;

import org.springframework.core.env.Environment;
import org.springframework.dao.*;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.*;
import org.springframework.web.servlet.resource.NoResourceFoundException;

@RestControllerAdvice
public final class ApiErrors {
    private final boolean businessEntry;

    public ApiErrors(Environment environment) {
        businessEntry =
                java.util.Arrays.asList(environment.getActiveProfiles()).contains("business");
    }

    @ExceptionHandler(ApiException.class)
    public ResponseEntity<byte[]> business(ApiException error, HttpServletRequest request) {
        if (error.bodyValidation()) {
            // The old Web API used Pydantic 422; App/firmware adapters used 400.
            boolean direct = businessEntry || protocol(request);
            return response(
                    request,
                    direct ? 400 : 422,
                    direct ? "bad_request" : "VALIDATION_ERROR",
                    direct ? "请求字段与协议约定不一致" : "请求字段校验失败");
        }
        if (protocol(request) && error.code().equals("VALIDATION_ERROR"))
            return response(request, 400, "bad_request", "请求字段与协议约定不一致");
        return response(request, error.status(), error.code(), error.getMessage());
    }

    @ExceptionHandler(DataIntegrityViolationException.class)
    public ResponseEntity<byte[]> conflict(HttpServletRequest request) {
        return response(
                request,
                409,
                protocol(request) ? "database_conflict" : "DATABASE_CONFLICT",
                "编号重复或数据库约束冲突");
    }

    @ExceptionHandler({
        DataAccessResourceFailureException.class,
        QueryTimeoutException.class,
        CannotAcquireLockException.class
    })
    public ResponseEntity<byte[]> database(HttpServletRequest request) {
        return response(
                request,
                503,
                protocol(request) ? "database_unavailable" : "DATABASE_UNAVAILABLE",
                "数据库服务暂不可用");
    }

    @ExceptionHandler(NoResourceFoundException.class)
    public ResponseEntity<byte[]> missing(HttpServletRequest request) {
        return response(request, 404, protocol(request) ? "http_error" : "HTTP_404", "资源不存在");
    }

    @ExceptionHandler(org.springframework.web.HttpRequestMethodNotSupportedException.class)
    public ResponseEntity<byte[]> method(
            org.springframework.web.HttpRequestMethodNotSupportedException error,
            HttpServletRequest request) {
        ResponseEntity<byte[]> result =
                response(request, 405, protocol(request) ? "http_error" : "HTTP_405", "请求方法不允许");
        var builder = ResponseEntity.status(result.getStatusCode()).headers(result.getHeaders());
        if (error.getSupportedHttpMethods() != null)
            builder.allow(
                    error.getSupportedHttpMethods()
                            .toArray(org.springframework.http.HttpMethod[]::new));
        return builder.body(result.getBody());
    }

    @ExceptionHandler(Exception.class)
    public ResponseEntity<byte[]> unexpected(HttpServletRequest request) {
        return response(
                request, 500, protocol(request) ? "internal_error" : "INTERNAL_ERROR", "服务内部错误");
    }

    private static boolean protocol(HttpServletRequest request) {
        String path = request.getRequestURI();
        return path.equals("/command")
                || path.equals("/status")
                || java.util.List.of(
                                "/device/", "/video/", "/snapshot/", "/lighting/", "/cooperation/")
                        .stream()
                        .anyMatch(path::startsWith);
    }

    private static ResponseEntity<byte[]> response(
            HttpServletRequest request, int status, String code, String message) {
        if (protocol(request)) {
            Object identity = request.getAttribute("risk.device_code");
            if (identity == null) identity = request.getParameter("device_code");
            if (identity == null) identity = request.getParameter("device_id");
            Object type = request.getAttribute("risk.device_type");
            return Http.json(
                    status,
                    map(
                            "device_code",
                            identity instanceof String ? identity : "CONE-M-001",
                            "device_type",
                            type instanceof String ? type : "master_cone",
                            "error",
                            code,
                            "message",
                            message));
        }
        ResponseEntity<byte[]> result =
                Http.json(
                        status,
                        map(
                                "error",
                                map(
                                        "code",
                                        code,
                                        "message",
                                        message,
                                        "details",
                                        java.util.List.of())));
        if (status == 401)
            return ResponseEntity.status(status)
                    .headers(result.getHeaders())
                    .header("WWW-Authenticate", "Bearer")
                    .body(result.getBody());
        return result;
    }
}
