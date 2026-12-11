package cn.riskplatform.common;

import static org.junit.jupiter.api.Assertions.*;

import cn.riskplatform.RiskPlatformApplication;

import org.junit.jupiter.api.Test;
import org.springframework.context.annotation.Import;
import org.springframework.core.annotation.AnnotatedElementUtils;
import org.springframework.web.bind.annotation.*;

import java.lang.reflect.Method;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.util.*;

/** The migration cannot silently omit dynamically registered Python routes. */
class RouteInventoryTest {
    private static String normalize(String path) {
        return path.replaceAll("\\{[^}]+}", "{}");
    }

    @Test
    void implementsEveryLegacyRouteAndExportsInventory() throws Exception {
        Map<String, Set<String>> supported = new LinkedHashMap<>();
        supported.put("management", inventory(RiskPlatformApplication.ManagementEntry.class));
        supported.put("business", inventory(RiskPlatformApplication.BusinessEntry.class));
        Map<String, Set<String>> legacy = new LinkedHashMap<>();
        legacy.put("management", new TreeSet<>());
        legacy.put("business", new TreeSet<>());
        List<Map<String, Object>> missing = new ArrayList<>();
        int total = 0, implemented = 0;
        try (var source = getClass().getResourceAsStream("/contracts/routes.json")) {
            for (Map<String, Object> route :
                    Json.objects(
                            Json.parse(
                                    new String(source.readAllBytes(), StandardCharsets.UTF_8)))) {
                String entry = (String) route.get("entry"),
                        path = normalize((String) route.get("path"));
                for (Object method : (List<?>) route.get("methods")) {
                    legacy.get(entry).add(method + " " + path);
                    total++;
                    if (supported.get(entry).contains(method + " " + path)) implemented++;
                    else
                        missing.add(
                                Json.map(
                                        "entry",
                                        entry,
                                        "method",
                                        method,
                                        "path",
                                        route.get("path")));
                }
            }
        }
        Map<String, Set<String>> added = new LinkedHashMap<>();
        for (String entry : supported.keySet()) {
            Set<String> additions = new TreeSet<>(supported.get(entry));
            additions.removeAll(legacy.get(entry));
            additions.removeAll(
                    Set.of(
                            "GET /docs",
                            "GET /redoc",
                            "GET /openapi.json",
                            "GET /docs/oauth2-redirect"));
            added.put(entry, additions);
            assertEquals(
                    Set.of("GET /ready"),
                    additions,
                    "Every new route must be an intentional contract addition");
        }
        Path report =
                Path.of(
                        System.getProperty("risk.project-root"),
                        "backend-java/target/route-coverage.json");
        Files.writeString(
                report,
                Json.write(
                                Json.map(
                                        "legacy_contracts",
                                        total,
                                        "implemented_routes",
                                        implemented,
                                        "missing",
                                        missing,
                                        "added",
                                        added))
                        + "\n");
        assertTrue(supported.get("management").contains("POST /api/v1/devices"));
        assertFalse(supported.get("business").contains("POST /api/v1/devices"));
        assertFalse(supported.get("business").contains("GET /api/v1/users"));
        assertEquals(
                154, implemented, "A legacy route was lost; inspect target/route-coverage.json");
    }

    private static Set<String> inventory(Class<?> entry) {
        Set<String> result = new TreeSet<>();
        result.add("WEBSOCKET /ws/realtime");
        for (Class<?> controller : entry.getAnnotation(Import.class).value()) {
            RequestMapping root =
                    AnnotatedElementUtils.findMergedAnnotation(controller, RequestMapping.class);
            String[] prefixes =
                    root == null || root.path().length == 0 ? new String[] {""} : root.path();
            for (Method method : controller.getDeclaredMethods()) {
                RequestMapping mapping =
                        AnnotatedElementUtils.findMergedAnnotation(method, RequestMapping.class);
                if (mapping == null) continue;
                String[] paths = mapping.path().length == 0 ? new String[] {""} : mapping.path();
                for (String prefix : prefixes)
                    for (String path : paths)
                        for (RequestMethod verb : mapping.method())
                            result.add(verb + " " + normalize(prefix + path));
            }
        }
        return result;
    }
}
