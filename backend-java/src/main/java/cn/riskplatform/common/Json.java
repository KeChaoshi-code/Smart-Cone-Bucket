package cn.riskplatform.common;

import com.fasterxml.jackson.core.JsonFactory;
import com.fasterxml.jackson.core.StreamReadConstraints;
import com.fasterxml.jackson.core.StreamReadFeature;
import com.fasterxml.jackson.core.json.JsonWriteFeature;
import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.SerializationFeature;
import com.fasterxml.jackson.datatype.jsr310.JavaTimeModule;

import java.nio.charset.StandardCharsets;
import java.time.Instant;
import java.time.OffsetDateTime;
import java.time.ZoneOffset;
import java.time.format.DateTimeFormatter;
import java.time.temporal.ChronoUnit;
import java.util.*;

public final class Json {
    private static final ObjectMapper MAPPER =
            new ObjectMapper(
                            JsonFactory.builder()
                                    .enable(StreamReadFeature.STRICT_DUPLICATE_DETECTION)
                                    .streamReadConstraints(
                                            StreamReadConstraints.builder()
                                                    .maxNestingDepth(26)
                                                    .maxStringLength(1_048_576)
                                                    .build())
                                    .build())
                    .registerModule(new JavaTimeModule())
                    .disable(SerializationFeature.WRITE_DATES_AS_TIMESTAMPS);
    private static final ObjectMapper ASCII =
            MAPPER.copy()
                    .registerModule(PythonJsonNumbers.module())
                    .configure(JsonWriteFeature.ESCAPE_NON_ASCII.mappedFeature(), true)
                    .configure(JsonWriteFeature.WRITE_HEX_UPPER_CASE.mappedFeature(), false);

    private Json() {}

    public static Object parse(String source) {
        try {
            return MAPPER.readValue(source, Object.class);
        } catch (Exception ignored) {
            throw ApiException.invalid("请求体必须为有效 UTF-8 JSON");
        }
    }

    @SuppressWarnings("unchecked")
    public static Map<String, Object> object(Object value) {
        if (!(value instanceof Map<?, ?>)) throw ApiException.invalid("请求字段必须为 JSON 对象");
        return (Map<String, Object>) value;
    }

    public static Map<String, Object> object(byte[] bytes) {
        try {
            Map<String, Object> result = MAPPER.readValue(bytes, new TypeReference<>() {});
            validateText(result);
            return result;
        } catch (ApiException error) {
            throw error;
        } catch (Exception ignored) {
            throw ApiException.invalid("请求体必须为有效 UTF-8 JSON 对象");
        }
    }

    private static void validateText(Object value) {
        if (value instanceof String text) {
            if (text.indexOf('\ufffd') >= 0) throw ApiException.invalid("文本包含无效编码替换字符");
            for (int i = 0; i < text.length(); i++) {
                char next = text.charAt(i);
                if (Character.isHighSurrogate(next)) {
                    if (++i >= text.length() || !Character.isLowSurrogate(text.charAt(i)))
                        throw ApiException.invalid("文本包含无效Unicode编码");
                } else if (Character.isLowSurrogate(next))
                    throw ApiException.invalid("文本包含无效Unicode编码");
            }
        }
        if (value instanceof Number number && !Double.isFinite(number.doubleValue()))
            throw ApiException.invalid("数值必须有限");
        if (value instanceof Map<?, ?> map)
            map.forEach(
                    (key, item) -> {
                        validateText(key);
                        validateText(item);
                    });
        if (value instanceof List<?> list) list.forEach(Json::validateText);
    }

    public static String write(Object value) {
        try {
            return MAPPER.writeValueAsString(value);
        } catch (Exception ignored) {
            throw new IllegalStateException("Response serialization failed");
        }
    }

    public static String canonical(Object value) {
        try {
            return ASCII.writeValueAsString(ordered(value));
        } catch (Exception ignored) {
            throw ApiException.invalid("请求不能规范化");
        }
    }

    private static Object ordered(Object value) {
        if (value instanceof Map<?, ?> source) {
            Map<String, Object> result =
                    new TreeMap<>(
                            (a, b) -> {
                                PrimitiveIterator.OfInt left = a.codePoints().iterator(),
                                        right = b.codePoints().iterator();
                                while (left.hasNext() && right.hasNext()) {
                                    int order = Integer.compare(left.nextInt(), right.nextInt());
                                    if (order != 0) return order;
                                }
                                return left.hasNext() ? 1 : right.hasNext() ? -1 : 0;
                            });
            source.forEach((key, item) -> result.put((String) key, ordered(item)));
            return result;
        }
        if (value instanceof Collection<?> source)
            return source.stream().map(Json::ordered).toList();
        return value;
    }

    public static String compactAscii(Object value) {
        try {
            return ASCII.writeValueAsString(value);
        } catch (Exception ignored) {
            throw ApiException.invalid("请求不能规范化");
        }
    }

    public static byte[] bytes(Object value) {
        return write(value).getBytes(StandardCharsets.UTF_8);
    }

    public static Map<String, Object> map(Object... pairs) {
        if (pairs.length % 2 != 0)
            throw new IllegalArgumentException("Map requires key/value pairs");
        Map<String, Object> result = new LinkedHashMap<>();
        for (int i = 0; i < pairs.length; i += 2) result.put((String) pairs[i], pairs[i + 1]);
        return result;
    }

    public static Map<String, Object> copy(Map<String, Object> value) {
        return object(parse(write(value)));
    }

    public static Map<String, Object> select(Map<String, Object> source, String... keys) {
        Map<String, Object> result = new LinkedHashMap<>();
        for (String key : keys) result.put(key, source.get(key));
        return result;
    }

    @SuppressWarnings("unchecked")
    public static List<Map<String, Object>> objects(Object value) {
        if (value == null) return new ArrayList<>();
        if (!(value instanceof List<?> list)
                || list.stream().anyMatch(item -> !(item instanceof Map)))
            throw ApiException.invalid("需要对象数组");
        return (List<Map<String, Object>>) value;
    }

    public static String string(Map<String, Object> map, String key, String fallback) {
        return map.get(key) instanceof String value ? value : fallback;
    }

    public static boolean yes(Map<String, Object> map, String key) {
        return Boolean.TRUE.equals(map.get(key));
    }

    public static long number(Map<String, Object> map, String key, long fallback) {
        return map.get(key) instanceof Number value ? value.longValue() : fallback;
    }

    public static Instant instant(Object value) {
        // Python datetime and PostgreSQL both store microseconds. Normalize before
        // comparison and hashing so the JDBC driver's rounding cannot change a sample.
        if (value instanceof Instant instant) return instant.truncatedTo(ChronoUnit.MICROS);
        if (value instanceof OffsetDateTime date) return instant(date.toInstant());
        if (value instanceof java.sql.Timestamp date) return instant(date.toInstant());
        if (!(value instanceof String text)) throw ApiException.invalid("时间必须为带时区的 ISO 8601 字符串");
        try {
            return instant(OffsetDateTime.parse(text));
        } catch (Exception ignored) {
            throw ApiException.invalid("时间必须为带时区的 ISO 8601 字符串");
        }
    }

    /** Python's UTC isoformat is part of the existing idempotency fingerprints. */
    public static String pythonTime(Instant value) {
        OffsetDateTime date = value.atOffset(ZoneOffset.UTC);
        String base = date.format(DateTimeFormatter.ofPattern("uuuu-MM-dd'T'HH:mm:ss"));
        int micros = date.getNano() / 1_000;
        return base + (micros == 0 ? "" : ".%06d".formatted(micros)) + "+00:00";
    }
}
