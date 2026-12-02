#!/bin/sh
set -eu

exec pg_dump --dbname="${INVESTMENT_DUMP_DSN:?Missing backup connection}" \
    --format=custom --data-only --enable-row-security \
    --table=public.investment_batches --table=public.investment_transactions \
    --table=public.investment_daily --table=public.investment_preferences \
    --table=public.investment_plan_revisions --table=investment_private.broker_matches
