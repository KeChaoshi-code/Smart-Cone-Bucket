package cn.riskplatform.domain;

import static cn.riskplatform.common.Json.*;

import cn.riskplatform.config.PlatformSettings;
import cn.riskplatform.persistence.Database;
import cn.riskplatform.realtime.DomainEvents;

import java.util.*;
import java.util.concurrent.*;

/** Observes persisted measurements every 30 seconds; never creates motor commands. */
public final class AlarmMaintenance implements AutoCloseable {
    private static final org.slf4j.Logger LOG =
            org.slf4j.LoggerFactory.getLogger(AlarmMaintenance.class);
    private final Database db;
    private final DeviceRepository devices;
    private final AlarmService alarms;
    private final DomainEvents events;
    private final ScheduledExecutorService timer =
            Executors.newSingleThreadScheduledExecutor(
                    Thread.ofPlatform().daemon().name("alarm-sweep").factory());

    public AlarmMaintenance(
            Database db,
            DeviceRepository devices,
            AlarmService alarms,
            DomainEvents events,
            PlatformSettings settings) {
        this.db = db;
        this.devices = devices;
        this.alarms = alarms;
        this.events = events;
        if (!Set.of("false", "0")
                .contains(settings.get("ALARM_SWEEP_ENABLED", "true").toLowerCase(Locale.ROOT)))
            timer.scheduleWithFixedDelay(this::safely, 30, 30, TimeUnit.SECONDS);
    }

    private void safely() {
        try {
            sweep();
        } catch (RuntimeException error) {
            LOG.warn("Alarm sweep unavailable; check migrations and database connectivity");
        }
    }

    public long sweep() {
        long cursor = 0, count = 0;
        while (!Thread.currentThread().isInterrupted()) {
            long after = cursor;
            List<Long> batch =
                    db.transaction(
                            () -> {
                                List<Long> ids = new ArrayList<>();
                                for (Map<String, Object> device :
                                        db.rows(
                                                "SELECT * FROM devices WHERE id>? AND enabled=true"
                                                        + " ORDER BY id LIMIT 200 FOR UPDATE",
                                                after)) {
                                    long id = number(device, "id", 0);
                                    devices.ensureStatus(id);
                                    Object previous = devices.status(id).get("online_status");
                                    alarms.evaluate(device);
                                    Map<String, Object> current = devices.status(id);
                                    if (!Objects.equals(previous, current.get("online_status")))
                                        events.device(
                                                "device_status_updated",
                                                map(
                                                        "device",
                                                        DeviceRepository.publicDevice(device),
                                                        "status",
                                                        current),
                                                id);
                                    ids.add(id);
                                }
                                return ids;
                            });
            count += batch.size();
            if (batch.size() < 200) break;
            cursor = batch.getLast();
        }
        return count;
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
