package cn.riskplatform.domain;

import static cn.riskplatform.common.Json.*;

import cn.riskplatform.audit.AuditLog;
import cn.riskplatform.common.*;
import cn.riskplatform.persistence.Database;
import cn.riskplatform.realtime.RealtimeSocketHub;
import cn.riskplatform.security.*;

import java.util.*;

/** Soft one-to-one ownership. Every mutation locks users before devices. */
public final class BindingService {
    private record Attempt(long started, int count) {}

    private final LinkedHashMap<String, Attempt> attempts = new LinkedHashMap<>();
    private final Database db;
    private final DeviceRepository devices;
    private final DeviceAdministration administration;
    private final AuditLog audit;
    private final RealtimeSocketHub sockets;

    public BindingService(
            Database db,
            DeviceRepository devices,
            DeviceAdministration administration,
            AuditLog audit,
            RealtimeSocketHub sockets) {
        this.db = db;
        this.devices = devices;
        this.administration = administration;
        this.audit = audit;
        this.sockets = sockets;
    }

    private synchronized void attempt(long userId, String code) {
        String key = userId + ":" + code;
        long now = System.nanoTime();
        Attempt old = attempts.remove(key);
        if (old == null || now - old.started >= 300_000_000_000L) old = new Attempt(now, 0);
        attempts.put(key, new Attempt(old.started, old.count + 1));
        while (attempts.size() > 4096) attempts.remove(attempts.keySet().iterator().next());
        if (old.count >= 10) throw new ApiException(429, "BINDING_RATE_LIMITED", "绑定尝试过于频繁，请稍后重试");
    }

    private Map<String, Object> current(String column, long id) {
        return db.one(
                "SELECT * FROM device_bindings WHERE " + column + "=? AND binding_status='active'",
                id);
    }

    private static void requireDevice(Map<String, Object> device) {
        if (!yes(device, "enabled")) throw new ApiException(409, "DEVICE_DISABLED", "停用设备不能建立绑定");
        if (!Set.of("triangle", "master_cone").contains(string(device, "device_type", "")))
            throw new ApiException(409, "DEVICE_TYPE_MISMATCH", "App只能直接绑定三角牌或主锥桶");
    }

    public Map<String, Object> bind(Principal user, String code, String secret) {
        attempt(user.id(), code);
        return db.transaction(
                () -> {
                    Map<String, Object> owner =
                            db.one("SELECT * FROM users WHERE id=? FOR UPDATE", user.id());
                    AuthenticationService.requireClient(owner, "app");
                    Map<String, Object> device = devices.byCode(code, true);
                    requireDevice(device);
                    if (!LegacyCryptography.verifyPassword(
                            secret, (String) device.get("binding_code_hash")))
                        throw new ApiException(403, "INVALID_BINDING_CODE", "设备绑定码无效");
                    if (current("user_id", user.id()) != null)
                        throw new ApiException(409, "USER_ALREADY_BOUND", "用户已存在有效设备绑定");
                    if (current("device_id", number(device, "id", 0)) != null)
                        throw new ApiException(409, "DEVICE_ALREADY_BOUND", "该设备已绑定其他用户");
                    Map<String, Object> row =
                            db.one(
                                    "INSERT INTO device_bindings(user_id,device_id,binding_status)"
                                            + " VALUES (?,?,'active') RETURNING *",
                                    user.id(),
                                    device.get("id"));
                    audit.record(
                            user,
                            "bound",
                            "device_binding",
                            number(row, "id", 0),
                            null,
                            map("device_id", device.get("id")));
                    db.afterCommit(() -> sockets.closeUser(user.id()));
                    return publicBinding(row);
                });
    }

    public Map<String, Object> unbind(Principal user, long id) {
        return db.transaction(
                () -> {
                    Map<String, Object> binding =
                            db.one("SELECT * FROM device_bindings WHERE id=?", id);
                    if (binding == null)
                        throw new ApiException(404, "BINDING_NOT_FOUND", "绑定记录不存在");
                    long owner = number(binding, "user_id", 0),
                            device = number(binding, "device_id", 0);
                    if (user.id() != owner && !user.administrator())
                        throw new ApiException(403, "FORBIDDEN", "只能解除自己的设备绑定");
                    db.one("SELECT id FROM users WHERE id=? FOR UPDATE", owner);
                    devices.byId(device, true);
                    binding = db.one("SELECT * FROM device_bindings WHERE id=? FOR UPDATE", id);
                    if (!"inactive".equals(binding.get("binding_status"))) {
                        administration.cancelBindingControl(device);
                        db.execute(
                                "UPDATE device_bindings SET"
                                        + " binding_status='inactive',updated_at=clock_timestamp()"
                                        + " WHERE id=?",
                                id);
                        audit.record(
                                user,
                                "unbound",
                                "device_binding",
                                id,
                                null,
                                map("device_id", device));
                    }
                    db.afterCommit(() -> sockets.closeUser(owner));
                    return publicBinding(db.one("SELECT * FROM device_bindings WHERE id=?", id));
                });
    }

    public Map<String, Object> assign(Principal admin, Map<String, Object> body) {
        admin.requireAdministrator();
        Validation.fields(
                body,
                "user_id",
                "device_id",
                "expected_user_binding_id",
                "expected_device_binding_id");
        long userId = Validation.integer(body, "user_id", 1, Long.MAX_VALUE),
                deviceId = Validation.integer(body, "device_id", 1, Long.MAX_VALUE);
        for (String key : List.of("expected_user_binding_id", "expected_device_binding_id")) {
            if (!body.containsKey(key))
                throw new ApiException(422, "VALIDATION_ERROR", "必须提交已审阅的当前绑定编号");
            if (body.get(key) != null) Validation.integer(body, key, 1, Long.MAX_VALUE);
        }
        return db.transaction(
                () -> {
                    Map<String, Object> userBinding = current("user_id", userId),
                            deviceBinding = current("device_id", deviceId);
                    SortedSet<Long> users = new TreeSet<>(Set.of(userId)),
                            hardware = new TreeSet<>(Set.of(deviceId));
                    if (deviceBinding != null) users.add(number(deviceBinding, "user_id", 0));
                    if (userBinding != null) hardware.add(number(userBinding, "device_id", 0));
                    for (long id : users) db.one("SELECT id FROM users WHERE id=? FOR UPDATE", id);
                    for (long id : hardware) devices.byId(id, true);
                    Map<String, Object> user = db.one("SELECT * FROM users WHERE id=?", userId),
                            device = devices.byId(deviceId, false);
                    if (user == null) throw new ApiException(404, "USER_NOT_FOUND", "用户不存在");
                    if (!yes(user, "enabled"))
                        throw new ApiException(409, "USER_DISABLED", "停用用户不能建立绑定");
                    AuthenticationService.requireClient(user, "app");
                    requireDevice(device);
                    userBinding = current("user_id", userId);
                    deviceBinding = current("device_id", deviceId);
                    if (!sameId(userBinding, body.get("expected_user_binding_id"))
                            || !sameId(deviceBinding, body.get("expected_device_binding_id")))
                        throw new ApiException(409, "STALE_BINDING", "绑定关系已变化，请刷新并重新确认");
                    if (userBinding != null && number(userBinding, "device_id", 0) == deviceId)
                        return publicBinding(userBinding);
                    Map<Long, Map<String, Object>> replaced = new TreeMap<>();
                    if (userBinding != null)
                        replaced.put(number(userBinding, "id", 0), userBinding);
                    if (deviceBinding != null)
                        replaced.put(number(deviceBinding, "id", 0), deviceBinding);
                    for (long id : hardware) administration.cancelBindingControl(id);
                    for (Map<String, Object> row : replaced.values()) {
                        db.execute(
                                "UPDATE device_bindings SET"
                                        + " binding_status='inactive',updated_at=clock_timestamp()"
                                        + " WHERE id=?",
                                row.get("id"));
                        audit.record(
                                admin,
                                "unbound",
                                "device_binding",
                                number(row, "id", 0),
                                null,
                                select(row, "user_id", "device_id"));
                    }
                    Map<String, Object> binding =
                            db.one(
                                    "INSERT INTO device_bindings(user_id,device_id,binding_status)"
                                            + " VALUES (?,?,'active') RETURNING *",
                                    userId,
                                    deviceId);
                    audit.record(
                            admin,
                            "binding_assigned",
                            "device_binding",
                            number(binding, "id", 0),
                            null,
                            map(
                                    "user_id",
                                    userId,
                                    "device_id",
                                    deviceId,
                                    "replaced_binding_ids",
                                    replaced.keySet()));
                    for (long id : users) db.afterCommit(() -> sockets.closeUser(id));
                    return publicBinding(binding);
                });
    }

    private static boolean sameId(Map<String, Object> row, Object expected) {
        return row == null
                ? expected == null
                : expected instanceof Number value && number(row, "id", 0) == value.longValue();
    }

    public Map<String, Object> publicBinding(Map<String, Object> row) {
        Map<String, Object>
                user = db.one("SELECT id,username FROM users WHERE id=?", row.get("user_id")),
                device =
                        db.one(
                                "SELECT id,device_code,device_type FROM devices WHERE id=?",
                                row.get("device_id"));
        return map(
                "binding_id",
                row.get("id"),
                "binding_status",
                row.get("binding_status"),
                "user",
                user,
                "device",
                device,
                "created_at",
                row.get("created_at"),
                "updated_at",
                row.get("updated_at"));
    }

    public List<Map<String, Object>> list(Principal user, int limit, int offset, String status) {
        user.requireAdministrator();
        if (status != null)
            Validation.choice(map("status", status), "status", null, "active", "inactive");
        return db
                .rows(
                        "SELECT * FROM device_bindings"
                                + (status == null ? "" : " WHERE binding_status=?")
                                + " ORDER BY id DESC LIMIT ? OFFSET ?",
                        status == null
                                ? new Object[] {limit, offset}
                                : new Object[] {status, limit, offset})
                .stream()
                .map(this::publicBinding)
                .toList();
    }

    public Map<String, Object> mine(Principal user) {
        Map<String, Object> binding = devices.activeBinding(user.id(), false),
                device = devices.byId(number(binding, "device_id", 0), false),
                status =
                        db.one(
                                "SELECT "
                                        + DeviceRepository.STATUS
                                        + " FROM device_status WHERE device_id=?",
                                device.get("id"));
        return map(
                "binding_id",
                binding.get("id"),
                "binding_status",
                binding.get("binding_status"),
                "device_id",
                device.get("id"),
                "device_code",
                device.get("device_code"),
                "device_type",
                device.get("device_type"),
                "enabled",
                device.get("enabled"),
                "online_status",
                status == null ? "unknown" : status.get("online_status"),
                "battery",
                status == null ? null : status.get("battery"),
                "work_status",
                status == null ? "unknown" : status.get("work_status"),
                "status",
                status);
    }
}
