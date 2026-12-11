package cn.riskplatform.api;

import static org.junit.jupiter.api.Assertions.*;

import cn.riskplatform.common.*;
import cn.riskplatform.config.PlatformSettings;

import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import org.springframework.mock.env.MockEnvironment;

import java.nio.file.Path;
import java.util.Map;

class ApiDocumentationTest {
    @TempDir Path directory;

    @Test
    void managementAndBusinessPublishSeparateContracts() {
        PlatformSettings settings =
                new PlatformSettings(directory, Map.of("API_DOCS_ENABLED", "true"));
        for (String entry : new String[] {"management", "business"}) {
            MockEnvironment environment = new MockEnvironment();
            environment.setActiveProfiles(entry);
            Map<String, Object> schema =
                    Json.object(new ApiDocumentation(settings, environment).schema().getBody());
            assertTrue(Json.object(schema.get("paths")).containsKey("/api/v1/auth/login"));
            assertEquals(
                    entry.equals("management"),
                    Json.object(schema.get("paths")).containsKey("/api/v1/users"));
            Map<String, Object> paths = Json.object(schema.get("paths"));
            Map<String, Object> readiness =
                    Json.object(Json.object(paths.get("/ready")).get("get"));
            assertEquals(
                    java.util.Set.of("200", "503"),
                    Json.object(readiness.get("responses")).keySet());
            try (var input =
                    getClass().getResourceAsStream("/api-docs/openapi-" + entry + ".json")) {
                Map<String, Object> legacy = Json.object(input.readAllBytes());
                paths.remove("/ready");
                assertEquals(
                        legacy,
                        schema,
                        "Readiness must not rewrite existing schemas or operations");
            } catch (java.io.IOException error) {
                throw new AssertionError(error);
            }
        }
    }

    @Test
    void disabledDocumentationDoesNotExposeSchemasOrInteractivePages() {
        ApiDocumentation api =
                new ApiDocumentation(
                        new PlatformSettings(directory, Map.of("API_DOCS_ENABLED", "false")),
                        new MockEnvironment());
        for (Runnable request : new Runnable[] {api::schema, api::swagger, api::redoc, api::oauth})
            assertEquals(404, assertThrows(ApiException.class, request::run).status());
    }
}
