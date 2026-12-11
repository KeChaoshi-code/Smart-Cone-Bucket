package cn.riskplatform.common;

import java.time.Instant;
import java.util.*;
import java.util.regex.Pattern;

/** Explicit protocol validation: no implicit string/boolean/number coercion. */
public final class Validation {
    private static final Pattern CODE = Pattern.compile("^[A-Za-z0-9][A-Za-z0-9_.-]*$");

    private Validation() {}

    public static void fields(Map<String, Object> body, String... allowed) {
        Set<String> keys = Set.of(allowed);
        if (!keys.containsAll(body.keySet())) throw ApiException.undefinedFields();
    }

    public static String text(
            Map<String, Object> body, String key, int min, int max, boolean trim) {
        if (!(body.get(key) instanceof String result)) throw ApiException.invalid("缺少有效字段：" + key);
        result = trim ? result.strip() : result;
        int length = result.codePointCount(0, result.length());
        if (length < min || length > max) throw ApiException.invalid("字段长度不符合约定：" + key);
        return result;
    }

    public static String code(Map<String, Object> body, String key) {
        String value = text(body, key, 1, 64, true);
        if (!CODE.matcher(value).matches()) throw ApiException.invalid("设备或业务编号格式无效");
        return value;
    }

    public static String identity(Map<String, Object> body, String fallback) {
        String value = null;
        for (String key : List.of("device_code", "deviceId", "device_id")) {
            if (body.get(key) == null) continue;
            String next = code(body, key);
            if (value != null && !value.equals(next)) throw ApiException.invalid("设备编号不一致");
            value = next;
        }
        if (value == null && fallback == null) throw ApiException.invalid("需要有效的 device_code");
        return value == null ? fallback : value;
    }

    public static String choice(
            Map<String, Object> body, String key, String fallback, String... choices) {
        Object value = body.getOrDefault(key, fallback);
        if (!(value instanceof String text) || !Set.of(choices).contains(text))
            throw ApiException.invalid("字段值不符合约定：" + key);
        return text;
    }

    public static long integer(Map<String, Object> body, String key, long min, long max) {
        Object value = body.get(key);
        if (!(value instanceof Byte
                || value instanceof Short
                || value instanceof Integer
                || value instanceof Long)) throw ApiException.invalid("需要整数字段：" + key);
        long result = ((Number) value).longValue();
        if (result < min || result > max) throw ApiException.invalid("整数字段超出范围：" + key);
        return result;
    }

    public static long integer(
            Map<String, Object> body, String key, long fallback, long min, long max) {
        return body.containsKey(key) ? integer(body, key, min, max) : fallback;
    }

    public static double number(Map<String, Object> body, String key, double min, double max) {
        if (!(body.get(key) instanceof Number value)) throw ApiException.invalid("需要数值字段：" + key);
        double result = value.doubleValue();
        if (!Double.isFinite(result) || result < min || result > max)
            throw ApiException.invalid("数值字段超出范围：" + key);
        return result;
    }

    public static boolean bool(Map<String, Object> body, String key) {
        if (!(body.get(key) instanceof Boolean value)) throw ApiException.invalid("需要布尔字段：" + key);
        return value;
    }

    public static String hex(Map<String, Object> body, String key, int length) {
        String value = text(body, key, length, length, false);
        if (!value.matches("[0-9a-fA-F]{" + length + "}"))
            throw ApiException.invalid("十六进制标识无效：" + key);
        return value;
    }

    public static Instant time(Map<String, Object> body, String key) {
        return Json.instant(body.get(key));
    }

    public static long id(String value) {
        try {
            long result = Long.parseLong(value);
            if (result > 0) return result;
        } catch (NumberFormatException ignored) {
        }
        throw new ApiException(422, "INVALID_RESOURCE_ID", "资源编号必须为正整数");
    }
}
