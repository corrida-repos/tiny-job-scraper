begin;
create table public.investment_preferences (
    owner uuid primary key references auth.users,
    reconciliation_days int not null check (reconciliation_days between 1 and 90)
);
create table public.investment_plan_revisions (
    id bigint generated always as identity primary key,
    owner uuid not null references auth.users,
    purchase_id bigint not null references public.investment_transactions,
    revised_at timestamptz not null default now(),
    exit_on date not null,
    thesis text not null check (length(thesis) between 1 and 4000),
    reason text not null check (length(reason) between 1 and 4000),
    target numeric(22,8) check (target > 0),
    stop numeric(22,8) check (stop > 0)
);
alter table public.investment_preferences enable row level security;
alter table public.investment_plan_revisions enable row level security;
create policy investment_read_preferences on public.investment_preferences for select to authenticated using (owner = auth.uid());
create policy investment_read_plan_revisions on public.investment_plan_revisions for select to authenticated using (owner = auth.uid());
revoke all on public.investment_preferences, public.investment_plan_revisions from public, anon, authenticated;
grant select on public.investment_preferences, public.investment_plan_revisions to authenticated, service_role;
create function public.save_investment_preferences(p_reconciliation_days int) returns void
language plpgsql security definer set search_path = '' as $$
declare caller uuid := auth.uid();
begin
    if not exists (select 1 from investment_private.owners where id = caller) then
        raise exception 'Portfolio access denied';
    end if;
    insert into public.investment_preferences values (caller, p_reconciliation_days)
    on conflict (owner) do update set reconciliation_days = excluded.reconciliation_days;
end $$;
create function public.revise_investment_plan(p_purchase bigint, p_exit_on date, p_thesis text,
                                              p_reason text, p_target numeric, p_stop numeric)
returns void language plpgsql security definer set search_path = '' as $$
declare caller uuid := auth.uid();
begin
    if not exists (select 1 from investment_private.owners where id = caller) then
        raise exception 'Portfolio access denied';
    end if;
    perform pg_advisory_xact_lock(hashtextextended(caller::text, 0));
    if not exists (select 1 from public.investment_ledger where owner = caller and id = p_purchase and kind = 'buy'
                   and p_exit_on >= (occurred_at at time zone 'Europe/Lisbon')::date) then
        raise exception 'Active purchase or date is invalid';
    end if;
    insert into public.investment_plan_revisions (owner, purchase_id, exit_on, thesis, reason, target, stop)
        values (caller, p_purchase, p_exit_on, trim(p_thesis), trim(p_reason), p_target, p_stop);
end $$;
revoke all on function public.save_investment_preferences(int),
    public.revise_investment_plan(bigint,date,text,text,numeric,numeric) from public, anon;
grant execute on function public.save_investment_preferences(int),
    public.revise_investment_plan(bigint,date,text,text,numeric,numeric) to authenticated;
create table investment_private.broker_matches (
    owner uuid not null references auth.users,
    batch uuid not null references public.investment_batches,
    broker_id text not null,
    transaction_id bigint not null references public.investment_transactions,
    primary key (batch, broker_id)
);
create or replace function public.confirm_investment_batch(p_batch uuid, p_kind text, p_rows jsonb, p_as_of date default null)
returns jsonb language plpgsql security definer set search_path = '' as $$
declare
    caller uuid := auth.uid();
    item jsonb;
    candidate public.investment_transactions;
    matches bigint[];
    inserted int := 0;
    duplicates int := 0;
begin
    if not exists (select 1 from investment_private.owners where id = caller) then
        raise exception 'Portfolio access denied';
    end if;
    perform pg_advisory_xact_lock(hashtextextended(caller::text, 0));
    if exists (select 1 from public.investment_batches where id = p_batch and owner = caller) then
        return (select reconciliation from public.investment_batches where id = p_batch);
    end if;
    if p_kind not in ('manual', 'transactions') or jsonb_typeof(p_rows) is distinct from 'array'
       or jsonb_array_length(p_rows) not between 1 and 2000
       or (p_kind = 'manual' and jsonb_array_length(p_rows) <> 1)
       or p_as_of > current_date then
        raise exception 'Invalid confirmation batch';
    end if;
    insert into public.investment_batches(id, owner, kind, as_of) values (p_batch, caller, p_kind, p_as_of);
    for item in select value from jsonb_array_elements(p_rows) loop
        candidate := jsonb_populate_record(null::public.investment_transactions, item);
        if p_kind = 'transactions' and (nullif(trim(candidate.broker_id), '') is null
                                        or length(candidate.broker_id) > 160) then
            raise exception 'An exact broker transaction ID is required';
        end if;
        if candidate.occurred_at > now() or candidate.occurred_at is null
           or (p_kind = 'manual' and candidate.kind = 'buy'
               and (nullif(trim(candidate.thesis), '') is null or candidate.exit_on is null
                    or candidate.exit_on < candidate.occurred_at::date)) then
            raise exception 'Transaction date or investment plan is invalid';
        end if;
        select array_agg(id) into matches from public.investment_ledger t
        where t.owner = caller and (
           (candidate.broker_id is not null and (t.broker_id = candidate.broker_id or exists (
               select 1 from investment_private.broker_matches m
               join public.investment_batches b on b.id = m.batch
               where m.owner = caller and m.transaction_id = t.id
                 and m.broker_id = candidate.broker_id and b.reversed_at is null)))
           or (p_kind = 'transactions' and t.broker_id is null and t.batch <> p_batch
               and t.symbol = candidate.symbol and t.kind = candidate.kind and t.currency = candidate.currency
               and (t.occurred_at at time zone 'Europe/Lisbon')::date =
                   (candidate.occurred_at at time zone 'Europe/Lisbon')::date
               and t.quantity is not distinct from candidate.quantity and t.price is not distinct from candidate.price
               and t.cash is not distinct from candidate.cash
               and not exists (select 1 from investment_private.broker_matches m
                               join public.investment_batches b on b.id = m.batch
                               where m.transaction_id = t.id and b.reversed_at is null)));
        if cardinality(matches) > 1 then
            raise exception 'Multiple matching transactions. Review the import';
        elsif cardinality(matches) = 1 then
            if exists (select 1 from public.investment_ledger t where t.id = matches[1] and
               row(t.kind,t.symbol,t.currency,t.quantity,t.price,t.cash,t.fx_eur,t.fee_eur)
               is distinct from row(candidate.kind,candidate.symbol,candidate.currency,candidate.quantity,
                                    candidate.price,candidate.cash,candidate.fx_eur,candidate.fee_eur)) then
                raise exception 'Confirmed transaction conflicts with import';
            end if;
            if p_kind = 'transactions' and exists (
                select 1 from public.investment_ledger t where t.id = matches[1] and t.broker_id is null
            ) then
                insert into investment_private.broker_matches(owner, batch, broker_id, transaction_id)
                values (caller, p_batch, candidate.broker_id, matches[1])
                on conflict do nothing;
            end if;
            duplicates := duplicates + 1;
            continue;
        end if;
        insert into public.investment_transactions
            (owner,batch,broker_id,kind,symbol,occurred_at,quantity,price,cash,currency,fx_eur,fee_eur,
             thesis,exit_on,target,stop,recommendation)
        values (caller,p_batch,candidate.broker_id,candidate.kind,candidate.symbol,candidate.occurred_at,
                candidate.quantity,candidate.price,candidate.cash,candidate.currency,candidate.fx_eur,candidate.fee_eur,
                candidate.thesis,candidate.exit_on,candidate.target,candidate.stop,candidate.recommendation);
        inserted := inserted + 1;
    end loop;
    perform investment_private.verify_holdings(caller);
    update public.investment_batches set reconciliation = jsonb_build_object('inserted', inserted, 'duplicates', duplicates)
        where id = p_batch;
    return jsonb_build_object('inserted', inserted, 'duplicates', duplicates);
end $$;

create or replace function public.reverse_investment_batch(p_batch uuid) returns void
language plpgsql security definer set search_path = '' as $$
declare caller uuid := auth.uid();
begin
    if not exists (select 1 from investment_private.owners where id = caller) then
        raise exception 'Portfolio access denied';
    end if;
    perform pg_advisory_xact_lock(hashtextextended(caller::text, 0));
    if exists (
        select 1 from investment_private.broker_matches m
        join public.investment_transactions t on t.id = m.transaction_id
        join public.investment_batches b on b.id = m.batch
        where t.batch = p_batch and m.owner = caller and b.reversed_at is null
    ) then
        raise exception 'Reverse the matching statement batch before reversing this purchase or sale';
    end if;
    update public.investment_batches set reversed_at = now()
      where id = p_batch and owner = caller and reversed_at is null;
    perform investment_private.verify_holdings(caller);
end $$;

commit;
