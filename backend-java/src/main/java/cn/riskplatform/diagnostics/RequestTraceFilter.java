package cn.riskplatform.diagnostics;

import static cn.riskplatform.common.Json.*;

import cn.riskplatform.audit.AuditLog;
import cn.riskplatform.common.*;
import cn.riskplatform.security.*;

import jakarta.servlet.*;
import jakarta.servlet.http.*;

import org.springframework.web.filter.OncePerRequestFilter;
import org.springframework.web.util.ContentCachingRequestWrapper;

import java.io.*;
import java.net.URLDecoder;
import java.nio.charset.StandardCharsets;
import java.util.*;
import java.util.concurrent.atomic.AtomicBoolean;

/** Tee bounded previews without buffering streams or changing request/response bodies. */
public final class RequestTraceFilter extends OncePerRequestFilter {
    private final DebugBuffer monitor;
    private final String defaultClient;

    public RequestTraceFilter(DebugBuffer monitor, String defaultClient) {
        this.monitor = monitor;
        this.defaultClient = defaultClient;
    }

    @Override
    protected boolean shouldNotFilter(HttpServletRequest request) {
        String path = request.getRequestURI();
        return path.equals("/health")
                || path.equals("/ready")
                || path.equals("/openapi.json")
                || path.startsWith("/docs")
                || path.startsWith("/api/v1/port-debug");
    }

    @Override
    protected void doFilterInternal(
            HttpServletRequest original, HttpServletResponse originalResponse, FilterChain chain)
            throws ServletException, IOException {
        long started = System.nanoTime();
        String trace = LegacyCryptography.identifier();
        originalResponse.setHeader("X-Trace-ID", trace);
        ContentCachingRequestWrapper request = new ContentCachingRequestWrapper(original, 65536);
        AtomicBoolean captured = new AtomicBoolean();
        TeeResponse response = new TeeResponse(originalResponse);
        Runnable capture =
                () -> {
                    if (!captured.compareAndSet(false, true)) return;
                    byte[]
                            input =
                                    request.getAttribute("risk.trace.document")
                                                    instanceof Map<?, ?> summary
                                            ? bytes(DebugBuffer.sanitize(summary))
                                            : document(
                                                    request.getContentAsByteArray(),
                                                    request.getContentType()),
                            output = document(response.body(), response.getContentType());
                    DebugBuffer.Preview reply = DebugBuffer.preview(output);
                    Map<String, Object> query = query(request.getQueryString());
                    String path = request.getRequestURI();
                    boolean firmware =
                            path.startsWith("/device/")
                                    || path.startsWith("/api/v1/device-ingest/");
                    Principal user =
                            request.getAttribute("risk.principal") instanceof Principal value
                                    ? value
                                    : null;
                    Map<String, Object> metadata =
                            map(
                                    "method",
                                    request.getMethod(),
                                    "port",
                                    request.getLocalPort(),
                                    "path",
                                    AuditLog.safe(path.substring(0, Math.min(1024, path.length()))),
                                    "query",
                                    DebugBuffer.sanitize(query),
                                    "content_type",
                                    request.getContentType() == null
                                            ? ""
                                            : request.getContentType(),
                                    "status",
                                    response.getStatus(),
                                    "trace_id",
                                    trace,
                                    "response_content",
                                    reply.content(),
                                    "response_encoding",
                                    reply.encoding(),
                                    "response_size",
                                    response.size,
                                    "response_truncated",
                                    reply.truncated() || response.size > 65536,
                                    "duration_ms",
                                    Math.rint((System.nanoTime() - started) / 10000.0) / 100,
                                    "client_kind",
                                    firmware
                                            ? "device"
                                            : user == null ? defaultClient : user.clientType(),
                                    "identity_verified",
                                    user != null);
                    if (user != null) {
                        metadata.put("user_id", user.id());
                        metadata.put("username", user.username());
                        if (user.sessionId() != null)
                            metadata.put(
                                    "app_session_ref",
                                    LegacyCryptography.sha256(user.sessionId()).substring(0, 12));
                    }
                    if (request.getAttribute("risk.device_code") instanceof String code)
                        metadata.put(
                                "device_code", code.substring(0, Math.min(128, code.length())));
                    if (request.getAttribute("risk.device_type") instanceof String type)
                        metadata.put("device_type", type);
                    correlate(metadata, parsed(input), parsed(output), query);
                    monitor.record(
                            input,
                            request.getRemoteAddr() + ":" + request.getRemotePort(),
                            metadata);
                };
        response.onMedia = capture;
        try {
            chain.doFilter(request, response);
        } finally {
            if (request.isAsyncStarted())
                try {
                    request.getAsyncContext()
                            .addListener(
                                    new AsyncListener() {
                                        @Override
                                        public void onComplete(AsyncEvent event) {
                                            capture.run();
                                        }

                                        @Override
                                        public void onTimeout(AsyncEvent event) {
                                            capture.run();
                                        }

                                        @Override
                                        public void onError(AsyncEvent event) {
                                            capture.run();
                                        }

                                        @Override
                                        public void onStartAsync(AsyncEvent event) {}
                                    });
                } catch (IllegalStateException completed) {
                    capture.run();
                }
            else capture.run();
        }
    }

    private static Map<String, Object> parsed(byte[] bytes) {
        try {
            return object(bytes);
        } catch (ApiException ignored) {
            return map();
        }
    }

    private static Map<String, Object> nested(Map<String, Object> source, String key) {
        return source.get(key) instanceof Map<?, ?> value ? object(value) : map();
    }

    private static void correlate(
            Map<String, Object> metadata,
            Map<String, Object> input,
            Map<String, Object> output,
            Map<String, Object> query) {
        List<Map<String, Object>> sources =
                List.of(
                        output,
                        nested(output, "command"),
                        input,
                        nested(input, "metadata"),
                        nested(input, "fields"),
                        nested(input, "event"),
                        query,
                        nested(output, "device"));
        for (var entry :
                Map.of(
                                "device_code",
                                        List.of(
                                                "device_code",
                                                "deviceCode",
                                                "device_id",
                                                "deviceId"),
                                "device_type", List.of("device_type", "deviceType"),
                                "command_id", List.of("command_id", "commandId", "cmdId"),
                                "image_id", List.of("image_id", "imageId"),
                                "event_id", List.of("event_id", "eventId", "riskId"))
                        .entrySet()) {
            if (metadata.containsKey(entry.getKey())) continue;
            Object found = null;
            search:
            for (Map<String, Object> source : sources)
                for (String key : entry.getValue()) {
                    Object candidate = source.get(key);
                    if (candidate instanceof String text
                            && !text.isBlank()
                            && text.length() <= 128
                            && text.chars().noneMatch(Character::isISOControl)) {
                        found = AuditLog.safe(text);
                        break search;
                    }
                    if (entry.getKey().equals("event_id") && candidate instanceof Number) {
                        found = candidate;
                        break search;
                    }
                }
            if (found != null) metadata.put(entry.getKey(), found);
        }
    }

    private static Map<String, Object> query(String raw) {
        Map<String, Object> result = map();
        if (raw == null || raw.length() > 4096) return result;
        try {
            String[] pairs = raw.split("&");
            if (pairs.length > 100) return map("notice", "查询参数过多，已省略");
            for (String pair : pairs) {
                String[] field = pair.split("=", 2);
                result.put(
                        URLDecoder.decode(field[0], StandardCharsets.UTF_8),
                        field.length == 2
                                ? URLDecoder.decode(field[1], StandardCharsets.UTF_8)
                                : "");
            }
        } catch (IllegalArgumentException failure) {
            return map("notice", "无效查询参数，已省略");
        }
        return result;
    }

    private static byte[] document(byte[] bytes, String type) {
        if (type != null && (type.startsWith("image/") || type.startsWith("multipart/")))
            return ("[" + type + ": binary content omitted]").getBytes(StandardCharsets.UTF_8);
        if (bytes.length >= 6
                && bytes[0] == 'S'
                && bytes[1] == 'C'
                && bytes[2] == 'V'
                && bytes[3] == '0') {
            int length = (bytes[4] & 255) * 256 + (bytes[5] & 255);
            if (length > 0 && length <= 1200 && 6 + length <= bytes.length)
                try {
                    return Json.bytes(
                            map(
                                    "format",
                                    "SCV0",
                                    "metadata",
                                    DebugBuffer.sanitize(
                                            object(Arrays.copyOfRange(bytes, 6, 6 + length))),
                                    "jpeg_chunk_bytes",
                                    bytes.length - 6 - length));
                } catch (ApiException ignored) {
                }
            return "[invalid SCV0 metadata]".getBytes(StandardCharsets.UTF_8);
        }
        try {
            Map<String, Object> parsed = object(bytes);
            if (parsed.containsKey("data")
                    && (parsed.containsKey("image_id") || parsed.containsKey("imageId"))) {
                parsed.put("data", "[JPEG Base64 omitted]");
                return Json.bytes(parsed);
            }
        } catch (ApiException ignored) {
        }
        return bytes;
    }

    private static final class TeeResponse extends HttpServletResponseWrapper {
        private final ByteArrayOutputStream captured = new ByteArrayOutputStream();
        private ServletOutputStream stream;
        private PrintWriter writer;
        private Runnable onMedia;
        private long size;

        TeeResponse(HttpServletResponse response) {
            super(response);
        }

        byte[] body() {
            return captured.toByteArray();
        }

        @Override
        public ServletOutputStream getOutputStream() throws IOException {
            if (stream == null) {
                ServletOutputStream delegate = super.getOutputStream();
                stream =
                        new ServletOutputStream() {
                            @Override
                            public boolean isReady() {
                                return delegate.isReady();
                            }

                            @Override
                            public void setWriteListener(WriteListener listener) {
                                delegate.setWriteListener(listener);
                            }

                            @Override
                            public void write(int value) throws IOException {
                                write(new byte[] {(byte) value}, 0, 1);
                            }

                            @Override
                            public void write(byte[] bytes, int offset, int length)
                                    throws IOException {
                                String type = getContentType();
                                boolean media =
                                        type != null
                                                && (type.startsWith("image/")
                                                        || type.startsWith("multipart/"));
                                if (media && onMedia != null) onMedia.run();
                                if (!media && captured.size() < 65536)
                                    captured.write(
                                            bytes,
                                            offset,
                                            Math.min(length, 65536 - captured.size()));
                                size += length;
                                delegate.write(bytes, offset, length);
                            }

                            @Override
                            public void flush() throws IOException {
                                delegate.flush();
                            }

                            @Override
                            public void close() throws IOException {
                                delegate.close();
                            }
                        };
            }
            return stream;
        }

        @Override
        public PrintWriter getWriter() throws IOException {
            if (writer == null)
                writer =
                        new PrintWriter(
                                new OutputStreamWriter(getOutputStream(), getCharacterEncoding()),
                                true);
            return writer;
        }

        @Override
        public void flushBuffer() throws IOException {
            if (writer != null) writer.flush();
            else if (stream != null) stream.flush();
            super.flushBuffer();
        }
    }
}
