-- Apply only when configuring the optional encrypted portfolio backup.
begin;
create role corrida_investment_backup nologin;
grant usage on schema public, investment_private to corrida_investment_backup;
grant select on public.investment_batches, public.investment_transactions, public.investment_daily,
    public.investment_preferences, public.investment_plan_revisions,
    investment_private.broker_matches to corrida_investment_backup;
grant select on sequence public.investment_transactions_id_seq, public.investment_plan_revisions_id_seq
    to corrida_investment_backup;

create policy investment_backup_batches on public.investment_batches
    for select to corrida_investment_backup using (true);
create policy investment_backup_transactions on public.investment_transactions
    for select to corrida_investment_backup using (true);
create policy investment_backup_daily on public.investment_daily
    for select to corrida_investment_backup using (true);
create policy investment_backup_preferences on public.investment_preferences
    for select to corrida_investment_backup using (true);
create policy investment_backup_plan_revisions on public.investment_plan_revisions
    for select to corrida_investment_backup using (true);
commit;
