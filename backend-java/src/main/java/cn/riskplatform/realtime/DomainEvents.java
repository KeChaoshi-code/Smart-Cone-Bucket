package cn.riskplatform.realtime;

import cn.riskplatform.common.Json;
import cn.riskplatform.persistence.Database;

import java.time.Clock;
import java.util.*;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.atomic.AtomicLong;
import java.util.function.Consumer;

/** Committed facts only. Observers cannot make a rolled-back mutation visible. */
public final class DomainEvents {
    private static final org.slf4j.Logger LOG =
            org.slf4j.LoggerFactory.getLogger(DomainEvents.class);

    public record Recipient(long userId, long bindingId) {}

    public record Event(
            String type,
            Map<String, Object> data,
            String timestamp,
            long sequence,
            List<Recipient> recipients) {}

    private final Database db;
    private final Clock clock;
    private final AtomicLong sequence = new AtomicLong();
    private final List<Consumer<Event>> observers = new CopyOnWriteArrayList<>();
    private final String streamId = UUID.randomUUID().toString().replace("-", "");

    public DomainEvents(Database db, Clock clock) {
        this.db = db;
        this.clock = clock;
    }

    public String streamId() {
        return streamId;
    }

    public long sequence() {
        return sequence.get();
    }

    public AutoCloseable subscribe(Consumer<Event> observer) {
        observers.add(observer);
        return () -> observers.remove(observer);
    }

    public void enqueue(String type, Map<String, Object> data, List<Recipient> recipients) {
        Map<String, Object> snapshot = Json.copy(data);
        List<Recipient> targets = List.copyOf(recipients);
        db.afterCommit(
                () -> {
                    synchronized (sequence) {
                        Event event =
                                new Event(
                                        type,
                                        snapshot,
                                        clock.instant().toString(),
                                        sequence.incrementAndGet(),
                                        targets);
                        for (Consumer<Event> observer : observers) {
                            try {
                                observer.accept(event);
                            } catch (RuntimeException ignored) {
                                LOG.warn(
                                        "A committed event observer failed; clients must"
                                                + " resynchronize");
                            }
                        }
                    }
                });
    }

    public void device(String type, Map<String, Object> data, long deviceId) {
        List<Recipient> recipients =
                db
                        .rows(
                                "SELECT DISTINCT b.user_id,b.id FROM device_bindings b WHERE"
                                    + " b.binding_status='active' AND (b.device_id=? OR b.device_id"
                                    + " IN (SELECT o.master_device_id FROM cone_operations o JOIN"
                                    + " cone_operation_devices m ON m.operation_id=o.id WHERE"
                                    + " m.device_id=? AND o.operation_status IN"
                                    + " ('created','grouping','ready','active','returning','paused')))",
                                deviceId,
                                deviceId)
                        .stream()
                        .map(
                                row ->
                                        new Recipient(
                                                Json.number(row, "user_id", 0),
                                                Json.number(row, "id", 0)))
                        .toList();
        enqueue(type, data, recipients);
    }

    public void global(String type, Map<String, Object> data) {
        enqueue(type, data, List.of());
    }
}
