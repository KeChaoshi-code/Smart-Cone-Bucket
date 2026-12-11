package cn.riskplatform.security;

import static org.junit.jupiter.api.Assertions.*;

import cn.riskplatform.common.ApiException;

import org.junit.jupiter.api.Test;

import java.time.*;

class SetupProofTest {
    @Test
    void csrfProofIsBoundToTheCookieNonceAndProcessSecret() {
        var proof = new SetupProof(Clock.systemUTC());
        var issued = proof.issue();
        assertDoesNotThrow(() -> proof.verify(issued.cookie(), issued.nonce()));
        assertThrows(ApiException.class, () -> proof.verify(issued.cookie(), "another-nonce"));
        assertThrows(
                ApiException.class,
                () -> new SetupProof(Clock.systemUTC()).verify(issued.cookie(), issued.nonce()));
    }
}
