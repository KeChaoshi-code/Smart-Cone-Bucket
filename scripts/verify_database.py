"""Read-only live PostGIS / migration checks. Does not print the database URL."""

from pathlib import Path
import sys

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root / "backend" if (root / "backend").is_dir() else root))


def verify_connection(connection) -> dict:
    from sqlalchemy import inspect, text
    from sqlalchemy.schema import CheckConstraint, UniqueConstraint
    from geoalchemy2 import Geometry
    from app.db.base import Base
    from app import models  # noqa: F401

    def require(condition, message):
        if not condition:
            raise ValueError(message)

    require(connection.scalar(text("SELECT 1")) == 1, "Connection query failed")
    version = connection.scalar(text("SELECT PostGIS_Version()"))
    require(bool(version), "PostGIS is unavailable")
    from alembic.config import Config
    from alembic.script import ScriptDirectory
    head = ScriptDirectory.from_config(Config(str(root / 'backend/alembic.ini'))).get_current_head()
    require(connection.scalar(text("SELECT version_num FROM alembic_version")) == head, "Migration revision mismatch")
    inspector = inspect(connection)
    require(set(Base.metadata.tables) | {"alembic_version"} <= set(inspector.get_table_names()), "Required tables missing")
    for table in Base.metadata.tables.values():
        columns = {item["name"]: item for item in inspector.get_columns(table.name)}
        require(set(table.columns.keys()) == set(columns), f"{table.name}: columns mismatch")
        require(inspector.get_pk_constraint(table.name)["constrained_columns"] == list(table.primary_key.columns.keys()), f"{table.name}: primary key mismatch")
        for column in table.columns:
            require(columns[column.name]["nullable"] == column.nullable, f"{table.name}: nullability mismatch")
            if isinstance(column.type, Geometry):
                actual = connection.execute(text("SELECT type, srid FROM geometry_columns WHERE f_table_schema=current_schema() AND f_table_name=:table AND f_geometry_column=:column"), {"table": table.name, "column": column.name}).one()
                require(actual.type == column.type.geometry_type and actual.srid == column.type.srid, f"{table.name}: geometry type/SRID mismatch")
        actual_checks = {item["name"] for item in inspector.get_check_constraints(table.name)}
        actual_uniques = {item["name"]: item["column_names"] for item in inspector.get_unique_constraints(table.name)}
        actual_fks = {item["name"]: item for item in inspector.get_foreign_keys(table.name)}
        for constraint in table.constraints:
            if isinstance(constraint, CheckConstraint):
                require(constraint.name in actual_checks, f"{table.name}: CHECK missing")
            if isinstance(constraint, UniqueConstraint):
                require(actual_uniques.get(constraint.name) == list(constraint.columns.keys()), f"{table.name}: UNIQUE mismatch")
        for fk in table.foreign_key_constraints:
            actual = actual_fks.get(fk.name)
            require(actual is not None, f"{table.name}: FK missing")
            require(actual["constrained_columns"] == list(fk.columns.keys()) and actual["referred_table"] == fk.referred_table.name and actual["referred_columns"] == [item.column.name for item in fk.elements], f"{table.name}: FK target mismatch")
            require(actual.get("options", {}).get("ondelete") == "RESTRICT", f"{table.name}: FK deletion rule mismatch")
            if fk.onupdate:
                require(actual.get('options', {}).get('onupdate') == fk.onupdate, f'{table.name}: FK update rule mismatch')
        actual_indexes = {item["name"]: item for item in inspector.get_indexes(table.name)}
        for index in table.indexes:
            actual = actual_indexes.get(index.name)
            require(actual is not None and actual["column_names"] == list(index.columns.keys()), f"{table.name}: index mismatch")
            require(bool(actual["unique"]) == bool(index.unique), f"{table.name}: index uniqueness mismatch")
            if index.dialect_options["postgresql"].get("where") is not None:
                require(bool(actual.get("dialect_options", {}).get("postgresql_where")), f"{table.name}: partial index predicate missing")
            expected_method = index.dialect_options["postgresql"].get("using") or "btree"
            require(actual.get("dialect_options", {}).get("postgresql_using", "btree") == expected_method, f"{table.name}: index access method mismatch")
    return {
        "database": connection.scalar(text("SELECT current_database()")),
        "user": connection.scalar(text("SELECT current_user")),
        "postgresql": connection.scalar(text("SHOW server_version")),
        "postgis": version,
    }


def main() -> None:
    try:
        from app.db.session import get_engine
    except ImportError:
        raise SystemExit("Database dependencies missing; install backend/requirements.txt") from None
    try:
        engine = get_engine()
        with engine.connect() as connection:
            result = verify_connection(connection)
            print("PASS: connection, all business tables, PK/FK/UNIQUE/CHECK, Geometry/SRID and index methods")
            print("PostgreSQL:", result["postgresql"])
            print("PostGIS:", result["postgis"])
    except Exception:
        # Driver exceptions may contain sensitive connection information.
        raise SystemExit("Database verification failed; check connectivity, PostGIS and migration without sharing credentials") from None


if __name__ == "__main__":
    main()
