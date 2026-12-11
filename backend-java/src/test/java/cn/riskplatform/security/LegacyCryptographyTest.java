package cn.riskplatform.security;

import static org.junit.jupiter.api.Assertions.*;

import cn.riskplatform.common.ApiException;
import cn.riskplatform.common.Json;

import org.junit.jupiter.api.Test;

import java.time.*;
import java.util.*;

class LegacyCryptographyTest {
    static final String KEY = "java-compatibility-vector-key-0123456789";
    static final Clock CLOCK = Clock.fixed(Instant.parse("2026-12-10T12:00:00Z"), ZoneOffset.UTC);
    final LegacyCryptography crypto = new LegacyCryptography(KEY, KEY, CLOCK);

    @Test
    void acceptsCredentialsAndEncryptedBindingsGeneratedByTheOriginalPythonBackend()
            throws Exception {
        try (var stream = getClass().getResourceAsStream("/contracts/crypto.json")) {
            assertNotNull(stream);
            var vector = Json.object(stream.readAllBytes());
            assertTrue(
                    LegacyCryptography.verifyPassword(
                            (String) vector.get("password"), (String) vector.get("password_hash")));
            assertEquals(
                    "123456",
                    crypto.decryptBinding("CONE-M-001", (String) vector.get("binding_ciphertext")));
            assertEquals(
                    "session-123", crypto.claims((String) vector.get("token")).get("app_session"));
        }
    }

    @Test
    void passwordsKeepTheExistingFormatAndRejectUnboundedParameters() {
        String password = "联调兼容-Pass123";
        String hash = LegacyCryptography.passwordHash(password);
        assertTrue(hash.startsWith("scrypt$32768$8$3$"));
        assertTrue(LegacyCryptography.verifyPassword(password, hash));
        assertFalse(LegacyCryptography.verifyPassword("incorrect", hash));
        assertFalse(
                LegacyCryptography.verifyPassword(password, hash.replace("32768", "1073741824")));
    }

    @Test
    void jwtPreservesClaimsAndRejectsTamperingExpiryAndWrongAudience() {
        String token = crypto.accessToken(9302, "app", "session-123");
        Map<String, Object> claims = crypto.claims(token);
        assertEquals("9302", claims.get("sub"));
        assertEquals("session-123", claims.get("app_session"));
        assertThrows(
                ApiException.class,
                () ->
                        crypto.claims(
                                token.substring(0, token.lastIndexOf('.') + 1) + "a".repeat(43)));
        claims.put("exp", CLOCK.instant().getEpochSecond());
        assertThrows(ApiException.class, () -> crypto.claims(crypto.signClaims(claims)));
        claims.put("exp", CLOCK.instant().plusSeconds(60).getEpochSecond());
        claims.put("aud", "another-project");
        assertThrows(ApiException.class, () -> crypto.claims(crypto.signClaims(claims)));
    }

    @Test
    void bindingCipherAuthenticatesBothTheCiphertextAndDeviceIdentity() {
        String encrypted = crypto.encryptBinding("CONE-M-001", "123456");
        assertEquals("123456", crypto.decryptBinding("CONE-M-001", encrypted));
        assertNull(crypto.decryptBinding("CONE-M-002", encrypted));
        byte[] bytes = Base64.getUrlDecoder().decode(encrypted);
        bytes[30] ^= 1;
        assertNull(
                crypto.decryptBinding("CONE-M-001", Base64.getUrlEncoder().encodeToString(bytes)));
    }

    @Test
    void canonicalTimePreservesPythonMicrosecondsForExistingRetryLedgers() {
        assertEquals("2026-12-10T12:00:00+00:00", Json.pythonTime(CLOCK.instant()));
        assertEquals(
                "2026-12-10T12:00:00.123000+00:00",
                Json.pythonTime(CLOCK.instant().plusMillis(123)));
        assertEquals("{\"a\":1,\"b\":true}", Json.canonical(Json.map("b", true, "a", 1)));
    }
}
