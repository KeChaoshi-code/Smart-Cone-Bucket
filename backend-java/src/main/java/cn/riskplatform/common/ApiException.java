package cn.riskplatform.common;

/** Public, value-free failures. Driver and cryptographic exceptions never cross HTTP. */
public final class ApiException extends RuntimeException {
    private final int status;
    private final String code;
    private final boolean bodyValidation;

    public ApiException(int status, String code, String message) {
        this(status, code, message, false);
    }

    private ApiException(int status, String code, String message, boolean bodyValidation) {
        super(message);
        this.status = status;
        this.code = code;
        this.bodyValidation = bodyValidation;
    }

    public int status() {
        return status;
    }

    public String code() {
        return code;
    }

    public boolean bodyValidation() {
        return bodyValidation;
    }

    public static ApiException undefinedFields() {
        return new ApiException(422, "VALIDATION_ERROR", "请求包含未定义字段", true);
    }

    public static ApiException invalid(String message) {
        return new ApiException(400, "bad_request", message, true);
    }
}
