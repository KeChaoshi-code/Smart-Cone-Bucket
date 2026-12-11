package cn.riskplatform.api;

import static cn.riskplatform.common.Json.*;

import cn.riskplatform.common.*;
import cn.riskplatform.domain.*;
import cn.riskplatform.security.*;

import jakarta.servlet.http.HttpServletRequest;

import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.*;

import java.util.*;

@RestController
public final class ManagementApi {
    private final AuthenticationService auth;
    private final AccountService accounts;
    private final EventService events;

    public ManagementApi(AuthenticationService auth, AccountService accounts, EventService events) {
        this.auth = auth;
        this.accounts = accounts;
        this.events = events;
    }

    @GetMapping("/health")
    public ResponseEntity<byte[]> health() {
        return Http.json(map("status", "ok", "service", "risk-incident-platform"));
    }

    @PostMapping("/api/v1/auth/login")
    public ResponseEntity<byte[]> login(HttpServletRequest request) {
        return Http.json(auth.login(Http.body(request), false));
    }

    @GetMapping("/api/v1/users")
    public ResponseEntity<byte[]> users(HttpServletRequest request) {
        return Http.json(
                accounts.list(
                        Http.user(request, auth, false),
                        Http.limit(request),
                        Http.offset(request)));
    }

    @PostMapping("/api/v1/users")
    public ResponseEntity<byte[]> createUser(HttpServletRequest request) {
        return Http.json(
                201, accounts.create(Http.user(request, auth, false), Http.body(request), false));
    }

    @GetMapping("/api/v1/events")
    public ResponseEntity<byte[]> events(HttpServletRequest request) {
        Http.user(request, auth, false);
        return Http.json(
                events.list(
                        Http.limit(request),
                        Http.offset(request),
                        request.getParameter("event_status"),
                        request.getParameter("q")));
    }

    @PostMapping("/api/v1/events")
    public ResponseEntity<byte[]> createEvent(HttpServletRequest request) {
        return Http.json(201, events.create(Http.user(request, auth, false), Http.body(request)));
    }

    @GetMapping("/api/v1/events/{id}")
    public ResponseEntity<byte[]> event(HttpServletRequest request, @PathVariable String id) {
        Http.user(request, auth, false);
        return Http.json(events.get(Validation.id(id), true));
    }

    @PatchMapping("/api/v1/events/{id}")
    public ResponseEntity<byte[]> patchEvent(HttpServletRequest request, @PathVariable String id) {
        return Http.json(
                events.patch(
                        Http.user(request, auth, false), Validation.id(id), Http.body(request)));
    }

    @GetMapping("/api/v1/events/{id}/history")
    public ResponseEntity<byte[]> history(HttpServletRequest request, @PathVariable String id) {
        Http.user(request, auth, false);
        return Http.json(
                events.history(Validation.id(id), Http.limit(request), Http.offset(request)));
    }

    @PostMapping({
        "/api/v1/events/{id}/activate",
        "/api/v1/events/{id}/request-close",
        "/api/v1/events/{id}/close",
        "/api/v1/events/{id}/invalidate"
    })
    public ResponseEntity<byte[]> transition(HttpServletRequest request, @PathVariable String id) {
        Principal user = Http.user(request, auth, false);
        Map<String, Object> body = Http.body(request);
        Validation.fields(body, "description");
        if (body.get("description") != null) Validation.text(body, "description", 0, 10_000, false);
        String action =
                request.getRequestURI().substring(request.getRequestURI().lastIndexOf('/') + 1);
        return Http.json(
                events.transition(
                        user, Validation.id(id), action, (String) body.get("description")));
    }
}
