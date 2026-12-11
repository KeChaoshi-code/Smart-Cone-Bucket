package cn.riskplatform.gateway;

import cn.riskplatform.common.Json;
import cn.riskplatform.config.RuntimeIdentity;
import cn.riskplatform.domain.DeviceRepository;
import cn.riskplatform.persistence.Database;

import java.util.Map;
import java.util.concurrent.*;

/**
 * Serialized DB locks also fence permission expiry against concurrent HTTP and firmware requests.
 */
public final class GatewayMaintenance implements AutoCloseable {
    private static final org.slf4j.Logger LOG =
            org.slf4j.LoggerFactory.getLogger(GatewayMaintenance.class);
    private final Database db;
    private final DeviceRepository devices;
    private final GatewayStore gateways;
    private final CooperationService cooperation;
    private final CommandQueue commands;
    private final RuntimeIdentity runtime;
    private final ScheduledExecutorService timer =
            Executors.newSingleThreadScheduledExecutor(
                    Thread.ofPlatform().daemon().name("gateway-permissions").factory());
    private long lastFailure;

    public GatewayMaintenance(
            Database db,
            DeviceRepository devices,
            GatewayStore gateways,
            CooperationService cooperation,
            CommandQueue commands,
            RuntimeIdentity runtime) {
        this.db = db;
        this.devices = devices;
        this.gateways = gateways;
        this.cooperation = cooperation;
        this.commands = commands;
        this.runtime = runtime;
        timer.scheduleWithFixedDelay(this::runSafely, 1, 100, TimeUnit.MILLISECONDS);
    }

    private void runSafely() {
        try {
            runOnce();
        } catch (RuntimeException error) {
            long now = System.nanoTime();
            if (lastFailure == 0 || now - lastFailure > 60_000_000_000L) {
                LOG.warn(
                        "Gateway permission maintenance is unavailable; delivered motion remains"
                                + " bounded by firmware TTL");
                lastFailure = now;
            }
        }
    }

    public void runOnce() {
        for (Map<String, Object> row :
                db.rows(
                        "SELECT p.id,p.user_id,p.gateway_id FROM cooperation_plans p JOIN"
                            + " gateway_devices g ON g.device_id=p.gateway_id WHERE p.state NOT IN"
                            + " ('completed','aborted','cancelled') AND"
                            + " p.data->'_manual'->>'active'='true' AND g.server_session=?",
                        runtime.serverSession())) {
            db.transaction(
                    () -> {
                        db.one("SELECT id FROM users WHERE id=? FOR UPDATE", row.get("user_id"));
                        Map<String, Object> device =
                                devices.byId(Json.number(row, "gateway_id", 0), true);
                        CooperationService.Plan plan = cooperation.get((String) row.get("id"));
                        GatewayState state = gateways.get(Json.number(row, "gateway_id", 0));
                        if (plan != null && !CooperationService.DONE.contains(plan.state)) {
                            commands.expire(device, state);
                            cooperation.intervention().tick(plan, device, state);
                            gateways.save(state);
                        }
                        return null;
                    });
        }
    }

    @Override
    public void close() {
        timer.shutdownNow();
        try {
            timer.awaitTermination(2, TimeUnit.SECONDS);
        } catch (InterruptedException error) {
            Thread.currentThread().interrupt();
        }
    }
}
