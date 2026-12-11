package cn.riskplatform.api;

import static cn.riskplatform.common.Json.*;

import cn.riskplatform.common.*;
import cn.riskplatform.domain.*;
import cn.riskplatform.security.*;

import jakarta.servlet.http.HttpServletRequest;

import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.*;

import java.util.*;

@RestController
public final class DeviceAdministrationApi {
    private final AuthenticationService auth;
    private final DeviceAdministration administration;
    private final BindingService bindings;
    private final LegacyCryptography crypto;

    public DeviceAdministrationApi(
            AuthenticationService auth,
            DeviceAdministration administration,
            BindingService bindings,
            LegacyCryptography crypto) {
        this.auth = auth;
        this.administration = administration;
        this.bindings = bindings;
        this.crypto = crypto;
    }

    @PostMapping({"/api/v1/devices", "/api/v1/devices/register"})
    public ResponseEntity<byte[]> create(HttpServletRequest request) {
        return Http.json(
                201,
                administration.create(
                        Http.user(request, auth, false),
                        Http.body(request),
                        request.getRequestURI().endsWith("/register")));
    }

    @PatchMapping("/api/v1/devices/{id}")
    public ResponseEntity<byte[]> patch(HttpServletRequest request, @PathVariable String id) {
        return Http.json(
                administration.patch(
                        Http.user(request, auth, false), Validation.id(id), Http.body(request)));
    }

    @PostMapping("/api/v1/devices/{id}/token")
    public ResponseEntity<byte[]> issue(HttpServletRequest request, @PathVariable String id) {
        return Http.json(
                administration.token(Http.user(request, auth, false), Validation.id(id), true));
    }

    @DeleteMapping("/api/v1/devices/{id}/token")
    public ResponseEntity<byte[]> revoke(HttpServletRequest request, @PathVariable String id) {
        administration.token(Http.user(request, auth, false), Validation.id(id), false);
        return Http.empty();
    }

    @PostMapping({
        "/api/v1/device-ingest/{code}/status",
        "/api/v1/device-ingest/{code}/position",
        "/api/v1/device-ingest/{code}/identify"
    })
    public ResponseEntity<byte[]> report(HttpServletRequest request, @PathVariable String code) {
        String kind =
                request.getRequestURI().substring(request.getRequestURI().lastIndexOf('/') + 1);
        return Http.json(
                kind.equals("position") ? 201 : 200,
                administration.report(
                        code, request.getHeader("Authorization"), Http.body(request), kind));
    }

    @GetMapping("/api/v1/device-bindings")
    public ResponseEntity<byte[]> list(HttpServletRequest request) {
        return Http.json(
                bindings.list(
                        Http.user(request, auth, false),
                        Http.limit(request),
                        Http.offset(request),
                        request.getParameter("binding_status")));
    }

    @PutMapping("/api/v1/device-bindings")
    public ResponseEntity<byte[]> assign(HttpServletRequest request) {
        return Http.json(bindings.assign(Http.user(request, auth, false), Http.body(request)));
    }

    @DeleteMapping("/api/v1/device-bindings/{id}")
    public ResponseEntity<byte[]> unbind(HttpServletRequest request, @PathVariable String id) {
        return Http.json(bindings.unbind(Http.user(request, auth, false), Validation.id(id)));
    }

    @GetMapping("/api/v1/my-device")
    public ResponseEntity<byte[]> mine(HttpServletRequest request) {
        return Http.json(bindings.mine(Http.user(request, auth, false)));
    }

    @PostMapping("/api/v1/device-bindings/bind")
    public ResponseEntity<byte[]> bind(HttpServletRequest request) {
        Map<String, Object> body = Http.body(request);
        Validation.fields(body, "username", "password", "device_code", "binding_code");
        Map<String, Object> owner =
                auth.authenticate(
                        Validation.text(body, "username", 1, 64, true),
                        Validation.text(body, "password", 1, 1024, false));
        AuthenticationService.requireClient(owner, "app");
        String code = Validation.code(body, "device_code"),
                secret = Validation.text(body, "binding_code", 6, 6, false);
        if (!code.matches("EIE-[0-9]{3}") || !secret.matches("[0-9]{6}"))
            throw ApiException.invalid("设备编号或六位绑定码格式无效");
        long id = number(owner, "id", 0);
        String token = crypto.accessToken(id, "app", null);
        Principal user = auth.principal("Bearer " + token, true);
        Map<String, Object> result = bindings.bind(user, code, secret);
        result.putAll(map("access_token", token, "token_type", "bearer", "expires_in", 3600));
        return Http.json(201, result);
    }
}
