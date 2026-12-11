package cn.riskplatform.api;

import static cn.riskplatform.common.Json.*;

import cn.riskplatform.common.*;
import cn.riskplatform.domain.DeviceRepository;
import cn.riskplatform.gateway.*;
import cn.riskplatform.media.MediaUploads;
import cn.riskplatform.persistence.Database;
import cn.riskplatform.security.*;

import jakarta.servlet.http.HttpServletRequest;

import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.*;

import java.io.IOException;
import java.util.*;

/** Native firmware and administrator console paths shared by the two HTTP listeners. */
@RestController
public final class GatewayApi {
    private final GatewayEngine gateway;
    private final DeviceRepository devices;
    private final GatewayStore store;
    private final CooperationService cooperation;
    private final AuthenticationService auth;
    private final Database db;
    private final MediaUploads uploads;

    public GatewayApi(
            GatewayEngine gateway,
            DeviceRepository devices,
            GatewayStore store,
            CooperationService cooperation,
            AuthenticationService auth,
            Database db,
            MediaUploads uploads) {
        this.gateway = gateway;
        this.devices = devices;
        this.store = store;
        this.cooperation = cooperation;
        this.auth = auth;
        this.db = db;
        this.uploads = uploads;
    }

    private Principal admin(HttpServletRequest request) {
        Principal user = Http.user(request, auth, false);
        user.requireAdministrator();
        return user;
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

    @PostMapping("/device/exchange")
    public ResponseEntity<byte[]> exchange(HttpServletRequest request) {
        return Http.json(gateway.exchange(Http.body(request, 6144)));
    }

    @PostMapping("/device/image")
    public ResponseEntity<byte[]> image(HttpServletRequest request) {
        return Http.json(uploads.upload(Http.body(request, 6144), false));
    }

    @PostMapping("/device/video-chunk")
    public ResponseEntity<byte[]> videoChunk(HttpServletRequest request) throws IOException {
        byte[] raw = request.getInputStream().readNBytes(3357);
        if (raw.length > 3356
                || raw.length < 7
                || raw[0] != 'S'
                || raw[1] != 'C'
                || raw[2] != 'V'
                || raw[3] != '0') throw ApiException.invalid("视频包必须使用SCV0");
        int length = (raw[4] & 255) * 256 + (raw[5] & 255);
        if (length < 1 || length > 1200 || 6 + length >= raw.length)
            throw ApiException.invalid("视频元数据长度无效");
        Map<String, Object> body = object(Arrays.copyOfRange(raw, 6, 6 + length));
        body.put(
                "data",
                Base64.getEncoder()
                        .encodeToString(Arrays.copyOfRange(raw, 6 + length, raw.length)));
        return Http.json(uploads.upload(body, true));
    }

    @PostMapping("/command")
    public ResponseEntity<byte[]> command(HttpServletRequest request) {
        Principal user = admin(request);
        return Http.json(202, gateway.queue(user, code(request), Http.body(request), true, null));
    }

    @GetMapping("/status")
    public ResponseEntity<byte[]> status(HttpServletRequest request) {
        admin(request);
        return Http.json(gateway.snapshot(devices.byCode(code(request), false)));
    }

    @PostMapping("/lighting/test")
    public ResponseEntity<byte[]> lighting(HttpServletRequest request) {
        Principal user = admin(request);
        Validation.fields(Http.body(request));
        return Http.json(202, gateway.lighting(user, code(request), true));
    }

    @PostMapping({"/video/start", "/video/stop"})
    public ResponseEntity<byte[]> video(HttpServletRequest request) {
        Principal user = admin(request);
        Validation.fields(Http.body(request));
        return Http.json(
                gateway.video(
                        user, code(request), request.getRequestURI().endsWith("/start"), true));
    }

    @PostMapping("/cooperation/start")
    public ResponseEntity<byte[]> start(HttpServletRequest request) {
        return Http.json(start(admin(request), code(request), Http.body(request)));
    }

    @PostMapping("/cooperation/control")
    public ResponseEntity<byte[]> control(HttpServletRequest request) {
        return Http.json(control(admin(request), code(request), Http.body(request)));
    }

    public Map<String, Object> start(Principal user, String code, Map<String, Object> body) {
        Validation.fields(body, "task_phase", "nodes", "execution_mode", "launch_distance_cm");
        String
                phase =
                        Validation.choice(
                                body, "task_phase", "deployment", "deployment", "recovery"),
                mode =
                        Validation.choice(
                                body, "execution_mode", "sequential", "sequential", "distance");
        Long launch =
                body.get("launch_distance_cm") == null
                        ? null
                        : Validation.integer(body, "launch_distance_cm", 1, 500);
        if (mode.equals("sequential") && launch != null
                || mode.equals("distance") && launch == null)
            throw ApiException.invalid("执行模式与先行距离不一致");
        List<Map<String, Object>> nodes = new ArrayList<>();
        for (Map<String, Object> node : objects(body.get("nodes"))) {
            Validation.fields(node, "target_device_code", "pwm", "steps", "planned_spacing_cm");
            nodes.add(
                    map(
                            "target_device_code",
                            Validation.code(node, "target_device_code"),
                            "pwm",
                            Validation.integer(node, "pwm", 70, 45, 140),
                            "steps",
                            FirmwareProtocol.steps(node.get("steps")),
                            "planned_spacing_cm",
                            Validation.integer(node, "planned_spacing_cm", 0, 0, 500)));
        }
        return db.transaction(
                () -> {
                    Map<String, Object> device = gateway.owned(user, code, true, true);
                    GatewayState state = store.get(number(device, "id", 0));
                    CooperationService.Plan plan =
                            cooperation.create(
                                    user,
                                    device,
                                    state,
                                    LegacyCryptography.identifier(),
                                    nodes,
                                    phase,
                                    map(),
                                    true,
                                    mode,
                                    launch);
                    cooperation.start(plan, device, state);
                    store.save(state);
                    return cooperation.snapshot(plan);
                });
    }

    public Map<String, Object> control(Principal user, String code, Map<String, Object> body) {
        Validation.fields(body, "action", "confirmed", "accept_skipped", "position_confirmed");
        String action =
                Validation.choice(
                        body, "action", null, "pause", "resume", "retry", "skip", "stop", "verify");
        for (String key : List.of("confirmed", "accept_skipped", "position_confirmed"))
            if (body.containsKey(key)) Validation.bool(body, key);
        return db.transaction(
                () -> {
                    Map<String, Object> device = gateway.owned(user, code, true, true);
                    GatewayState state = store.get(number(device, "id", 0));
                    CooperationService.Plan plan = cooperation.active(state.deviceId);
                    if (plan == null)
                        throw new ApiException(409, "no_active_cooperation", "当前设备没有活动接力任务");
                    Map<String, Object> result =
                            cooperation.control(
                                    plan,
                                    device,
                                    state,
                                    action,
                                    yes(body, "confirmed"),
                                    yes(body, "accept_skipped"),
                                    yes(body, "position_confirmed"));
                    store.save(state);
                    return result;
                });
    }
}
