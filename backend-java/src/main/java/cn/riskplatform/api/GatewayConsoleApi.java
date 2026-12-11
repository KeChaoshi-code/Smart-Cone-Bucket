package cn.riskplatform.api;

import cn.riskplatform.common.*;
import cn.riskplatform.domain.DeviceRepository;
import cn.riskplatform.gateway.GatewayEngine;
import cn.riskplatform.persistence.Database;
import cn.riskplatform.security.*;

import jakarta.servlet.http.HttpServletRequest;

import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.*;

import java.util.*;

@RestController
@RequestMapping("/api/v1/gateway")
public final class GatewayConsoleApi {
    private final GatewayEngine gateway;
    private final GatewayApi api;
    private final AuthenticationService auth;
    private final Database db;
    private final DeviceRepository devices;
    private final LegacyCryptography crypto;

    public GatewayConsoleApi(
            GatewayEngine gateway,
            GatewayApi api,
            AuthenticationService auth,
            Database db,
            DeviceRepository devices,
            LegacyCryptography crypto) {
        this.gateway = gateway;
        this.api = api;
        this.auth = auth;
        this.db = db;
        this.devices = devices;
        this.crypto = crypto;
    }

    private Principal admin(HttpServletRequest request) {
        Principal user = Http.user(request, auth, false);
        user.requireAdministrator();
        return user;
    }

    @GetMapping("/devices")
    public ResponseEntity<byte[]> list(HttpServletRequest request) {
        admin(request);
        List<Map<String, Object>> result = new ArrayList<>();
        for (Map<String, Object> device :
                db.rows("SELECT * FROM devices WHERE device_type<>'slave_cone' ORDER BY id")) {
            Map<String, Object> item =
                    Json.map(
                            "id",
                            device.get("id"),
                            "code",
                            device.get("device_code"),
                            "name",
                            device.get("name"));
            item.putAll(gateway.snapshot(device));
            result.add(item);
        }
        return Http.json(result);
    }

    @GetMapping("/devices/{code}")
    public ResponseEntity<byte[]> status(HttpServletRequest request, @PathVariable String code) {
        admin(request);
        return Http.json(gateway.snapshot(devices.byCode(code, false)));
    }

    @PostMapping("/devices/{code}/command")
    public ResponseEntity<byte[]> command(HttpServletRequest request, @PathVariable String code) {
        Principal user = admin(request);
        return Http.json(202, gateway.queue(user, code, Http.body(request), true, null));
    }

    @PostMapping("/devices/{code}/cooperation/start")
    public ResponseEntity<byte[]> start(HttpServletRequest request, @PathVariable String code) {
        return Http.json(api.start(admin(request), code, Http.body(request)));
    }

    @PostMapping("/devices/{code}/cooperation/control")
    public ResponseEntity<byte[]> control(HttpServletRequest request, @PathVariable String code) {
        return Http.json(api.control(admin(request), code, Http.body(request)));
    }

    @PostMapping("/devices/{code}/lighting-test")
    public ResponseEntity<byte[]> lighting(HttpServletRequest request, @PathVariable String code) {
        Principal user = admin(request);
        Validation.fields(Http.body(request));
        return Http.json(202, gateway.lighting(user, code, true));
    }

    @PostMapping("/devices/{code}/video/{action}")
    public ResponseEntity<byte[]> video(
            HttpServletRequest request, @PathVariable String code, @PathVariable String action) {
        Principal user = admin(request);
        Validation.fields(Http.body(request));
        if (!Set.of("start", "stop").contains(action))
            throw new ApiException(404, "unknown_action", "操作不存在");
        return Http.json(gateway.video(user, code, action.equals("start"), true));
    }

    @PutMapping("/devices/{code}/binding-code")
    public ResponseEntity<byte[]> bindingCode(
            HttpServletRequest request, @PathVariable String code) {
        admin(request);
        Map<String, Object> body = Http.body(request);
        Validation.fields(body, "binding_code");
        String secret = Validation.text(body, "binding_code", 1, 128, false);
        return Http.json(
                db.transaction(
                        () -> {
                            Map<String, Object> device = devices.byCode(code, true);
                            for (Map<String, Object> plan :
                                    db.rows(
                                            "SELECT data FROM cooperation_plans WHERE state NOT IN"
                                                    + " ('completed','aborted','cancelled')"))
                                if (Json.objects(Json.object(plan.get("data")).get("nodes"))
                                        .stream()
                                        .anyMatch(
                                                node ->
                                                        code.equals(
                                                                node.get("target_device_code"))))
                                    throw new ApiException(
                                            409, "device_occupied", "请先结束设备所属接力任务，再更换绑定码");
                            db.execute(
                                    "UPDATE devices SET"
                                        + " binding_code_hash=?,binding_code_ciphertext=?,updated_at=clock_timestamp()"
                                        + " WHERE id=?",
                                    LegacyCryptography.passwordHash(secret),
                                    crypto.encryptBinding(code, secret),
                                    device.get("id"));
                            return Json.map("device_code", code, "configured", true);
                        }));
    }
}
