package cn.riskplatform.domain;

import static cn.riskplatform.common.Json.*;

import cn.riskplatform.common.*;
import cn.riskplatform.persistence.Database;

import java.util.*;

public final class DeviceRepository {
    public static final String STATUS =
            "device_id,online_status,work_status,battery,position_accuracy,heading,speed,health_status,warning_state,position_recorded_at,last_heartbeat_at,updated_at,ST_AsGeoJSON(current_position)::jsonb"
                + " AS current_position";
    public static final String POSITION =
            "id,device_id,speed,heading,position_accuracy,recorded_at,received_at,ST_AsGeoJSON(position)::jsonb"
                + " AS position";
    private final Database db;

    public DeviceRepository(Database db) {
        this.db = db;
    }

    public Map<String, Object> byId(long id, boolean lock) {
        Map<String, Object> result =
                db.one("SELECT * FROM devices WHERE id=?" + (lock ? " FOR UPDATE" : ""), id);
        if (result == null) throw new ApiException(404, "DEVICE_NOT_FOUND", "设备不存在");
        return result;
    }

    public Map<String, Object> byCode(String code, boolean lock) {
        Map<String, Object> result =
                db.one(
                        "SELECT * FROM devices WHERE device_code=?" + (lock ? " FOR UPDATE" : ""),
                        code);
        if (result == null) throw new ApiException(404, "unknown_device", "设备尚未登记");
        return result;
    }

    public static Map<String, Object> publicDevice(Map<String, Object> device) {
        return select(
                device,
                "id",
                "device_code",
                "name",
                "device_type",
                "enabled",
                "created_at",
                "updated_at");
    }

    public Map<String, Object> status(long id) {
        Map<String, Object> result =
                db.one("SELECT " + STATUS + " FROM device_status WHERE device_id=?", id);
        if (result == null) throw new ApiException(404, "STATUS_NOT_FOUND", "设备尚无状态");
        return result;
    }

    public void ensureStatus(long id) {
        db.execute(
                "INSERT INTO device_status(device_id) VALUES (?) ON CONFLICT(device_id) DO NOTHING",
                id);
    }

    public Map<String, Object> bindingState(long id) {
        Map<String, Object> binding =
                db.one(
                        "SELECT id,user_id FROM device_bindings WHERE device_id=? AND"
                                + " binding_status='active'",
                        id);
        return map(
                "status",
                binding == null ? "unbound" : "bound",
                "binding_id",
                binding == null ? null : binding.get("id"),
                "user_id",
                binding == null ? null : binding.get("user_id"));
    }

    public Map<String, Object> activeBinding(long userId, boolean lock) {
        if (lock) db.one("SELECT id FROM users WHERE id=? FOR UPDATE", userId);
        Map<String, Object> result =
                db.one(
                        "SELECT * FROM device_bindings WHERE user_id=? AND binding_status='active'",
                        userId);
        if (result == null) throw new ApiException(404, "BINDING_NOT_FOUND", "当前用户尚未绑定设备");
        return result;
    }
}
