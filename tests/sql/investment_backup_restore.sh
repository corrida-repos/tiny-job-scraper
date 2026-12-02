#!/usr/bin/env bash
# Run only against the synthetic lifecycle database.
set -euo pipefail

test -n "${PGDATABASE:?Select the test database}"
recovery_db="portfolio_recovery_$$"
workspace="$(mktemp -d)"
trap 'dropdb --if-exists "$recovery_db" >/dev/null 2>&1 || true; rm -rf "$workspace"' EXIT

psql -q -v ON_ERROR_STOP=1 -f supabase/investment-backup-role.sql
psql -q -v ON_ERROR_STOP=1 <<'SQL'
set role corrida_investment_backup;
do $$
begin
    assert (select count(*) from public.investment_batches) > 0;
    assert (select count(*) from public.investment_daily) > 0;
    assert not has_table_privilege(current_user, 'public.investment_batches', 'INSERT,UPDATE,DELETE');
    assert not has_table_privilege(current_user, 'investment_private.owners', 'SELECT');
    assert not has_table_privilege(current_user, 'investment_private.daily_reporters', 'SELECT');
end $$;
SQL

age-keygen -o "$workspace/identity" 2>/dev/null
recipient="$(age-keygen -y "$workspace/identity")"
PGOPTIONS='-c role=corrida_investment_backup' INVESTMENT_DUMP_DSN="$PGDATABASE" \
    sh scripts/dump-investment-portfolio.sh |
    age -r "$recipient" -o "$workspace/portfolio.dump.age"

createdb "$recovery_db"
{
    sed '/^create role /d' tests/sql/investment_auth_fixture.sql
    cat supabase/migrations/*.sql
    printf "insert into auth.users values ('33333333-3333-4333-8333-333333333333'), ('44444444-4444-4444-8444-444444444444');\n"
} | psql -q -d "$recovery_db" -v ON_ERROR_STOP=1

age -d -i "$workspace/identity" "$workspace/portfolio.dump.age" |
    pg_restore -d "$recovery_db" --data-only --single-transaction --exit-on-error

# Compare both the historical rows and the next identifiers to catch incomplete restores.
cat > "$workspace/verify.sql" <<'SQL'
select to_jsonb(t) from public.investment_batches t order by id;
select to_jsonb(t) from public.investment_transactions t order by id;
select to_jsonb(t) from public.investment_daily t order by owner, report_date;
select to_jsonb(t) from public.investment_preferences t order by owner;
select to_jsonb(t) from public.investment_plan_revisions t order by id;
select to_jsonb(t) from investment_private.broker_matches t order by owner, batch, broker_id;
select last_value, is_called from public.investment_transactions_id_seq;
select last_value, is_called from public.investment_plan_revisions_id_seq;
SQL
psql -qAt -v ON_ERROR_STOP=1 -f "$workspace/verify.sql" > "$workspace/source"
psql -qAt -d "$recovery_db" -v ON_ERROR_STOP=1 -f "$workspace/verify.sql" > "$workspace/restored"
cmp -s "$workspace/source" "$workspace/restored"
