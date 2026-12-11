package cn.riskplatform.security;

import cn.riskplatform.common.ApiException;
import cn.riskplatform.common.Json;

import org.bouncycastle.crypto.generators.SCrypt;

import java.nio.ByteBuffer;
import java.nio.charset.StandardCharsets;
import java.security.*;
import java.time.*;
import java.util.*;

import javax.crypto.Cipher;
import javax.crypto.Mac;
import javax.crypto.spec.IvParameterSpec;
import javax.crypto.spec.SecretKeySpec;

/** Wire-compatible scrypt, HS256 JWT and Fernet; existing credentials are retained. */
public final class LegacyCryptography {
    private static final SecureRandom RANDOM = new SecureRandom();
    private static final Base64.Encoder URL = Base64.getUrlEncoder();
    private static final Base64.Encoder TOKEN = Base64.getUrlEncoder().withoutPadding();
    private static final Base64.Decoder DECODER = Base64.getUrlDecoder();
    private static final String ISSUER = "risk-incident-platform", AUDIENCE = "risk-platform:web";
    private final byte[] jwtKey, bindingKey;
    private final Clock clock;

    public LegacyCryptography(String signingKey, String encryptionSource, Clock clock) {
        jwtKey = signingKey.getBytes(StandardCharsets.UTF_8);
        if (jwtKey.length < 32 || encryptionSource.getBytes(StandardCharsets.UTF_8).length < 32)
            throw new IllegalArgumentException("Authentication key configuration is incomplete");
        bindingKey =
                sha256Bytes(
                        ("risk-platform:binding-code:v1\0" + encryptionSource)
                                .getBytes(StandardCharsets.UTF_8));
        this.clock = clock;
    }

    public static String identifier() {
        return UUID.randomUUID().toString().replace("-", "");
    }

    public static String randomToken(int bytes) {
        byte[] buffer = new byte[bytes];
        RANDOM.nextBytes(buffer);
        return TOKEN.encodeToString(buffer);
    }

    public static String passwordHash(String password) {
        if (password == null || password.isEmpty() || password.length() > 1024)
            throw ApiException.invalid("密码长度无效");
        byte[] salt = new byte[16];
        RANDOM.nextBytes(salt);
        byte[] digest =
                SCrypt.generate(password.getBytes(StandardCharsets.UTF_8), salt, 32768, 8, 3, 32);
        return "scrypt$32768$8$3$" + URL.encodeToString(salt) + "$" + URL.encodeToString(digest);
    }

    public static boolean verifyPassword(String password, String encoded) {
        if (password == null || password.isEmpty() || password.length() > 1024 || encoded == null)
            return false;
        try {
            String[] parts = encoded.split("\\$", -1);
            if (parts.length != 6
                    || !Arrays.equals(
                            Arrays.copyOf(parts, 4), new String[] {"scrypt", "32768", "8", "3"}))
                return false;
            byte[] salt = DECODER.decode(parts[4]), expected = DECODER.decode(parts[5]);
            if (salt.length != 16 || expected.length != 32) return false;
            return MessageDigest.isEqual(
                    expected,
                    SCrypt.generate(
                            password.getBytes(StandardCharsets.UTF_8), salt, 32768, 8, 3, 32));
        } catch (IllegalArgumentException ignored) {
            return false;
        }
    }

    public String accessToken(long userId, String client, String session) {
        if (userId <= 0 || !Set.of("web", "app").contains(client))
            throw new IllegalArgumentException("Invalid token principal");
        long now = clock.instant().getEpochSecond();
        Map<String, Object> claims =
                Json.map(
                        "sub",
                        "" + userId,
                        "iss",
                        ISSUER,
                        "aud",
                        AUDIENCE,
                        "iat",
                        now,
                        "exp",
                        now + 3600,
                        "token_type",
                        "web_access",
                        "client_type",
                        client,
                        "jti",
                        identifier());
        if (session != null) claims.put("app_session", session);
        return signClaims(claims);
    }

    public String signClaims(Map<String, Object> claims) {
        String body =
                TOKEN.encodeToString(Json.bytes(Json.map("alg", "HS256", "typ", "JWT")))
                        + "."
                        + TOKEN.encodeToString(Json.bytes(claims));
        return body
                + "."
                + TOKEN.encodeToString(hmac(jwtKey, body.getBytes(StandardCharsets.US_ASCII)));
    }

    public String videoToken(long userId, long deviceId) {
        return signClaims(
                Json.map(
                        "sub",
                        "" + userId,
                        "device",
                        deviceId,
                        "iss",
                        ISSUER,
                        "aud",
                        "risk-platform:video",
                        "purpose",
                        "gateway_video",
                        "exp",
                        clock.instant().plusSeconds(3600).getEpochSecond()));
    }

    public Map<String, Object> videoClaims(String token) {
        try {
            if (token == null || token.length() > 8192) throw new IllegalArgumentException();
            String[] parts = token.split("\\.", -1);
            if (parts.length != 3) throw new IllegalArgumentException();
            Map<String, Object> header = Json.object(DECODER.decode(parts[0]));
            if (!"HS256".equals(header.get("alg"))
                    || header.containsKey("crit")
                    || !MessageDigest.isEqual(
                            DECODER.decode(parts[2]),
                            hmac(
                                    jwtKey,
                                    (parts[0] + "." + parts[1])
                                            .getBytes(StandardCharsets.US_ASCII))))
                throw new IllegalArgumentException();
            Map<String, Object> value = Json.object(DECODER.decode(parts[1]));
            if (!ISSUER.equals(value.get("iss"))
                    || !"risk-platform:video".equals(value.get("aud"))
                    || !"gateway_video".equals(value.get("purpose"))
                    || !(value.get("device") instanceof Number)
                    || !(value.get("sub") instanceof String sub)
                    || Long.parseLong(sub) <= 0
                    || !(value.get("exp") instanceof Number expiry)
                    || expiry.doubleValue() <= clock.instant().getEpochSecond())
                throw new IllegalArgumentException();
            return value;
        } catch (RuntimeException error) {
            throw new ApiException(401, "invalid_video_session", "视频凭证无效或已过期");
        }
    }

    public Map<String, Object> claims(String token) {
        try {
            if (token == null || token.length() > 8192) throw new IllegalArgumentException();
            String[] parts = token.split("\\.", -1);
            if (parts.length != 3) throw new IllegalArgumentException();
            Map<String, Object> header = Json.object(DECODER.decode(parts[0]));
            if (!"HS256".equals(header.get("alg")) || header.containsKey("crit"))
                throw new IllegalArgumentException();
            if (!MessageDigest.isEqual(
                    DECODER.decode(parts[2]),
                    hmac(jwtKey, (parts[0] + "." + parts[1]).getBytes(StandardCharsets.US_ASCII))))
                throw new IllegalArgumentException();
            Map<String, Object> claims = Json.object(DECODER.decode(parts[1]));
            for (String key : List.of("sub", "iss", "aud", "exp", "iat", "jti", "token_type"))
                if (claims.get(key) == null) throw new IllegalArgumentException();
            Object audience = claims.get("aud");
            if (!ISSUER.equals(claims.get("iss"))
                    || !(AUDIENCE.equals(audience)
                            || audience instanceof List<?> list && list.contains(AUDIENCE)))
                throw new IllegalArgumentException();
            if (!(claims.get("sub") instanceof String sub)
                    || !sub.matches("[0-9]+")
                    || Long.parseLong(sub) <= 0) throw new IllegalArgumentException();
            if (!(claims.get("jti") instanceof String)
                    || !"web_access".equals(claims.get("token_type")))
                throw new IllegalArgumentException();
            if (!(claims.get("exp") instanceof Number exp)
                    || !Double.isFinite(exp.doubleValue())
                    || exp.doubleValue() <= clock.instant().getEpochSecond())
                throw new IllegalArgumentException();
            if (!(claims.get("iat") instanceof Number iat)
                    || !Double.isFinite(iat.doubleValue())
                    || iat.doubleValue() > clock.instant().getEpochSecond())
                throw new IllegalArgumentException();
            if (claims.containsKey("nbf")
                    && (!(claims.get("nbf") instanceof Number nbf)
                            || nbf.doubleValue() > clock.instant().getEpochSecond()))
                throw new IllegalArgumentException();
            if (!Set.of("web", "app").contains(claims.getOrDefault("client_type", "web")))
                throw new IllegalArgumentException();
            return claims;
        } catch (RuntimeException ignored) {
            throw new ApiException(401, "INVALID_TOKEN", "登录凭证无效或已过期");
        }
    }

    public String encryptBinding(String deviceCode, String code) {
        byte[] plaintext = Json.bytes(Json.map("device_code", deviceCode, "code", code));
        byte[] iv = new byte[16];
        RANDOM.nextBytes(iv);
        try {
            Cipher aes = Cipher.getInstance("AES/CBC/PKCS5Padding");
            aes.init(
                    Cipher.ENCRYPT_MODE,
                    new SecretKeySpec(Arrays.copyOfRange(bindingKey, 16, 32), "AES"),
                    new IvParameterSpec(iv));
            byte[] ciphertext = aes.doFinal(plaintext);
            byte[] payload =
                    ByteBuffer.allocate(25 + ciphertext.length)
                            .put((byte) 0x80)
                            .putLong(clock.instant().getEpochSecond())
                            .put(iv)
                            .put(ciphertext)
                            .array();
            return URL.encodeToString(
                    ByteBuffer.allocate(payload.length + 32)
                            .put(payload)
                            .put(hmac(Arrays.copyOf(bindingKey, 16), payload))
                            .array());
        } catch (GeneralSecurityException ignored) {
            throw new IllegalStateException("Binding encryption failed");
        }
    }

    public String decryptBinding(String deviceCode, String encoded) {
        if (encoded == null || encoded.length() > 4096) return null;
        try {
            byte[] token = DECODER.decode(encoded);
            if (token.length < 73 || token[0] != (byte) 0x80) return null;
            byte[] payload = Arrays.copyOf(token, token.length - 32);
            if (!MessageDigest.isEqual(
                    Arrays.copyOfRange(token, token.length - 32, token.length),
                    hmac(Arrays.copyOf(bindingKey, 16), payload))) return null;
            Cipher aes = Cipher.getInstance("AES/CBC/PKCS5Padding");
            aes.init(
                    Cipher.DECRYPT_MODE,
                    new SecretKeySpec(Arrays.copyOfRange(bindingKey, 16, 32), "AES"),
                    new IvParameterSpec(Arrays.copyOfRange(payload, 9, 25)));
            Map<String, Object> value =
                    Json.object(aes.doFinal(Arrays.copyOfRange(payload, 25, payload.length)));
            return deviceCode.equals(value.get("device_code"))
                            && value.get("code") instanceof String code
                    ? code
                    : null;
        } catch (GeneralSecurityException | RuntimeException ignored) {
            return null;
        }
    }

    public static String sha256(String value) {
        return HexFormat.of().formatHex(sha256Bytes(value.getBytes(StandardCharsets.UTF_8)));
    }

    public static String sha256(byte[] value) {
        return HexFormat.of().formatHex(sha256Bytes(value));
    }

    private static byte[] sha256Bytes(byte[] value) {
        try {
            return MessageDigest.getInstance("SHA-256").digest(value);
        } catch (NoSuchAlgorithmException ignored) {
            throw new IllegalStateException("SHA-256 unavailable");
        }
    }

    public static byte[] hmac(byte[] key, byte[] value) {
        try {
            Mac mac = Mac.getInstance("HmacSHA256");
            mac.init(new SecretKeySpec(key, "HmacSHA256"));
            return mac.doFinal(value);
        } catch (GeneralSecurityException ignored) {
            throw new IllegalStateException("HMAC unavailable");
        }
    }
}
