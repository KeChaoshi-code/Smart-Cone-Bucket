package cn.riskplatform.persistence;

import cn.riskplatform.common.Json;

import org.postgresql.util.PGobject;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.datasource.DataSourceTransactionManager;
import org.springframework.transaction.support.*;

import java.sql.*;
import java.time.*;
import java.util.*;
import java.util.function.Supplier;

import javax.sql.DataSource;

/** Parameterized SQL and explicit transactions over the existing schema. No DDL. */
public final class Database {
    private final JdbcTemplate jdbc;
    private final TransactionTemplate transactions;

    public Database(DataSource source) {
        jdbc = new JdbcTemplate(source);
        jdbc.setQueryTimeout(10);
        transactions = new TransactionTemplate(new DataSourceTransactionManager(source));
        transactions.setTimeout(15);
    }

    public <T> T transaction(Supplier<T> operation) {
        return transactions.execute(status -> operation.get());
    }

    public void afterCommit(Runnable callback) {
        if (!TransactionSynchronizationManager.isSynchronizationActive())
            throw new IllegalStateException("A publication requires an active transaction");
        TransactionSynchronizationManager.registerSynchronization(
                new TransactionSynchronization() {
                    @Override
                    public void afterCommit() {
                        callback.run();
                    }
                });
    }

    public List<Map<String, Object>> rows(String sql, Object... parameters) {
        return jdbc.query(
                sql,
                (result, rowNumber) -> {
                    Map<String, Object> row = new LinkedHashMap<>();
                    ResultSetMetaData columns = result.getMetaData();
                    for (int i = 1; i <= columns.getColumnCount(); i++)
                        row.put(columns.getColumnLabel(i), value(result.getObject(i)));
                    return row;
                },
                parameters);
    }

    public Map<String, Object> one(String sql, Object... parameters) {
        List<Map<String, Object>> results = rows(sql, parameters);
        return results.isEmpty() ? null : results.getFirst();
    }

    public long count(String sql, Object... parameters) {
        Number result = jdbc.queryForObject(sql, Number.class, parameters);
        return result == null ? 0 : result.longValue();
    }

    public int execute(String sql, Object... parameters) {
        return jdbc.update(sql, parameters);
    }

    public static Timestamp timestamp(Instant value) {
        return value == null ? null : Timestamp.from(value);
    }

    private static Object value(Object raw) throws SQLException {
        if (raw instanceof PGobject value && Set.of("json", "jsonb").contains(value.getType()))
            return value.getValue() == null ? null : Json.parse(value.getValue());
        if (raw instanceof Timestamp value) return value.toInstant().toString();
        if (raw instanceof OffsetDateTime value) return value.toInstant().toString();
        if (raw instanceof java.sql.Array value) return Arrays.asList((Object[]) value.getArray());
        return raw;
    }
}
