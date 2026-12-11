package cn.riskplatform.config;

import static org.junit.jupiter.api.Assertions.*;

import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

import java.nio.file.Path;
import java.util.Map;

class PlatformSettingsTest {
    @TempDir Path directory;

    @Test
    void preservesUrlCredentialsAndSslOptionsWithoutLoggingSecrets() {
        var database =
                new PlatformSettings(
                                directory,
                                Map.of(
                                        "DATABASE_URL",
                                        "postgresql+psycopg://user+name:p+a%3Ass@localhost:5433/risk?sslmode=verify-full&application_name=risk+test&options=-c%20statement_timeout%3D5000"))
                        .database();
        assertEquals("user+name", database.user());
        assertEquals("p+a:ss", database.password());
        assertEquals(
                "jdbc:postgresql://localhost:5433/risk?sslmode=verify-full&ApplicationName=risk+test&options=-c+statement_timeout%3D5000",
                database.url());
        assertEquals("DatabaseConnection[redacted]", database.toString());
    }

    @Test
    void refusesJdbcCredentialOverridesAndUnknownConnectionPlugins() {
        for (String query :
                new String[] {
                    "user=other",
                    "password=other",
                    "socketFactory=arbitrary",
                    "sslmode=require&sslmode=disable"
                }) {
            var settings =
                    new PlatformSettings(
                            directory,
                            Map.of(
                                    "DATABASE_URL",
                                    "postgresql://test:private@localhost/test?" + query));
            var error = assertThrows(IllegalStateException.class, settings::database);
            assertFalse(error.getMessage().contains("private"));
        }
    }
}
