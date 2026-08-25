"""Create the frozen paper-research source-of-truth ledger.

Revision ID: 20260825_0001
Revises: None
"""

import sqlalchemy as sa
from alembic import op

revision = "20260825_0001"
down_revision = None
branch_labels = None
depends_on = None


_APPEND_ONLY_TABLES = (
    "broker_event",
    "audit_log",
    "kill_switch_event",
    "candidate",
    "market_snapshot",
    "option_leg_snapshot",
)


def _create_immutability_guards() -> None:
    op.execute(
        """
        CREATE FUNCTION spreadfinder_reject_all_mutations()
        RETURNS trigger LANGUAGE plpgsql AS $function$
        BEGIN
            RAISE EXCEPTION '% is append-only', TG_TABLE_NAME USING ERRCODE = '55000';
        END;
        $function$
        """
    )
    for table_name in _APPEND_ONLY_TABLES:
        op.execute(
            f"""
            CREATE TRIGGER {table_name}_append_only
            BEFORE UPDATE OR DELETE ON {table_name}
            FOR EACH ROW EXECUTE FUNCTION spreadfinder_reject_all_mutations()
            """
        )

    op.execute(
        """
        CREATE FUNCTION spreadfinder_guard_strategy_version()
        RETURNS trigger LANGUAGE plpgsql AS $function$
        BEGIN
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'strategy_version rows cannot be deleted' USING ERRCODE = '55000';
            END IF;
            IF NEW.id IS DISTINCT FROM OLD.id
               OR NEW.strategy_identifier IS DISTINCT FROM OLD.strategy_identifier
               OR NEW.human_name IS DISTINCT FROM OLD.human_name
               OR NEW.semantic_version IS DISTINCT FROM OLD.semantic_version
               OR NEW.canonical_configuration::text IS DISTINCT FROM OLD.canonical_configuration::text
               OR NEW.configuration_hash IS DISTINCT FROM OLD.configuration_hash
               OR NEW.paper_only IS DISTINCT FROM OLD.paper_only
               OR NEW.management_policy_identifier IS DISTINCT FROM OLD.management_policy_identifier
               OR NEW.code_commit IS DISTINCT FROM OLD.code_commit
               OR NEW.data_contract_version IS DISTINCT FROM OLD.data_contract_version
               OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
                RAISE EXCEPTION 'strategy_version identity and configuration are immutable'
                    USING ERRCODE = '55000';
            END IF;
            RETURN NEW;
        END;
        $function$
        """
    )
    op.execute(
        """
        CREATE TRIGGER strategy_version_immutable
        BEFORE UPDATE OR DELETE ON strategy_version
        FOR EACH ROW EXECUTE FUNCTION spreadfinder_guard_strategy_version()
        """
    )

    op.execute(
        """
        CREATE FUNCTION spreadfinder_guard_risk_policy_version()
        RETURNS trigger LANGUAGE plpgsql AS $function$
        BEGIN
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'risk_policy_version rows cannot be deleted' USING ERRCODE = '55000';
            END IF;
            IF NEW.id IS DISTINCT FROM OLD.id
               OR NEW.policy_identifier IS DISTINCT FROM OLD.policy_identifier
               OR NEW.semantic_version IS DISTINCT FROM OLD.semantic_version
               OR NEW.canonical_configuration::text IS DISTINCT FROM OLD.canonical_configuration::text
               OR NEW.configuration_hash IS DISTINCT FROM OLD.configuration_hash
               OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
                RAISE EXCEPTION 'risk_policy_version identity and configuration are immutable'
                    USING ERRCODE = '55000';
            END IF;
            RETURN NEW;
        END;
        $function$
        """
    )
    op.execute(
        """
        CREATE TRIGGER risk_policy_version_immutable
        BEFORE UPDATE OR DELETE ON risk_policy_version
        FOR EACH ROW EXECUTE FUNCTION spreadfinder_guard_risk_policy_version()
        """
    )

    op.execute(
        """
        CREATE FUNCTION spreadfinder_guard_signal()
        RETURNS trigger LANGUAGE plpgsql AS $function$
        BEGIN
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'signal rows cannot be deleted' USING ERRCODE = '55000';
            END IF;
            IF NEW.id IS DISTINCT FROM OLD.id
               OR NEW.candidate_id IS DISTINCT FROM OLD.candidate_id
               OR NEW.event_revision_id IS DISTINCT FROM OLD.event_revision_id
               OR NEW.logical_event_id IS DISTINCT FROM OLD.logical_event_id
               OR NEW.strategy_version_id IS DISTINCT FROM OLD.strategy_version_id
               OR NEW.risk_policy_version_id IS DISTINCT FROM OLD.risk_policy_version_id
               OR NEW.signal_at IS DISTINCT FROM OLD.signal_at
               OR NEW.scheduled_entry_start IS DISTINCT FROM OLD.scheduled_entry_start
               OR NEW.order_deadline IS DISTINCT FROM OLD.order_deadline
               OR NEW.strategy_hash IS DISTINCT FROM OLD.strategy_hash
               OR NEW.risk_policy_result::text IS DISTINCT FROM OLD.risk_policy_result::text
               OR NEW.decision_reasons::text IS DISTINCT FROM OLD.decision_reasons::text
               OR NEW.idempotency_key IS DISTINCT FROM OLD.idempotency_key
               OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
                RAISE EXCEPTION 'signal identity and decision fields are immutable'
                    USING ERRCODE = '55000';
            END IF;
            RETURN NEW;
        END;
        $function$
        """
    )
    op.execute(
        """
        CREATE TRIGGER signal_immutable
        BEFORE UPDATE OR DELETE ON signal
        FOR EACH ROW EXECUTE FUNCTION spreadfinder_guard_signal()
        """
    )

    op.execute(
        """
        CREATE FUNCTION spreadfinder_guard_earnings_event()
        RETURNS trigger LANGUAGE plpgsql AS $function$
        BEGIN
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'earnings_event rows cannot be deleted' USING ERRCODE = '55000';
            END IF;
            IF NEW.id IS DISTINCT FROM OLD.id
               OR NEW.provider IS DISTINCT FROM OLD.provider
               OR NEW.provider_event_id IS DISTINCT FROM OLD.provider_event_id
               OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
                RAISE EXCEPTION 'earnings_event identity is immutable' USING ERRCODE = '55000';
            END IF;
            RETURN NEW;
        END;
        $function$
        """
    )
    op.execute(
        """
        CREATE TRIGGER earnings_event_immutable
        BEFORE UPDATE OR DELETE ON earnings_event
        FOR EACH ROW EXECUTE FUNCTION spreadfinder_guard_earnings_event()
        """
    )

    op.execute(
        """
        CREATE FUNCTION spreadfinder_guard_earnings_revision()
        RETURNS trigger LANGUAGE plpgsql AS $function$
        BEGIN
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'earnings_event_revision rows cannot be deleted'
                    USING ERRCODE = '55000';
            END IF;
            IF NEW.id IS DISTINCT FROM OLD.id
               OR NEW.logical_event_id IS DISTINCT FROM OLD.logical_event_id
               OR NEW.revision_number IS DISTINCT FROM OLD.revision_number
               OR NEW.symbol IS DISTINCT FROM OLD.symbol
               OR NEW.provider IS DISTINCT FROM OLD.provider
               OR NEW.provider_event_id IS DISTINCT FROM OLD.provider_event_id
               OR NEW.source_revision IS DISTINCT FROM OLD.source_revision
               OR NEW.fiscal_period IS DISTINCT FROM OLD.fiscal_period
               OR NEW.scheduled_date IS DISTINCT FROM OLD.scheduled_date
               OR NEW.scheduled_release_at IS DISTINCT FROM OLD.scheduled_release_at
               OR NEW.session IS DISTINCT FROM OLD.session
               OR NEW.confirmation IS DISTINCT FROM OLD.confirmation
               OR NEW.evidence_metadata::text IS DISTINCT FROM OLD.evidence_metadata::text
               OR NEW.source_observed_at IS DISTINCT FROM OLD.source_observed_at
               OR NEW.first_seen_at IS DISTINCT FROM OLD.first_seen_at
               OR NEW.valid_from IS DISTINCT FROM OLD.valid_from
               OR NEW.raw_payload_hash IS DISTINCT FROM OLD.raw_payload_hash
               OR NEW.sanitized_payload::text IS DISTINCT FROM OLD.sanitized_payload::text
               OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
                RAISE EXCEPTION 'earnings revision evidence is immutable; insert a new revision'
                    USING ERRCODE = '55000';
            END IF;
            RETURN NEW;
        END;
        $function$
        """
    )
    op.execute(
        """
        CREATE TRIGGER earnings_event_revision_immutable
        BEFORE UPDATE OR DELETE ON earnings_event_revision
        FOR EACH ROW EXECUTE FUNCTION spreadfinder_guard_earnings_revision()
        """
    )


def _drop_immutability_guards() -> None:
    op.execute(
        "DROP TRIGGER IF EXISTS earnings_event_revision_immutable ON earnings_event_revision"
    )
    op.execute("DROP TRIGGER IF EXISTS earnings_event_immutable ON earnings_event")
    op.execute("DROP TRIGGER IF EXISTS signal_immutable ON signal")
    op.execute("DROP TRIGGER IF EXISTS risk_policy_version_immutable ON risk_policy_version")
    op.execute("DROP TRIGGER IF EXISTS strategy_version_immutable ON strategy_version")
    for table_name in reversed(_APPEND_ONLY_TABLES):
        op.execute(f"DROP TRIGGER IF EXISTS {table_name}_append_only ON {table_name}")

    op.execute("DROP FUNCTION IF EXISTS spreadfinder_guard_earnings_revision()")
    op.execute("DROP FUNCTION IF EXISTS spreadfinder_guard_earnings_event()")
    op.execute("DROP FUNCTION IF EXISTS spreadfinder_guard_signal()")
    op.execute("DROP FUNCTION IF EXISTS spreadfinder_guard_risk_policy_version()")
    op.execute("DROP FUNCTION IF EXISTS spreadfinder_guard_strategy_version()")
    op.execute("DROP FUNCTION IF EXISTS spreadfinder_reject_all_mutations()")


def upgrade() -> None:
    # ### commands auto generated by Alembic - please adjust! ###
    op.create_table(
        "audit_log",
        sa.Column("actor", sa.String(length=128), nullable=False),
        sa.Column("action", sa.String(length=128), nullable=False),
        sa.Column("object_type", sa.String(length=64), nullable=False),
        sa.Column("object_id", sa.String(length=128), nullable=True),
        sa.Column("correlation_id", sa.String(length=128), nullable=True),
        sa.Column("details", sa.JSON(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_audit_log")),
    )
    op.create_index(
        op.f("ix_audit_log_correlation_id"), "audit_log", ["correlation_id"], unique=False
    )
    op.create_table(
        "durable_job",
        sa.Column("job_type", sa.String(length=64), nullable=False),
        sa.Column("idempotency_key", sa.String(length=160), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("payload_hash", sa.String(length=64), nullable=False),
        sa.Column(
            "state",
            sa.Enum("PENDING", "LEASED", "COMPLETED", "RETRY", "TERMINAL_FAILED", name="jobstate"),
            nullable=False,
        ),
        sa.Column("priority", sa.Integer(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("max_attempts", sa.Integer(), nullable=False),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("leased_by", sa.String(length=128), nullable=True),
        sa.Column("lease_token", sa.Uuid(), nullable=True),
        sa.Column("lease_generation", sa.Integer(), nullable=False),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("attempts >= 0", name=op.f("ck_durable_job_nonnegative_attempts")),
        sa.CheckConstraint(
            "lease_generation >= 0", name=op.f("ck_durable_job_nonnegative_lease_generation")
        ),
        sa.CheckConstraint("max_attempts > 0", name=op.f("ck_durable_job_positive_max_attempts")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_durable_job")),
        sa.UniqueConstraint("idempotency_key", name=op.f("uq_durable_job_idempotency_key")),
    )
    op.create_index(
        "ix_job_claim",
        "durable_job",
        ["state", "next_attempt_at", "lease_expires_at"],
        unique=False,
    )
    op.create_table(
        "earnings_event",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("provider", sa.String(length=64), nullable=False),
        sa.Column("provider_event_id", sa.String(length=256), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_earnings_event")),
        sa.UniqueConstraint(
            "provider", "provider_event_id", name=op.f("uq_earnings_event_provider")
        ),
    )
    op.create_table(
        "market_snapshot",
        sa.Column("symbol", sa.String(length=16), nullable=False),
        sa.Column("snapshot_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("provider_response_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("source", sa.String(length=64), nullable=False),
        sa.Column(
            "feed_type",
            sa.Enum(
                "REALTIME",
                "DELAYED",
                "INDICATIVE",
                "HISTORICAL",
                "FIXTURE",
                "UNKNOWN",
                name="feedtype",
            ),
            nullable=False,
        ),
        sa.Column("entitlement", sa.String(length=64), nullable=False),
        sa.Column("known_delay_seconds", sa.Integer(), nullable=False),
        sa.Column("stock_bid", sa.Numeric(precision=18, scale=6), nullable=True),
        sa.Column("stock_ask", sa.Numeric(precision=18, scale=6), nullable=True),
        sa.Column("stock_last", sa.Numeric(precision=18, scale=6), nullable=True),
        sa.Column("stock_bid_size", sa.Integer(), nullable=True),
        sa.Column("stock_ask_size", sa.Integer(), nullable=True),
        sa.Column("stock_quote_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("option_expiration", sa.DateTime(timezone=True), nullable=True),
        sa.Column("raw_response_hash", sa.String(length=64), nullable=False),
        sa.Column("staleness_seconds", sa.Integer(), nullable=False),
        sa.Column("market_status", sa.String(length=32), nullable=False),
        sa.Column("data_quality_flags", sa.JSON(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_market_snapshot")),
    )
    op.create_index(op.f("ix_market_snapshot_symbol"), "market_snapshot", ["symbol"], unique=False)
    op.create_table(
        "provider_health",
        sa.Column("provider", sa.String(length=64), nullable=False),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column("failure_count", sa.Integer(), nullable=False),
        sa.Column("details", sa.JSON(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_provider_health")),
    )
    op.create_index(
        op.f("ix_provider_health_provider"), "provider_health", ["provider"], unique=False
    )
    op.create_table(
        "reconciliation_run",
        sa.Column("broker_adapter", sa.String(length=32), nullable=False),
        sa.Column("paper_account", sa.String(length=128), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("discrepancies", sa.JSON(), nullable=False),
        sa.Column("evidence_hash", sa.String(length=64), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_reconciliation_run")),
    )
    op.create_table(
        "report_run",
        sa.Column("report_type", sa.String(length=32), nullable=False),
        sa.Column("period_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("period_end", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("result", sa.JSON(), nullable=False),
        sa.Column("limitations", sa.JSON(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_report_run")),
    )
    op.create_table(
        "risk_policy_version",
        sa.Column("policy_identifier", sa.String(length=64), nullable=False),
        sa.Column("semantic_version", sa.String(length=32), nullable=False),
        sa.Column("canonical_configuration", sa.JSON(), nullable=False),
        sa.Column("configuration_hash", sa.String(length=64), nullable=False),
        sa.Column("first_signal_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_risk_policy_version")),
        sa.UniqueConstraint(
            "configuration_hash", name=op.f("uq_risk_policy_version_configuration_hash")
        ),
        sa.UniqueConstraint(
            "policy_identifier",
            "semantic_version",
            name=op.f("uq_risk_policy_version_policy_identifier"),
        ),
    )
    op.create_table(
        "risk_state",
        sa.Column("scope", sa.String(length=128), nullable=False),
        sa.Column("open_risk", sa.Numeric(precision=18, scale=6), nullable=False),
        sa.Column("new_risk_today", sa.Numeric(precision=18, scale=6), nullable=False),
        sa.Column("active_kill_switch", sa.Boolean(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("changed_by", sa.String(length=128), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_risk_state")),
        sa.UniqueConstraint("scope", name=op.f("uq_risk_state_scope")),
    )
    op.create_table(
        "strategy_version",
        sa.Column("strategy_identifier", sa.String(length=64), nullable=False),
        sa.Column("human_name", sa.String(length=160), nullable=False),
        sa.Column("semantic_version", sa.String(length=32), nullable=False),
        sa.Column("canonical_configuration", sa.JSON(), nullable=False),
        sa.Column("configuration_hash", sa.String(length=64), nullable=False),
        sa.Column("activation_state", sa.String(length=32), nullable=False),
        sa.Column("paper_only", sa.Boolean(), nullable=False),
        sa.Column("management_policy_identifier", sa.String(length=64), nullable=False),
        sa.Column("code_commit", sa.String(length=64), nullable=False),
        sa.Column("data_contract_version", sa.String(length=32), nullable=False),
        sa.Column("first_signal_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("paper_only", name=op.f("ck_strategy_version_paper_only_required")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_strategy_version")),
        sa.UniqueConstraint(
            "configuration_hash", name=op.f("uq_strategy_version_configuration_hash")
        ),
        sa.UniqueConstraint(
            "strategy_identifier",
            "semantic_version",
            name=op.f("uq_strategy_version_strategy_identifier"),
        ),
    )
    op.create_table(
        "system_configuration_revision",
        sa.Column("configuration_key", sa.String(length=128), nullable=False),
        sa.Column("revision_number", sa.Integer(), nullable=False),
        sa.Column("sanitized_configuration", sa.JSON(), nullable=False),
        sa.Column("configuration_hash", sa.String(length=64), nullable=False),
        sa.Column("valid_from", sa.DateTime(timezone=True), nullable=False),
        sa.Column("superseded_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_system_configuration_revision")),
        sa.UniqueConstraint(
            "configuration_key",
            "revision_number",
            name=op.f("uq_system_configuration_revision_configuration_key"),
        ),
    )
    op.create_index(
        op.f("ix_system_configuration_revision_configuration_key"),
        "system_configuration_revision",
        ["configuration_key"],
        unique=False,
    )
    op.create_table(
        "earnings_event_revision",
        sa.Column("logical_event_id", sa.Uuid(), nullable=False),
        sa.Column("revision_number", sa.Integer(), nullable=False),
        sa.Column("symbol", sa.String(length=16), nullable=False),
        sa.Column("provider", sa.String(length=64), nullable=False),
        sa.Column("provider_event_id", sa.String(length=256), nullable=False),
        sa.Column("source_revision", sa.String(length=128), nullable=True),
        sa.Column("fiscal_period", sa.String(length=64), nullable=True),
        sa.Column("scheduled_date", sa.Date(), nullable=False),
        sa.Column("scheduled_release_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "session",
            sa.Enum("BMO", "AMC", "DURING_MARKET", "UNKNOWN", name="earningssession"),
            nullable=False,
        ),
        sa.Column(
            "confirmation",
            sa.Enum(
                "OFFICIAL",
                "VENDOR_CONFIRMED",
                "CORROBORATED",
                "ESTIMATED",
                "CONFLICT",
                "UNKNOWN",
                name="confirmationclass",
            ),
            nullable=False,
        ),
        sa.Column("evidence_metadata", sa.JSON(), nullable=False),
        sa.Column("source_observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("valid_from", sa.DateTime(timezone=True), nullable=False),
        sa.Column("superseded_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("superseded_by_id", sa.Uuid(), nullable=True),
        sa.Column("raw_payload_hash", sa.String(length=64), nullable=False),
        sa.Column("sanitized_payload", sa.JSON(), nullable=True),
        sa.Column(
            "eligibility_state",
            sa.Enum("ELIGIBLE", "INELIGIBLE", "INVALIDATED", name="eligibilitystate"),
            nullable=False,
        ),
        sa.Column("ineligibility_reasons", sa.JSON(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["logical_event_id"],
            ["earnings_event.id"],
            name=op.f("fk_earnings_event_revision_logical_event_id_earnings_event"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["superseded_by_id"],
            ["earnings_event_revision.id"],
            name=op.f("fk_earnings_event_revision_superseded_by_id_earnings_event_revision"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_earnings_event_revision")),
        sa.UniqueConstraint("id", "logical_event_id", name=op.f("uq_earnings_event_revision_id")),
        sa.UniqueConstraint(
            "logical_event_id",
            "revision_number",
            name=op.f("uq_earnings_event_revision_logical_event_id"),
        ),
    )
    op.create_index(
        "ix_earnings_current_symbol",
        "earnings_event_revision",
        ["symbol", "superseded_at"],
        unique=False,
    )
    op.create_index(
        op.f("ix_earnings_event_revision_logical_event_id"),
        "earnings_event_revision",
        ["logical_event_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_earnings_event_revision_symbol"),
        "earnings_event_revision",
        ["symbol"],
        unique=False,
    )
    op.create_index(
        "uq_earnings_current_logical_event",
        "earnings_event_revision",
        ["logical_event_id"],
        unique=True,
        postgresql_where=sa.text("superseded_at IS NULL"),
    )
    op.create_table(
        "job_attempt",
        sa.Column("job_id", sa.Uuid(), nullable=False),
        sa.Column("attempt_number", sa.Integer(), nullable=False),
        sa.Column("worker_id", sa.String(length=128), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("outcome", sa.String(length=32), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["job_id"],
            ["durable_job.id"],
            name=op.f("fk_job_attempt_job_id_durable_job"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_job_attempt")),
        sa.UniqueConstraint("job_id", "attempt_number", name=op.f("uq_job_attempt_job_id")),
    )
    op.create_index(op.f("ix_job_attempt_job_id"), "job_attempt", ["job_id"], unique=False)
    op.create_table(
        "kill_switch_event",
        sa.Column("scope", sa.String(length=128), nullable=False),
        sa.Column("action", sa.String(length=16), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("actor", sa.String(length=128), nullable=False),
        sa.Column("reconciliation_run_id", sa.Uuid(), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["reconciliation_run_id"],
            ["reconciliation_run.id"],
            name=op.f("fk_kill_switch_event_reconciliation_run_id_reconciliation_run"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_kill_switch_event")),
    )
    op.create_index(
        op.f("ix_kill_switch_event_scope"), "kill_switch_event", ["scope"], unique=False
    )
    op.create_table(
        "option_leg_snapshot",
        sa.Column("snapshot_id", sa.Uuid(), nullable=False),
        sa.Column("occ_symbol", sa.String(length=32), nullable=False),
        sa.Column("underlying", sa.String(length=16), nullable=False),
        sa.Column("option_type", sa.Enum("PUT", "CALL", name="optiontype"), nullable=False),
        sa.Column("strike", sa.Numeric(precision=18, scale=6), nullable=False),
        sa.Column("expiration", sa.DateTime(timezone=True), nullable=False),
        sa.Column("multiplier", sa.Integer(), nullable=True),
        sa.Column("bid", sa.Numeric(precision=18, scale=6), nullable=True),
        sa.Column("ask", sa.Numeric(precision=18, scale=6), nullable=True),
        sa.Column("bid_size", sa.Integer(), nullable=True),
        sa.Column("ask_size", sa.Integer(), nullable=True),
        sa.Column("last", sa.Numeric(precision=18, scale=6), nullable=True),
        sa.Column("volume", sa.Integer(), nullable=True),
        sa.Column("open_interest", sa.Integer(), nullable=True),
        sa.Column("implied_volatility", sa.Numeric(precision=18, scale=8), nullable=True),
        sa.Column("delta", sa.Numeric(precision=18, scale=8), nullable=True),
        sa.Column("gamma", sa.Numeric(precision=18, scale=8), nullable=True),
        sa.Column("theta", sa.Numeric(precision=18, scale=8), nullable=True),
        sa.Column("vega", sa.Numeric(precision=18, scale=8), nullable=True),
        sa.Column("quote_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("trade_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("greeks_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("source_feed", sa.String(length=64), nullable=False),
        sa.Column("broker_supported", sa.Boolean(), nullable=False),
        sa.Column("corporate_action_flags", sa.JSON(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.CheckConstraint(
            "bid IS NULL OR ask IS NULL OR bid <= ask",
            name=op.f("ck_option_leg_snapshot_valid_quote_order"),
        ),
        sa.CheckConstraint(
            "multiplier IS NULL OR multiplier > 0",
            name=op.f("ck_option_leg_snapshot_positive_multiplier"),
        ),
        sa.ForeignKeyConstraint(
            ["snapshot_id"],
            ["market_snapshot.id"],
            name=op.f("fk_option_leg_snapshot_snapshot_id_market_snapshot"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_option_leg_snapshot")),
        sa.UniqueConstraint("snapshot_id", "id", name="uq_option_leg_snapshot_identity"),
        sa.UniqueConstraint("snapshot_id", "occ_symbol", name="uq_option_leg_snapshot_occ"),
    )
    op.create_index(
        op.f("ix_option_leg_snapshot_occ_symbol"),
        "option_leg_snapshot",
        ["occ_symbol"],
        unique=False,
    )
    op.create_index(
        op.f("ix_option_leg_snapshot_snapshot_id"),
        "option_leg_snapshot",
        ["snapshot_id"],
        unique=False,
    )
    op.create_table(
        "candidate",
        sa.Column("event_revision_id", sa.Uuid(), nullable=False),
        sa.Column("strategy_version_id", sa.Uuid(), nullable=False),
        sa.Column("strategy_hash", sa.String(length=64), nullable=False),
        sa.Column("snapshot_id", sa.Uuid(), nullable=False),
        sa.Column("side", sa.Enum("BULL_PUT", "BEAR_CALL", name="spreadside"), nullable=False),
        sa.Column("short_leg_id", sa.Uuid(), nullable=False),
        sa.Column("long_leg_id", sa.Uuid(), nullable=False),
        sa.Column("spread_width", sa.Numeric(precision=18, scale=6), nullable=False),
        sa.Column(
            "conservative_displayed_credit", sa.Numeric(precision=18, scale=6), nullable=False
        ),
        sa.Column("mid_credit", sa.Numeric(precision=18, scale=6), nullable=False),
        sa.Column("best_displayed_credit", sa.Numeric(precision=18, scale=6), nullable=False),
        sa.Column("maximum_profit", sa.Numeric(precision=18, scale=6), nullable=False),
        sa.Column("maximum_loss", sa.Numeric(precision=18, scale=6), nullable=False),
        sa.Column("return_on_risk", sa.Numeric(precision=18, scale=8), nullable=False),
        sa.Column("short_delta", sa.Numeric(precision=18, scale=8), nullable=True),
        sa.Column("delta_provenance", sa.String(length=64), nullable=False),
        sa.Column("expected_move", sa.Numeric(precision=18, scale=6), nullable=True),
        sa.Column("implied_move_metadata", sa.JSON(), nullable=False),
        sa.Column(
            "distance_beyond_expected_move", sa.Numeric(precision=18, scale=8), nullable=True
        ),
        sa.Column("liquidity_metrics", sa.JSON(), nullable=False),
        sa.Column("quote_width_metrics", sa.JSON(), nullable=False),
        sa.Column("eligible", sa.Boolean(), nullable=False),
        sa.Column("rejection_reasons", sa.JSON(), nullable=False),
        sa.Column("rank_components", sa.JSON(), nullable=False),
        sa.Column("selection_context", sa.JSON(), nullable=False),
        sa.Column("selection_rank", sa.Integer(), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "short_leg_id <> long_leg_id", name=op.f("ck_candidate_distinct_candidate_legs")
        ),
        sa.CheckConstraint("spread_width > 0", name=op.f("ck_candidate_positive_width")),
        sa.ForeignKeyConstraint(
            ["event_revision_id"],
            ["earnings_event_revision.id"],
            name=op.f("fk_candidate_event_revision_id_earnings_event_revision"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["snapshot_id", "long_leg_id"],
            ["option_leg_snapshot.snapshot_id", "option_leg_snapshot.id"],
            name="fk_candidate_long_leg_snapshot",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["snapshot_id", "short_leg_id"],
            ["option_leg_snapshot.snapshot_id", "option_leg_snapshot.id"],
            name="fk_candidate_short_leg_snapshot",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["snapshot_id"],
            ["market_snapshot.id"],
            name=op.f("fk_candidate_snapshot_id_market_snapshot"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["strategy_version_id"],
            ["strategy_version.id"],
            name=op.f("fk_candidate_strategy_version_id_strategy_version"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_candidate")),
        sa.UniqueConstraint(
            "event_revision_id",
            "strategy_version_id",
            "snapshot_id",
            "short_leg_id",
            "long_leg_id",
            name=op.f("uq_candidate_event_revision_id"),
        ),
        sa.UniqueConstraint(
            "id", "event_revision_id", "strategy_version_id", name=op.f("uq_candidate_id")
        ),
    )
    op.create_index(
        op.f("ix_candidate_event_revision_id"), "candidate", ["event_revision_id"], unique=False
    )
    op.create_index(op.f("ix_candidate_snapshot_id"), "candidate", ["snapshot_id"], unique=False)
    op.create_index(
        op.f("ix_candidate_strategy_version_id"), "candidate", ["strategy_version_id"], unique=False
    )
    op.create_table(
        "signal",
        sa.Column("candidate_id", sa.Uuid(), nullable=False),
        sa.Column("event_revision_id", sa.Uuid(), nullable=False),
        sa.Column("logical_event_id", sa.Uuid(), nullable=False),
        sa.Column("strategy_version_id", sa.Uuid(), nullable=False),
        sa.Column("risk_policy_version_id", sa.Uuid(), nullable=False),
        sa.Column("signal_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("scheduled_entry_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("order_deadline", sa.DateTime(timezone=True), nullable=False),
        sa.Column("strategy_hash", sa.String(length=64), nullable=False),
        sa.Column("risk_policy_result", sa.JSON(), nullable=False),
        sa.Column("decision_reasons", sa.JSON(), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column(
            "status",
            sa.Enum("SELECTED", "INVALIDATED", "ORDER_INTENT_CREATED", name="signalstate"),
            nullable=False,
        ),
        sa.Column("invalidation_reason", sa.Text(), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["candidate_id", "event_revision_id", "strategy_version_id"],
            ["candidate.id", "candidate.event_revision_id", "candidate.strategy_version_id"],
            name=op.f("fk_signal_candidate_id_candidate"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["event_revision_id", "logical_event_id"],
            ["earnings_event_revision.id", "earnings_event_revision.logical_event_id"],
            name=op.f("fk_signal_event_revision_id_earnings_event_revision"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["risk_policy_version_id"],
            ["risk_policy_version.id"],
            name=op.f("fk_signal_risk_policy_version_id_risk_policy_version"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_signal")),
        sa.UniqueConstraint("candidate_id", name=op.f("uq_signal_candidate_id")),
        sa.UniqueConstraint(
            "id",
            "event_revision_id",
            "logical_event_id",
            "strategy_version_id",
            name=op.f("uq_signal_id"),
        ),
        sa.UniqueConstraint("idempotency_key", name=op.f("uq_signal_idempotency_key")),
        sa.UniqueConstraint(
            "logical_event_id", "strategy_version_id", name=op.f("uq_signal_logical_event_id")
        ),
    )
    op.create_index(
        op.f("ix_signal_logical_event_id"), "signal", ["logical_event_id"], unique=False
    )
    op.create_table(
        "order_intent",
        sa.Column("signal_id", sa.Uuid(), nullable=False),
        sa.Column("broker_adapter", sa.String(length=32), nullable=False),
        sa.Column("paper_account", sa.String(length=128), nullable=False),
        sa.Column("action", sa.String(length=32), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("limit_price", sa.Numeric(precision=18, scale=6), nullable=False),
        sa.Column("legs", sa.JSON(), nullable=False),
        sa.Column("client_order_id", sa.String(length=64), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("allowed_submission_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("allowed_submission_end", sa.DateTime(timezone=True), nullable=False),
        sa.Column("repricing_policy", sa.JSON(), nullable=False),
        sa.Column(
            "desired_state",
            sa.Enum("WORKING", "CANCEL", "TERMINAL", name="orderdesiredstate"),
            nullable=False,
        ),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("quantity > 0", name=op.f("ck_order_intent_positive_quantity")),
        sa.ForeignKeyConstraint(
            ["signal_id"],
            ["signal.id"],
            name=op.f("fk_order_intent_signal_id_signal"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_order_intent")),
        sa.UniqueConstraint("client_order_id", name=op.f("uq_order_intent_client_order_id")),
        sa.UniqueConstraint("idempotency_key", name=op.f("uq_order_intent_idempotency_key")),
    )
    op.create_index(op.f("ix_order_intent_signal_id"), "order_intent", ["signal_id"], unique=True)
    op.create_table(
        "position",
        sa.Column("event_revision_id", sa.Uuid(), nullable=False),
        sa.Column("logical_event_id", sa.Uuid(), nullable=False),
        sa.Column("strategy_version_id", sa.Uuid(), nullable=False),
        sa.Column("signal_id", sa.Uuid(), nullable=False),
        sa.Column("broker_adapter", sa.String(length=32), nullable=False),
        sa.Column("paper_account", sa.String(length=128), nullable=False),
        sa.Column("open_quantity", sa.Integer(), nullable=False),
        sa.Column("leg_quantities", sa.JSON(), nullable=False),
        sa.Column("entry_cash_flow", sa.Numeric(precision=18, scale=6), nullable=False),
        sa.Column(
            "state",
            sa.Enum(
                "OPENING",
                "OPEN",
                "CLOSING",
                "CLOSED",
                "EXPIRED",
                "ASSIGNED",
                "UNRECONCILED",
                name="positionstate",
            ),
            nullable=False,
        ),
        sa.Column("opened_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("exit_reason", sa.String(length=64), nullable=True),
        sa.Column("expiration_state", sa.String(length=64), nullable=True),
        sa.Column("assignment_state", sa.String(length=64), nullable=True),
        sa.Column("realized_pnl", sa.Numeric(precision=18, scale=6), nullable=True),
        sa.Column("broker_reported_pnl", sa.Numeric(precision=18, scale=6), nullable=True),
        sa.Column("conservative_adjusted_pnl", sa.Numeric(precision=18, scale=6), nullable=True),
        sa.Column("reconciliation_state", sa.String(length=32), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "open_quantity >= 0", name=op.f("ck_position_nonnegative_open_quantity")
        ),
        sa.ForeignKeyConstraint(
            ["event_revision_id", "logical_event_id"],
            ["earnings_event_revision.id", "earnings_event_revision.logical_event_id"],
            name=op.f("fk_position_event_revision_id_earnings_event_revision"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["signal_id", "event_revision_id", "logical_event_id", "strategy_version_id"],
            [
                "signal.id",
                "signal.event_revision_id",
                "signal.logical_event_id",
                "signal.strategy_version_id",
            ],
            name=op.f("fk_position_signal_id_signal"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_position")),
        sa.UniqueConstraint(
            "logical_event_id",
            "strategy_version_id",
            "paper_account",
            name=op.f("uq_position_logical_event_id"),
        ),
    )
    op.create_index(
        op.f("ix_position_logical_event_id"), "position", ["logical_event_id"], unique=False
    )
    op.create_table(
        "broker_event",
        sa.Column("order_intent_id", sa.Uuid(), nullable=True),
        sa.Column("broker_adapter", sa.String(length=32), nullable=False),
        sa.Column("broker_event_id", sa.String(length=128), nullable=False),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("broker_order_id", sa.String(length=128), nullable=True),
        sa.Column("payload_hash", sa.String(length=64), nullable=False),
        sa.Column("sanitized_payload", sa.JSON(), nullable=True),
        sa.Column("correlation_id", sa.String(length=128), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["order_intent_id"],
            ["order_intent.id"],
            name=op.f("fk_broker_event_order_intent_id_order_intent"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_broker_event")),
        sa.UniqueConstraint(
            "broker_adapter", "broker_event_id", name=op.f("uq_broker_event_broker_adapter")
        ),
    )
    op.create_index(
        op.f("ix_broker_event_broker_order_id"), "broker_event", ["broker_order_id"], unique=False
    )
    op.create_index(
        op.f("ix_broker_event_order_intent_id"), "broker_event", ["order_intent_id"], unique=False
    )
    op.create_index(
        "ix_broker_event_order_time",
        "broker_event",
        ["order_intent_id", "occurred_at"],
        unique=False,
    )
    op.create_table(
        "fill",
        sa.Column("order_intent_id", sa.Uuid(), nullable=False),
        sa.Column("broker_adapter", sa.String(length=32), nullable=False),
        sa.Column("paper_account", sa.String(length=128), nullable=False),
        sa.Column("broker_fill_id", sa.String(length=128), nullable=False),
        sa.Column("broker_order_id", sa.String(length=128), nullable=False),
        sa.Column("contract_symbol", sa.String(length=32), nullable=False),
        sa.Column("side", sa.String(length=32), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("price", sa.Numeric(precision=18, scale=6), nullable=False),
        sa.Column("filled_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("fee", sa.Numeric(precision=18, scale=6), nullable=False),
        sa.Column("liquidity_metadata", sa.JSON(), nullable=False),
        sa.Column("reconciliation_state", sa.String(length=32), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["order_intent_id"],
            ["order_intent.id"],
            name=op.f("fk_fill_order_intent_id_order_intent"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_fill")),
        sa.UniqueConstraint(
            "broker_adapter", "paper_account", "broker_fill_id", name=op.f("uq_fill_broker_adapter")
        ),
    )
    op.create_index(op.f("ix_fill_order_intent_id"), "fill", ["order_intent_id"], unique=False)
    op.create_table(
        "order_intent_leg",
        sa.Column("order_intent_id", sa.Uuid(), nullable=False),
        sa.Column("leg_number", sa.Integer(), nullable=False),
        sa.Column("occ_symbol", sa.String(length=32), nullable=False),
        sa.Column("option_type", sa.Enum("PUT", "CALL", name="optiontype"), nullable=False),
        sa.Column("strike", sa.Numeric(precision=18, scale=6), nullable=False),
        sa.Column("expiration", sa.Date(), nullable=False),
        sa.Column("multiplier", sa.Integer(), nullable=False),
        sa.Column("side", sa.String(length=8), nullable=False),
        sa.Column("ratio_quantity", sa.Integer(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.CheckConstraint(
            "side IN ('buy', 'sell')", name=op.f("ck_order_intent_leg_valid_order_leg_side")
        ),
        sa.CheckConstraint(
            "leg_number IN (1, 2)", name=op.f("ck_order_intent_leg_two_leg_vertical_only")
        ),
        sa.CheckConstraint(
            "multiplier > 0", name=op.f("ck_order_intent_leg_positive_order_leg_multiplier")
        ),
        sa.CheckConstraint(
            "ratio_quantity = 1", name=op.f("ck_order_intent_leg_one_to_one_leg_ratio")
        ),
        sa.ForeignKeyConstraint(
            ["order_intent_id"],
            ["order_intent.id"],
            name=op.f("fk_order_intent_leg_order_intent_id_order_intent"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_order_intent_leg")),
        sa.UniqueConstraint("order_intent_id", "leg_number", name="uq_order_intent_leg_number"),
        sa.UniqueConstraint("order_intent_id", "occ_symbol", name="uq_order_intent_leg_occ"),
    )
    op.create_index(
        op.f("ix_order_intent_leg_order_intent_id"),
        "order_intent_leg",
        ["order_intent_id"],
        unique=False,
    )
    op.create_table(
        "position_leg",
        sa.Column("position_id", sa.Uuid(), nullable=False),
        sa.Column("occ_symbol", sa.String(length=32), nullable=False),
        sa.Column("option_type", sa.Enum("PUT", "CALL", name="optiontype"), nullable=False),
        sa.Column("strike", sa.Numeric(precision=18, scale=6), nullable=False),
        sa.Column("expiration", sa.Date(), nullable=False),
        sa.Column("multiplier", sa.Integer(), nullable=False),
        sa.Column("signed_quantity", sa.Integer(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.CheckConstraint(
            "multiplier > 0", name=op.f("ck_position_leg_positive_position_leg_multiplier")
        ),
        sa.ForeignKeyConstraint(
            ["position_id"],
            ["position.id"],
            name=op.f("fk_position_leg_position_id_position"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_position_leg")),
        sa.UniqueConstraint("position_id", "occ_symbol", name=op.f("uq_position_leg_position_id")),
    )
    op.create_index(
        op.f("ix_position_leg_position_id"), "position_leg", ["position_id"], unique=False
    )
    op.create_table(
        "position_mark",
        sa.Column("position_id", sa.Uuid(), nullable=False),
        sa.Column("marked_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("source", sa.String(length=64), nullable=False),
        sa.Column("stock_quote", sa.JSON(), nullable=False),
        sa.Column("option_quotes", sa.JSON(), nullable=False),
        sa.Column("broker_mark", sa.Numeric(precision=18, scale=6), nullable=True),
        sa.Column("conservative_close_debit", sa.Numeric(precision=18, scale=6), nullable=False),
        sa.Column("mid_close_debit", sa.Numeric(precision=18, scale=6), nullable=False),
        sa.Column("unrealized_pnl", sa.Numeric(precision=18, scale=6), nullable=False),
        sa.Column("short_delta", sa.Numeric(precision=18, scale=8), nullable=False),
        sa.Column("distance_to_short_strike", sa.Numeric(precision=18, scale=8), nullable=False),
        sa.Column("data_quality_status", sa.String(length=32), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["position_id"],
            ["position.id"],
            name=op.f("fk_position_mark_position_id_position"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_position_mark")),
        sa.UniqueConstraint(
            "position_id", "marked_at", "source", name=op.f("uq_position_mark_position_id")
        ),
    )
    op.create_index(
        op.f("ix_position_mark_position_id"), "position_mark", ["position_id"], unique=False
    )
    # ### end Alembic commands ###
    _create_immutability_guards()


def downgrade() -> None:
    _drop_immutability_guards()
    # ### commands auto generated by Alembic - please adjust! ###
    op.drop_index(op.f("ix_position_mark_position_id"), table_name="position_mark")
    op.drop_table("position_mark")
    op.drop_index(op.f("ix_position_leg_position_id"), table_name="position_leg")
    op.drop_table("position_leg")
    op.drop_index(op.f("ix_order_intent_leg_order_intent_id"), table_name="order_intent_leg")
    op.drop_table("order_intent_leg")
    op.drop_index(op.f("ix_fill_order_intent_id"), table_name="fill")
    op.drop_table("fill")
    op.drop_index("ix_broker_event_order_time", table_name="broker_event")
    op.drop_index(op.f("ix_broker_event_order_intent_id"), table_name="broker_event")
    op.drop_index(op.f("ix_broker_event_broker_order_id"), table_name="broker_event")
    op.drop_table("broker_event")
    op.drop_index(op.f("ix_position_logical_event_id"), table_name="position")
    op.drop_table("position")
    op.drop_index(op.f("ix_order_intent_signal_id"), table_name="order_intent")
    op.drop_table("order_intent")
    op.drop_index(op.f("ix_signal_logical_event_id"), table_name="signal")
    op.drop_table("signal")
    op.drop_index(op.f("ix_candidate_strategy_version_id"), table_name="candidate")
    op.drop_index(op.f("ix_candidate_snapshot_id"), table_name="candidate")
    op.drop_index(op.f("ix_candidate_event_revision_id"), table_name="candidate")
    op.drop_table("candidate")
    op.drop_index(op.f("ix_option_leg_snapshot_snapshot_id"), table_name="option_leg_snapshot")
    op.drop_index(op.f("ix_option_leg_snapshot_occ_symbol"), table_name="option_leg_snapshot")
    op.drop_table("option_leg_snapshot")
    op.drop_index(op.f("ix_kill_switch_event_scope"), table_name="kill_switch_event")
    op.drop_table("kill_switch_event")
    op.drop_index(op.f("ix_job_attempt_job_id"), table_name="job_attempt")
    op.drop_table("job_attempt")
    op.drop_index(
        "uq_earnings_current_logical_event",
        table_name="earnings_event_revision",
        postgresql_where=sa.text("superseded_at IS NULL"),
    )
    op.drop_index(op.f("ix_earnings_event_revision_symbol"), table_name="earnings_event_revision")
    op.drop_index(
        op.f("ix_earnings_event_revision_logical_event_id"), table_name="earnings_event_revision"
    )
    op.drop_index("ix_earnings_current_symbol", table_name="earnings_event_revision")
    op.drop_table("earnings_event_revision")
    op.drop_index(
        op.f("ix_system_configuration_revision_configuration_key"),
        table_name="system_configuration_revision",
    )
    op.drop_table("system_configuration_revision")
    op.drop_table("strategy_version")
    op.drop_table("risk_state")
    op.drop_table("risk_policy_version")
    op.drop_table("report_run")
    op.drop_table("reconciliation_run")
    op.drop_index(op.f("ix_provider_health_provider"), table_name="provider_health")
    op.drop_table("provider_health")
    op.drop_index(op.f("ix_market_snapshot_symbol"), table_name="market_snapshot")
    op.drop_table("market_snapshot")
    op.drop_table("earnings_event")
    op.drop_index("ix_job_claim", table_name="durable_job")
    op.drop_table("durable_job")
    op.drop_index(op.f("ix_audit_log_correlation_id"), table_name="audit_log")
    op.drop_table("audit_log")
    op.execute("DROP TYPE positionstate")
    op.execute("DROP TYPE orderdesiredstate")
    op.execute("DROP TYPE signalstate")
    op.execute("DROP TYPE spreadside")
    op.execute("DROP TYPE optiontype")
    op.execute("DROP TYPE eligibilitystate")
    op.execute("DROP TYPE confirmationclass")
    op.execute("DROP TYPE earningssession")
    op.execute("DROP TYPE feedtype")
    op.execute("DROP TYPE jobstate")
    # ### end Alembic commands ###
