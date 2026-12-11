package cn.riskplatform.security;

public record Principal(
        long id,
        String username,
        String role,
        String accountType,
        String clientType,
        String sessionId,
        long expiresAt,
        boolean scoped) {
    public boolean administrator() {
        return "admin".equals(role) && !scoped;
    }

    public void requireAdministrator() {
        if (!administrator())
            throw new cn.riskplatform.common.ApiException(403, "FORBIDDEN", "无操作权限");
    }

    public void requireWriter() {
        if (!java.util.Set.of("admin", "operator").contains(role))
            throw new cn.riskplatform.common.ApiException(403, "FORBIDDEN", "无操作权限");
    }
}
