package cn.riskplatform.api;

import static cn.riskplatform.common.Json.*;

import cn.riskplatform.domain.AppPositionService;
import cn.riskplatform.realtime.RealtimeSocketHub;
import cn.riskplatform.security.AuthenticationService;

import jakarta.servlet.http.HttpServletRequest;

import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.*;

@RestController
public final class BusinessApi {
    private final AuthenticationService auth;
    private final AppPositionService positions;
    private final RealtimeSocketHub realtime;

    public BusinessApi(
            AuthenticationService auth, AppPositionService positions, RealtimeSocketHub realtime) {
        this.auth = auth;
        this.positions = positions;
        this.realtime = realtime;
    }

    @GetMapping("/health")
    public ResponseEntity<byte[]> health() {
        return Http.json(
                map(
                        "status",
                        "ok",
                        "service",
                        "risk-incident-business-gateway",
                        "protocol",
                        "direct-json-v1"));
    }

    @PostMapping("/api/v1/auth/login")
    public ResponseEntity<byte[]> login(HttpServletRequest request) {
        return Http.json(auth.login(Http.body(request), true));
    }

    @PostMapping("/api/v1/auth/refresh")
    public ResponseEntity<byte[]> refresh(HttpServletRequest request) {
        var body = Http.body(request);
        return Http.json(
                auth.refresh(string(body, "refresh_token", string(body, "refreshToken", null))));
    }

    @GetMapping("/api/v1/auth/profile")
    public ResponseEntity<byte[]> profile(HttpServletRequest request) {
        var user = Http.user(request, auth, true);
        return Http.json(
                map(
                        "id",
                        "u-" + user.id(),
                        "username",
                        user.username(),
                        "name",
                        user.username(),
                        "role",
                        user.role(),
                        "account_type",
                        user.accountType(),
                        "phone",
                        null));
    }

    @PostMapping("/api/v1/auth/logout")
    public ResponseEntity<byte[]> logout(HttpServletRequest request) {
        if (request.getHeader("Authorization") == null) return Http.empty();
        var user = Http.user(request, auth, true);
        auth.logout(user);
        realtime.closeUser(user.id());
        return Http.empty();
    }

    @PostMapping("/api/v1/device/position")
    public ResponseEntity<byte[]> reportPosition(HttpServletRequest request) {
        var user = Http.user(request, auth, true);
        var result = positions.report(user, Http.body(request));
        return Http.json(result.created() ? 201 : 200, result.body());
    }
}
