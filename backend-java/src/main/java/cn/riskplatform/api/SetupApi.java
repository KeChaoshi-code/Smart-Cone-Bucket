package cn.riskplatform.api;

import static cn.riskplatform.common.Json.*;

import cn.riskplatform.common.ApiException;
import cn.riskplatform.domain.AccountService;
import cn.riskplatform.security.SetupProof;

import jakarta.servlet.http.*;

import org.springframework.http.*;
import org.springframework.web.bind.annotation.*;

import java.net.*;
import java.time.Duration;
import java.util.*;

@RestController
public final class SetupApi {
    private static final String COOKIE = "risk-setup-proof", PATH = "/api/v1/auth/setup";
    private final AccountService accounts;
    private final SetupProof proof;

    public SetupApi(AccountService accounts, SetupProof proof) {
        this.accounts = accounts;
        this.proof = proof;
    }

    @GetMapping(PATH)
    public ResponseEntity<byte[]> status(HttpServletRequest request) {
        boolean required = accounts.initializationRequired(),
                available = required && local(request);
        Map<String, Object> result =
                map(
                        "initialization_required",
                        required,
                        "setup_available",
                        available,
                        "password_min_length",
                        5);
        String cookie = "";
        if (available) {
            var issued = proof.issue();
            cookie = issued.cookie();
            result.put("csrf_token", issued.nonce());
        }
        return ResponseEntity.ok()
                .contentType(MediaType.APPLICATION_JSON)
                .cacheControl(CacheControl.noStore())
                .header(HttpHeaders.SET_COOKIE, cookie(cookie, request.isSecure(), available))
                .body(bytes(result));
    }

    @PostMapping(PATH)
    public ResponseEntity<byte[]> initialize(HttpServletRequest request) {
        if (!local(request))
            throw new ApiException(403, "LOCAL_SETUP_REQUIRED", "请通过本机地址或 SSH 端口转发完成首次配置");
        String value =
                Arrays.stream(Optional.ofNullable(request.getCookies()).orElse(new Cookie[0]))
                        .filter(item -> item.getName().equals(COOKIE))
                        .map(Cookie::getValue)
                        .findFirst()
                        .orElse(null);
        proof.verify(value, request.getHeader("X-Setup-Csrf"));
        var result = accounts.create(null, Http.body(request), true);
        return ResponseEntity.status(201)
                .contentType(MediaType.APPLICATION_JSON)
                .cacheControl(CacheControl.noStore())
                .header(HttpHeaders.SET_COOKIE, cookie("", request.isSecure(), false))
                .body(bytes(result));
    }

    private static String cookie(String value, boolean secure, boolean available) {
        return ResponseCookie.from(COOKIE, value)
                .httpOnly(true)
                .sameSite("Strict")
                .secure(secure)
                .path(PATH)
                .maxAge(available ? Duration.ofMinutes(10) : Duration.ZERO)
                .build()
                .toString();
    }

    static boolean local(HttpServletRequest request) {
        if (!loopback(request.getRemoteAddr())) return false;
        for (String header : List.of("X-Real-IP", "X-Forwarded-For")) {
            String value = request.getHeader(header);
            if (value != null
                    && Arrays.stream(value.split(",", -1))
                            .anyMatch(item -> !loopback(item.strip()))) return false;
        }
        String origin = request.getHeader("Origin");
        if (origin == null) return true;
        try {
            URI uri = URI.create(origin);
            return Set.of("http", "https").contains(uri.getScheme())
                    && loopback(uri.getHost())
                    && uri.getUserInfo() == null
                    && (uri.getPath() == null || uri.getPath().isEmpty())
                    && uri.getQuery() == null
                    && uri.getFragment() == null;
        } catch (RuntimeException ignored) {
            return false;
        }
    }

    private static boolean loopback(String host) {
        if (host == null) return false;
        if (host.equals("localhost")) return true;
        if (!host.matches("[0-9a-fA-F:.\\[\\]]+")) return false;
        try {
            return InetAddress.getByName(host).isLoopbackAddress();
        } catch (UnknownHostException ignored) {
            return false;
        }
    }
}
