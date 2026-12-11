package cn.riskplatform;

import cn.riskplatform.audit.AuditLog;
import cn.riskplatform.common.*;
import cn.riskplatform.config.*;
import cn.riskplatform.domain.*;
import cn.riskplatform.persistence.*;

import org.springframework.context.annotation.AnnotationConfigApplicationContext;

import java.io.Console;
import java.nio.file.Path;
import java.util.*;

/** Runs without HTTP listeners, background workers or Python dependencies. */
final class PlatformCommand {
    private PlatformCommand() {}

    static boolean handle(String[] args) {
        if (args.length == 0
                || !Set.of(
                                "--database-check",
                                "--migrate",
                                "--version",
                                "--alarm-sweep",
                                "--init-admin")
                        .contains(args[0])) return false;
        try {
            if (args.length != 1)
                throw new IllegalArgumentException("This command accepts no additional arguments");
            SchemaMigrations migrations = new SchemaMigrations();
            if (args[0].equals("--version"))
                System.out.println(
                        "risk-platform-backend 1.0.0 / Java "
                                + Runtime.version().feature()
                                + " / schema "
                                + migrations.head());
            else {
                PlatformSettings settings =
                        new PlatformSettings(
                                Path.of(System.getProperty("risk.project-root", "."))
                                        .toAbsolutePath()
                                        .normalize(),
                                System.getenv());
                if (args[0].equals("--migrate")) migrations.migrate(settings);
                else migrations.check(settings);
                if (args[0].equals("--alarm-sweep")) {
                    try (var context =
                            new AnnotationConfigApplicationContext(CoreConfiguration.class)) {
                        System.out.println(
                                "PASS: alarm observations evaluated for "
                                        + context.getBean(AlarmMaintenance.class).sweep()
                                        + " enabled devices; no motor commands issued.");
                    }
                } else if (args[0].equals("--init-admin")) {
                    Map<String, Object> body;
                    Console console = System.console();
                    if (console == null) {
                        byte[] source = System.in.readNBytes(16385);
                        if (source.length > 16384)
                            throw new IllegalArgumentException(
                                    "Administrator input exceeds 16 KiB");
                        body = Json.object(source);
                    } else {
                        String username = console.readLine("管理员用户名：");
                        char[] password = console.readPassword("密码："),
                                confirmation = console.readPassword("再次输入：");
                        if (username == null || password == null || confirmation == null)
                            throw new IllegalArgumentException("Administrator setup cancelled");
                        body =
                                Json.map(
                                        "username",
                                        username,
                                        "password",
                                        new String(password),
                                        "confirm_password",
                                        new String(confirmation));
                        Arrays.fill(password, '\0');
                        Arrays.fill(confirmation, '\0');
                    }
                    settings.secret();
                    try (var source = new CoreConfiguration().dataSource(settings)) {
                        Database db = new Database(source);
                        Map<String, Object> created =
                                new AccountService(db, new AuditLog(db)).create(null, body, true);
                        System.out.println(
                                "PASS: initial web administrator created; user ID "
                                        + created.get("id"));
                    }
                } else
                    System.out.println(
                            "PASS: database "
                                    + (args[0].equals("--migrate")
                                            ? "migrations applied atomically"
                                            : "schema checked read-only")
                                    + "; revision "
                                    + migrations.head());
            }
        } catch (Exception error) {
            // SQL/driver exception messages may contain passwords or connection URLs.
            System.err.println(
                    error instanceof IllegalStateException
                                    || error instanceof IllegalArgumentException
                                    || error instanceof ApiException
                            ? error.getMessage()
                            : "Database operation failed ("
                                    + error.getClass().getSimpleName()
                                    + "); check private configuration, database availability and"
                                    + " PostGIS installation.");
            System.exit(1);
        }
        return true;
    }
}
