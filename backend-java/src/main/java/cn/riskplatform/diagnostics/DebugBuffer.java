package cn.riskplatform.diagnostics;

import static cn.riskplatform.common.Json.*;

import cn.riskplatform.audit.AuditLog;
import cn.riskplatform.common.*;
import cn.riskplatform.security.LegacyCryptography;

import java.nio.*;
import java.nio.charset.*;
import java.time.Clock;
import java.util.*;
import java.util.regex.Pattern;

/** Ephemeral bounded previews. Credentials are redacted before clipping or retention. */
public final class DebugBuffer {
    public record Preview(String content, String encoding, boolean truncated) {}

    private static final Pattern PRIVATE =
            Pattern.compile(
                    "password|token|secret|credential|fingerprint|binding_code|database_url|cookie|authorization|api.?key|passwd|pwd|access.?key",
                    Pattern.CASE_INSENSITIVE);
    private final Deque<Map<String, Object>> rows = new ArrayDeque<>();
    private final Clock clock;
    private long sequence, total, evicted, cleared;
    private String bufferId = LegacyCryptography.identifier();
    private String host = "0.0.0.0", protocol = "http";
    private int port = 8083, clients;
    private boolean running;

    public DebugBuffer(Clock clock) {
        this.clock = clock;
    }

    public synchronized void listener(String protocol, String host, int port, boolean running) {
        this.protocol = protocol;
        this.host = host;
        this.port = port;
        this.running = running;
    }

    public synchronized void clients(int clients) {
        this.clients = clients;
    }

    public synchronized Map<String, Object> state() {
        return map(
                "buffer_id",
                bufferId,
                "running",
                running,
                "host",
                host,
                "port",
                port,
                "protocol",
                protocol,
                "capacity",
                500,
                "retained",
                rows.size(),
                "total",
                total,
                "evicted",
                evicted,
                "preview_bytes",
                8192,
                "http_body_limit",
                65536,
                "clients",
                clients);
    }

    public synchronized void record(byte[] body, String source, Map<String, Object> metadata) {
        Preview preview = preview(body);
        Map<String, Object> row =
                map(
                        "id",
                        ++sequence,
                        "received_at",
                        clock.instant(),
                        "protocol",
                        protocol,
                        "port",
                        port,
                        "source",
                        source,
                        "size",
                        body.length,
                        "content",
                        preview.content,
                        "encoding",
                        preview.encoding,
                        "truncated",
                        preview.truncated);
        row.putAll(metadata);
        if (rows.size() == 500) {
            rows.removeFirst();
            evicted++;
        }
        rows.addLast(row);
        total++;
    }

    public synchronized Map<String, Object> messages(
            long after, int limit, String query, String requestedBuffer) {
        if (requestedBuffer != null
                        && !requestedBuffer.isEmpty()
                        && !requestedBuffer.equals(bufferId)
                || after > sequence) after = cleared;
        long cursor = Math.max(after, cleared);
        String filter = query == null ? "" : query.toLowerCase(Locale.ROOT);
        List<Map<String, Object>> matching =
                rows.stream()
                        .filter(
                                row ->
                                        number(row, "id", 0) > cursor
                                                && (filter.isEmpty()
                                                        || write(row)
                                                                .toLowerCase(Locale.ROOT)
                                                                .contains(filter)))
                        .toList();
        int begin = Math.max(0, matching.size() - limit);
        List<Map<String, Object>> page =
                matching.subList(begin, matching.size()).stream().map(Json::copy).toList();
        return map(
                "state",
                state(),
                "messages",
                page,
                "cursor",
                sequence,
                "missed",
                Math.max(0, rows.isEmpty() ? 0 : number(rows.getFirst(), "id", 0) - cursor - 1)
                        + begin);
    }

    public synchronized void clear() {
        rows.clear();
        total = evicted = 0;
        cleared = sequence;
        bufferId = LegacyCryptography.identifier();
    }

    public static Object sanitize(Object value) {
        if (value instanceof Map<?, ?> source) {
            Map<String, Object> result = map();
            source.forEach(
                    (key, item) -> {
                        String name = key.toString();
                        result.put(
                                name,
                                !name.equals("binding_code") && PRIVATE.matcher(name).find()
                                        ? "[REDACTED]"
                                        : name.equals("binding_code") && item instanceof String text
                                                ? text.substring(0, Math.min(10000, text.length()))
                                                : sanitize(item));
                    });
            return result;
        }
        if (value instanceof List<?> source)
            return source.stream().map(DebugBuffer::sanitize).toList();
        return AuditLog.safe(value);
    }

    public static Preview preview(byte[] body) {
        String text, encoding;
        try {
            text =
                    StandardCharsets.UTF_8
                            .newDecoder()
                            .onMalformedInput(CodingErrorAction.REPORT)
                            .decode(ByteBuffer.wrap(body))
                            .toString();
        } catch (CharacterCodingException failure) {
            int maximum = Math.min(body.length, 2731);
            return new Preview(
                    HexFormat.ofDelimiter(" ").formatHex(body, 0, maximum),
                    "hex",
                    maximum < body.length);
        }
        try {
            Object parsed = parse(text);
            text = write(sanitize(parsed));
            encoding = "json";
        } catch (ApiException failure) {
            text =
                    PRIVATE.matcher(text).find()
                            ? "[检测到凭证字段，非JSON内容已省略]"
                            : AuditLog.safe(text).toString();
            encoding = "text";
        }
        byte[] utf8 = text.getBytes(StandardCharsets.UTF_8);
        boolean truncated = utf8.length > 8192;
        if (truncated) {
            int end = 8192;
            while (end > 0 && (utf8[end] & 0xc0) == 0x80) end--;
            text = new String(utf8, 0, end, StandardCharsets.UTF_8);
        }
        return new Preview(text, encoding, truncated);
    }
}
