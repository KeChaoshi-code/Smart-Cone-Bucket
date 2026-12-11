package cn.riskplatform.media;

import static org.junit.jupiter.api.Assertions.*;

import cn.riskplatform.common.Json;

import org.junit.jupiter.api.Test;

import java.time.*;
import java.util.*;
import java.util.concurrent.atomic.AtomicLong;

class UdpVideoReceiverTest {
    private Map<String, Object> vector() throws Exception {
        try (var source = getClass().getResourceAsStream("/contracts/udp.json")) {
            return Json.object(source.readAllBytes());
        }
    }

    @Test
    void acceptsPythonBinaryPacketsOutOfOrderWithUnsignedSequenceAndCrc() throws Exception {
        Map<String, Object> vector = vector();
        FrameStore frames = new FrameStore(Clock.systemUTC());
        AtomicLong now = new AtomicLong(1_000_000_000L);
        UdpVideoReceiver receiver = new UdpVideoReceiver(frames, now::get);
        String code = (String) vector.get("code"), boot = (String) vector.get("boot");
        receiver.sync(code, 42, boot, true, 8, 100);
        List<?> packets = (List<?>) vector.get("packets");
        assertNull(receiver.receive(Base64.getDecoder().decode((String) packets.get(2))));
        assertNull(receiver.receive(Base64.getDecoder().decode((String) packets.getFirst())));
        assertNotNull(receiver.receive(Base64.getDecoder().decode((String) packets.get(1))));
        assertArrayEquals(
                Base64.getDecoder().decode((String) vector.get("jpeg")),
                frames.latest(42, false).jpeg());
        assertEquals(
                Json.number(vector, "sequence", 0),
                Json.number(frames.latest(42, false).metadata(), "frame_seq", 0));
        assertNull(receiver.receive(Base64.getDecoder().decode((String) packets.getFirst())));
        assertEquals(1L, Json.number(Json.object(receiver.info(code).get("udp")), "frames", 0));
    }

    @Test
    void datagramsCannotGrantHeartbeatOrSurviveLeaseExpiryOrOwnershipGenerationChange()
            throws Exception {
        Map<String, Object> vector = vector();
        FrameStore frames = new FrameStore(Clock.systemUTC());
        AtomicLong now = new AtomicLong(1_000_000_000L);
        UdpVideoReceiver receiver = new UdpVideoReceiver(frames, now::get);
        String code = (String) vector.get("code"), boot = (String) vector.get("boot");
        byte[] packet =
                Base64.getDecoder().decode((String) ((List<?>) vector.get("packets")).getFirst());
        assertNull(receiver.receive(packet));
        assertNull(frames.latest(42, false));
        receiver.sync(code, 42, boot, true, .1, 100);
        now.addAndGet(200_000_000);
        assertNull(receiver.receive(packet));
        receiver.sync(code, 42, boot, true, 8, 200);
        frames.clear(42);
        assertNull(receiver.receive(packet));
        assertEquals(
                3L, Json.number(Json.object(receiver.info(code).get("total")), "stale_packets", 0));
    }

    @Test
    void conflictingDuplicateDropsFrameAndCannotBeReassembled() throws Exception {
        Map<String, Object> vector = vector();
        FrameStore frames = new FrameStore(Clock.systemUTC());
        UdpVideoReceiver receiver = new UdpVideoReceiver(frames);
        receiver.sync((String) vector.get("code"), 42, (String) vector.get("boot"), true, 8, 100);
        List<?> packets = (List<?>) vector.get("packets");
        byte[] first = Base64.getDecoder().decode((String) packets.getFirst());
        assertNull(receiver.receive(first));
        first[first.length - 1] ^= 1;
        assertNull(receiver.receive(first));
        for (Object packet : packets)
            assertNull(receiver.receive(Base64.getDecoder().decode((String) packet)));
        assertNull(frames.latest(42, false));
    }
}
