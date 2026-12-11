package cn.riskplatform.persistence;

import static cn.riskplatform.common.Json.*;

import cn.riskplatform.common.Json;
import cn.riskplatform.config.PlatformSettings;

import org.springframework.core.io.ClassPathResource;
import org.springframework.jdbc.datasource.init.ScriptUtils;

import java.io.*;
import java.nio.charset.StandardCharsets;
import java.security.*;
import java.sql.*;
import java.util.*;

/** Explicit, transactional PostgreSQL migrations; application startup never performs DDL. */
public final class SchemaMigrations {
    private static final String HISTORY = "risk_schema_history";
    private final List<Map<String, Object>> migrations;
    private final Map<String, Object> tables;

    public SchemaMigrations() {
        Map<String, Object> manifest =
                object(Json.parse(new String(resource("manifest.json"), StandardCharsets.UTF_8)));
        migrations = objects(manifest.get("migrations"));
        tables = object(manifest.get("tables"));
        if (migrations.isEmpty() || tables.isEmpty())
            throw new IllegalStateException("Schema manifest is empty");
        if (tables.keySet().stream().anyMatch(table -> !table.matches("[a-z][a-z0-9_]+")))
            throw new IllegalStateException("Schema manifest has an invalid table name");
        Set<String> seen = new HashSet<>();
        for (Map<String, Object> migration : migrations) {
            String version = (String) migration.get("version");
            if (!version.matches("[0-9]{4}_[a-z0-9_]+")
                    || !seen.add(version)
                    || !migration.get("resource").equals(version + ".sql")
                    || !checksum(resource(version + ".sql")).equals(migration.get("sha256")))
                throw new IllegalStateException("Migration resource checksum is invalid");
        }
    }

    public String head() {
        return (String) migrations.getLast().get("version");
    }

    public int size() {
        return migrations.size();
    }

    public String connectionInitSql(String schema) {
        if (!schema.matches("[a-z][a-z0-9_]{0,62}"))
            throw new IllegalArgumentException("Invalid database schema configuration");
        String required =
                String.join(",", tables.keySet().stream().map(table -> "'" + table + "'").toList());
        return "SET TIME ZONE 'UTC'; SET search_path TO \""
                + schema
                + "\",public; DO $risk$ BEGIN IF (SELECT count(*) FROM pg_catalog.pg_class c JOIN"
                + " pg_catalog.pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='"
                + schema
                + "' AND c.relkind IN ('r','p') AND c.relname IN ("
                + required
                + "))<>"
                + tables.size()
                + " THEN RAISE EXCEPTION 'Configured risk schema is incomplete'; END IF; END;"
                + " $risk$;";
    }

    private static byte[] resource(String name) {
        try (InputStream input = new ClassPathResource("db/migration/" + name).getInputStream()) {
            return input.readAllBytes();
        } catch (IOException error) {
            throw new IllegalStateException("Migration resource is unavailable");
        }
    }

    private static String checksum(byte[] value) {
        try {
            return HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(value));
        } catch (NoSuchAlgorithmException impossible) {
            throw new IllegalStateException("SHA-256 is unavailable");
        }
    }

    public static String schema(PlatformSettings settings) {
        String value = settings.get("RISK_DATABASE_SCHEMA", "public");
        if (!value.matches("[a-z][a-z0-9_]{0,62}"))
            throw new IllegalArgumentException("Invalid database schema configuration");
        return value;
    }

    public static Connection connect(PlatformSettings settings) throws SQLException {
        var configured = settings.database();
        Properties properties = new Properties();
        properties.setProperty("user", configured.user());
        properties.setProperty("password", configured.password());
        properties.setProperty("connectTimeout", "5");
        properties.setProperty("socketTimeout", "65");
        properties.setProperty("ApplicationName", "risk-platform-schema");
        return DriverManager.getConnection(configured.url(), properties);
    }

    private static void prepare(Connection connection, String schema, boolean write)
            throws SQLException {
        connection.setReadOnly(!write);
        connection.setAutoCommit(false);
        execute(connection, "SET LOCAL lock_timeout='5s'");
        execute(connection, "SET LOCAL statement_timeout='60s'");
        execute(connection, "SET LOCAL TIME ZONE 'UTC'");
        execute(connection, "SET LOCAL search_path TO \"" + schema + "\",public");
        if (!exists(connection, "SELECT 1 FROM pg_namespace WHERE nspname=?", schema))
            throw new IllegalStateException("Configured database schema does not exist");
        if (!exists(connection, "SELECT 1 FROM pg_extension WHERE extname='postgis'"))
            throw new IllegalStateException(
                    "PostGIS must first be installed by the database administrator");
    }

    public void check(PlatformSettings settings) throws SQLException {
        try (Connection connection = connect(settings)) {
            String schema = schema(settings);
            prepare(connection, schema, false);
            if (!head().equals(legacyVersion(connection, schema)))
                throw new IllegalStateException(
                        "Database migrations are pending; run scripts/java_backend.sh migrate");
            verifyHistory(connection, schema, migrations.size());
            verifyStructure(connection, schema);
            connection.rollback();
        }
    }

    public void migrate(PlatformSettings settings) throws SQLException {
        try (Connection connection = connect(settings)) {
            String schema = schema(settings);
            prepare(connection, schema, true);
            execute(connection, "SELECT pg_advisory_xact_lock(78043061001002)");
            String legacy = legacyVersion(connection, schema);
            int applied = 0;
            if (legacy != null) {
                applied = -1;
                for (int index = 0; index < migrations.size(); index++)
                    if (legacy.equals(migrations.get(index).get("version"))) applied = index + 1;
                if (applied < 0)
                    throw new IllegalStateException(
                            "Unrecognized legacy schema revision; no migrations applied");
            } else if (exists(
                    connection,
                    "SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE"
                            + " n.nspname=? AND c.relkind IN ('r','p','v','m','f') AND NOT EXISTS"
                            + " (SELECT 1 FROM pg_depend d WHERE d.classid='pg_class'::regclass AND"
                            + " d.objid=c.oid AND d.deptype='e')",
                    schema))
                throw new IllegalStateException(
                        "Nonempty schema has no recognized migration history; no migrations"
                                + " applied");
            verifyHistory(connection, schema, applied);
            if (applied == migrations.size()) verifyStructure(connection, schema);
            execute(
                    connection,
                    "CREATE TABLE IF NOT EXISTS risk_schema_history(version varchar(64) PRIMARY"
                        + " KEY,checksum varchar(64) NOT NULL,installed_at timestamptz NOT NULL"
                        + " DEFAULT clock_timestamp(),origin varchar(16) NOT NULL CHECK(origin IN"
                        + " ('legacy','java')))");
            if (legacy == null)
                execute(
                        connection,
                        "CREATE TABLE alembic_version(version_num varchar(32) PRIMARY KEY)");
            for (int index = 0; index < migrations.size(); index++) {
                Map<String, Object> migration = migrations.get(index);
                String version = (String) migration.get("version");
                if (index >= applied) {
                    ScriptUtils.executeSqlScript(
                            connection,
                            new ClassPathResource("db/migration/" + migration.get("resource")));
                    execute(connection, "DELETE FROM alembic_version");
                    execute(
                            connection,
                            "INSERT INTO alembic_version(version_num) VALUES (?)",
                            version);
                }
                execute(
                        connection,
                        "INSERT INTO risk_schema_history(version,checksum,origin) VALUES (?,?,?) ON"
                                + " CONFLICT(version) DO NOTHING",
                        version,
                        migration.get("sha256"),
                        index < applied ? "legacy" : "java");
            }
            verifyStructure(connection, schema);
            verifyHistory(connection, schema, migrations.size());
            connection.commit();
        }
    }

    private String legacyVersion(Connection connection, String schema) throws SQLException {
        if (!relation(connection, schema, "alembic_version")) return null;
        try (Statement statement = connection.createStatement();
                ResultSet rows =
                        statement.executeQuery("SELECT version_num FROM alembic_version")) {
            if (!rows.next()) throw new IllegalStateException("Legacy migration history is empty");
            String version = rows.getString(1);
            if (rows.next())
                throw new IllegalStateException("Multiple legacy migration heads are unsupported");
            return version;
        }
    }

    private void verifyHistory(Connection connection, String schema, int applied)
            throws SQLException {
        if (!relation(connection, schema, HISTORY)) return;
        Map<String, String> stored = new HashMap<>();
        try (Statement statement = connection.createStatement();
                ResultSet rows =
                        statement.executeQuery(
                                "SELECT version,checksum FROM risk_schema_history")) {
            while (rows.next()) stored.put(rows.getString(1), rows.getString(2));
        }
        if (stored.size() != applied)
            throw new IllegalStateException("Migration history does not match the legacy revision");
        for (int index = 0; index < applied; index++)
            if (!migrations
                    .get(index)
                    .get("sha256")
                    .equals(stored.get(migrations.get(index).get("version"))))
                throw new IllegalStateException(
                        "Applied migration checksum has changed; no migrations applied");
    }

    private void verifyStructure(Connection connection, String schema) throws SQLException {
        for (var entry : tables.entrySet()) {
            String table = entry.getKey();
            Map<String, Object> expected = object(entry.getValue()),
                    columns = object(expected.get("columns"));
            Map<String, Map<String, Object>> actual = new HashMap<>();
            try (PreparedStatement statement =
                    connection.prepareStatement(
                            "SELECT column_name,udt_name,is_nullable,character_maximum_length FROM"
                                    + " information_schema.columns WHERE table_schema=? AND"
                                    + " table_name=?")) {
                statement.setString(1, schema);
                statement.setString(2, table);
                try (ResultSet rows = statement.executeQuery()) {
                    while (rows.next()) {
                        Map<String, Object> column =
                                map(
                                        "type",
                                        rows.getString(2),
                                        "nullable",
                                        "YES".equals(rows.getString(3)));
                        if (rows.getString(2).equals("varchar"))
                            column.put("max_length", rows.getObject(4));
                        actual.put(rows.getString(1), column);
                    }
                }
            }
            for (var column : columns.entrySet()) {
                Map<String, Object> found = actual.get(column.getKey());
                if (found != null && "geometry".equals(found.get("type")))
                    try (PreparedStatement statement =
                            connection.prepareStatement(
                                    "SELECT srid,type FROM geometry_columns WHERE f_table_schema=?"
                                            + " AND f_table_name=? AND f_geometry_column=?")) {
                        parameters(statement, new Object[] {schema, table, column.getKey()});
                        try (ResultSet rows = statement.executeQuery()) {
                            if (rows.next()) {
                                found.put("srid", rows.getInt(1));
                                found.put("geometry_type", rows.getString(2));
                            }
                        }
                    }
                if (!column.getValue().equals(found))
                    throw new IllegalStateException(
                            "Database column contract differs: " + table + "." + column.getKey());
            }
            for (Object name : (List<?>) expected.get("constraints"))
                if (!exists(
                        connection,
                        "SELECT 1 FROM pg_constraint c JOIN pg_class t ON t.oid=c.conrelid JOIN"
                                + " pg_namespace n ON n.oid=t.relnamespace WHERE n.nspname=? AND"
                                + " t.relname=? AND c.conname=? AND c.convalidated",
                        schema,
                        table,
                        name))
                    throw new IllegalStateException("Database constraint is missing: " + name);
            for (Object name : (List<?>) expected.get("indexes"))
                if (!exists(
                        connection,
                        "SELECT 1 FROM pg_index i JOIN pg_class t ON t.oid=i.indrelid JOIN pg_class"
                            + " x ON x.oid=i.indexrelid JOIN pg_namespace n ON n.oid=t.relnamespace"
                            + " WHERE n.nspname=? AND t.relname=? AND x.relname=? AND i.indisvalid"
                            + " AND i.indisready",
                        schema,
                        table,
                        name))
                    throw new IllegalStateException("Database index is missing: " + name);
        }
    }

    private static boolean relation(Connection connection, String schema, String name)
            throws SQLException {
        return exists(
                connection,
                "SELECT 1 FROM information_schema.tables WHERE table_schema=? AND table_name=?",
                schema,
                name);
    }

    private static boolean exists(Connection connection, String sql, Object... arguments)
            throws SQLException {
        try (PreparedStatement statement = connection.prepareStatement(sql)) {
            parameters(statement, arguments);
            try (ResultSet rows = statement.executeQuery()) {
                return rows.next();
            }
        }
    }

    private static void execute(Connection connection, String sql, Object... arguments)
            throws SQLException {
        try (PreparedStatement statement = connection.prepareStatement(sql)) {
            parameters(statement, arguments);
            statement.execute();
        }
    }

    private static void parameters(PreparedStatement statement, Object[] arguments)
            throws SQLException {
        for (int index = 0; index < arguments.length; index++)
            statement.setObject(index + 1, arguments[index]);
    }
}
