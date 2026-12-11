package cn.riskplatform.media;

import static cn.riskplatform.common.Json.*;

import cn.riskplatform.security.LegacyCryptography;

import java.time.*;
import java.util.*;

/** One latest validated JPEG per device; generation fences old upload sessions. */
public final class FrameStore {
    public static final class Frame {
        private final byte[] jpeg;
        private final Map<String, Object> metadata;
        public final String imageId, sha256;
        public final Instant at;
        public final long sequence;
        public final int sourceAgeMs;

        private Frame(
                byte[] jpeg,
                Map<String, Object> metadata,
                String imageId,
                String sha256,
                Instant at,
                long sequence,
                int sourceAgeMs) {
            this.jpeg = jpeg.clone();
            this.metadata = copy(metadata);
            this.imageId = imageId;
            this.sha256 = sha256;
            this.at = at;
            this.sequence = sequence;
            this.sourceAgeMs = sourceAgeMs;
        }

        public byte[] jpeg() {
            return jpeg.clone();
        }

        public Map<String, Object> metadata() {
            return copy(metadata);
        }
    }

    private final Map<Long, Frame> frames = new HashMap<>();
    private final Map<Long, Deque<Instant>> times = new HashMap<>();
    private final Map<Long, String> generations = new HashMap<>();
    private final Clock clock;

    public FrameStore(Clock clock) {
        this.clock = clock;
    }

    public synchronized String generation(long deviceId) {
        return generations.computeIfAbsent(deviceId, id -> LegacyCryptography.identifier());
    }

    public synchronized void clear(long deviceId) {
        frames.remove(deviceId);
        times.remove(deviceId);
        generations.put(deviceId, LegacyCryptography.identifier());
    }

    public synchronized boolean publish(
            long deviceId,
            String imageId,
            byte[] jpeg,
            String digest,
            Map<String, Object> metadata,
            int sourceAgeMs,
            String expectedGeneration) {
        if (expectedGeneration != null && !expectedGeneration.equals(generations.get(deviceId)))
            return false;
        Frame previous = frames.get(deviceId);
        Frame frame =
                new Frame(
                        jpeg,
                        metadata,
                        imageId,
                        digest,
                        clock.instant(),
                        previous == null ? 1 : previous.sequence + 1,
                        sourceAgeMs);
        frames.put(deviceId, frame);
        Deque<Instant> history = times.computeIfAbsent(deviceId, id -> new ArrayDeque<>());
        history.addLast(frame.at);
        while (history.size() > 20) history.removeFirst();
        return true;
    }

    public synchronized Frame latest(long deviceId, boolean fresh) {
        Frame result = frames.get(deviceId);
        if (result != null
                && fresh
                && "udp".equals(result.metadata.get("transport"))
                && Duration.between(result.at, clock.instant()).toMillis() + result.sourceAgeMs
                        > 2000) return null;
        return result;
    }

    public synchronized Map<String, Object> info(
            long deviceId, boolean enabled, String fallbackTransport) {
        Frame frame = frames.get(deviceId);
        Deque<Instant> history = times.get(deviceId);
        String transport =
                frame == null
                        ? fallbackTransport
                        : string(frame.metadata, "transport", fallbackTransport);
        double fps = 0;
        if (enabled
                && history != null
                && history.size() > 1
                && Duration.between(history.getLast(), clock.instant()).toMillis()
                        < (transport.equals("udp") ? 2000 : 10_000)) {
            double span = Duration.between(history.getFirst(), history.getLast()).toNanos() / 1e9;
            if (span > 0) fps = Math.round((history.size() - 1) / span * 1000) / 1000.0;
        }
        return map(
                "enabled",
                enabled,
                "transport",
                transport,
                "frames",
                frame == null ? 0 : frame.sequence,
                "fps",
                fps,
                "frame_age_ms",
                frame == null
                        ? null
                        : Math.max(0, Duration.between(frame.at, clock.instant()).toMillis())
                                + frame.sourceAgeMs);
    }
}
