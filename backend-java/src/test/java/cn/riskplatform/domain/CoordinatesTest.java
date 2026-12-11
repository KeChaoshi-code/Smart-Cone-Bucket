package cn.riskplatform.domain;

import static org.junit.jupiter.api.Assertions.*;

import org.junit.jupiter.api.Test;

class CoordinatesTest {
    @Test
    void restoresMainlandCoordinatesWithoutSwappingAxes() {
        var source = new Coordinates.Point(104.0668, 30.5728);
        var display = Coordinates.toGcj02(source.longitude(), source.latitude());
        assertNotEquals(source.longitude(), display.longitude());
        var restored = Coordinates.toWgs84(display.longitude(), display.latitude());
        assertEquals(source.longitude(), restored.longitude(), 1e-8);
        assertEquals(source.latitude(), restored.latitude(), 1e-8);
    }

    @Test
    void leavesInternationalCoordinatesUntouched() {
        assertEquals(
                new Coordinates.Point(-0.1276, 51.5072), Coordinates.toWgs84(-0.1276, 51.5072));
    }
}
