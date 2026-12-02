begin;
alter table public.investment_batches
    add column portfolio_scope text not null default 'account',
    add constraint investment_portfolio_scope check (
        portfolio_scope = 'account'
        or (portfolio_member is not null and (
            portfolio_scope = 'open_positions' or portfolio_scope ~ '^plan:[a-z0-9][a-z0-9 -]{0,59}$'
        ))
    );

drop index public.investment_portfolio_upload_order;
create index investment_portfolio_upload_order on public.investment_batches
    (owner, portfolio_member, portfolio_scope, as_of desc, confirmed_at desc, id desc)
    where portfolio_member is not null and reversed_at is null;

alter function public.confirm_corrida_holdings(uuid,text,text,jsonb,date,text)
    set schema investment_private;
revoke all on function investment_private.confirm_corrida_holdings(uuid,text,text,jsonb,date,text)
    from public, anon, authenticated;

create function public.confirm_corrida_holdings(
    p_batch uuid, p_member text, p_kind text, p_rows jsonb, p_as_of date, p_source text,
    p_scope text default 'account'
) returns jsonb language plpgsql security definer set search_path = '' as $$
declare
    caller uuid := auth.uid();
    existing_scope text;
    summary jsonb;
begin
    if not exists (select 1 from investment_private.owners where id = caller) then
        raise exception 'Portfolio access denied';
    end if;
    if p_scope is null or p_scope <> btrim(p_scope)
       or (p_scope not in ('account', 'open_positions') and p_scope !~ '^plan:[a-z0-9][a-z0-9 -]{0,59}$') then
        raise exception 'Portfolio upload source is invalid';
    end if;
    perform pg_advisory_xact_lock(hashtextextended(caller::text, 0));
    select portfolio_scope into existing_scope from public.investment_batches where id = p_batch and owner = caller;
    if found then
        if existing_scope is distinct from p_scope then
            raise exception 'Upload ID has already been used with different details';
        end if;
        return investment_private.confirm_corrida_holdings(p_batch, p_member, p_kind, p_rows, p_as_of, p_source);
    end if;
    -- Whole-account and individual-source uploads can describe the same shares.
    if exists (
        select 1 from public.investment_batches
        where owner = caller and portfolio_member = p_member and reversed_at is null
          and (portfolio_scope = 'account') <> (p_scope = 'account')
    ) then
        raise exception 'This account has uploads with overlapping coverage. Review and reverse the conflicting uploads before switching sources.';
    end if;
    summary := investment_private.confirm_corrida_holdings(p_batch, p_member, p_kind, p_rows, p_as_of, p_source);
    update public.investment_batches set portfolio_scope = p_scope where id = p_batch and owner = caller;
    return summary;
end $$;

revoke all on function public.confirm_corrida_holdings(uuid,text,text,jsonb,date,text,text) from public, anon;
grant execute on function public.confirm_corrida_holdings(uuid,text,text,jsonb,date,text,text) to authenticated;

-- Full and partial snapshots reconcile within one source. Corrida-level consumers
-- sum the surviving quantities across all sources for the symbol.
create or replace view public.investment_corrida_holdings with (security_invoker = true) as
with uploads as (
    select id, owner, portfolio_member, portfolio_scope, kind, as_of, confirmed_at, reconciliation
    from public.investment_batches
    where portfolio_member is not null and reversed_at is null
), complete as (
    select distinct on (owner, portfolio_member, portfolio_scope) owner, portfolio_member, portfolio_scope, as_of, confirmed_at, id
    from uploads where kind = 'complete_snapshot'
    order by owner, portfolio_member, portfolio_scope, as_of desc, confirmed_at desc, id desc
), latest as (
    select distinct on (u.owner, u.portfolio_member, u.portfolio_scope, s.symbol)
        u.owner, u.portfolio_member, u.as_of, u.id as upload_id, s.symbol, s.quantity, s.currency, s.exit_on, s.target, s.stop, u.portfolio_scope
    from uploads u
    left join complete c using (owner, portfolio_member, portfolio_scope)
    cross join lateral jsonb_to_recordset(u.reconciliation->'positions')
        as s(symbol text, quantity numeric, currency text, exit_on date, target numeric, stop numeric)
    where c.id is null or (u.as_of, u.confirmed_at, u.id) >= (c.as_of, c.confirmed_at, c.id)
    order by u.owner, u.portfolio_member, u.portfolio_scope, s.symbol, u.as_of desc, u.confirmed_at desc, u.id desc
)
select * from latest where quantity > 0;

create or replace view public.investment_corrida_accounts with (security_invoker = true) as
with accounts as (
    select owner, portfolio_member, max(as_of) as latest_as_of,
           max(as_of) filter (where kind = 'complete_snapshot' and portfolio_scope = 'account') as complete_as_of
    from public.investment_batches
    where portfolio_member is not null and reversed_at is null
    group by owner, portfolio_member
)
select a.*, coalesce((
    select jsonb_agg(jsonb_build_object(
        'symbol', h.symbol, 'quantity', h.quantity::text, 'currency', h.currency,
        'scope', h.portfolio_scope, 'as_of', h.as_of, 'upload_id', h.upload_id, 'exit_on', h.exit_on, 'target', h.target, 'stop', h.stop
    ) order by h.symbol, h.portfolio_scope)
    from public.investment_corrida_holdings h
    where h.owner = a.owner and h.portfolio_member = a.portfolio_member
), '[]'::jsonb) as holdings
from accounts a;

commit;
