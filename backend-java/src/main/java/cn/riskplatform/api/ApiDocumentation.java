package cn.riskplatform.api;

import cn.riskplatform.common.ApiException;
import cn.riskplatform.common.Json;
import cn.riskplatform.config.PlatformSettings;

import org.springframework.core.env.Environment;
import org.springframework.core.io.ClassPathResource;
import org.springframework.http.*;
import org.springframework.web.bind.annotation.*;

import java.io.*;
import java.util.*;

/** Publish the preserved API contract on each entry, under the existing docs switch. */
@RestController
public final class ApiDocumentation {
    private final boolean enabled;
    private final String entry;

    public ApiDocumentation(PlatformSettings settings, Environment environment) {
        String flag = settings.get("API_DOCS_ENABLED", "true").toLowerCase(Locale.ROOT);
        if (!Set.of("true", "false", "1", "0").contains(flag))
            throw new IllegalArgumentException("API_DOCS_ENABLED must be true or false");
        enabled = Set.of("true", "1").contains(flag);
        entry =
                Arrays.asList(environment.getActiveProfiles()).contains("business")
                        ? "business"
                        : "management";
    }

    @GetMapping("/openapi.json")
    public ResponseEntity<byte[]> schema() {
        ResponseEntity<byte[]> original =
                document("openapi-" + entry + ".json", MediaType.APPLICATION_JSON);
        Map<String, Object> schema =
                Json.object(
                        Json.parse(
                                new String(
                                        original.getBody(),
                                        java.nio.charset.StandardCharsets.UTF_8)));
        Json.object(schema.get("paths"))
                .put(
                        "/ready",
                        Json.map(
                                "get",
                                Json.map(
                                        "tags",
                                        List.of("Operations"),
                                        "summary",
                                        "HTTP/UDP listeners and database readiness",
                                        "operationId",
                                        "java_readiness_" + entry,
                                        "responses",
                                        Json.map(
                                                "200",
                                                        readinessResponse(
                                                                "All enabled listeners and database"
                                                                        + " are ready",
                                                                List.of("ready")),
                                                "503",
                                                        readinessResponse(
                                                                "Starting or database unavailable",
                                                                List.of(
                                                                        "starting",
                                                                        "unavailable"))))));
        return ResponseEntity.status(original.getStatusCode())
                .headers(original.getHeaders())
                .body(Json.bytes(schema));
    }

    private static Map<String, Object> readinessResponse(
            String description, List<String> statuses) {
        return Json.map(
                "description",
                description,
                "content",
                Json.map(
                        "application/json",
                        Json.map(
                                "schema",
                                Json.map(
                                        "type",
                                        "object",
                                        "required",
                                        List.of("status"),
                                        "properties",
                                        Json.map(
                                                "status",
                                                Json.map("type", "string", "enum", statuses))))));
    }

    @GetMapping("/docs")
    public ResponseEntity<byte[]> swagger() {
        return document("docs-" + entry + ".html", MediaType.TEXT_HTML);
    }

    @GetMapping("/redoc")
    public ResponseEntity<byte[]> redoc() {
        return document("redoc-" + entry + ".html", MediaType.TEXT_HTML);
    }

    @GetMapping("/docs/oauth2-redirect")
    public ResponseEntity<byte[]> oauth() {
        return document("oauth2-redirect.html", MediaType.TEXT_HTML);
    }

    private ResponseEntity<byte[]> document(String resource, MediaType type) {
        if (!enabled) throw new ApiException(404, "NOT_FOUND", "接口文档已禁用");
        try (InputStream input = new ClassPathResource("api-docs/" + resource).getInputStream()) {
            return ResponseEntity.ok()
                    .contentType(new MediaType(type, java.nio.charset.StandardCharsets.UTF_8))
                    .cacheControl(CacheControl.noCache())
                    .body(input.readAllBytes());
        } catch (IOException failure) {
            throw new IllegalStateException("Packaged API documentation is missing");
        }
    }
}
