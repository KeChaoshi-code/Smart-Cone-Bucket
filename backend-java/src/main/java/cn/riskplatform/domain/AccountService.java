package cn.riskplatform.domain;

import static cn.riskplatform.common.Json.*;

import cn.riskplatform.audit.AuditLog;
import cn.riskplatform.common.*;
import cn.riskplatform.persistence.Database;
import cn.riskplatform.security.*;

import java.util.*;

public final class AccountService {
    private final Database db;
    private final AuditLog audit;

    public AccountService(Database db, AuditLog audit) {
        this.db = db;
        this.audit = audit;
    }

    public boolean initializationRequired() {
        return db.count("SELECT count(*) FROM users") == 0;
    }

    public List<Map<String, Object>> list(Principal user, int limit, int offset) {
        user.requireAdministrator();
        return db.rows(
                "SELECT id,username,role,enabled,created_at,account_type FROM users ORDER BY id"
                        + " DESC LIMIT ? OFFSET ?",
                limit,
                offset);
    }

    public Map<String, Object> create(
            Principal user, Map<String, Object> body, boolean firstAdmin) {
        if (!firstAdmin) user.requireAdministrator();
        Validation.fields(
                body,
                firstAdmin
                        ? new String[] {"username", "password", "confirm_password"}
                        : new String[] {
                            "username", "password", "confirm_password", "role", "account_type"
                        });
        String username = Validation.text(body, "username", 1, 64, true);
        if (!username.matches("(?U)[\\w.-]+")) throw ApiException.invalid("用户名格式无效");
        String password = Validation.text(body, "password", 5, 1024, false);
        if (!password.equals(body.get("confirm_password")))
            throw ApiException.invalid("两次输入的密码不一致");
        String role =
                firstAdmin
                        ? "admin"
                        : Validation.choice(body, "role", "viewer", "admin", "operator", "viewer");
        String purpose =
                firstAdmin
                        ? "web"
                        : Validation.choice(body, "account_type", "both", "web", "app", "both");
        if (purpose.equals("app") && !role.equals("viewer"))
            throw ApiException.invalid("App账号不能拥有平台管理角色");
        return db.transaction(
                () -> {
                    if (firstAdmin) {
                        db.one("SELECT pg_advisory_xact_lock(?)", 78043061001001L);
                        if (!initializationRequired())
                            throw new ApiException(409, "SETUP_COMPLETED", "系统已有账号，请使用已有账号登录");
                    }
                    if (db.count("SELECT count(*) FROM users WHERE username=?", username) > 0)
                        throw new ApiException(409, "USERNAME_EXISTS", "用户名已存在，请换一个用户名");
                    Map<String, Object> created =
                            db.one(
                                    "INSERT INTO"
                                        + " users(username,password_hash,role,account_type,enabled)"
                                        + " VALUES (?,?,?,?,true) RETURNING"
                                        + " id,username,role,account_type,enabled,created_at",
                                    username,
                                    LegacyCryptography.passwordHash(password),
                                    role,
                                    purpose);
                    audit.record(
                            user,
                            firstAdmin ? "initialized" : "created",
                            "user",
                            number(created, "id", 0),
                            null,
                            map("role", role, "account_type", purpose));
                    return created;
                });
    }
}
