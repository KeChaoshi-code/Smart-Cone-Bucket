package cn.riskplatform.security;

import cn.riskplatform.common.ApiException;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.time.Clock;
import java.util.HexFormat;

public final class SetupProof {
    public record Issued(String nonce, String cookie) {}

    private final byte[] key;
    private final Clock clock;

    public SetupProof(Clock clock) {
        this.clock = clock;
        key = LegacyCryptography.randomToken(32).getBytes(StandardCharsets.US_ASCII);
    }

    public Issued issue() {
        String nonce = LegacyCryptography.randomToken(32),
                value = clock.instant().getEpochSecond() + "." + nonce;
        return new Issued(
                nonce,
                value
                        + "."
                        + HexFormat.of()
                                .formatHex(
                                        LegacyCryptography.hmac(
                                                key, value.getBytes(StandardCharsets.US_ASCII))));
    }

    public void verify(String cookie, String nonce) {
        try {
            if (cookie == null || nonce == null || cookie.length() > 256 || nonce.length() > 64)
                throw new IllegalArgumentException();
            String[] pieces = cookie.split("\\.", -1);
            if (pieces.length != 3 || pieces[1].isEmpty()) throw new IllegalArgumentException();
            long age = clock.instant().getEpochSecond() - Long.parseLong(pieces[0]);
            if (age < 0 || age > 600) throw new IllegalArgumentException();
            byte[] expected =
                    LegacyCryptography.hmac(
                            key, (pieces[0] + "." + pieces[1]).getBytes(StandardCharsets.US_ASCII));
            if (!MessageDigest.isEqual(expected, HexFormat.of().parseHex(pieces[2]))
                    || !MessageDigest.isEqual(
                            pieces[1].getBytes(StandardCharsets.US_ASCII),
                            nonce.getBytes(StandardCharsets.US_ASCII)))
                throw new IllegalArgumentException();
        } catch (RuntimeException ignored) {
            throw new ApiException(403, "SETUP_PROOF_REQUIRED", "首次配置验证已失效，请刷新页面后重试");
        }
    }
}
