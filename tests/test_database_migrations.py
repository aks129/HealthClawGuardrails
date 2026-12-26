"""Alembic lifecycle and schema-upgrade contracts."""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest
import yaml
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text


ROOT = Path(__file__).resolve().parents[1]
BASELINE_REVISION = "0001_v1_8_0"


def _config(url: str) -> Config:
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "migrations"))
    config.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    config.attributes["database_url"] = url
    return config


def test_fresh_install_builds_current_schema_without_flask_app(tmp_path):
    url = f"sqlite:///{tmp_path / 'fresh.db'}"

    command.upgrade(_config(url), "head")

    engine = create_engine(url)
    schema = inspect(engine)
    tables = set(schema.get_table_names())
    assert {
        "alembic_version",
        "r6_resources",
        "audit_events",
        "context_envelopes",
        "fasten_connections",
        "fasten_jobs",
        "tenant_closures",
        "proposed_actions",
        "action_events",
        "action_confirmations",
        "cc_conversation_messages",
        "cc_conversations",
        "cc_agent_tasks",
        "agent_runs",
        "agent_tool_calls",
        "agent_run_events",
        "wearable_connections",
        "smbp_sessions",
        "telegram_bindings",
    } <= tables
    assert schema.get_pk_constraint("r6_resources")["constrained_columns"] == [
        "tenant_id",
        "resource_type",
        "id",
    ]
    assert schema.get_pk_constraint("cc_conversations")[
        "constrained_columns"
    ] == ["tenant_id", "id"]
    resource_columns = {
        column["name"]: column for column in schema.get_columns("r6_resources")
    }
    assert resource_columns["id"]["type"].length == 255
    assert "outcome_detail_code" in {
        column["name"] for column in schema.get_columns("audit_events")
    }
    engine.dispose()


def test_audit_outcome_detail_migration_is_reversible(tmp_path):
    url = f"sqlite:///{tmp_path / 'audit-outcome.db'}"
    config = _config(url)
    engine = create_engine(url)

    command.upgrade(config, "head")
    assert "outcome_detail_code" in {
        column["name"] for column in inspect(engine).get_columns("audit_events")
    }

    command.downgrade(config, "0002_current_contract")
    assert "outcome_detail_code" not in {
        column["name"] for column in inspect(engine).get_columns("audit_events")
    }

    command.upgrade(config, "head")
    assert "outcome_detail_code" in {
        column["name"] for column in inspect(engine).get_columns("audit_events")
    }
    engine.dispose()


def test_conversation_migration_backfills_legacy_tenant_transcripts(tmp_path):
    url = f"sqlite:///{tmp_path / 'conversation-backfill.db'}"
    config = _config(url)
    engine = create_engine(url)
    command.upgrade(config, "0003_audit_outcome_detail")
    with engine.begin() as connection:
        connection.execute(text(
            "INSERT INTO cc_conversation_messages "
            "(id, tenant_id, agent_id, channel, role, text, created_at) "
            "VALUES ('message-1', 'tenant-1', 'legacy-agent', 'telegram', "
            "'user', 'preserve me', CURRENT_TIMESTAMP)"
        ))

    command.upgrade(config, "head")

    with engine.connect() as connection:
        conversation = connection.execute(text(
            "SELECT id, tenant_id, created_by_surface FROM cc_conversations"
        )).mappings().one()
        message = connection.execute(text(
            "SELECT conversation_id, text FROM cc_conversation_messages"
        )).mappings().one()
    assert dict(conversation) == {
        "id": "legacy:tenant-1",
        "tenant_id": "tenant-1",
        "created_by_surface": "legacy",
    }
    assert dict(message) == {
        "conversation_id": "legacy:tenant-1",
        "text": "preserve me",
    }

    command.downgrade(config, "0003_audit_outcome_detail")
    schema = inspect(engine)
    assert "cc_conversations" not in schema.get_table_names()
    assert {"conversation_id", "request_id", "reply_to"}.isdisjoint(
        column["name"]
        for column in schema.get_columns("cc_conversation_messages")
    )
    with engine.connect() as connection:
        assert connection.execute(text(
            "SELECT text FROM cc_conversation_messages WHERE id = 'message-1'"
        )).scalar_one() == "preserve me"
    engine.dispose()


def test_agent_run_control_plane_migration_is_reversible(tmp_path):
    url = f"sqlite:///{tmp_path / 'agent-runs.db'}"
    config = _config(url)
    engine = create_engine(url)

    command.upgrade(config, "head")
    assert {
        "agent_runs", "agent_tool_calls", "agent_run_events",
        "agent_worker_presence",
    } <= set(inspect(engine).get_table_names())

    command.downgrade(config, "0004_conversation_identity")
    assert {
        "agent_runs", "agent_tool_calls", "agent_run_events",
        "agent_worker_presence",
    }.isdisjoint(inspect(engine).get_table_names())
    assert "cc_conversations" in inspect(engine).get_table_names()

    command.upgrade(config, "head")
    assert {
        "agent_runs", "agent_tool_calls", "agent_run_events",
        "agent_worker_presence",
    } <= set(inspect(engine).get_table_names())
    engine.dispose()


def test_action_confirmation_payload_digest_migration_is_reversible(tmp_path):
    url = f"sqlite:///{tmp_path / 'digest.db'}"
    config = _config(url)
    engine = create_engine(url)

    def columns():
        return {c["name"] for c in inspect(engine).get_columns("action_confirmations")}

    command.upgrade(config, "head")
    assert "payload_digest" in columns()
    command.downgrade(config, "0007_agent_worker_presence")
    assert "payload_digest" not in columns()
    command.upgrade(config, "head")
    assert "payload_digest" in columns()
    engine.dispose()


def test_record_source_migration_is_reversible_and_keeps_rows(tmp_path):
    """FHI-42: a nullable column, no backfill. A row written before the
    migration survives it with source NULL (it emits no tag), and a second
    upgrade is a no-op."""
    url = f"sqlite:///{tmp_path / 'record-source.db'}"
    config = _config(url)
    engine = create_engine(url)

    def columns():
        return {c["name"]: c for c in inspect(engine).get_columns("r6_resources")}

    command.upgrade(config, "0010_fasten_tenant_revocation")
    assert "source" not in columns()
    with engine.begin() as connection:
        connection.execute(text(
            "INSERT INTO r6_resources (id, resource_type, version_id, "
            "last_updated, resource_json, sha256, tenant_id) VALUES "
            "('pre-1', 'Condition', 1, CURRENT_TIMESTAMP, '{}', "
            "'" + "0" * 64 + "', 'tenant-1')"))

    command.upgrade(config, "head")
    column = columns()["source"]
    assert column["nullable"] is True
    assert column["type"].length == 16
    with engine.connect() as connection:
        assert connection.execute(text(
            "SELECT source FROM r6_resources WHERE id = 'pre-1'"
        )).scalar_one() is None
    command.upgrade(config, "head")  # re-run: no-op, no 'duplicate column'

    command.downgrade(config, "0010_fasten_tenant_revocation")
    assert "source" not in columns()
    command.upgrade(config, "head")
    assert "source" in columns()
    engine.dispose()


def _audit_statements_refused(engine, event_id: str) -> dict[str, bool]:
    """Try an UPDATE and a DELETE on one audit row; report which failed."""
    from sqlalchemy.exc import DBAPIError

    refused = {}
    for verb, sql in (
        ("UPDATE", "UPDATE audit_events SET agent_id = 'x' WHERE id = :i"),
        ("DELETE", "DELETE FROM audit_events WHERE id = :i"),
    ):
        try:
            with engine.begin() as connection:
                connection.execute(text(sql), {"i": event_id})
                # Roll back an allowed statement, so the row survives for the
                # next probe and the outcome is the only thing measured.
                raise _Allowed()
        except DBAPIError:
            refused[verb] = True
        except _Allowed:
            refused[verb] = False
    return refused


class _Allowed(Exception):
    pass


def _insert_audit_row(engine, event_id: str) -> None:
    with engine.begin() as connection:
        connection.execute(
            text("INSERT INTO audit_events (id, event_type, recorded) "
                 "VALUES (:i, 'read', CURRENT_TIMESTAMP)"), {"i": event_id})


def test_audit_append_only_migration_refuses_changes_and_is_reversible(tmp_path):
    """0009 installs the triggers on the Alembic path, which is the one every
    deployed database takes (the test suite's create_all path is pinned in
    tests/test_audit_rows_immutable.py).

    MUTATION: empty upgrade() in 0009 -> red on the first assertion.
    """
    url = f"sqlite:///{tmp_path / 'append-only.db'}"
    config = _config(url)
    engine = create_engine(url)

    command.upgrade(config, "head")
    _insert_audit_row(engine, "evt-1")
    assert _audit_statements_refused(engine, "evt-1") == {
        "UPDATE": True, "DELETE": True}

    command.downgrade(config, "0008_confirmation_digest")
    assert _audit_statements_refused(engine, "evt-1") == {
        "UPDATE": False, "DELETE": False}

    command.upgrade(config, "head")
    assert _audit_statements_refused(engine, "evt-1") == {
        "UPDATE": True, "DELETE": True}
    engine.dispose()


def test_every_revision_id_fits_the_alembic_version_column():
    """alembic_version.version_num is VARCHAR(32). SQLite does not enforce
    the length; Postgres does, and a longer id fails the upgrade with
    'value too long for type character varying(32)' on the first deploy
    that meets it. Found by the Postgres lane on #658, whose first id was
    39 characters and green everywhere else.

    MUTATION: rename any revision to 33 characters -> red naming it.
    """
    too_long = []
    for path in sorted((ROOT / "migrations" / "versions").glob("*.py")):
        for line in path.read_text().splitlines():
            if line.startswith("revision = "):
                rid = line.split("=", 1)[1].strip().strip("\"'")
                if len(rid) > 32:
                    too_long.append(f"{path.name}: {rid!r} is {len(rid)} chars")
    assert not too_long, "\n".join(too_long)


def test_migrations_are_explicit_and_never_delegate_to_create_all():
    migration_sources = "\n".join(
        path.read_text()
        for path in sorted((ROOT / "migrations" / "versions").glob("*.py"))
    )
    assert "create_all" not in migration_sources
    assert "reconcile_schema" not in migration_sources
    environment_source = (ROOT / "migrations" / "env.py").read_text()
    assert "import main" not in environment_source
    assert "from main import" not in environment_source


def test_initialize_database_runs_alembic_on_the_app_engine(monkeypatch):
    from main import create_app, initialize_database
    from models import db

    flask_app = create_app(
        {
            "TESTING": True,
            "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
        }
    )
    monkeypatch.setattr(db, "create_all", lambda: pytest.fail("create_all called"))

    revision = initialize_database(flask_app)

    with flask_app.app_context():
        schema = inspect(db.engine)
        assert "r6_resources" in schema.get_table_names()
        assert schema.get_pk_constraint("r6_resources")[
            "constrained_columns"
        ] == ["tenant_id", "resource_type", "id"]
    assert revision == "0016_caller_settings"


def test_legacy_environment_flag_cannot_run_ddl_during_factory(monkeypatch):
    import main

    monkeypatch.setenv("HEALTHCLAW_LEGACY_BOOT", "1")
    monkeypatch.setattr(
        main,
        "run_legacy_boot_tasks",
        lambda _app: pytest.fail("mutable lifecycle ran during create_app"),
    )

    main.create_app(
        {
            "TESTING": True,
            "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
        }
    )


def test_deploy_configs_run_migrations_before_web_processes():
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text())
    services = compose["services"]
    assert services["migrate"]["command"] == ["flask", "--app", "main", "init-db"]
    assert services["fhir-mcp-guardrails"]["depends_on"]["migrate"] == {
        "condition": "service_completed_successfully"
    }
    assert services["seed-demo"]["depends_on"]["migrate"] == {
        "condition": "service_completed_successfully"
    }
    assert "careagents-worker" in services
    # Compose picks each CareAgents role the way production does: by
    # CARE_ROLE alone, through the image's own CMD dispatch. A `command:`
    # override would bypass that dispatch, so a regression in it could never
    # be reproduced locally (#276).
    for name, role in (("careagents", "web"), ("careagents-worker", "worker")):
        assert f"CARE_ROLE={role}" in services[name]["environment"]
        assert "command" not in services[name], (
            f"{name} overrides the image CMD, bypassing the CARE_ROLE dispatch")
    assert any(
        value.startswith("CARE_RUN_WORKER_STALE_SECONDS=")
        for value in services["careagents-worker"]["environment"])
    dockerfile = (ROOT / "deploy/careagents/Dockerfile").read_text()
    assert "python -m careagents.healthcheck" in dockerfile
    assert "CARE_ROLE')=='worker'" not in dockerfile

    # The live values are settings on the Railway service, which no test here
    # can read. docs/development.md records them; this holds the record.
    # MUTATION: swap the two commands, split them into two elements, or put
    # `;` for `&&` in that block -> red.
    blocks = re.findall(
        r"```toml\n(\s*# Railway settings for the Flask app\n.*?)```",
        (ROOT / "docs/development.md").read_text(), re.S)
    assert len(blocks) == 1, "docs/development.md must record the settings once"
    railway = blocks[0]
    assert "preDeployCommand" in railway
    # Migration must run before seeding. They are chained in ONE preDeploy
    # command because Railway's preDeployCommand accepts at most one element —
    # a multi-element array is a config parse error that fails the deploy.
    assert railway.index("flask --app main init-db") < railway.index(
        "flask --app main seed-demo --tenant-id desktop-demo"
    )
    import tomllib
    pre = tomllib.loads(railway)["deploy"]["preDeployCommand"]
    assert pre == ["flask --app main init-db && "
                   "flask --app main seed-demo --tenant-id desktop-demo"]
    assert "SEED_DEMO_TENANT" not in railway


def test_postgres_fresh_install_and_v1_8_upgrade_path():
    """Exercise both operator paths against a disposable CI database."""
    url = os.environ.get("MIGRATION_TEST_DATABASE_URL", "")
    if not url.startswith(("postgresql://", "postgres://")):
        pytest.skip("MIGRATION_TEST_DATABASE_URL is not configured for Postgres")
    if url.startswith("postgres://"):
        url = url.replace("postgres://", "postgresql://", 1)

    config = _config(url)
    engine = create_engine(url)
    with engine.begin() as connection:
        connection.execute(text("DROP SCHEMA public CASCADE"))
        connection.execute(text("CREATE SCHEMA public"))

    try:
        # A completely new deployment reaches the current schema.
        command.upgrade(config, "head")
        command.check(config)
        schema = inspect(engine)
        assert schema.get_pk_constraint("r6_resources")[
            "constrained_columns"
        ] == ["tenant_id", "resource_type", "id"]
        assert {
            col["name"]: getattr(col["type"], "length", None)
            for col in schema.get_columns("fasten_jobs")
        }["task_id"] == 255
        # 0009's plpgsql trigger, not only the SQLite one, refuses both verbs.
        _insert_audit_row(engine, "pg-evt-1")
        assert _audit_statements_refused(engine, "pg-evt-1") == {
            "UPDATE": True, "DELETE": True}

        # Rehearse an existing v1.8 deployment at the compatibility baseline
        # before the former boot-time schema_sync changes. The contract
        # migration must preserve data while adding/widening known fields.
        with engine.begin() as connection:
            connection.execute(text("DROP SCHEMA public CASCADE"))
            connection.execute(text("CREATE SCHEMA public"))
        command.upgrade(config, BASELINE_REVISION)
        with engine.begin() as connection:
            connection.execute(
                text(
                    """
                    INSERT INTO r6_resources
                        (id, resource_type, version_id, last_updated,
                         resource_json, sha256, tenant_id)
                    VALUES
                        ('legacy-id', 'Patient', 1, NOW(), '{}',
                         repeat('0', 64), 'legacy-tenant');
                    """
                )
            )
        command.upgrade(config, "head")
        command.check(config)

        schema = inspect(engine)
        assert schema.get_pk_constraint("r6_resources")[
            "constrained_columns"
        ] == ["tenant_id", "resource_type", "id"]
        r6_columns = {
            col["name"]: getattr(col["type"], "length", None)
            for col in schema.get_columns("r6_resources")
        }
        assert r6_columns["id"] == 255
        assert {"curation_state", "quality_score", "review_needed",
                "source"} <= set(r6_columns)
        assert r6_columns["source"] == 16
        fasten_columns = {
            col["name"]: getattr(col["type"], "length", None)
            for col in schema.get_columns("fasten_connections")
        }
        assert fasten_columns["org_connection_id"] == 255
        assert {
            "webhook_verified_at",
            "agent_token_issued_at",
            "enrollment_proof_hash",
            "enrollment_expires_at",
        } <= set(fasten_columns)
        with engine.connect() as connection:
            assert connection.execute(
                text("SELECT resource_json FROM r6_resources")
            ).scalar_one() == "{}"
            # FHI-42: no backfill. The legacy row keeps no source.
            assert connection.execute(
                text("SELECT source FROM r6_resources")
            ).scalar_one() is None
        # A second run over the migrated database is a no-op.
        command.upgrade(config, "head")
        command.check(config)
    finally:
        with engine.begin() as connection:
            connection.execute(text("DROP SCHEMA public CASCADE"))
            connection.execute(text("CREATE SCHEMA public"))
        engine.dispose()


def test_legacy_create_all_database_is_adopted_not_recreated(tmp_path):
    """THE PROD UPGRADE PATH: every deployed database predating #103 was built
    by db.create_all() and has real tables but NO alembic_version. Running the
    baseline migration against it dies with 'table already exists' (found live:
    the compose migrate service failed exactly this way on a reused volume).
    upgrade_database() must detect that state, STAMP the baseline, and then
    upgrade to head — 0002 reconciles drift idempotently (inspects first)."""
    from r6.database_migrations import upgrade_database
    import main as main_module  # registers every model on db.metadata
    from models import db

    main_module.register_model_metadata()
    url = f"sqlite:///{tmp_path / 'legacy.db'}"
    engine = create_engine(url)
    db.metadata.create_all(engine)  # what every pre-Alembic deploy did at boot

    inspector = inspect(engine)
    assert "r6_resources" in inspector.get_table_names()
    assert "alembic_version" not in inspector.get_table_names()

    revision = upgrade_database(engine)  # must NOT raise 'already exists'

    assert revision == "0016_caller_settings"
    inspector = inspect(engine)
    assert "alembic_version" in inspector.get_table_names()
    # And it must be repeatable (deploys run it every release).
    assert upgrade_database(engine) == "0016_caller_settings"


def test_pre_v1_8_database_missing_baseline_tables_is_adopted(tmp_path):
    """A database built by an older ``db.create_all()`` has fewer tables than
    the v1.8.0 baseline (found live: a dev SQLite file with 11 tables). It
    lacks ``proposed_actions`` and ``audit_events.outcome_detail_code``, and
    an interrupted earlier run left an EMPTY ``alembic_version`` behind.
    Stamping it at 0001 as-is made 0002 die with NoSuchTableError on
    ``proposed_actions``. upgrade_database() must reach head with every
    baseline table present."""
    from r6.database_migrations import upgrade_database

    url = f"sqlite:///{tmp_path / 'pre-v1-8.db'}"
    command.upgrade(_config(url), BASELINE_REVISION)
    engine = create_engine(url)
    with engine.begin() as connection:
        for table in (
            "action_confirmations", "action_events", "proposed_actions",
            "smbp_sessions",
        ):
            connection.execute(text(f"DROP TABLE {table}"))
        connection.execute(text("DELETE FROM alembic_version"))
    inspector = inspect(engine)
    assert set(inspector.get_table_names()) == {
        "alembic_version", "r6_resources", "audit_events",
        "context_envelopes", "context_items", "fasten_connections",
        "fasten_jobs", "cc_agent_tasks", "cc_conversation_messages",
        "telegram_bindings", "wearable_connections",
    }
    assert "outcome_detail_code" not in {
        column["name"] for column in inspector.get_columns("audit_events")
    }

    revision = upgrade_database(engine)

    assert revision == "0016_caller_settings"
    inspector = inspect(engine)
    assert {
        "action_confirmations", "action_events", "proposed_actions",
        "smbp_sessions",
    } <= set(inspector.get_table_names())
    assert "outcome_detail_code" in {
        column["name"] for column in inspector.get_columns("audit_events")
    }
    engine.dispose()


def test_pre_w0_sqlite_database_with_unnamed_pk_upgrades(tmp_path):
    """A pre-W0 SQLite deployment (docker-compose default) has r6_resources
    with an UNNAMED single-column primary key, VARCHAR(64) id, and nullable
    tenant_id. 0002 must rebuild it to the composite identity without dying on
    'No such constraint' (found live: compose migrate failed exactly here on a
    reused volume)."""
    from r6.database_migrations import upgrade_database
    import main as main_module
    from models import db

    main_module.register_model_metadata()
    url = f"sqlite:///{tmp_path / 'pre-w0.db'}"
    engine = create_engine(url)
    # Realistic legacy state: the complete schema the old boot path built,
    # with r6_resources swapped for its pre-W0 shape (single unnamed PK,
    # 64-char id, nullable tenant). A DB missing whole baseline tables is
    # covered by test_pre_v1_8_database_missing_baseline_tables_is_adopted.
    db.metadata.create_all(engine)
    with engine.begin() as c:
        c.execute(text("DROP TABLE r6_resources"))
        c.execute(text(
            "CREATE TABLE r6_resources ("
            " id VARCHAR(64) NOT NULL PRIMARY KEY,"
            " resource_type VARCHAR(64) NOT NULL,"
            " tenant_id VARCHAR(64),"
            " resource_json TEXT NOT NULL,"
            " version_id INTEGER,"
            " last_updated DATETIME)"
        ))
        c.execute(text(
            "INSERT INTO r6_resources (id, resource_type, tenant_id,"
            " resource_json, version_id) VALUES"
            " ('p1', 'Patient', 't1', '{}', 1)"
        ))

    revision = upgrade_database(engine)
    assert revision == "0016_caller_settings"

    inspector = inspect(engine)
    pk = inspector.get_pk_constraint("r6_resources")
    assert pk["constrained_columns"] == ["tenant_id", "resource_type", "id"]
    # Data survives the rebuild.
    with engine.connect() as c:
        rows = list(c.execute(text("SELECT id, tenant_id FROM r6_resources")))
    assert rows == [("p1", "t1")]


def test_legacy_create_all_upgrade_on_configured_database():
    """The prod-down bug: a create_all-era database (real tables, no
    alembic_version) must be ADOPTED, not re-created. Runs against whatever
    SQLALCHEMY_DATABASE_URI is configured — the Postgres CI lane exercises the
    real Railway scenario; elsewhere it uses a temp SQLite file."""
    import tempfile
    from r6.database_migrations import upgrade_database
    import main as main_module
    from models import db

    main_module.register_model_metadata()

    url = os.environ.get("SQLALCHEMY_DATABASE_URI", "")
    is_pg = url.startswith(("postgresql://", "postgres://"))
    if is_pg:
        engine = create_engine(url.replace("postgres://", "postgresql://", 1))
        with engine.begin() as c:
            c.execute(text("DROP SCHEMA public CASCADE"))
            c.execute(text("CREATE SCHEMA public"))
        cleanup = engine
    else:
        tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        tmp.close()
        engine = create_engine(f"sqlite:///{tmp.name}")
        cleanup = None

    try:
        db.metadata.create_all(engine)  # pre-Alembic boot path
        assert "alembic_version" not in inspect(engine).get_table_names()

        revision = upgrade_database(engine)  # must not raise "already exists"

        assert revision == "0016_caller_settings"
        assert "alembic_version" in inspect(engine).get_table_names()
        assert upgrade_database(engine) == "0016_caller_settings"  # idempotent
        assert inspect(engine).get_pk_constraint("r6_resources")[
            "constrained_columns"
        ] == ["tenant_id", "resource_type", "id"]
    finally:
        if cleanup is not None:
            with cleanup.begin() as c:
                c.execute(text("DROP SCHEMA public CASCADE"))
                c.execute(text("CREATE SCHEMA public"))
        engine.dispose()


def test_tenant_closure_migration_is_reversible(tmp_path):
    """0010 creates the tenant-wide disconnect record that every Fasten
    ingest path checks; without it the first disconnect 500s in production.

    MUTATION: empty upgrade() in 0010 -> red on the first assertion.
    """
    url = f"sqlite:///{tmp_path / 'revocation.db'}"
    config = _config(url)
    engine = create_engine(url)

    command.upgrade(config, "head")
    schema = inspect(engine)
    assert "tenant_closures" in schema.get_table_names()
    assert schema.get_pk_constraint("tenant_closures")[
        "constrained_columns"] == ["tenant_id"]

    command.downgrade(config, "0009_audit_append_only")
    assert "tenant_closures" not in inspect(
        engine).get_table_names()

    command.upgrade(config, "head")
    assert "tenant_closures" in inspect(engine).get_table_names()
    engine.dispose()
