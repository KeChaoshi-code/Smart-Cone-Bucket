package cn.riskplatform.common;

import static org.junit.jupiter.api.Assertions.*;

import org.junit.jupiter.api.Test;

import java.nio.charset.StandardCharsets;

class PythonJsonTest {
    @Test
    void matchesPythonGoldenFingerprintsIncludingUnicodeAndFiniteFloatSpelling() throws Exception {
        try (var source = getClass().getResourceAsStream("/contracts/json.json")) {
            for (var vector :
                    Json.objects(
                            Json.parse(
                                    new String(source.readAllBytes(), StandardCharsets.UTF_8)))) {
                assertEquals(vector.get("canonical"), Json.canonical(vector.get("value")));
                assertEquals(vector.get("compact"), Json.compactAscii(vector.get("value")));
            }
        }
    }
}
