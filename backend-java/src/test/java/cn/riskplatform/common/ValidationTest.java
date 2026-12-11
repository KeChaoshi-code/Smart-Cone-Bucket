package cn.riskplatform.common;

import static cn.riskplatform.common.Json.*;

import static org.junit.jupiter.api.Assertions.*;

import org.junit.jupiter.api.Test;

import java.time.Instant;

class ValidationTest {
    @Test
    void preservesStrictNumberBooleanAndIdentityBoundaries() {
        assertThrows(
                ApiException.class,
                () -> Validation.integer(map("revision", true), "revision", 1, 100));
        assertThrows(
                ApiException.class,
                () -> Validation.integer(map("revision", "1"), "revision", 1, 100));
        assertThrows(
                ApiException.class,
                () -> Validation.number(map("longitude", Double.NaN), "longitude", -180, 180));
        assertThrows(
                ApiException.class,
                () ->
                        Validation.identity(
                                map("device_code", "CONE-M-001", "deviceId", "CONE-M-002"), null));
        assertEquals("CONE-M-001", Validation.identity(map("deviceId", "CONE-M-001"), null));
    }

    @Test
    void rejectsDuplicateJsonMembersAndNaiveTimestamps() {
        assertThrows(
                ApiException.class,
                () -> object("{\"action\":\"arm\",\"action\":\"stop\"}".getBytes()));
        assertThrows(ApiException.class, () -> instant("2026-12-10T12:00:00"));
        assertEquals(instant("2026-12-10T12:00:00Z"), instant("2026-12-10T20:00:00+08:00"));
    }

    @Test
    void matchesPythonMicrosecondsBeforeFingerprintingAndDatabaseRounding() {
        Instant expected = Instant.parse("2026-12-10T12:00:00.123456Z");
        assertEquals(expected, instant("2026-12-10T12:00:00.123456789Z"));
        assertEquals(expected, instant("2026-12-10T20:00:00.123456999+08:00"));
        assertEquals(expected, instant(Instant.parse("2026-12-10T12:00:00.123456100Z")));
        assertEquals(
                Instant.parse("1969-12-31T23:59:59.999999Z"),
                instant("1969-12-31T23:59:59.999999999Z"));
        assertEquals(
                "2026-12-10T12:00:00.999999+00:00",
                pythonTime(instant("2026-12-10T12:00:00.999999999Z")));
    }
}
