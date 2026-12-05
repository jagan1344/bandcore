# Database schema

PostgreSQL, managed by Alembic (`migrations/versions/5a42941d75a5_initial_schema.py`, then `8b2be4460b6d_dashboard_sign_in_passwords_and_sessions.py`). This file was generated from the SQLAlchemy models in `src/bondcore/db/models.py`; `alembic check` reports no difference between the models and the migration.

21 tables. The 12 high-volume tables use BIGINT primary keys on PostgreSQL; the model maps them to INTEGER on SQLite, which only the demo uses. Reference tables use INTEGER keys.

## audit_events

| Column | Type | Null | Notes |
|---|---|---|---|
| id | BIGINT | no | PK |
| ts | TIMESTAMP WITH TIME ZONE | no |  |
| actor | VARCHAR(80) | no |  |
| action | VARCHAR(80) | no |  |
| entity_type | VARCHAR(60) | yes |  |
| entity_id | VARCHAR(60) | yes |  |
| outcome | VARCHAR(16) | no |  |
| details | JSON | no |  |
| client_ip | VARCHAR(64) | yes |  |

- index ix_audit_action (action)
- index ix_audit_ts (ts)

## issuers

| Column | Type | Null | Notes |
|---|---|---|---|
| id | INTEGER | no | PK |
| name | VARCHAR(200) | no | unique |
| issuer_type | VARCHAR(50) | no |  |
| country | VARCHAR(2) | no |  |

- unique (name)

## market_data_providers

| Column | Type | Null | Notes |
|---|---|---|---|
| id | INTEGER | no | PK |
| code | VARCHAR(32) | no | unique |
| name | VARCHAR(200) | no |  |
| homepage | VARCHAR(300) | yes |  |
| access_mode | VARCHAR(32) | no |  |
| publication_frequency | VARCHAR(100) | no |  |
| terms_url | VARCHAR(300) | yes |  |
| terms_summary | TEXT | no |  |
| data_categories | JSON | no |  |
| expected_max_age_hours | INTEGER | no |  |

- unique (code)

## role_permissions

| Column | Type | Null | Notes |
|---|---|---|---|
| id | INTEGER | no | PK |
| role | VARCHAR(32) | no |  |
| permission | VARCHAR(60) | no |  |

- unique (role, permission)

## scenarios

| Column | Type | Null | Notes |
|---|---|---|---|
| id | INTEGER | no | PK |
| name | VARCHAR(120) | no |  |
| kind | VARCHAR(24) | no |  |
| params | JSON | no |  |
| is_synthetic | BOOLEAN | no |  |
| created_by | VARCHAR(80) | no |  |
| created_at | TIMESTAMP WITH TIME ZONE | no |  |

## users

| Column | Type | Null | Notes |
|---|---|---|---|
| id | INTEGER | no | PK |
| username | VARCHAR(80) | no | unique |
| role | VARCHAR(32) | no |  |
| api_key_hash | VARCHAR(64) | yes | unique; SHA-256 of the API key, empty for dashboard-only users |
| password_hash | VARCHAR(255) | yes | scrypt hash for dashboard sign-in, empty for API-key-only users |
| active | BOOLEAN | no |  |
| created_at | TIMESTAMP WITH TIME ZONE | no |  |
| last_login_at | TIMESTAMP WITH TIME ZONE | yes |  |

- unique (api_key_hash)
- unique (username)

## bonds

| Column | Type | Null | Notes |
|---|---|---|---|
| id | INTEGER | no | PK |
| security_code | VARCHAR(80) | no | unique |
| isin | VARCHAR(12) | yes | unique |
| name | VARCHAR(200) | no |  |
| issuer_id | INTEGER | no | FK → issuers.id |
| bond_type | VARCHAR(16) | no |  |
| currency | VARCHAR(3) | no |  |
| face_value | NUMERIC(20, 6) | no |  |
| coupon_rate | NUMERIC(12, 8) | no |  |
| frequency | INTEGER | no |  |
| issue_date | DATE | yes |  |
| first_coupon_date | DATE | yes |  |
| maturity_date | DATE | no |  |
| day_count | VARCHAR(16) | no |  |
| business_day_convention | VARCHAR(24) | no |  |
| calendar | VARCHAR(40) | no |  |
| redemption | NUMERIC(12, 6) | no |  |
| yield_convention | VARCHAR(16) | no |  |
| settlement_days | INTEGER | no |  |
| priceable | BOOLEAN | no |  |
| notes | TEXT | yes |  |
| source_provider_id | INTEGER | yes | FK → market_data_providers.id |
| source_url | VARCHAR(400) | yes |  |
| created_at | TIMESTAMP WITH TIME ZONE | no |  |
| updated_at | TIMESTAMP WITH TIME ZONE | no |  |

- check `coupon_rate >= 0 AND coupon_rate < 1`
- check `face_value > 0`
- check `frequency IN (0,1,2,4,12)`
- index ix_bonds_maturity (maturity_date)
- unique (isin)
- unique (security_code)

## ingestion_jobs

| Column | Type | Null | Notes |
|---|---|---|---|
| id | INTEGER | no | PK |
| provider_id | INTEGER | no | FK → market_data_providers.id |
| job_type | VARCHAR(60) | no |  |
| parameters | JSON | no |  |
| status | VARCHAR(32) | no |  |
| started_at | TIMESTAMP WITH TIME ZONE | no |  |
| finished_at | TIMESTAMP WITH TIME ZONE | yes |  |
| documents_fetched | INTEGER | no |  |
| records_parsed | INTEGER | no |  |
| records_inserted | INTEGER | no |  |
| duplicates | INTEGER | no |  |
| rejected | INTEGER | no |  |
| error | TEXT | yes |  |
| triggered_by | VARCHAR(80) | no |  |

## provider_health

| Column | Type | Null | Notes |
|---|---|---|---|
| id | BIGINT | no | PK |
| provider_id | INTEGER | no | FK → market_data_providers.id |
| checked_at | TIMESTAMP WITH TIME ZONE | no |  |
| status | VARCHAR(32) | no |  |
| latency_ms | FLOAT | yes |  |
| message | TEXT | no |  |

- index ix_health_provider_time (provider_id, checked_at)

## yield_curves

| Column | Type | Null | Notes |
|---|---|---|---|
| id | INTEGER | no | PK |
| provider_id | INTEGER | no | FK → market_data_providers.id |
| curve_date | DATE | no |  |
| as_of_ts | TIMESTAMP WITH TIME ZONE | no |  |
| curve_type | VARCHAR(24) | no |  |
| method | VARCHAR(200) | no |  |
| data_category | VARCHAR(32) | no |  |
| compounding | INTEGER | no |  |
| params | JSON | no |  |
| fit_rmse_bp | FLOAT | yes |  |
| n_inputs | INTEGER | yes |  |
| inputs_window_start | DATE | yes |  |
| inputs_window_end | DATE | yes |  |
| validation_status | VARCHAR(32) | no |  |
| validation_messages | JSON | no |  |
| source_ref | TEXT | no |  |
| created_at | TIMESTAMP WITH TIME ZONE | no |  |

- index ix_curve_date (curve_date)

## coupon_schedules

| Column | Type | Null | Notes |
|---|---|---|---|
| id | BIGINT | no | PK |
| bond_id | INTEGER | no | FK → bonds.id (CASCADE) |
| accrual_start | DATE | no |  |
| accrual_end | DATE | no |  |
| payment_date | DATE | no |  |
| coupon_per_100 | NUMERIC(24, 12) | no |  |
| is_regular | BOOLEAN | no |  |
| generated_at | TIMESTAMP WITH TIME ZONE | no |  |

- unique (bond_id, accrual_end)

## discount_factors

| Column | Type | Null | Notes |
|---|---|---|---|
| id | BIGINT | no | PK |
| curve_id | INTEGER | no | FK → yield_curves.id (CASCADE) |
| tenor_years | FLOAT | no |  |
| discount_factor | FLOAT | no |  |

- unique (curve_id, tenor_years)

## raw_documents

| Column | Type | Null | Notes |
|---|---|---|---|
| id | INTEGER | no | PK |
| provider_id | INTEGER | no | FK → market_data_providers.id |
| source_url | VARCHAR(500) | no |  |
| source_identifier | VARCHAR(120) | yes |  |
| title | VARCHAR(400) | yes |  |
| published_date | DATE | yes |  |
| retrieved_at | TIMESTAMP WITH TIME ZONE | no |  |
| sha256 | VARCHAR(64) | no |  |
| content_type | VARCHAR(100) | yes |  |
| storage_path | VARCHAR(400) | no |  |
| ingestion_job_id | INTEGER | yes | FK → ingestion_jobs.id |

- unique (provider_id, sha256)

## yield_curve_points

| Column | Type | Null | Notes |
|---|---|---|---|
| id | BIGINT | no | PK |
| curve_id | INTEGER | no | FK → yield_curves.id (CASCADE) |
| tenor_years | FLOAT | no |  |
| zero_rate | FLOAT | no |  |
| par_yield | FLOAT | yes |  |
| point_kind | VARCHAR(16) | no |  |

- unique (curve_id, tenor_years)

## market_observations

| Column | Type | Null | Notes |
|---|---|---|---|
| id | BIGINT | no | PK |
| provider_id | INTEGER | no | FK → market_data_providers.id |
| bond_id | INTEGER | yes | FK → bonds.id |
| instrument_ref | VARCHAR(120) | no |  |
| observation_type | VARCHAR(60) | no |  |
| data_category | VARCHAR(32) | no |  |
| observation_date | DATE | no |  |
| observation_ts | TIMESTAMP WITH TIME ZONE | yes |  |
| settlement_date | DATE | yes |  |
| retrieved_at | TIMESTAMP WITH TIME ZONE | no |  |
| original_value | VARCHAR(120) | no |  |
| normalized_value | NUMERIC(28, 12) | no |  |
| unit | VARCHAR(40) | no |  |
| currency | VARCHAR(3) | yes |  |
| validation_status | VARCHAR(32) | no |  |
| validation_messages | JSON | no |  |
| source_url | VARCHAR(500) | no |  |
| source_identifier | VARCHAR(120) | yes |  |
| raw_document_id | INTEGER | yes | FK → raw_documents.id |
| ingestion_job_id | INTEGER | yes | FK → ingestion_jobs.id |
| provenance | JSON | no |  |
| dedupe_key | VARCHAR(64) | no | unique |

- index ix_obs_bond_date (bond_id, observation_date)
- index ix_obs_category (data_category)
- index ix_obs_type_date (observation_type, observation_date)
- unique (dedupe_key)

## data_quality_results

| Column | Type | Null | Notes |
|---|---|---|---|
| id | BIGINT | no | PK |
| ingestion_job_id | INTEGER | yes | FK → ingestion_jobs.id |
| observation_id | BIGINT | yes | FK → market_observations.id (CASCADE) |
| curve_id | INTEGER | yes | FK → yield_curves.id (CASCADE) |
| check_name | VARCHAR(80) | no |  |
| severity | VARCHAR(16) | no |  |
| passed | BOOLEAN | no |  |
| message | TEXT | no |  |
| subject | VARCHAR(200) | yes |  |
| checked_at | TIMESTAMP WITH TIME ZONE | no |  |

- index ix_dq_job (ingestion_job_id)

## valuation_requests

| Column | Type | Null | Notes |
|---|---|---|---|
| id | BIGINT | no | PK |
| bond_id | INTEGER | yes | FK → bonds.id |
| settlement_date | DATE | no |  |
| method | VARCHAR(16) | no |  |
| inputs | JSON | no |  |
| input_category | VARCHAR(32) | no |  |
| input_observation_id | BIGINT | yes | FK → market_observations.id |
| curve_id | INTEGER | yes | FK → yield_curves.id |
| scenario_id | INTEGER | yes | FK → scenarios.id |
| requested_by | VARCHAR(80) | no |  |
| requested_at | TIMESTAMP WITH TIME ZONE | no |  |

- index ix_valreq_time (requested_at)

## valuation_results

| Column | Type | Null | Notes |
|---|---|---|---|
| id | BIGINT | no | PK |
| request_id | BIGINT | no | FK → valuation_requests.id (CASCADE); unique |
| status | VARCHAR(16) | no |  |
| error_code | VARCHAR(40) | yes |  |
| error_message | TEXT | yes |  |
| clean_price | NUMERIC(24, 10) | yes |  |
| dirty_price | NUMERIC(24, 10) | yes |  |
| accrued_interest | NUMERIC(24, 10) | yes |  |
| model_yield | NUMERIC(20, 12) | yes |  |
| observed_price | NUMERIC(24, 10) | yes |  |
| observed_yield | NUMERIC(20, 12) | yes |  |
| calc_ms | FLOAT | yes |  |
| engine_version | VARCHAR(20) | no |  |
| diagnostics | JSON | no |  |
| computed_at | TIMESTAMP WITH TIME ZONE | no |  |

- unique (request_id)

## cash_flows

| Column | Type | Null | Notes |
|---|---|---|---|
| id | BIGINT | no | PK |
| valuation_result_id | BIGINT | no | FK → valuation_results.id (CASCADE) |
| accrual_start | DATE | no |  |
| accrual_end | DATE | no |  |
| payment_date | DATE | no |  |
| coupon | NUMERIC(24, 12) | no |  |
| principal | NUMERIC(24, 12) | no |  |
| time_years | FLOAT | no |  |
| discount_factor | FLOAT | no |  |
| present_value | FLOAT | no |  |

## risk_metrics

| Column | Type | Null | Notes |
|---|---|---|---|
| id | BIGINT | no | PK |
| valuation_result_id | BIGINT | no | FK → valuation_results.id (CASCADE); unique |
| macaulay_duration | NUMERIC(20, 10) | no |  |
| modified_duration | NUMERIC(20, 10) | no |  |
| convexity | NUMERIC(24, 10) | no |  |
| dv01 | NUMERIC(20, 10) | no |  |
| effective_duration | FLOAT | yes |  |
| key_rate_dv01 | JSON | yes |  |

- unique (valuation_result_id)

## user_sessions

Dashboard sign-ins. Only the SHA-256 of the session token is stored.

| Column | Type | Null | Notes |
|---|---|---|---|
| id | BIGINT | no | PK |
| token_hash | VARCHAR(64) | no | unique |
| user_id | INTEGER | no | FK → users.id (CASCADE) |
| created_at | TIMESTAMP WITH TIME ZONE | no |  |
| expires_at | TIMESTAMP WITH TIME ZONE | no | absolute end (8 h after sign-in by default) |
| last_seen_at | TIMESTAMP WITH TIME ZONE | no | idle timeout is measured from here |
| revoked_at | TIMESTAMP WITH TIME ZONE | yes | set on sign-out, password change or revoke-sessions |
| client_ip | VARCHAR(64) | yes |  |
| user_agent | VARCHAR(200) | yes |  |

- unique (token_hash)
- index ix_user_sessions_user_id (user_id)

## Database roles

The schema belongs to `bondcore_migrator`, which runs migrations. The application connects as `bondcore_app`, which has SELECT, INSERT and UPDATE on the data tables, SELECT and INSERT only on `audit_events`, SELECT only on `alembic_version`, and DELETE in addition on `user_sessions`. Neither role is a superuser. Grants are set by `src/bondcore/db/privileges.py` after every migration; the roles are created by `docker/postgres/roles.sql`. See `SECURITY.md`.
