package cn.riskplatform.domain;

import static cn.riskplatform.common.Json.*;

import static org.junit.jupiter.api.Assertions.*;

import cn.riskplatform.common.ApiException;

import org.junit.jupiter.api.Test;

import java.util.List;

class AppCommandsTest {
    @Test
    void excessiveMetreRoutePreservesTheAppBudgetErrorAndComputedDuration() {
        var error =
                assertThrows(
                        ApiException.class,
                        () ->
                                AppCommands.fixed(
                                        map(
                                                "targetM",
                                                20,
                                                "segments",
                                                List.of(map("action", "fwd", "value", 20))),
                                        true));
        assertEquals(409, error.status());
        assertEquals("route_exceeds_firmware_budget", error.code());
        assertTrue(error.getMessage().contains("240.4"));
    }

    @Test
    void redundantMetreTotalDoesNotAddAnExtraMotionSegment() {
        assertEquals(
                List.of(map("action", "forward", "value", 500L)),
                AppCommands.fixed(
                        map("targetM", 5, "segments", List.of(map("action", "fwd", "value", 5))),
                        true));
    }
}
