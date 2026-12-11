"""Export the reviewed Alembic history as deterministic JDBC migrations, offline only."""
from contextlib import redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'backend'))


def exports():
    from alembic import command
    from alembic.config import Config
    from app.db.base import Base
    import app.models  # noqa: F401
    from sqlalchemy.dialects import postgresql
    capture = io.StringIO()
    config = Config(str(ROOT / 'backend/alembic.ini'), stdout=capture)
    config.set_main_option('script_location', str(ROOT / 'backend/alembic'))
    with redirect_stdout(capture):
        command.upgrade(config, 'head', sql=True)
    chunks = re.split(r'^-- Running upgrade .*? -> (\w+)\s*$', capture.getvalue(), flags=re.M)
    if len(chunks) != 25:
        raise RuntimeError('Unexpected legacy migration inventory')
    result, migrations = {}, []
    for index in range(1, len(chunks), 2):
        version, source = chunks[index], chunks[index + 1]
        source = re.sub(r'^UPDATE alembic_version .*?;\s*$', '', source, flags=re.M)
        source = re.sub(r'^INSERT INTO alembic_version .*?;\s*$', '', source, flags=re.M)
        source = re.sub(r'^COMMIT;\s*$', '', source, flags=re.M)
        source = source.replace('CREATE EXTENSION IF NOT EXISTS postgis;', '')
        source = '-- Preserved from backend/alembic; do not edit an applied migration.\n' + source.strip() + '\n'
        name = version + '.sql'
        result[name] = source
        migrations.append(dict(version=version, resource=name, sha256=hashlib.sha256(source.encode()).hexdigest()))
    types = {'BIGINT': 'int8', 'INTEGER': 'int4', 'FLOAT': 'float8', 'BOOLEAN': 'bool',
             'TEXT': 'text', 'JSONB': 'jsonb', 'BYTEA': 'bytea', 'TIMESTAMP WITH TIME ZONE': 'timestamptz'}
    tables = {}
    for table in sorted(Base.metadata.tables.values(), key=lambda value: value.name):
        columns = {}
        for column in table.columns:
            name = str(column.type.compile(dialect=postgresql.dialect())).upper()
            udt = 'varchar' if name.startswith('VARCHAR') else 'geometry' if name.startswith('GEOMETRY') else types[name]
            columns[column.name] = dict(type=udt, nullable=column.nullable)
            if udt == 'varchar':
                columns[column.name]['max_length'] = column.type.length
            if udt == 'geometry':
                columns[column.name].update(srid=column.type.srid, geometry_type=column.type.geometry_type.upper())
        tables[table.name] = dict(columns=columns, constraints=sorted(str(item.name) for item in table.constraints if item.name),
                                 indexes=sorted(str(item.name) for item in table.indexes if item.name))
    result['manifest.json'] = json.dumps(dict(migrations=migrations, tables=tables), ensure_ascii=False, indent=2) + '\n'
    return result


def main():
    output = ROOT / 'backend-java/src/main/resources/db/migration'
    expected = exports()
    if sys.argv[1:] == ['--check']:
        if not all((output / name).is_file() and (output / name).read_text() == content for name, content in expected.items()):
            raise SystemExit('FAIL: Java migration resources differ from the legacy SQL history or model contract.')
        print('PASS: 12 SQL migrations and schema contract match the legacy backend; no database access.')
    elif sys.argv[1:]:
        raise SystemExit('Usage: export_java_schema.py [--check]')
    else:
        output.mkdir(parents=True, exist_ok=True)
        for name, content in expected.items():
            (output / name).write_text(content)
        print(f'Exported 12 SQL migrations and {len(json.loads(expected["manifest.json"])["tables"])} table contracts; no database access.')


if __name__ == '__main__':
    main()
