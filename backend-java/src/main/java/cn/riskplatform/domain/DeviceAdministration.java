package cn.riskplatform.domain;

import static cn.riskplatform.common.Json.*;

import cn.riskplatform.audit.AuditLog;
import cn.riskplatform.common.*;
import cn.riskplatform.config.RuntimeIdentity;
import cn.riskplatform.gateway.*;
import cn.riskplatform.media.FrameStore;
import cn.riskplatform.persistence.Database;
import cn.riskplatform.realtime.DomainEvents;
import cn.riskplatform.security.*;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.time.Clock;
import java.util.*;

public final class DeviceAdministration {
    private final Database db;
    private final DeviceRepository devices;
    private final GatewayStore gateways;
    private final CommandQueue commands;
    private final CooperationService cooperation;
    private final FrameStore frames;
    private final RuntimeIdentity runtime;
    private final LegacyCryptography crypto;
    private final PositionStore positions;
    private final AlarmService alarms;
    private final AuditLog audit;
    private final DomainEvents events;
    private final Clock clock;

    public DeviceAdministration(
            Database db,
            DeviceRepository devices,
            GatewayStore gateways,
            CommandQueue commands,
            CooperationService cooperation,
            FrameStore frames,
            RuntimeIdentity runtime,
            LegacyCryptography crypto,
            PositionStore positions,
            AlarmService alarms,
            AuditLog audit,
            DomainEvents events,
            Clock clock) {
        this.db = db;
        this.devices = devices;
        this.gateways = gateways;
        this.commands = commands;
        this.cooperation = cooperation;
        this.frames = frames;
        this.runtime = runtime;
        this.crypto = crypto;
        this.positions = positions;
        this.alarms = alarms;
        this.audit = audit;
        this.events = events;
        this.clock = clock;
    }

    public Map<String, Object> create(
            Principal user, Map<String, Object> body, boolean registered) {
        user.requireAdministrator();
        Validation.fields(body, "device_code", "name", "device_type", "enabled");
        String code = Validation.code(body, "device_code");
        if ((registered || code.toUpperCase(Locale.ROOT).startsWith("EIE"))
                && !code.matches("EIE-[0-9]{3}")) throw ApiException.invalid("EIE设备编号须为EIE及三位数字");
        String name = Validation.text(body, "name", 1, 128, true),
                type =
                        Validation.choice(
                                body, "device_type", null, "triangle", "master_cone", "slave_cone");
        boolean enabled = !body.containsKey("enabled") || Validation.bool(body, "enabled");
        return db.transaction(
                () -> {
                    Map<String, Object> device =
                            db.one(
                                    "INSERT INTO devices(device_code,name,device_type,enabled)"
                                            + " VALUES (?,?,?,?) RETURNING *",
                                    code,
                                    name,
                                    type,
                                    enabled);
                    long id = number(device, "id", 0);
                    devices.ensureStatus(id);
                    audit.record(user, "created", "device", id, null, map("device_type", type));
                    Map<String, Object> result = DeviceRepository.publicDevice(device);
                    events.global("device_created", map("device", result));
                    return result;
                });
    }

    public Map<String, Object> patch(Principal user, long id, Map<String, Object> body) {
        user.requireAdministrator();
        Validation.fields(body, "name", "enabled");
        if (body.isEmpty()) throw ApiException.invalid("至少提供一个非空字段");
        if (body.containsKey("name")) body.put("name", Validation.text(body, "name", 1, 128, true));
        if (body.containsKey("enabled")) Validation.bool(body, "enabled");
        return db.transaction(
                () -> {
                    Map<String, Object> device = devices.byId(id, true);
                    for (Map.Entry<String, Object> field : body.entrySet())
                        db.execute(
                                "UPDATE devices SET "
                                        + field.getKey()
                                        + "=?,updated_at=clock_timestamp() WHERE id=?",
                                field.getValue(),
                                id);
                    if (Boolean.FALSE.equals(body.get("enabled"))
                            || !yes(device, "enabled") && body.get("enabled") == null) {
                        db.execute("UPDATE devices SET device_token_hash=NULL WHERE id=?", id);
                        cancelBindingControl(id);
                    }
                    audit.record(
                            user,
                            "updated",
                            "device",
                            id,
                            null,
                            map(
                                    "fields",
                                    body.keySet().stream().sorted().toList(),
                                    "enabled",
                                    body.getOrDefault("enabled", device.get("enabled"))));
                    Map<String, Object> result =
                            DeviceRepository.publicDevice(devices.byId(id, false));
                    events.global("device_updated", map("device", result));
                    return result;
                });
    }

    public Map<String, Object> token(Principal user, long id, boolean issue) {
        user.requireAdministrator();
        return db.transaction(
                () -> {
                    Map<String, Object> device = devices.byId(id, true);
                    if (issue && !yes(device, "enabled"))
                        throw new ApiException(409, "DEVICE_DISABLED", "停用设备不能签发凭证");
                    String token =
                            issue ? "rip_device_" + LegacyCryptography.randomToken(32) : null;
                    db.execute(
                            "UPDATE devices SET device_token_hash=? WHERE id=?",
                            issue ? LegacyCryptography.sha256(token) : null,
                            id);
                    audit.record(
                            user,
                            issue ? "credential_issued" : "credential_revoked",
                            "device",
                            id,
                            null,
                            map());
                    return map("device_code", device.get("device_code"), "device_token", token);
                });
    }

    public void cancelBindingControl(long id) {
        GatewayState state = gateways.find(id);
        if (state == null) return;
        if (cooperation.active(id) != null)
            throw new ApiException(409, "cooperation_in_progress", "设备存在未结束的接力任务，请先中止或完成核验再解绑或停用");
        commands.cancel(id, "binding_or_device_changed", false);
        commands.cancelFuture(id, false);
        state.hold = null;
        state.videoEnabled = false;
        if (state.bootId != null && runtime.serverSession().equals(state.serverSession))
            commands.create(
                    devices.byId(id, false),
                    state,
                    null,
                    "disarm",
                    map("pwm", 70, "duration_ms", 500));
        gateways.save(state);
        db.afterCommit(() -> frames.clear(id));
    }

    public Map<String, Object> ingestDevice(String code, String authorization) {
        return ingestDevice(code, authorization, true);
    }

    public Map<String, Object> ingestDevice(String code, String authorization, boolean lock) {
        if (authorization == null
                || !authorization.regionMatches(true, 0, "Bearer rip_device_", 0, 18))
            throw new ApiException(401, "DEVICE_AUTH_REQUIRED", "需要独立设备凭证");
        Map<String, Object> device = devices.byCode(code, lock);
        String token = authorization.substring(7),
                expected = (String) device.get("device_token_hash");
        if (token.length() > 128
                || expected == null
                || !MessageDigest.isEqual(
                        LegacyCryptography.sha256(token).getBytes(StandardCharsets.US_ASCII),
                        expected.getBytes(StandardCharsets.US_ASCII)))
            throw new ApiException(401, "INVALID_DEVICE_TOKEN", "设备凭证无效");
        if (!yes(device, "enabled")) throw new ApiException(403, "DEVICE_DISABLED", "设备已停用");
        return device;
    }

    public void identify(Map<String, Object> device, Map<String, Object> body, boolean required) {
        if (required || body.containsKey("device_code")) {
            String code = Validation.code(body, "device_code");
            if (!code.matches("EIE-[0-9]{3}")) throw ApiException.invalid("设备身份编号须为EIE及三位数字");
            if (!code.equals(device.get("device_code")))
                throw new ApiException(409, "DEVICE_IDENTITY_MISMATCH", "路径与请求中的设备编号不一致");
        }
        if (required || body.containsKey("device_type"))
            if (!Validation.choice(
                            body, "device_type", null, "triangle", "master_cone", "slave_cone")
                    .equals(device.get("device_type")))
                throw new ApiException(409, "DEVICE_TYPE_MISMATCH", "设备类型与登记信息不一致");
        if (required || body.containsKey("binding_code")) {
            String code = Validation.text(body, "binding_code", 6, 6, false);
            if (!code.matches("[0-9]{6}")
                    || !body.containsKey("device_code")
                    || !body.containsKey("device_type"))
                throw ApiException.invalid("绑定码须为六位数字并附带完整设备身份");
            if (!LegacyCryptography.verifyPassword(code, (String) device.get("binding_code_hash")))
                db.execute(
                        "UPDATE devices SET binding_code_hash=?,binding_code_ciphertext=? WHERE"
                                + " id=?",
                        LegacyCryptography.passwordHash(code),
                        crypto.encryptBinding((String) device.get("device_code"), code),
                        device.get("id"));
            else if (device.get("binding_code_ciphertext") == null)
                db.execute(
                        "UPDATE devices SET binding_code_ciphertext=? WHERE id=?",
                        crypto.encryptBinding((String) device.get("device_code"), code),
                        device.get("id"));
        }
    }

    public Map<String, Object> report(
            String code, String authorization, Map<String, Object> body, String kind) {
        return db.transaction(
                () -> {
                    Map<String, Object> device = ingestDevice(code, authorization);
                    long id = number(device, "id", 0);
                    identify(device, body, kind.equals("identify"));
                    devices.ensureStatus(id);
                    if (kind.equals("identify")) {
                        Validation.fields(body, "device_code", "device_type", "binding_code");
                        audit.record("device", id, "identified", "device", id, null, null, map());
                        return map(
                                "device",
                                DeviceRepository.publicDevice(device),
                                "binding_code_registered",
                                true);
                    }
                    Map<String, Object> result;
                    if (kind.equals("position")) {
                        Validation.fields(
                                body,
                                "device_code",
                                "device_type",
                                "binding_code",
                                "latitude",
                                "longitude",
                                "recorded_at",
                                "speed",
                                "heading",
                                "position_accuracy");
                        PositionStore.Saved saved = positions.save(id, PositionSample.parse(body));
                        result =
                                map(
                                        "position",
                                        saved.position(),
                                        "current_status",
                                        saved.status(),
                                        "current_position_updated",
                                        saved.currentUpdated());
                    } else {
                        Validation.fields(
                                body,
                                "device_code",
                                "device_type",
                                "binding_code",
                                "work_status",
                                "battery",
                                "position_accuracy",
                                "heading",
                                "speed",
                                "health_status",
                                "warning_state");
                        if (body.isEmpty() || body.values().stream().anyMatch(Objects::isNull))
                            throw ApiException.invalid("至少提供一个非空状态字段");
                        for (String key :
                                List.of(
                                        "work_status",
                                        "health_status",
                                        "warning_state",
                                        "battery",
                                        "position_accuracy",
                                        "heading",
                                        "speed"))
                            if (body.containsKey(key)) {
                                Object value = body.get(key);
                                if (value != null) {
                                    if (Set.of("work_status", "health_status", "warning_state")
                                            .contains(key))
                                        Validation.text(body, key, 1, 32, false);
                                    else
                                        Validation.number(
                                                body,
                                                key,
                                                0,
                                                key.equals("battery")
                                                        ? 100
                                                        : key.equals("heading")
                                                                ? Math.nextDown(360.0)
                                                                : Double.MAX_VALUE);
                                } else if (Set.of("work_status", "health_status", "warning_state")
                                        .contains(key)) throw ApiException.invalid("状态文本不能为null");
                                db.execute(
                                        "UPDATE device_status SET " + key + "=? WHERE device_id=?",
                                        value,
                                        id);
                            }
                        result = devices.status(id);
                    }
                    db.execute(
                            "UPDATE device_status SET"
                                + " online_status='online',last_heartbeat_at=?,updated_at=clock_timestamp()"
                                + " WHERE device_id=?",
                            Database.timestamp(clock.instant()),
                            id);
                    alarms.evaluate(device);
                    if (kind.equals("position")) result.put("current_status", devices.status(id));
                    else result = devices.status(id);
                    Map<String, Object> message =
                            map("device", DeviceRepository.publicDevice(device));
                    if (kind.equals("position")) message.putAll(result);
                    else message.put("status", result);
                    events.device(
                            kind.equals("position")
                                    ? "device_position_updated"
                                    : "device_status_updated",
                            message,
                            id);
                    return result;
                });
    }
}
