begin;
create schema if not exists investment_private;
revoke all on schema investment_private from public, anon, authenticated;
create table investment_private.owners (id uuid primary key references auth.users);
create table public.investment_batches (
    id uuid primary key, owner uuid not null references auth.users,
    kind text not null check (kind in ('manual', 'transactions', 'complete_snapshot', 'partial_snapshot')),
    confirmed_at timestamptz not null default now(), as_of date,
    reversed_at timestamptz, reconciliation jsonb not null default '{}'
);
create table public.investment_transactions (
    id bigint generated always as identity primary key,
    owner uuid not null references auth.users,
    batch uuid not null references public.investment_batches,
    broker_id text,
    kind text not null check (kind in ('buy','sell','dividend','fee')),
    symbol text not null check (symbol ~ '^[A-Z0-9][A-Z0-9._&-]{0,29}\.[A-Z]{2,3}$'),
    occurred_at timestamptz not null,
    quantity numeric(22,8) check (quantity > 0),
    price numeric(22,8) check (price > 0),
    cash numeric(22,8) check (cash > 0),
    currency text not null check (currency ~ '^[A-Z]{3}$'),
    fx_eur numeric(22,12) not null check (fx_eur > 0 and (currency <> 'EUR' or fx_eur = 1)),
    fee_eur numeric(22,8) not null check (fee_eur >= 0),
    thesis text check (length(thesis) <= 4000),
    exit_on date,
    target numeric(22,8) check (target > 0),
    stop numeric(22,8) check (stop > 0),
    recommendation text check (length(recommendation) <= 200),
    check (case when kind in ('buy','sell') then quantity is not null and price is not null and cash is null
                else cash is not null and quantity is null and price is null end)
);
create index investment_transaction_owner on public.investment_transactions (owner, occurred_at, id);
create view public.investment_ledger with (security_invoker = true) as
select t.* from public.investment_transactions t join public.investment_batches b on t.batch = b.id
where b.reversed_at is null;
create table public.investment_daily (
    owner uuid not null references auth.users, report_date date not null,
    report jsonb not null, primary key (owner, report_date)
);
alter table public.investment_batches enable row level security;
alter table public.investment_transactions enable row level security;
alter table public.investment_daily enable row level security;
create policy investment_read_batches on public.investment_batches for select to authenticated using (owner = auth.uid());
create policy investment_read_transactions on public.investment_transactions for select to authenticated using (owner = auth.uid());
create policy investment_read_daily on public.investment_daily for select to authenticated using (owner = auth.uid());
revoke all on public.investment_batches, public.investment_transactions, public.investment_ledger,
    public.investment_daily from public, anon, authenticated;
grant select on public.investment_batches, public.investment_transactions, public.investment_ledger,
    public.investment_daily to authenticated;
grant select on public.investment_batches, public.investment_transactions, public.investment_ledger to service_role;
grant select,insert,update on public.investment_daily to service_role;

create function investment_private.verify_holdings(p_owner uuid) returns void
language plpgsql set search_path = '' as $$
begin
    if exists (select 1 from (
        select sum(case when kind = 'buy' then quantity else -quantity end) over
            (partition by symbol order by occurred_at, id rows unbounded preceding) as position
        from public.investment_ledger where owner = p_owner and kind in ('buy','sell')
    ) t where position < 0) then
        raise exception 'Transaction history would contain a negative position';
    end if;
end $$;

create function public.confirm_investment_batch(p_batch uuid, p_kind text, p_rows jsonb, p_as_of date default null)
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
        if candidate.occurred_at > now() or candidate.occurred_at is null
           or (p_kind = 'manual' and candidate.kind = 'buy'
               and (nullif(trim(candidate.thesis), '') is null or candidate.exit_on is null
                    or candidate.exit_on < candidate.occurred_at::date)) then
            raise exception 'Transaction date or investment plan is invalid';
        end if;
        select array_agg(id) into matches from public.investment_ledger t
        where t.owner = caller and (
           (candidate.broker_id is not null and t.broker_id = candidate.broker_id)
           or (p_kind = 'transactions' and t.broker_id is null and t.batch <> p_batch
               and t.symbol = candidate.symbol and t.kind = candidate.kind and t.currency = candidate.currency
               and (t.occurred_at at time zone 'Europe/Lisbon')::date =
                   (candidate.occurred_at at time zone 'Europe/Lisbon')::date
               and t.quantity is not distinct from candidate.quantity and t.price is not distinct from candidate.price
               and t.cash is not distinct from candidate.cash));
        if cardinality(matches) > 1 then
            raise exception 'Multiple matching transactions. Review the import';
        elsif cardinality(matches) = 1 then
            if exists (select 1 from public.investment_ledger t where t.id = matches[1] and
               row(t.kind,t.symbol,t.currency,t.quantity,t.price,t.cash,t.fx_eur,t.fee_eur)
               is distinct from row(candidate.kind,candidate.symbol,candidate.currency,candidate.quantity,
                                    candidate.price,candidate.cash,candidate.fx_eur,candidate.fee_eur)) then
                raise exception 'Confirmed transaction conflicts with import';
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

create function public.confirm_investment_snapshot(p_batch uuid, p_kind text, p_rows jsonb, p_as_of date)
returns jsonb language plpgsql security definer set search_path = '' as $$
declare
    caller uuid := auth.uid();
    discrepancies jsonb;
    summary jsonb;
begin
    if not exists (select 1 from investment_private.owners where id = caller) then
        raise exception 'Portfolio access denied';
    end if;
    if p_kind not in ('complete_snapshot', 'partial_snapshot') or p_as_of is null or p_as_of > current_date
       or jsonb_typeof(p_rows) is distinct from 'array' or jsonb_array_length(p_rows) > 2000
       or (p_kind = 'partial_snapshot' and jsonb_array_length(p_rows) = 0)
       or exists (select 1 from jsonb_to_recordset(p_rows) as s(symbol text, quantity numeric)
                  where s.symbol is null or s.symbol !~ '^[A-Z0-9][A-Z0-9._&-]{0,29}\.[A-Z]{2,3}$'
                     or s.quantity is null or s.quantity < 0 or s.quantity > 999999999
                     or scale(s.quantity) > 8)
       or exists (select 1 from jsonb_to_recordset(p_rows) as s(symbol text, quantity numeric)
                  group by s.symbol having count(*) > 1) then
        raise exception 'Snapshot data is invalid';
    end if;
    perform pg_advisory_xact_lock(hashtextextended(caller::text, 0));
    if exists (select 1 from public.investment_batches where id = p_batch and owner = caller) then
        return (select reconciliation from public.investment_batches where id = p_batch);
    end if;
    with ledger as (
        select symbol, sum(case when kind = 'buy' then quantity else -quantity end) as quantity
        from public.investment_ledger
        where owner = caller and kind in ('buy','sell')
          and (occurred_at at time zone 'Europe/Lisbon')::date <= p_as_of
        group by symbol
    ), snapshot as (
        select * from jsonb_to_recordset(p_rows) as s(symbol text, quantity numeric)
    )
    select coalesce(jsonb_agg(jsonb_build_object('symbol', coalesce(s.symbol, l.symbol),
                'ledger_quantity', coalesce(l.quantity, 0), 'statement_quantity', coalesce(s.quantity, 0))), '[]')
    into discrepancies from ledger l full join snapshot s using (symbol)
    where (s.symbol is not null or p_kind = 'complete_snapshot')
      and coalesce(s.quantity, 0) <> coalesce(l.quantity, 0);
    summary := jsonb_build_object('positions', p_rows, 'discrepancies', discrepancies);
    insert into public.investment_batches(id, owner, kind, as_of, reconciliation)
    values (p_batch, caller, p_kind, p_as_of, summary);
    return summary;
end $$;

create function public.reverse_investment_batch(p_batch uuid) returns void
language plpgsql security definer set search_path = '' as $$
declare caller uuid := auth.uid();
begin
    if not exists (select 1 from investment_private.owners where id = caller) then
        raise exception 'Portfolio access denied';
    end if;
    perform pg_advisory_xact_lock(hashtextextended(caller::text, 0));
    update public.investment_batches set reversed_at = now()
      where id = p_batch and owner = caller and reversed_at is null;
    perform investment_private.verify_holdings(caller);
end $$;

revoke all on function public.confirm_investment_batch(uuid,text,jsonb,date),
    public.confirm_investment_snapshot(uuid,text,jsonb,date),
    public.reverse_investment_batch(uuid) from public, anon;
grant execute on function public.confirm_investment_batch(uuid,text,jsonb,date),
    public.confirm_investment_snapshot(uuid,text,jsonb,date),
    public.reverse_investment_batch(uuid) to authenticated;
commit;
