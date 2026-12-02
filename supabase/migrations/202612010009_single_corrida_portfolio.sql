begin;
alter table public.investment_batches
    drop constraint investment_batches_portfolio_member_check,
    add constraint investment_batches_portfolio_member_check check (portfolio_member in ('tiny', 'cucu', 'corrida')),
    drop constraint investment_portfolio_scope,
    add constraint investment_portfolio_scope check (
        portfolio_scope = 'account'
        or (portfolio_member is not null and (
            portfolio_scope = 'open_positions' or portfolio_scope ~ '^plan:[a-z0-9][a-z0-9 -]{0,59}$'
            or (portfolio_member = 'corrida' and portfolio_scope ~ '^upload:[a-f0-9-]{36}$')
        ))
    );

create function public.confirm_corrida_portfolio(
    p_batch uuid, p_action text, p_rows jsonb, p_as_of date, p_source text, p_files text[], p_replaces uuid default null
) returns jsonb language plpgsql security definer set search_path = '' as $$
declare
    caller uuid := auth.uid();
    summary jsonb;
    existing public.investment_batches;
    replaced public.investment_batches;
    scope text := 'upload:' || p_batch::text;
begin
    if not exists (select 1 from investment_private.owners where id = caller) then
        raise exception 'Portfolio access denied';
    end if;
    if p_batch is null or p_action is null or p_action not in ('add', 'replace_upload', 'replace_all')
       or (p_action = 'replace_upload') <> (p_replaces is not null)
       or p_as_of is null or p_as_of > (now() at time zone 'Europe/Lisbon')::date
       or p_source is null or p_source not in ('spreadsheet', 'screenshot')
       or p_files is null or cardinality(p_files) not between 1 and 10
       or exists (select 1 from unnest(p_files) f where f is null or f !~ '^[a-f0-9]{64}$')
       or cardinality(p_files) <> (select count(distinct f) from unnest(p_files) f)
       or jsonb_typeof(p_rows) is distinct from 'array' then
        raise exception 'Portfolio upload is invalid';
    end if;
    if jsonb_array_length(p_rows) > 2000 or (p_action = 'add' and jsonb_array_length(p_rows) = 0)
       or exists (
          select 1 from jsonb_to_recordset(p_rows)
            as s(symbol text, quantity numeric, currency text, exit_on date, target numeric, stop numeric,
                 market_value_eur text, open_profit_eur text)
          where symbol is null or symbol !~ '^[A-Z0-9][A-Z0-9._&-]{0,29}\.[A-Z]{2,3}$'
             or quantity is null or quantity < 0 or quantity > 999999999 or scale(quantity) > 8
             or (p_action = 'add' and quantity = 0)
             or (currency is not null and currency !~ '^[A-Z]{3}$')
             or (target is not null and (not (target > 0 and target <= 999999999) or currency is null))
             or (stop is not null and (not (stop > 0 and stop <= 999999999) or currency is null))
             or (market_value_eur is not null and market_value_eur !~ '^\d{1,12}(\.\d{1,2})?$')
             or (open_profit_eur is not null and open_profit_eur !~ '^-?\d{1,12}(\.\d{1,2})?$')
             or (quantity = 0 and (market_value_eur is not null or open_profit_eur is not null))
       )
       or exists (select 1 from jsonb_to_recordset(p_rows) as s(symbol text) group by symbol having count(*) > 1)
    then
        raise exception 'Portfolio holdings are invalid';
    end if;
    summary := jsonb_build_object('positions', p_rows, 'source', p_source, 'action', p_action,
        'confirmed', jsonb_array_length(p_rows), 'files', (select jsonb_agg(f order by f) from unnest(p_files) f),
        'replaces', p_replaces);
    perform pg_advisory_xact_lock(hashtextextended(caller::text, 0));
    select * into existing from public.investment_batches where owner = caller and id = p_batch;
    if found then
        if existing.as_of is distinct from p_as_of or existing.reconciliation is distinct from summary then
            raise exception 'Upload ID has already been used with different details';
        end if;
        return summary;
    end if;
    if p_action = 'add' and exists (
        select 1 from public.investment_batches
        where owner = caller and reversed_at is null and reconciliation->'files' ?| p_files
    ) then
        raise exception 'A selected file has already been confirmed. Select new files or explicitly replace an upload.';
    end if;
    if p_action = 'replace_upload' then
        select * into replaced from public.investment_batches
        where owner = caller and id = p_replaces and portfolio_member = 'corrida' and reversed_at is null;
        if not found or p_as_of < replaced.as_of or exists (
            select 1 from public.investment_batches b
            where b.owner = caller and b.reversed_at is null
              and (b.portfolio_scope = replaced.portfolio_scope or b.reconciliation->>'action' = 'replace_all')
              and (b.confirmed_at, b.id) > (replaced.confirmed_at, replaced.id)
        ) then
            raise exception 'Select the current confirmed upload and use its holdings date or a later date.';
        end if;
        scope := replaced.portfolio_scope;
    end if;
    insert into public.investment_batches(id, owner, portfolio_member, portfolio_scope, kind, confirmed_at, as_of, reconciliation)
        values (p_batch, caller, 'corrida', scope, 'complete_snapshot', clock_timestamp(), p_as_of, summary);
    return summary;
end $$;

revoke all on function public.confirm_corrida_portfolio(uuid,text,jsonb,date,text,text[],uuid) from public, anon, authenticated;
grant execute on function public.confirm_corrida_portfolio(uuid,text,jsonb,date,text,text[],uuid) to authenticated;
revoke execute on function public.confirm_corrida_holdings(uuid,text,text,jsonb,date,text,text) from authenticated;

create or replace function public.reverse_investment_batch(p_batch uuid) returns void
language plpgsql security definer set search_path = '' as $$
declare caller uuid := auth.uid();
begin
    if not exists (select 1 from investment_private.owners where id = caller) then
        raise exception 'Portfolio access denied';
    end if;
    perform pg_advisory_xact_lock(hashtextextended(caller::text, 0));
    if exists (
        select 1 from public.investment_batches where owner = caller and reversed_at is null
          and reconciliation->>'replaces' = p_batch::text
    ) then
        raise exception 'Reverse the more recent correction first.';
    end if;
    update public.investment_batches set reversed_at = clock_timestamp()
      where id = p_batch and owner = caller and reversed_at is null;
    perform investment_private.verify_holdings(caller);
end $$;

-- Existing source scopes remain available for audit. The report and dashboard
-- have a single owner row, with independent uploads summed by their consumers.
create or replace view public.investment_corrida_accounts with (security_invoker = true) as
with resets as (
    select distinct on (owner) owner, id, confirmed_at, as_of
    from public.investment_batches
    where portfolio_member = 'corrida' and reversed_at is null and reconciliation->>'action' = 'replace_all'
    order by owner, confirmed_at desc, id desc
), active as (
    select b.id, b.owner, b.as_of
    from public.investment_batches b left join resets r using (owner)
    where b.portfolio_member is not null and b.reversed_at is null
      and (r.id is null or (b.confirmed_at, b.id) >= (r.confirmed_at, r.id))
), accounts as (
    select a.owner, 'corrida'::text as portfolio_member, max(a.as_of) as latest_as_of, r.as_of as complete_as_of
    from active a left join resets r using (owner)
    group by a.owner, r.as_of
)
select a.*, coalesce((
    select jsonb_agg(jsonb_build_object(
        'symbol', h.symbol, 'quantity', h.quantity::text, 'currency', h.currency,
        'scope', h.portfolio_scope, 'as_of', h.as_of, 'upload_id', h.upload_id, 'exit_on', h.exit_on,
        'original_exit_on', h.original_exit_on, 'target', h.target, 'stop', h.stop,
        'market_value_eur', quote.market_value_eur, 'open_profit_eur', quote.open_profit_eur
    ) order by h.symbol, h.portfolio_scope, h.upload_id)
    from public.investment_corrida_holdings h
    join active v on v.id = h.upload_id and v.owner = h.owner
    join public.investment_batches b on b.id = v.id
    cross join lateral jsonb_to_recordset(b.reconciliation->'positions')
        as quote(symbol text, market_value_eur text, open_profit_eur text)
    where h.owner = a.owner and quote.symbol = h.symbol
), '[]'::jsonb) as holdings
from accounts a;

alter function public.read_corrida_daily_inputs(date) rename to read_corrida_scoped_daily_inputs;
alter function public.read_corrida_scoped_daily_inputs(date) set schema investment_private;
revoke all on function investment_private.read_corrida_scoped_daily_inputs(date) from public, anon, authenticated;

create function public.read_corrida_daily_inputs(p_before date default (now() at time zone 'Europe/Lisbon')::date)
returns jsonb language plpgsql stable security definer set search_path = '' as $$
declare
    portfolio_owner uuid := investment_private.reporter_owner();
    inputs jsonb := investment_private.read_corrida_scoped_daily_inputs(p_before);
    reset_time timestamptz;
    reset_id uuid;
begin
    select confirmed_at, id into reset_time, reset_id from public.investment_batches
    where owner = portfolio_owner and portfolio_member = 'corrida'
      and reversed_at is null and reconciliation->>'action' = 'replace_all'
    order by confirmed_at desc, id desc limit 1;
    if not found then return inputs; end if;
    return jsonb_set(inputs, '{previous_sells}', coalesce((
        select jsonb_agg(alert)
        from jsonb_array_elements(inputs->'previous_sells') alert
        where exists (
            select 1 from jsonb_array_elements_text(alert->'lot'->'upload_ids') original(id)
            join public.investment_batches b on b.owner = portfolio_owner and b.id::text = original.id
            where (b.confirmed_at, b.id) >= (reset_time, reset_id)
        )
    ), '[]'::jsonb));
end $$;
revoke all on function public.read_corrida_daily_inputs(date) from public, anon, authenticated;
grant execute on function public.read_corrida_daily_inputs(date) to authenticated;
commit;
