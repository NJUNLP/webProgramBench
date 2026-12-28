"""Public Agent contracts, ported from V2 scripts/develop/taskcontract.py.

Full adapter exports stay authoritative; projections expose only the V2 fields.
"""
from pathlib import Path
import re

from jinja2 import Environment, StrictUndefined

from AutoTestSuiteV2.shared.lib_table_catalog import table_catalog


TASK_DIRECTORY = '/workspace/task'
TASK_README = f'{TASK_DIRECTORY}/README.md'
ENDPOINTS = 'endpoints.json'
DATABASE_CONTRACTS = 'database_schema.json'


def render_agent_prompt(inputs, *, include_live_reference=True):
    template = Path(__file__).with_name('agent-v2.md').read_text(encoding='utf-8')
    environment = Environment(undefined=StrictUndefined, trim_blocks=True, keep_trailing_newline=True)
    # Manual execution of an experiment prepared before input snapshots used both contracts.
    legacy = not inputs.is_dir()
    return environment.from_string(template).render(
        include_endpoints=legacy or (inputs / ENDPOINTS).is_file(),
        include_database_contracts=legacy or (inputs / DATABASE_CONTRACTS).is_file(),
        include_live_reference=include_live_reference,
    )


FORMAT_TYPE_TO_UDT = {
    "bigint": "int8",
    "bigserial": "int8",
    "integer": "int4",
    "int": "int4",
    "serial": "int4",
    "smallint": "int2",
    "smallserial": "int2",
    "boolean": "bool",
    "character varying": "varchar",
    "character": "bpchar",
    "double precision": "float8",
    "real": "float4",
    "numeric": "numeric",
    "decimal": "numeric",
    "money": "money",
    "text": "text",
    "citext": "citext",
    "uuid": "uuid",
    "bytea": "bytea",
    "inet": "inet",
    "cidr": "cidr",
    "macaddr": "macaddr",
    "macaddr8": "macaddr8",
    "json": "json",
    "jsonb": "jsonb",
    "xml": "xml",
    "date": "date",
    "time without time zone": "time",
    "time with time zone": "timetz",
    "timestamp without time zone": "timestamp",
    "timestamp with time zone": "timestamptz",
    "interval": "interval",
    "tsvector": "tsvector",
    "tsquery": "tsquery",
    "point": "point",
    "line": "line",
    "lseg": "lseg",
    "box": "box",
    "path": "path",
    "polygon": "polygon",
    "circle": "circle",
    "name": "name",
    "oid": "oid",
    "bit": "bit",
    "bit varying": "varbit",
    "pg_lsn": "pg_lsn",
}


def _bare_typname(base: str) -> str:
    """Extract the last identifier of a possibly schema-qualified, possibly
    quoted display name, preserving its original case."""
    tokens = [a or b.strip() for a, b in re.findall(r'"([^"]*)"|([^."]+)', base)]
    tokens = [token for token in tokens if token]
    return tokens[-1] if tokens else base


def format_type_to_udt(format_type: str) -> str:
    """Map a pg_catalog format_type() string to the internal udt_name."""
    base = re.sub(r"\(.*?\)", "", format_type).strip()
    is_array = base.endswith("[]")
    if is_array:
        base = base[:-2]
    mapped = FORMAT_TYPE_TO_UDT.get(base.lower())
    if mapped is None:
        # User-defined (enum/composite) or uncommon type: the typname keeps its
        # original case; only schema qualification and quoting are dropped.
        mapped = _bare_typname(base)
    return f"_{mapped}" if is_array else mapped


def convert_endpoints(document: dict) -> dict:
    """Explode the rich endpoint export into (method, path) contract entries."""
    pairs: set[tuple[str, str]] = set()
    for endpoint in document["endpoints"]:
        path = endpoint.get("path")
        methods = endpoint.get("methods")
        if not isinstance(path, str) or not path:
            raise ValueError("endpoint entry is missing a path")
        if not isinstance(methods, list) or not methods:
            raise ValueError(f"endpoint {path} has no methods")
        for method in methods:
            pairs.add((str(method), path))
    return {
        "endpoints": [
            {"method": method, "path": path} for method, path in sorted(pairs, key=lambda p: (p[1], p[0]))
        ]
    }


def convert_schema(document: dict) -> dict:
    """Reduce the full schema export to name/udt_name columns + primary keys."""
    tables: dict[str, dict] = {}
    for key, table in table_catalog(document).items():
        tables[key] = {
            "table_name": key,
            "columns": [
                {"name": column["name"], "udt_name": format_type_to_udt(column["type"])}
                for column in table.get("columns", [])
            ],
            "primary_keys": list(table.get("primary_key") or []),
        }
    return {"tables": tables}
