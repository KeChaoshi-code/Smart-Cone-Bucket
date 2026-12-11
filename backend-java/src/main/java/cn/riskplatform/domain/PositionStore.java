package cn.riskplatform.domain;

import static cn.riskplatform.common.Json.*;

import cn.riskplatform.common.ApiException;
import cn.riskplatform.persistence.Database;

import java.time.*;
import java.util.Map;

/** Stores measurements; only the caller may renew a device heartbeat. */
public final class PositionStore {
    public record Saved(
            Map<String, Object> position, Map<String, Object> status, boolean currentUpdated) {}

    private final Database db;
    private final DeviceRepository devices;
    private final Clock clock;

    public PositionStore(Database db, DeviceRepository devices, Clock clock) {
        this.db = db;
        this.devices = devices;
        this.clock = clock;
    }

    public Saved save(long deviceId, PositionSample sample) {
        if (sample.recordedAt().isAfter(clock.instant().plusSeconds(300)))
            throw new ApiException(422, "FUTURE_POSITION_TIME", "位置采集时间超出允许的时钟偏差");
        devices.ensureStatus(deviceId);
        Map<String, Object> inserted =
                db.one(
                        "INSERT INTO"
                            + " device_positions(device_id,position,speed,heading,position_accuracy,recorded_at,received_at)"
                            + " VALUES (?,ST_SetSRID(ST_MakePoint(?,?),4326),?,?,?,?,?) RETURNING"
                            + " id",
                        deviceId,
                        sample.longitude(),
                        sample.latitude(),
                        sample.speed(),
                        sample.heading(),
                        sample.accuracy(),
                        Database.timestamp(sample.recordedAt()),
                        Database.timestamp(clock.instant()));
        int updated =
                db.execute(
                        "UPDATE device_status SET"
                            + " current_position=ST_SetSRID(ST_MakePoint(?,?),4326),position_recorded_at=?,position_accuracy=?,speed=?,heading=?,updated_at=clock_timestamp()"
                            + " WHERE device_id=? AND (position_recorded_at IS NULL OR"
                            + " position_recorded_at<?)",
                        sample.longitude(),
                        sample.latitude(),
                        Database.timestamp(sample.recordedAt()),
                        sample.accuracy(),
                        sample.speed(),
                        sample.heading(),
                        deviceId,
                        Database.timestamp(sample.recordedAt()));
        Map<String, Object> point =
                db.one(
                        "SELECT " + DeviceRepository.POSITION + " FROM device_positions WHERE id=?",
                        inserted.get("id"));
        return new Saved(point, devices.status(deviceId), updated > 0);
    }

    public Map<String, Object> current(long deviceId) {
        Map<String, Object> status = devices.status(deviceId);
        if (status.get("current_position") == null) return null;
        @SuppressWarnings("unchecked")
        var point =
                (java.util.List<Number>) object(status.get("current_position")).get("coordinates");
        return map(
                "longitude",
                point.get(0),
                "latitude",
                point.get(1),
                "coordinate_system",
                "WGS84",
                "recorded_at",
                status.get("position_recorded_at"),
                "position_accuracy",
                status.get("position_accuracy"),
                "speed",
                status.get("speed"),
                "heading",
                status.get("heading"));
    }
}
