"""Local SQLite authority for complete batches of resource loans."""

from __future__ import annotations

import fcntl
import hashlib
import json
import sqlite3
import time
from collections import defaultdict
from contextlib import contextmanager
from pathlib import Path

from .lending import incompatible

SCHEMA_VERSION = 2
DATABASE_URL = "WCS_RESOURCE_DATABASE_URL"


def open_ledger(settings, identity, **options):
    state = settings.path("WCS_RESOURCE_STATE_DIR")
    if settings.values.get(DATABASE_URL):
        from .postgres_ledger import PostgresLedger

        return PostgresLedger(state, identity, settings.require(DATABASE_URL), **options)
    return Ledger(state, identity, **options)


class WaitingConnection(sqlite3.Connection):
    """Retry SQLite writer competition without a deadline; signals stay interruptible."""

    def execute(self, *args, **kwargs):
        while True:
            try:
                return super().execute(*args, **kwargs)
            except sqlite3.OperationalError as exc:
                if getattr(exc, "sqlite_errorcode", 0) & 255 != sqlite3.SQLITE_BUSY:
                    raise
                time.sleep(0.05)

    def commit(self):
        while True:
            try:
                return super().commit()
            except sqlite3.OperationalError as exc:
                if getattr(exc, "sqlite_errorcode", 0) & 255 != sqlite3.SQLITE_BUSY:
                    raise
                time.sleep(0.05)


class ResourceError(RuntimeError):
    def __init__(self, code, message, *, data=None, conflict=False):
        super().__init__(message)
        self.code, self.data, self.conflict = code, data, conflict


def local_identity(client):
    base = client.api.base_url
    if base != "http+docker://localhost" and not base.startswith("unix://"):
        raise ResourceError(
            "local_daemon_required", "Rendering requires a local Unix Docker daemon"
        )
    try:
        host = Path("/etc/machine-id").read_text().strip()
        daemon = client.info()["ID"]
        if not host or not daemon:
            raise ValueError()
        return {"host": host, "daemon": daemon}
    except Exception as exc:
        raise ResourceError(
            "docker_observation_failed",
            "Cannot verify local host and Docker Engine identity",
        ) from exc


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def decode_batch(row):
    return {"workspace": row["workspace"], "phase": row["phase"], **json.loads(row["payload"])}


def initialize_schema(execute, identity, policy, *, borrowing_id="INTEGER PRIMARY KEY"):
    statements = [
        "CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
        "CREATE TABLE batches (workspace TEXT PRIMARY KEY, phase TEXT NOT NULL CHECK(phase IN ('preparing','prepared','reserved','closing','released')), payload TEXT NOT NULL)",
        "CREATE TABLE resources (id TEXT PRIMARY KEY, kind TEXT NOT NULL, scope TEXT NOT NULL, key TEXT NOT NULL, attributes TEXT NOT NULL, UNIQUE(kind,scope,key))",
        f"CREATE TABLE borrowings (id {borrowing_id}, workspace TEXT NOT NULL REFERENCES batches(workspace) ON DELETE CASCADE, resource_id TEXT NOT NULL REFERENCES resources(id), project TEXT NOT NULL, service TEXT, usage TEXT NOT NULL, access TEXT, target TEXT, details TEXT NOT NULL)",
        "CREATE INDEX borrowings_batch ON borrowings(workspace)",
        "CREATE INDEX borrowings_resource ON borrowings(resource_id)",
    ]
    for statement in statements:
        execute(statement)
    for key, value in [
        ("schema", SCHEMA_VERSION),
        ("identity", identity),
        ("policy", policy),
    ]:
        execute("INSERT INTO metadata VALUES ($1,$2)", (key, encoded(value)))


class Ledger:
    schema_versions = (1, SCHEMA_VERSION)

    def __init__(
        self,
        state_dir: Path,
        identity: dict,
        *,
        policy=None,
        create=False,
        readonly=False,
    ):
        self.readonly = readonly
        self.state_dir = state_dir
        self.path = state_dir / "ledger.sqlite3"
        if not create and not self.path.is_file():
            raise ResourceError(
                "reservation_not_found", f"No existing ledger at {self.path}"
            )
        if create:
            state_dir.mkdir(parents=True, exist_ok=True)
        # Serialize file creation as well as schema initialization. An existing
        # empty or unrelated database must not be silently treated as a new one.
        if readonly:
            self._open(identity, policy, False)
        else:
            with self.target_lock("__ledger_initialization__"):
                self._open(identity, policy, create)

    def execute(self, query, params=()):
        # SQLite treats $1-style parameters as named bindings.
        return self.db.execute(query, {str(i): value for i, value in enumerate(params, 1)})

    def _open(self, identity, policy, create):
        existed = self.path.exists()
        # mode=rw avoids silently replacing a missing database on release.
        uri = (
            str(self.path)
            if create
            else self.path.as_uri() + ("?mode=ro" if self.readonly else "?mode=rw")
        )
        try:
            self.db = sqlite3.connect(
                uri,
                uri=not create,
                timeout=0,
                isolation_level=None,
                factory=WaitingConnection,
            )
            self.db.row_factory = sqlite3.Row
            # Foreign keys are checked before committing a schema migration.
            self.execute("PRAGMA foreign_keys=OFF")
            with self.transaction(readonly=self.readonly):
                tables = {
                    r[0]
                    for r in self.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    )
                }
                if not tables:
                    if not create or existed or self.readonly:
                        raise ResourceError(
                            "ledger_schema_mismatch",
                            "Existing ledger has no supported schema",
                        )
                    self._initialize(identity, policy)
                elif not {"metadata", "batches", "resources", "borrowings"}.issubset(
                    tables
                ):
                    raise ResourceError(
                        "ledger_schema_mismatch",
                        "Unsupported ledger schema; no automatic rebuild",
                    )
                self._check_metadata(identity, policy)
            self.execute("PRAGMA foreign_keys=ON")
        except sqlite3.Error as exc:
            if hasattr(self, "db"):
                self.db.close()
            raise ResourceError(
                "ledger_failed", "Cannot open or initialize resource ledger"
            ) from exc
        except ValueError as exc:
            self.db.close()
            raise ResourceError(
                "ledger_schema_mismatch",
                "Ledger metadata is invalid; no automatic rebuild",
            ) from exc
        except BaseException:
            if hasattr(self, "db"):
                self.db.close()
            raise

    def _check_metadata(self, identity, policy):
        meta = {
            row["key"]: json.loads(row["value"])
            for row in self.execute("SELECT * FROM metadata")
        }
        if meta.get("schema") not in self.schema_versions:
            raise ResourceError("ledger_schema_mismatch", "Unsupported ledger schema version")
        if meta.get("identity") != identity:
            raise ResourceError("ledger_identity_mismatch", "Ledger belongs to another host or Docker Engine")
        if meta["schema"] == 1 and not self.readonly:
            self._migrate()
        if not self.readonly and policy is not None and meta.get("policy") != json.loads(encoded(policy)):
            if self.execute("SELECT 1 FROM batches WHERE phase != 'released' LIMIT 1").fetchone():
                raise ResourceError(
                    "ledger_configuration_mismatch", "Allocation policy differs while reservations remain active",
                )
            self.execute("UPDATE metadata SET value=$1 WHERE key=$2", (encoded(policy), "policy"))

    @property
    def in_transaction(self):
        return self.db.in_transaction

    def policy(self):
        return json.loads(self.execute("SELECT value FROM metadata WHERE key='policy'").fetchone()["value"])

    def _initialize(self, identity, policy):
        initialize_schema(self.execute, identity, policy)

    def _migrate(self):
        self.execute(
            "CREATE TABLE batches_v2 (workspace TEXT PRIMARY KEY, phase TEXT NOT NULL CHECK(phase IN ('preparing','prepared','reserved','closing','released')), payload TEXT NOT NULL)"
        )
        self.execute("INSERT INTO batches_v2 SELECT * FROM batches")
        self.execute("DROP TABLE batches")
        self.execute("ALTER TABLE batches_v2 RENAME TO batches")
        if self.execute("PRAGMA foreign_key_check").fetchone():
            raise ResourceError(
                "ledger_schema_mismatch", "Ledger foreign keys are invalid"
            )
        self.execute(
            "UPDATE metadata SET value=$1 WHERE key='schema'", (encoded(SCHEMA_VERSION),)
        )

    def close(self):
        self.db.close()

    @contextmanager
    def transaction(self, *, readonly=False):
        try:
            self.execute("BEGIN" if readonly else "BEGIN IMMEDIATE")
            yield
            self.db.commit()
        except BaseException as exc:
            if self.db.in_transaction:
                self.db.rollback()
            if isinstance(exc, sqlite3.Error):
                raise ResourceError(
                    "ledger_busy" if "locked" in str(exc) else "ledger_failed",
                    "Resource ledger transaction failed; retry after checking the ledger",
                ) from exc
            raise

    @contextmanager
    def target_lock(self, workspace, *, shared=False):
        directory = self.state_dir / "locks"
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / (
            hashlib.sha256(str(workspace).encode()).hexdigest() + ".lock"
        )
        with path.open("a+b") as stream:
            fcntl.flock(stream, fcntl.LOCK_SH if shared else fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(stream, fcntl.LOCK_UN)

    def batches(self):
        """Read registered paths without creating a database or changing schema."""
        return [decode_batch(row) for row in self.execute('SELECT * FROM batches ORDER BY workspace')]

    def batch(self, workspace):
        row = self.execute(
            "SELECT * FROM batches WHERE workspace=$1", (str(workspace),)
        ).fetchone()
        return decode_batch(row) if row else None

    def graph(self, workspace=None):
        where, parameters = (
            ("WHERE workspace=$1", (str(workspace),))
            if workspace is not None
            else ("", ())
        )
        uses = [
            dict(r)
            for r in self.execute(
                f"SELECT * FROM borrowings {where} ORDER BY id", parameters
            )
        ]
        for use in uses:
            use.pop("id")
            use["details"] = json.loads(use["details"])
        ids = {u["resource_id"] for u in uses}
        resources = []
        for r in self.execute("SELECT * FROM resources ORDER BY kind,key"):
            if r["id"] in ids:
                resource = dict(r)
                resource["attributes"] = json.loads(resource["attributes"])
                resources.append(resource)
        return resources, uses

    def reserve(self, workspace, payload, resources, uses):
        """Caller holds the ledger write transaction through selection and insertion."""
        if not self.in_transaction:
            raise ResourceError(
                "ledger_failed",
                "Reservation requires the allocation writer transaction",
            )
        current = self.batch(workspace)
        if current and current["phase"] != "released":
            raise ResourceError(
                "destination_in_use", "An active batch already owns this workspace"
            )
        from .dependencies import validate_providers
        validate_providers(self, payload.get('dependencies', {}))
        previous, previous_uses = self.graph()
        for use in uses:
            if use["usage"] != "reference":
                continue
            for owner in previous_uses:
                if (
                    owner["resource_id"] == use["resource_id"]
                    and owner["usage"] == "create"
                ):
                    provider = self.batch(owner["workspace"])
                    if provider["phase"] != "reserved":
                        raise ResourceError(
                            "provider_unavailable",
                            "External provider is not reserved",
                            conflict=True,
                        )
        all_resources = previous + resources
        all_uses = previous_uses + [{**u, "workspace": str(workspace)} for u in uses]
        uses_by_id = {}
        for use in all_uses:
            uses_by_id.setdefault(use["resource_id"], []).append(use)
        for i, left in enumerate(all_resources):
            lu = uses_by_id.get(left["id"], [])
            # For identical IDs across separate plans, project/usage ownership must
            # be compared too; the aggregated uses retain both owners.
            for right in all_resources[i + 1 :]:
                ru = uses_by_id.get(right["id"], [])
                if incompatible(left, lu, right, ru):
                    raise ResourceError(
                        "resource_conflict",
                        f"Incompatible {left['kind']}: {left['key']} / {right['key']}",
                        conflict=True,
                        data={"conflicts": [{"planned": left, "existing": right}]},
                    )
            if left["kind"] in (
                "project",
                "container",
                "network",
                "volume",
                "ip_address",
                "host_port",
            ):
                if incompatible(left, lu, left, lu):
                    raise ResourceError(
                        "resource_conflict",
                        f"Multiple owners request {left['kind']} {left['key']}",
                        conflict=True,
                        data={"conflicts": [{"planned": left, "existing": left}]},
                    )
        if current:
            self.execute("DELETE FROM batches WHERE workspace=$1", (str(workspace),))
        self.execute(
            "INSERT INTO batches VALUES ($1,$2,$3)",
            (str(workspace), "preparing", encoded(payload)),
        )
        # A forward external reference must not erase its creator's metadata.
        resources = sorted(
            resources, key=lambda r: bool(r["attributes"].get("external"))
        )
        for resource in resources:
            self.execute(
                "INSERT INTO resources VALUES ($1,$2,$3,$4,$5) ON CONFLICT DO NOTHING",
                (
                    resource["id"],
                    resource["kind"],
                    resource["scope"],
                    resource["key"],
                    encoded(resource["attributes"]),
                ),
            )
        for u in uses:
            self.execute(
                "INSERT INTO borrowings(workspace,resource_id,project,service,usage,access,target,details) VALUES ($1,$2,$3,$4,$5,$6,$7,$8)",
                (
                    str(workspace),
                    u["resource_id"],
                    u["project"],
                    u["service"],
                    u["usage"],
                    u.get("access"),
                    u.get("target"),
                    encoded(u["details"]),
                ),
            )

    def confirm(self, workspace, phase, payload):
        with self.transaction():
            if (
                self.execute(
                    "UPDATE batches SET phase=$1,payload=$2 WHERE workspace=$3 AND phase != 'released'",
                    (phase, encoded(payload), str(workspace)),
                ).rowcount
                != 1
            ):
                raise ResourceError(
                    "reservation_not_found", "Reservation no longer exists"
                )

    def _borrowed_consumers(self, workspace=None, project=None):
        for row in self.execute(
            """
            SELECT DISTINCT owner.workspace AS provider_workspace, other.workspace, other.project,
                            other.resource_id, owner.project AS provider_project
            FROM borrowings owner JOIN borrowings other ON owner.resource_id=other.resource_id
            WHERE owner.usage='create' AND other.workspace != owner.workspace
              AND (CAST($1 AS TEXT) IS NULL OR owner.workspace=$1)
              AND (CAST($2 AS TEXT) IS NULL OR owner.project=$2)
            """,
            (workspace, project),
        ):
            blocker = dict(row)
            yield blocker.pop('provider_workspace'), blocker

    @staticmethod
    def _dependency_consumers(batches):
        for consumer in batches:
            if consumer['phase'] == 'released':
                continue
            for alias, dependency in consumer.get('dependencies', {}).items():
                if dependency['directory'] != consumer['workspace']:
                    yield dependency['directory'], {
                        'workspace': consumer['workspace'], 'dependency': alias,
                        'references': dependency['references'],
                    }

    def consumer_blockers(self, workspace, project=None, *, references=True):
        workspace = str(workspace)
        rows = [blocker for _, blocker in self._borrowed_consumers(workspace, project)]
        if references:
            rows.extend(blocker for provider, blocker in self._dependency_consumers(self.batches())
                        if provider == workspace)
        return rows

    def consumer_blockers_by_workspace(self, batches):
        result = defaultdict(list)
        for provider, blocker in self._borrowed_consumers():
            result[provider].append(blocker)
        for provider, blocker in self._dependency_consumers(batches):
            result[provider].append(blocker)
        return result

    def begin_closing(self, workspace):
        with self.transaction():
            batch = self.batch(workspace)
            if batch is None or batch["phase"] not in ("reserved", "closing"):
                raise ResourceError(
                    "invalid_reservation_state", "Workspace cannot begin closing"
                )
            blockers = self.consumer_blockers(workspace)
            if blockers:
                raise ResourceError(
                    "consumer_conflict",
                    "Other batches borrow these resources",
                    data={"blockers": blockers},
                    conflict=True,
                )
            self.execute(
                "UPDATE batches SET phase='closing' WHERE workspace=$1",
                (str(workspace),),
            )

    def release(self, workspace, observer, *, cancel=False):
        """Observer is read only and must raise on incomplete observation."""
        batch = self.batch(workspace)
        if batch is None:
            raise ResourceError(
                "reservation_not_found", f"No reservation for {workspace}"
            )
        if batch["phase"] == "released":
            return {
                "directory": str(workspace),
                "reservation_state": "released",
                "already_released": True,
                "released_resources": [],
                "released_borrowings_count": 0,
            }
        resources, uses = self.graph(workspace)
        blockers = observer(batch, resources, uses)
        with self.transaction():
            current = self.batch(workspace)
            if current != batch:
                raise ResourceError(
                    "render_recovery_required", "Batch changed during release"
                )
            blockers += self.consumer_blockers(workspace)
            if blockers:
                raise ResourceError(
                    "release_blocked",
                    "Docker objects or other batches still depend on this reservation",
                    data={"directory": str(workspace), "blockers": blockers},
                    conflict=True,
                )
            self.execute(
                "DELETE FROM borrowings WHERE workspace=$1", (str(workspace),)
            )
            self.execute(
                "DELETE FROM resources WHERE NOT EXISTS(SELECT 1 FROM borrowings WHERE borrowings.resource_id=resources.id)"
            )
            if cancel:
                self.execute(
                    "DELETE FROM batches WHERE workspace=$1", (str(workspace),)
                )
            else:
                self.execute(
                    "UPDATE batches SET phase='released',payload='{}' WHERE workspace=$1",
                    (str(workspace),),
                )
        return {
            "directory": str(workspace),
            "reservation_state": "released",
            "already_released": False,
            "released_resources": [r["id"] for r in resources],
            "released_borrowings_count": len(uses),
        }
