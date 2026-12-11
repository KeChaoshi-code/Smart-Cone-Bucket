package cn.riskplatform.api;

import cn.riskplatform.common.*;
import cn.riskplatform.diagnostics.*;
import cn.riskplatform.security.*;

import jakarta.servlet.http.HttpServletRequest;

import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.*;

import java.util.Map;

@RestController
@RequestMapping("/api/v1/port-debug")
public final class PortDebugApi {
    private final AuthenticationService auth;
    private final DebugReceiver receiver;
    private final DebugBuffer business;

    public PortDebugApi(AuthenticationService auth, DebugReceiver receiver, DebugBuffer business) {
        this.auth = auth;
        this.receiver = receiver;
        this.business = business;
    }

    private DebugBuffer source(HttpServletRequest request) {
        Http.user(request, auth, false).requireAdministrator();
        String source = request.getParameter("source");
        if (source == null || source.equals("receiver")) return receiver.buffer;
        if (source.equals("business")) return business;
        throw ApiException.invalid("未知调试来源");
    }

    @GetMapping
    public ResponseEntity<byte[]> state(HttpServletRequest request) {
        return Http.json(source(request).state());
    }

    @PostMapping("/start")
    public ResponseEntity<byte[]> start(HttpServletRequest request) {
        Http.user(request, auth, false).requireAdministrator();
        Map<String, Object> body = Http.body(request);
        Validation.fields(body, "protocol", "host", "port");
        return Http.json(
                receiver.start(
                        Validation.choice(body, "protocol", "http", "http", "tcp", "udp"),
                        Validation.choice(body, "host", "0.0.0.0", "0.0.0.0", "127.0.0.1"),
                        (int) Validation.integer(body, "port", 8083, 1024, 65535)));
    }

    @PostMapping("/stop")
    public ResponseEntity<byte[]> stop(HttpServletRequest request) {
        Http.user(request, auth, false).requireAdministrator();
        return Http.json(receiver.stop());
    }

    @GetMapping("/messages")
    public ResponseEntity<byte[]> messages(HttpServletRequest request) {
        DebugBuffer buffer = source(request);
        String query = request.getParameter("query"), id = request.getParameter("buffer_id");
        if (query != null && query.length() > 100 || id != null && id.length() > 32)
            throw ApiException.invalid("调试查询超出长度上限");
        return Http.json(
                buffer.messages(
                        Http.queryInt(request, "after", 0, 0, Integer.MAX_VALUE),
                        Http.queryInt(request, "limit", 100, 1, 500),
                        query == null ? "" : query.strip(),
                        id));
    }

    @DeleteMapping("/messages")
    public ResponseEntity<byte[]> clear(HttpServletRequest request) {
        source(request).clear();
        return Http.empty();
    }
}
