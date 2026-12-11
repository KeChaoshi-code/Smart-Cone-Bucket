package cn.riskplatform.domain;

import static cn.riskplatform.common.Json.*;

import cn.riskplatform.common.*;

import java.time.Instant;
import java.util.Map;

public record PositionSample(
        double longitude,
        double latitude,
        Instant recordedAt,
        Double accuracy,
        Double speed,
        Double heading) {
    public static PositionSample parse(Map<String, Object> body) {
        double longitude = Validation.number(body, "longitude", -180, 180),
                latitude = Validation.number(body, "latitude", -90, 90);
        Double accuracy = optional(body, "position_accuracy", Double.MAX_VALUE),
                speed = optional(body, "speed", Double.MAX_VALUE),
                heading = optional(body, "heading", 360);
        if (heading != null && heading >= 360) throw ApiException.invalid("航向必须小于360度");
        return new PositionSample(
                longitude,
                latitude,
                Validation.time(body, "recorded_at"),
                accuracy,
                speed,
                heading);
    }

    public Map<String, Object> fields() {
        return map(
                "latitude",
                latitude,
                "longitude",
                longitude,
                "recorded_at",
                pythonTime(recordedAt),
                "position_accuracy",
                accuracy,
                "speed",
                speed,
                "heading",
                heading);
    }

    private static Double optional(Map<String, Object> body, String key, double max) {
        return body.get(key) == null ? null : Validation.number(body, key, 0, max);
    }
}
