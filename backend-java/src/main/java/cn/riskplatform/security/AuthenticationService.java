package cn.riskplatform.security;

import static cn.riskplatform.common.Json.*;

import cn.riskplatform.audit.AuditLog;
import cn.riskplatform.common.*;
import cn.riskplatform.persistence.Database;

import java.time.*;
import java.util.*;

public final class AuthenticationService {
    private final Database db;
    private final LegacyCryptography crypto;
    private final Clock clock;
    private final AuditLog audit;
    private final String dummyHash =
            LegacyCryptography.passwordHash(LegacyCryptography.randomToken(24));

    public AuthenticationService(
            Database db, LegacyCryptography crypto, Clock clock, AuditLog audit) {
        this.db = db;
        this.crypto = crypto;
        this.clock = clock;
        this.audit = audit;
    }

    public Map<String, Object> authenticate(String username, String password) {
        Map<String, Object> user = db.one("SELECT * FROM users WHERE username=?", username);
        boolean valid =
                LegacyCryptography.verifyPassword(
                        password, user == null ? dummyHash : (String) user.get("password_hash"));
        if (user == null || !valid || !yes(user, "enabled"))
            throw new ApiException(401, "INVALID_CREDENTIALS", "用户名或密码错误");
        return user;
    }

    public static void requireClient(Map<String, Object> user, String client) {
        String purpose = string(user, "account_type", "both");
        if (!purpose.equals("both") && !purpose.equals(client))
            throw new ApiException(
                    403,
                    "ACCOUNT_CLIENT_MISMATCH",
                    purpose.equals("app") ? "该账号用于 App，请在 App 登录" : "该账号用于云平台，请在 Web 登录");
    }

    public Principal principal(String authorization, boolean appRequired) {
        if (authorization == null || !authorization.regionMatches(true, 0, "Bearer ", 0, 7))
            throw new ApiException(401, appRequired ? "auth_required" : "AUTH_REQUIRED", "需要登录");
        Map<String, Object> claims = crypto.claims(authorization.substring(7));
        String client = string(claims, "client_type", "web");
        if (appRequired && !client.equals("app"))
            throw new ApiException(401, "app_token_required", "请通过 App 接口登录");
        long id = Long.parseLong((String) claims.get("sub"));
        Map<String, Object> user = db.one("SELECT * FROM users WHERE id=?", id);
        if (user == null || !yes(user, "enabled"))
            throw new ApiException(401, "INVALID_TOKEN", "登录凭证无效或用户已停用");
        requireClient(user, client);
        String session = string(claims, "app_session", null);
        if (session != null) {
            Map<String, Object> row =
                    db.one("SELECT * FROM app_sessions WHERE id=? AND user_id=?", session, id);
            if (row == null
                    || yes(row, "revoked")
                    || !instant(row.get("expires_at")).isAfter(clock.instant()))
                throw new ApiException(401, "invalid_token", "App 会话已退出或过期");
        }
        boolean scoped =
                client.equals("app")
                        || !"admin".equals(user.get("role"))
                                && db.count(
                                                "SELECT count(*) FROM device_bindings WHERE"
                                                        + " user_id=?",
                                                id)
                                        > 0;
        return new Principal(
                id,
                (String) user.get("username"),
                (String) user.get("role"),
                string(user, "account_type", "both"),
                client,
                session,
                number(claims, "exp", 0),
                scoped);
    }

    public Map<String, Object> login(Map<String, Object> body, boolean app) {
        Validation.fields(
                body,
                app
                        ? new String[] {
                            "username", "password", "client_type", "client", "appVersion"
                        }
                        : new String[] {"username", "password", "client_type"});
        String username = Validation.text(body, "username", 1, 64, true);
        String password = Validation.text(body, "password", 1, 1024, false);
        for (String key : List.of("client", "appVersion"))
            if (body.get(key) != null) Validation.text(body, key, 0, 64, false);
        Map<String, Object> user;
        try {
            user = authenticate(username, password);
        } catch (ApiException error) {
            if (app && error.code().equals("INVALID_CREDENTIALS"))
                throw new ApiException(401, "bad_credentials", error.getMessage());
            throw error;
        }
        String client = app ? "app" : Validation.choice(body, "client_type", "web", "web", "app");
        requireClient(user, client);
        if (app) return db.transaction(() -> issueSession(user, null));
        return map(
                "access_token",
                crypto.accessToken(number(user, "id", 0), client, null),
                "token_type",
                "bearer",
                "expires_in",
                3600,
                "user",
                select(user, "id", "username", "role", "account_type"));
    }

    public Map<String, Object> refresh(String token) {
        if (token == null || token.isEmpty() || token.length() > 256)
            throw new ApiException(401, "invalid_refresh_token", "刷新凭证无效");
        return db.transaction(
                () -> {
                    Map<String, Object> session =
                            db.one(
                                    "SELECT * FROM app_sessions WHERE refresh_hash=? FOR UPDATE",
                                    LegacyCryptography.sha256(token));
                    if (session == null
                            || yes(session, "revoked")
                            || !instant(session.get("expires_at")).isAfter(clock.instant()))
                        throw new ApiException(401, "invalid_refresh_token", "刷新凭证无效或已过期");
                    Map<String, Object> user =
                            db.one("SELECT * FROM users WHERE id=?", session.get("user_id"));
                    if (user == null || !yes(user, "enabled"))
                        throw new ApiException(401, "invalid_refresh_token", "用户不可用");
                    requireClient(user, "app");
                    return issueSession(user, (String) session.get("id"));
                });
    }

    private Map<String, Object> issueSession(Map<String, Object> user, String existing) {
        String refresh = LegacyCryptography.randomToken(48),
                sid = existing == null ? LegacyCryptography.identifier() : existing;
        if (existing == null)
            db.execute(
                    "INSERT INTO app_sessions(id,user_id,refresh_hash,revoked,expires_at) VALUES"
                            + " (?,?,?,false,?)",
                    sid,
                    user.get("id"),
                    LegacyCryptography.sha256(refresh),
                    Database.timestamp(clock.instant().plus(Duration.ofDays(7))));
        else
            db.execute(
                    "UPDATE app_sessions SET refresh_hash=? WHERE id=?",
                    LegacyCryptography.sha256(refresh),
                    sid);
        String token = crypto.accessToken(number(user, "id", 0), "app", sid);
        audit.record(
                "web",
                number(user, "id", 0),
                "app_login",
                "auth",
                number(user, "id", 0),
                null,
                null,
                map());
        return map(
                "token",
                token,
                "access_token",
                token,
                "token_type",
                "bearer",
                "expires_in",
                3600,
                "expiresIn",
                3600,
                "refresh_token",
                refresh,
                "refreshToken",
                refresh,
                "user",
                appProfile(user));
    }

    public void logout(Principal principal) {
        if (principal.sessionId() == null)
            throw new ApiException(409, "session_login_required", "请通过8082 App登录接口建立可撤销会话");
        db.transaction(
                () ->
                        db.execute(
                                "UPDATE app_sessions SET revoked=true WHERE id=? AND user_id=?",
                                principal.sessionId(),
                                principal.id()));
    }

    public long boundDevice(Principal user, boolean lock) {
        if (lock) db.one("SELECT id FROM users WHERE id=? FOR UPDATE", user.id());
        Map<String, Object> binding =
                db.one(
                        "SELECT b.device_id,d.enabled,d.device_type FROM device_bindings b JOIN"
                                + " devices d ON d.id=b.device_id WHERE b.user_id=? AND"
                                + " b.binding_status='active'",
                        user.id());
        if (binding == null) throw new ApiException(404, "BINDING_NOT_FOUND", "当前用户尚未绑定设备");
        if (!yes(binding, "enabled")) throw new ApiException(403, "DEVICE_DISABLED", "绑定设备已停用");
        return number(binding, "device_id", 0);
    }

    public boolean deviceVisible(Principal user, long deviceId) {
        if (!user.scoped()) return true;
        long own = boundDevice(user, false);
        return own == deviceId
                || db.count(
                                "SELECT count(*) FROM cone_operation_devices m JOIN cone_operations"
                                    + " o ON o.id=m.operation_id WHERE m.device_id=? AND"
                                    + " o.master_device_id=? AND o.operation_status IN"
                                    + " ('created','grouping','ready','active','returning','paused')",
                                deviceId,
                                own)
                        > 0;
    }

    public void authorizeManagement(Principal user, String path, String method) {
        if (!user.scoped()) return;
        if (path.equals("/api/v1/my-device") || path.startsWith("/api/v1/device-bindings/")) return;
        if (path.equals("/api/v1/events") && Set.of("GET", "POST").contains(method)) return;
        if (method.equals("GET") && path.matches("/api/v1/events/[0-9]+")) return;
        if (method.equals("GET")
                && (path.startsWith("/api/v1/devices")
                        || path.startsWith("/api/v1/device-statuses"))) {
            long own = boundDevice(user, false);
            if (path.matches("/api/v1/devices/[0-9]+(?:/.*)?")) {
                long id = Validation.id(path.split("/")[4]);
                if (!deviceVisible(user, id))
                    throw new ApiException(403, "DEVICE_NOT_BOUND_TO_USER", "设备不属于当前用户或其作业编组");
            }
            return;
        }
        if (path.startsWith("/api/v1/triangle-tasks")
                || path.startsWith("/api/v1/cone-operations")
                || path.startsWith("/api/v1/alarms")) {
            long own = boundDevice(user, !method.equals("GET"));
            String[] pieces = path.split("/");
            if (pieces.length > 4 && pieces[4].matches("[0-9]+")) {
                long id = Validation.id(pieces[4]);
                boolean triangle = pieces[3].equals("triangle-tasks"),
                        cone = pieces[3].equals("cone-operations");
                Map<String, Object> row =
                        db.one(
                                triangle
                                        ? "SELECT device_id FROM triangle_tasks WHERE id=?"
                                        : cone
                                                ? "SELECT master_device_id AS device_id FROM"
                                                        + " cone_operations WHERE id=?"
                                                : "SELECT device_id,cone_operation_id FROM alarms"
                                                        + " WHERE id=?",
                                id);
                if (row == null)
                    throw new ApiException(
                            404,
                            triangle
                                    ? "TASK_NOT_FOUND"
                                    : cone ? "CONE_OPERATION_NOT_FOUND" : "ALARM_NOT_FOUND",
                            "业务记录不存在");
                boolean visible = number(row, "device_id", 0) == own;
                if (!visible && !triangle && !cone && row.get("cone_operation_id") != null)
                    visible =
                            db.count(
                                            "SELECT count(*) FROM cone_operations WHERE id=? AND"
                                                    + " master_device_id=?",
                                            row.get("cone_operation_id"),
                                            own)
                                    > 0;
                if (!visible)
                    throw new ApiException(403, "DEVICE_NOT_BOUND_TO_USER", "业务记录不属于当前绑定设备");
            }
            return;
        }
        throw new ApiException(403, "APP_SCOPE_REQUIRED", "App 凭证不能访问全局管理功能");
    }

    public static Map<String, Object> publicUser(Map<String, Object> user) {
        return select(user, "id", "username", "role", "enabled", "created_at", "account_type");
    }

    public static Map<String, Object> appProfile(Map<String, Object> user) {
        return map(
                "id",
                "u-" + user.get("id"),
                "name",
                user.get("username"),
                "username",
                user.get("username"),
                "role",
                user.get("role"),
                "phone",
                null,
                "account_type",
                string(user, "account_type", "both"));
    }
}
