package cn.riskplatform.common;

import com.fasterxml.jackson.core.JsonGenerator;
import com.fasterxml.jackson.databind.*;
import com.fasterxml.jackson.databind.module.SimpleModule;

import java.io.IOException;
import java.math.BigDecimal;
import java.math.MathContext;
import java.math.RoundingMode;

/** CPython's finite float JSON spelling is part of persisted request fingerprints. */
final class PythonJsonNumbers extends JsonSerializer<Double> {
    static SimpleModule module() {
        SimpleModule module = new SimpleModule("python-json-numbers");
        PythonJsonNumbers serializer = new PythonJsonNumbers();
        module.addSerializer(Double.class, serializer);
        module.addSerializer(double.class, serializer);
        return module;
    }

    @Override
    public void serialize(Double value, JsonGenerator out, SerializerProvider provider)
            throws IOException {
        if (!Double.isFinite(value)) throw ApiException.invalid("JSON数值必须有限");
        if (value == 0) {
            out.writeRawValue(Double.doubleToRawLongBits(value) < 0 ? "-0.0" : "0.0");
            return;
        }
        BigDecimal exact = new BigDecimal(value),
                decimal = BigDecimal.valueOf(value).stripTrailingZeros();
        for (int precision = 1; precision <= 17; precision++) {
            BigDecimal candidate =
                    exact.round(new MathContext(precision, RoundingMode.HALF_EVEN))
                            .stripTrailingZeros();
            if (Double.doubleToRawLongBits(candidate.doubleValue())
                    == Double.doubleToRawLongBits(value)) {
                decimal = candidate;
                break;
            }
        }
        double magnitude = Math.abs(value);
        if (magnitude >= 1e-4 && magnitude < 1e16) {
            String result = decimal.toPlainString();
            out.writeRawValue(result.contains(".") ? result : result + ".0");
            return;
        }
        String digits = decimal.unscaledValue().abs().toString();
        int exponent = decimal.precision() - decimal.scale() - 1;
        String coefficient =
                (value < 0 ? "-" : "")
                        + digits.charAt(0)
                        + (digits.length() > 1 ? "." + digits.substring(1) : "");
        out.writeRawValue(
                coefficient
                        + "e"
                        + (exponent >= 0 ? "+" : "-")
                        + String.format(java.util.Locale.ROOT, "%02d", Math.abs(exponent)));
    }
}
