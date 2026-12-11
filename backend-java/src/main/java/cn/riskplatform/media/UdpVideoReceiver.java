package cn.riskplatform.media;

import static cn.riskplatform.common.Json.*;

import cn.riskplatform.security.LegacyCryptography;

import java.nio.*;
import java.nio.charset.StandardCharsets;
import java.util.*;
import java.util.function.LongSupplier;
import java.util.zip.CRC32;

/** SCU1 ingress. Only a committed HTTP exchange can grant the boot/video lease. */
public final class UdpVideoReceiver {
    public static final int HEADER_BYTES = 72, CHUNK_BYTES = 1000, MAX_FRAME_BYTES = 12288;
    private static final List<String> COUNTERS =
            List.of("packets", "frames", "dropped_frames", "invalid_packets", "stale_packets");

    private static final class Pending {
        long seq, crc, first, deadline;
        int total, count, received;
        byte[][] chunks;
    }

    private static final class Session {
        long deviceId, expires, httpAt, closedSequence;
        String boot, generation;
        boolean enabled;
        Pending pending;
        final Map<String, Long> counters = new LinkedHashMap<>();

        Session() {
            COUNTERS.forEach(key -> counters.put(key, 0L));
        }
    }

    private final FrameStore frames;
    private final LongSupplier nanos;
    private final LinkedHashMap<String, Session> sessions = new LinkedHashMap<>();
    private final Map<String, Long> counters = new LinkedHashMap<>();
    public volatile boolean running;
    public volatile String host = "0.0.0.0", error = "";
    public volatile int port = 8083;

    public UdpVideoReceiver(FrameStore frames) {
        this(frames, System::nanoTime);
    }

    public UdpVideoReceiver(FrameStore frames, LongSupplier nanos) {
        this.frames = frames;
        this.nanos = nanos;
        COUNTERS.forEach(key -> counters.put(key, 0L));
    }

    private void count(Session session, String key) {
        counters.put(key, counters.get(key) + 1);
        if (session != null) session.counters.put(key, session.counters.get(key) + 1);
    }

    private void drop(Session session) {
        if (session.pending == null) return;
        session.closedSequence = Math.max(session.closedSequence, session.pending.seq);
        session.pending = null;
        count(session, "dropped_frames");
    }

    public synchronized void sync(
            String code,
            long deviceId,
            String boot,
            boolean enabled,
            double remainingSeconds,
            long httpAt) {
        long now = nanos.getAsLong();
        Session session = sessions.get(code);
        if (session != null && httpAt < session.httpAt) return;
        if (session != null
                && (!Objects.equals(session.boot, boot) || session.deviceId != deviceId)) {
            drop(session);
            sessions.remove(code);
            session = null;
        }
        if (session == null) {
            if (sessions.size() >= 128) {
                String inactive =
                        sessions.entrySet().stream()
                                .filter(
                                        entry ->
                                                entry.getValue().expires <= now
                                                        || !entry.getValue().enabled)
                                .map(Map.Entry::getKey)
                                .findFirst()
                                .orElse(null);
                if (inactive == null) return;
                sessions.remove(inactive);
            }
            session = new Session();
            session.deviceId = deviceId;
            session.boot = boot;
            sessions.put(code, session);
        }
        String generation = frames.generation(deviceId);
        if (!Objects.equals(session.generation, generation) || !enabled) drop(session);
        session.enabled = enabled;
        session.httpAt = httpAt;
        session.generation = generation;
        session.expires = now + (long) (Math.max(0, Math.min(8, remainingSeconds)) * 1e9);
    }

    public synchronized void expire() {
        long now = nanos.getAsLong();
        for (Iterator<Session> iterator = sessions.values().iterator(); iterator.hasNext(); ) {
            Session session = iterator.next();
            if (session.pending != null
                    && (now > session.pending.deadline
                            || now >= session.expires
                            || !session.enabled
                            || !frames.generation(session.deviceId).equals(session.generation)))
                drop(session);
            if (now - session.expires > 60_000_000_000L) iterator.remove();
        }
    }

    public synchronized Map<String, Object> info(String code) {
        Session session = sessions.get(code);
        return map(
                "udp",
                session == null
                        ? new LinkedHashMap<>(
                                COUNTERS.stream()
                                        .collect(
                                                java.util.stream.Collectors.toMap(
                                                        key -> key, key -> 0L)))
                        : new LinkedHashMap<>(session.counters),
                "total",
                new LinkedHashMap<>(counters),
                "receiver",
                map("running", running, "host", host, "port", port, "error", error));
    }

    public synchronized Map<String, Object> receive(byte[] packet) {
        count(null, "packets");
        if (packet.length < HEADER_BYTES || packet.length > HEADER_BYTES + CHUNK_BYTES) {
            count(null, "invalid_packets");
            return null;
        }
        ByteBuffer header = ByteBuffer.wrap(packet).order(ByteOrder.BIG_ENDIAN);
        int magic = header.getInt(),
                kind = Byte.toUnsignedInt(header.get()),
                flags = Byte.toUnsignedInt(header.get()),
                headerBytes = Short.toUnsignedInt(header.getShort());
        byte[] rawCode = new byte[24], rawBoot = new byte[16];
        header.get(rawCode);
        header.get(rawBoot);
        long seq = Integer.toUnsignedLong(header.getInt()),
                totalLong = Integer.toUnsignedLong(header.getInt()),
                crc = Integer.toUnsignedLong(header.getInt()),
                age = Integer.toUnsignedLong(header.getInt());
        int index = Short.toUnsignedInt(header.getShort()),
                count = Short.toUnsignedInt(header.getShort()),
                size = Short.toUnsignedInt(header.getShort()),
                reserved = Short.toUnsignedInt(header.getShort());
        int end = 0;
        while (end < rawCode.length && rawCode[end] != 0) end++;
        boolean codeValid = end > 0 && end < rawCode.length;
        for (int i = 0; i < end; i++) codeValid &= rawCode[i] > 0;
        for (int i = end; i < rawCode.length; i++) codeValid &= rawCode[i] == 0;
        String code = new String(rawCode, 0, end, StandardCharsets.US_ASCII),
                boot = new String(rawBoot, StandardCharsets.US_ASCII);
        Session session = sessions.get(code);
        if (session != null) session.counters.put("packets", session.counters.get("packets") + 1);
        if (magic != 0x53435531
                || kind != 1
                || flags != 0
                || headerBytes != HEADER_BYTES
                || reserved != 0
                || !codeValid
                || !boot.matches("[0-9a-f]{16}")
                || seq == 0
                || totalLong < 4
                || totalLong > MAX_FRAME_BYTES
                || age > 2000
                || count != (totalLong + CHUNK_BYTES - 1) / CHUNK_BYTES
                || index >= count
                || size != Math.min(CHUNK_BYTES, totalLong - (long) index * CHUNK_BYTES)
                || packet.length != HEADER_BYTES + size) {
            count(session, "invalid_packets");
            return null;
        }
        long now = nanos.getAsLong();
        if (session == null
                || !boot.equals(session.boot)
                || !session.enabled
                || now >= session.expires
                || !frames.generation(session.deviceId).equals(session.generation)) {
            count(session, "stale_packets");
            if (session != null
                    && (!session.enabled
                            || now >= session.expires
                            || !frames.generation(session.deviceId).equals(session.generation)))
                drop(session);
            return null;
        }
        Pending pending = session.pending;
        if (pending != null && now > pending.deadline) {
            drop(session);
            pending = null;
        }
        if (seq <= session.closedSequence || pending != null && seq < pending.seq) {
            count(session, "stale_packets");
            return null;
        }
        if (pending != null && seq > pending.seq) {
            drop(session);
            pending = null;
        }
        if (pending == null) {
            pending = new Pending();
            pending.seq = seq;
            pending.total = (int) totalLong;
            pending.crc = crc;
            pending.count = count;
            pending.chunks = new byte[count][];
            pending.first = now;
            pending.deadline = now + (2000 - age) * 1_000_000;
            session.pending = pending;
        }
        if (pending.total != totalLong || pending.crc != crc || pending.count != count) {
            count(session, "invalid_packets");
            drop(session);
            return null;
        }
        pending.deadline = Math.min(pending.deadline, now + (2000 - age) * 1_000_000);
        byte[] payload = Arrays.copyOfRange(packet, HEADER_BYTES, packet.length);
        if (pending.chunks[index] != null && !Arrays.equals(pending.chunks[index], payload)) {
            count(session, "invalid_packets");
            drop(session);
            return null;
        }
        if (pending.chunks[index] == null) pending.received++;
        pending.chunks[index] = payload;
        if (pending.received != count) return null;
        byte[] jpeg = new byte[pending.total];
        int offset = 0;
        for (byte[] chunk : pending.chunks) {
            System.arraycopy(chunk, 0, jpeg, offset, chunk.length);
            offset += chunk.length;
        }
        CRC32 checksum = new CRC32();
        checksum.update(jpeg);
        if (offset != pending.total
                || checksum.getValue() != crc
                || (jpeg[0] & 255) != 255
                || (jpeg[1] & 255) != 216
                || (jpeg[jpeg.length - 2] & 255) != 255
                || (jpeg[jpeg.length - 1] & 255) != 217) {
            count(session, "invalid_packets");
            drop(session);
            return null;
        }
        now = nanos.getAsLong();
        if (now > pending.deadline) {
            drop(session);
            return null;
        }
        int estimatedAge = (int) Math.max(0, Math.round(2000 - (pending.deadline - now) / 1e6));
        Map<String, Object> metadata =
                map(
                        "transport",
                        "udp",
                        "boot_id",
                        boot,
                        "frame_seq",
                        seq,
                        "source_age_ms",
                        estimatedAge,
                        "assembly_ms",
                        Math.max(0, Math.round((now - pending.first) / 1e6)));
        if (!frames.publish(
                session.deviceId,
                "udp-" + boot + "-" + seq,
                jpeg,
                LegacyCryptography.sha256(jpeg),
                metadata,
                estimatedAge,
                session.generation)) {
            drop(session);
            count(session, "stale_packets");
            return null;
        }
        session.closedSequence = seq;
        session.pending = null;
        count(session, "frames");
        return map(
                "device_code",
                code,
                "device_type",
                "master_cone",
                "bytes",
                totalLong,
                "metadata",
                metadata,
                "udp",
                new LinkedHashMap<>(session.counters));
    }
}
