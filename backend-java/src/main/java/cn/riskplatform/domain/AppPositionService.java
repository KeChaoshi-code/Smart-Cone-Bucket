package cn.riskplatform.domain;

import static cn.riskplatform.common.Json.*;

import cn.riskplatform.common.*;
import cn.riskplatform.config.RuntimeIdentity;
import cn.riskplatform.persistence.Database;
import cn.riskplatform.realtime.DomainEvents;
import cn.riskplatform.security.*;

import java.util.*;

/** App-relayed measurements never grant a heartbeat or movement permission. */
public final class AppPositionService {
    public record Result(Map<String, Object> body, boolean created) {}

    private record Ownership(Map<String, Object> device, Map<String, Object> binding) {}

    private final Database db;
    private final DeviceRepository devices;
    private final PositionStore store;
    private final AlarmService alarms;
    private final DomainEvents events;
    private final RuntimeIdentity runtime;

    public AppPositionService(
            Database db,
            DeviceRepository devices,
            PositionStore store,
            AlarmService alarms,
            DomainEvents events,
            RuntimeIdentity runtime) {
        this.db = db;
        this.devices = devices;
        this.store = store;
        this.alarms = alarms;
        this.events = events;
        this.runtime = runtime;
    }

    public Result report(Principal user, Map<String, Object> body) {
        Validation.fields(
                body,
                "sample_id",
                "device_code",
                "device_type",
                "coordinate_system",
                "latitude",
                "longitude",
                "recorded_at",
                "position_accuracy",
                "speed",
                "heading");
        String sampleId = Validation.text(body, "sample_id", 1, 128, true),
                code = Validation.code(body, "device_code");
        String category = Validation.choice(body, "device_type", null, "master_cone", "slave_cone");
        String system = Validation.choice(body, "coordinate_system", null, "WGS84", "GCJ-02");
        PositionSample sample = PositionSample.parse(body);
        Map<String, Object> normalized = sample.fields();
        normalized.putAll(
                map(
                        "sample_id",
                        sampleId,
                        "device_code",
                        code,
                        "device_type",
                        category,
                        "coordinate_system",
                        system));
        String fingerprint = LegacyCryptography.sha256(canonical(normalized));
        return db.transaction(
                () -> {
                    Ownership owner = owned(user, code, category);
                    long deviceId = number(owner.device, "id", 0);
                    String key =
                            LegacyCryptography.sha256(
                                    "app-position:" + user.id() + ":" + deviceId + ":" + sampleId);
                    Map<String, Object> previous =
                            db.one(
                                    "SELECT payload_fingerprint,details FROM operation_logs WHERE"
                                            + " idempotency_key=?",
                                    key);
                    if (previous != null) {
                        if (!fingerprint.equals(previous.get("payload_fingerprint")))
                            throw new ApiException(
                                    409, "position_sample_conflict", "同一采样编号已用于不同的位置数据");
                        Map<String, Object> position =
                                db.one(
                                        "SELECT "
                                                + DeviceRepository.POSITION
                                                + " FROM device_positions WHERE id=?",
                                        object(previous.get("details")).get("position_id"));
                        return new Result(
                                response(
                                        owner.device,
                                        sampleId,
                                        position,
                                        devices.status(deviceId),
                                        false,
                                        true),
                                false);
                    }
                    PositionSample actual = sample;
                    if (system.equals("GCJ-02")) {
                        Coordinates.Point point =
                                Coordinates.toWgs84(sample.longitude(), sample.latitude());
                        actual =
                                new PositionSample(
                                        point.longitude(),
                                        point.latitude(),
                                        sample.recordedAt(),
                                        sample.accuracy(),
                                        sample.speed(),
                                        sample.heading());
                    }
                    PositionStore.Saved saved = store.save(deviceId, actual);
                    alarms.evaluate(owner.device);
                    Map<String, Object> details =
                            map(
                                    "position_id",
                                    saved.position().get("id"),
                                    "device_id",
                                    deviceId,
                                    "master_device_id",
                                    owner.binding.get("device_id"),
                                    "source",
                                    "app_relay",
                                    "input_coordinate_system",
                                    system,
                                    "recorded_at",
                                    pythonTime(sample.recordedAt()));
                    db.execute(
                            "INSERT INTO"
                                + " operation_logs(actor_type,actor_id,action,resource_type,resource_id,result,details,idempotency_key,payload_fingerprint)"
                                + " VALUES"
                                + " ('web',?,'app_position_reported','device',?,'success',?::jsonb,?,?)",
                            user.id(),
                            deviceId,
                            write(details),
                            key,
                            fingerprint);
                    Map<String, Object> status = devices.status(deviceId);
                    Map<String, Object> result =
                            response(
                                    owner.device,
                                    sampleId,
                                    saved.position(),
                                    status,
                                    saved.currentUpdated(),
                                    false);
                    events.enqueue(
                            "device_position_updated",
                            map(
                                    "device",
                                    DeviceRepository.publicDevice(owner.device),
                                    "position",
                                    saved.position(),
                                    "current_status",
                                    status,
                                    "current_position_updated",
                                    saved.currentUpdated(),
                                    "source",
                                    "app_relay"),
                            List.of(
                                    new DomainEvents.Recipient(
                                            user.id(), number(owner.binding, "id", 0))));
                    return new Result(result, true);
                });
    }

    private Ownership owned(Principal user, String code, String category) {
        db.one("SELECT id FROM users WHERE id=? FOR UPDATE", user.id());
        Map<String, Object> binding =
                db.one(
                        "SELECT * FROM device_bindings WHERE user_id=? AND binding_status='active'",
                        user.id());
        if (binding == null) throw new ApiException(403, "device_not_bound", "请先绑定主锥桶");
        Map<String, Object> found = devices.byCode(code, false);
        db.rows(
                "SELECT id FROM devices WHERE id IN (?,?) ORDER BY id FOR UPDATE",
                binding.get("device_id"),
                found.get("id"));
        Map<String, Object> master = devices.byId(number(binding, "device_id", 0), false),
                target = devices.byId(number(found, "id", 0), false);
        if (!yes(master, "enabled") || !yes(target, "enabled"))
            throw new ApiException(403, "device_disabled", "主桶或目标锥桶已停用");
        if (!"master_cone".equals(master.get("device_type"))
                || !category.equals(target.get("device_type")))
            throw new ApiException(400, "device_type_mismatch", "上报类型与登记信息或主桶绑定不一致");
        if (Objects.equals(master.get("id"), target.get("id")))
            return new Ownership(target, binding);
        if (!"slave_cone".equals(target.get("device_type")))
            throw new ApiException(403, "device_not_bound", "只能上报绑定主桶及其从桶的位置");
        Map<String, Object> operation =
                db.one(
                        "SELECT o.master_device_id FROM cone_operation_devices m JOIN"
                            + " cone_operations o ON o.id=m.operation_id WHERE m.device_id=? AND"
                            + " o.operation_status IN"
                            + " ('created','grouping','ready','active','returning','paused') LIMIT"
                            + " 1",
                        target.get("id"));
        boolean operationMember =
                operation != null
                        && Objects.equals(operation.get("master_device_id"), master.get("id"));
        if (operation != null && !operationMember)
            throw new ApiException(403, "slave_not_owned", "从桶已属于其他主桶的活动作业");
        if (db.count(
                        "SELECT count(*) FROM cooperation_plans WHERE gateway_id<>? AND state NOT"
                                + " IN ('completed','aborted','cancelled') AND data->'nodes' @>"
                                + " ?::jsonb",
                        master.get("id"),
                        write(List.of(map("target_device_code", code))))
                > 0) throw new ApiException(403, "slave_not_owned", "从桶已参与其他主桶的布设任务");
        Map<String, Object> gateway =
                db.one(
                        "SELECT server_session,status FROM gateway_devices WHERE device_id=?",
                        master.get("id"));
        boolean reported = false;
        if (gateway != null && runtime.serverSession().equals(gateway.get("server_session"))) {
            Map<String, Object> status = object(gateway.get("status"));
            reported =
                    yes(status, "cooperation_capable")
                            && objects(status.get("slaves")).stream()
                                    .anyMatch(
                                            slave ->
                                                    code.equals(slave.get("device_code"))
                                                            && "slave_cone"
                                                                    .equals(
                                                                            slave.get(
                                                                                    "device_type")));
        }
        if (!operationMember && !reported)
            throw new ApiException(403, "slave_not_owned", "目标不是绑定主桶上报的从桶或活动作业成员");
        return new Ownership(target, binding);
    }

    private static Map<String, Object> response(
            Map<String, Object> device,
            String sampleId,
            Map<String, Object> position,
            Map<String, Object> status,
            boolean updated,
            boolean duplicate) {
        return map(
                "device_code",
                device.get("device_code"),
                "device_type",
                device.get("device_type"),
                "sample_id",
                sampleId,
                "coordinate_system",
                "WGS84",
                "source",
                "app_relay",
                "duplicate",
                duplicate,
                "current_position_updated",
                updated,
                "position",
                position,
                "current_status",
                status);
    }
}
