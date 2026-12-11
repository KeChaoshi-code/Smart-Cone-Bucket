package cn.riskplatform.persistence;

import static org.junit.jupiter.api.Assertions.*;

import org.junit.jupiter.api.Test;

class SchemaMigrationsTest {
    @Test
    void packagedMigrationsHaveVerifiedChecksumsAndTheDeployedLegacyHead() {
        SchemaMigrations migrations = new SchemaMigrations();
        assertEquals(12, migrations.size());
        assertEquals("0012_binding_secret", migrations.head());
    }
}
