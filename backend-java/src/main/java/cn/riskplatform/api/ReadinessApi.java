package cn.riskplatform.api;

import static cn.riskplatform.common.Json.*;

import cn.riskplatform.config.RuntimeIdentity;
import cn.riskplatform.persistence.*;

import org.springframework.dao.DataAccessException;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.*;

/** Liveness remains independent of the DB; readiness requires every listener and the schema. */
@RestController
public final class ReadinessApi {
    private final RuntimeIdentity runtime;
    private final Database db;
    private final String expected = new SchemaMigrations().head();

    public ReadinessApi(RuntimeIdentity runtime, Database db) {
        this.runtime = runtime;
        this.db = db;
    }

    @GetMapping("/ready")
    public ResponseEntity<byte[]> ready() {
        if (!runtime.ready()) return Http.json(503, map("status", "starting"));
        try {
            var revisions = db.rows("SELECT version_num FROM alembic_version");
            if (revisions.size() != 1 || !expected.equals(revisions.getFirst().get("version_num")))
                return Http.json(503, map("status", "unavailable"));
            return Http.json(map("status", "ready"));
        } catch (DataAccessException failure) {
            return Http.json(503, map("status", "unavailable"));
        }
    }
}
