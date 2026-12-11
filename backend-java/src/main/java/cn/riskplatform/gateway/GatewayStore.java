package cn.riskplatform.gateway;

import static cn.riskplatform.common.Json.*;

import cn.riskplatform.config.RuntimeIdentity;
import cn.riskplatform.persistence.Database;

import java.util.Map;

public final class GatewayStore {
    private final Database db;
    private final RuntimeIdentity runtime;

    public GatewayStore(Database db, RuntimeIdentity runtime) {
        this.db = db;
        this.runtime = runtime;
    }

    public GatewayState get(long deviceId) {
        db.execute(
                "INSERT INTO"
                    + " gateway_devices(device_id,server_session,retired_boots,status,control_clients,request_seq,command_seq,video_enabled)"
                    + " VALUES (?,?,'[]'::jsonb,'{}'::jsonb,'{}'::jsonb,0,0,false) ON"
                    + " CONFLICT(device_id) DO NOTHING",
                deviceId,
                runtime.serverSession());
        return new GatewayState(
                db.one("SELECT * FROM gateway_devices WHERE device_id=?", deviceId));
    }

    public GatewayState find(long deviceId) {
        Map<String, Object> row =
                db.one("SELECT * FROM gateway_devices WHERE device_id=?", deviceId);
        return row == null ? null : new GatewayState(row);
    }

    public void save(GatewayState state) {
        db.execute(
                "UPDATE gateway_devices SET"
                    + " server_session=?,boot_id=?,retired_boots=?::jsonb,request_seq=?,command_seq=?,status=?::jsonb,last_seen_at=?,control_clients=?::jsonb,hold=?::jsonb,video_enabled=?"
                    + " WHERE device_id=?",
                state.serverSession,
                state.bootId,
                write(state.retiredBoots),
                state.requestSequence,
                state.commandSequence,
                write(state.status),
                Database.timestamp(state.lastSeen),
                write(state.clients),
                state.hold == null ? null : write(state.hold),
                state.videoEnabled,
                state.deviceId);
    }
}
