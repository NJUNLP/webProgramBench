"""Table identifiers shared by static analysis and the public database contract."""


def table_catalog(document):
    """Index the exported tables by the schema-qualified SQLAlchemy table key."""
    database = document.get("database") or {}
    if isinstance(database, str):
        database = {"name": database}
    engine = str(database.get("engine") or "postgresql").lower()
    default_schema = database.get("schema") or (
        database.get("name") if engine in {"mysql", "mariadb"} else None
    ) or ("main" if engine == "sqlite" else "public")

    tables = document.get("tables")
    if isinstance(tables, list):
        entries = ((table.get("name") if isinstance(table, dict) else None, table) for table in tables)
    elif isinstance(tables, dict):
        entries = tables.items()
    else:
        raise ValueError("schema tables must be an object or an array")

    catalog = {}
    for name, table in entries:
        if not isinstance(table, dict):
            raise ValueError("table entry must be an object")
        if not isinstance(name, str) or not name.strip():
            raise ValueError("table entry is missing a name")
        schema = table.get("schema")
        if isinstance(tables, dict) and "." in name:
            identifier = name
        else:
            identifier = f"{schema or default_schema}.{name}"
        if identifier in catalog:
            raise ValueError(f"duplicate schema-qualified table: {identifier}")
        catalog[identifier] = table
    return catalog


def business_table_names(document, catalog):
    excluded = set((document.get("meta") or {}).get("non_business_tables", ()))
    business = set()
    for identifier, table in catalog.items():
        name = table.get("name") or identifier.rsplit(".", 1)[-1]
        lower = name.lower()
        if identifier in excluded or name in excluded:
            continue
        if (
            lower.startswith("_") and "migration" in lower
            or lower in {"migration_versions", "schema_migrations", "knex_migrations", "sequelize_meta"}
            or lower.endswith(("_migrations", "_migration"))
        ):
            continue
        business.add(identifier)
    return business


def check_table_references(entries, allowed, field):
    for entry in entries or ():
        table = entry.get("table") if isinstance(entry, dict) else entry
        if isinstance(table, str) and table not in allowed:
            raise ValueError(f"{field}: {table!r} is not in schema_tables; use the exact schema.table identifier")
