begin;
alter table public.investment_batches
    add column portfolio_member text check (portfolio_member in ('tiny', 'cucu')),
    add constraint investment_portfolio_batch_kind check (
        portfolio_member is null or kind in ('complete_snapshot', 'partial_snapshot')
    );
create index investment_portfolio_upload_order on public.investment_batches
    (owner, portfolio_member, as_of desc, confirmed_at desc, id desc)
    where portfolio_member is not null and reversed_at is null;

create function public.confirm_corrida_holdings(
    p_batch uuid, p_member text, p_kind text, p_rows jsonb, p_as_of date, p_source text
) returns jsonb language plpgsql security definer set search_path = '' as $$
declare
    caller uuid := auth.uid();
    summary jsonb;
    existing public.investment_batches;
begin
    if not exists (select 1 from investment_private.owners where id = caller) then
        raise exception 'Portfolio access denied';
    end if;
    if p_member is null or p_member not in ('tiny', 'cucu')
       or p_source is null or p_source not in ('spreadsheet', 'screenshot')
       or p_kind is null or p_kind not in ('complete_snapshot', 'partial_snapshot')
       or p_as_of is null or p_as_of > (now() at time zone 'Europe/Lisbon')::date
       or jsonb_typeof(p_rows) is distinct from 'array' or jsonb_array_length(p_rows) > 2000
       or (p_kind = 'partial_snapshot' and jsonb_array_length(p_rows) = 0)
       or exists (
           select 1 from jsonb_to_recordset(p_rows)
               as s(symbol text, quantity numeric, currency text, exit_on date, target numeric, stop numeric)
           where s.symbol is null or s.symbol !~ '^[A-Z0-9][A-Z0-9._&-]{0,29}\.[A-Z]{2,3}$'
              or s.quantity is null or s.quantity < 0 or s.quantity > 999999999 or scale(s.quantity) > 8
              or (s.currency is not null and s.currency !~ '^[A-Z]{3}$')
              or (s.target is not null and (not (s.target > 0 and s.target <= 999999999) or s.currency is null))
              or (s.stop is not null and (not (s.stop > 0 and s.stop <= 999999999) or s.currency is null))
       )
       or exists (select 1 from jsonb_to_recordset(p_rows) as s(symbol text) group by s.symbol having count(*) > 1)
    then
        raise exception 'Portfolio upload is invalid';
    end if;
    perform pg_advisory_xact_lock(hashtextextended(caller::text, 0));
    select * into existing from public.investment_batches where id = p_batch and owner = caller;
    if found then
        if existing.portfolio_member is distinct from p_member or existing.kind is distinct from p_kind
           or existing.as_of is distinct from p_as_of or existing.reconciliation->'positions' is distinct from p_rows
           or existing.reconciliation->>'source' is distinct from p_source then
            raise exception 'Upload ID has already been used with different details';
        end if;
        return existing.reconciliation;
    end if;
    summary := jsonb_build_object('positions', p_rows, 'confirmed', jsonb_array_length(p_rows), 'source', p_source);
    insert into public.investment_batches(id, owner, portfolio_member, kind, as_of, reconciliation)
        values (p_batch, caller, p_member, p_kind, p_as_of, summary);
    return summary;
end $$;

-- A complete snapshot replaces its account's previous state. A newer partial
-- snapshot updates only the symbols it explicitly reports, including zero.
create view public.investment_corrida_holdings with (security_invoker = true) as
with uploads as (
    select id, owner, portfolio_member, kind, as_of, confirmed_at, reconciliation
    from public.investment_batches
    where portfolio_member is not null and reversed_at is null
), complete as (
    select distinct on (owner, portfolio_member) owner, portfolio_member, as_of, confirmed_at, id
    from uploads where kind = 'complete_snapshot'
    order by owner, portfolio_member, as_of desc, confirmed_at desc, id desc
), latest as (
    select distinct on (u.owner, u.portfolio_member, s.symbol)
        u.owner, u.portfolio_member, u.as_of, u.id as upload_id, s.symbol, s.quantity, s.currency, s.exit_on, s.target, s.stop
    from uploads u
    left join complete c using (owner, portfolio_member)
    cross join lateral jsonb_to_recordset(u.reconciliation->'positions')
        as s(symbol text, quantity numeric, currency text, exit_on date, target numeric, stop numeric)
    where c.id is null or (u.as_of, u.confirmed_at, u.id) >= (c.as_of, c.confirmed_at, c.id)
    order by u.owner, u.portfolio_member, s.symbol, u.as_of desc, u.confirmed_at desc, u.id desc
)
select * from latest where quantity > 0;

create view public.investment_corrida_accounts with (security_invoker = true) as
with accounts as (
    select owner, portfolio_member, max(as_of) as latest_as_of,
           max(as_of) filter (where kind = 'complete_snapshot') as complete_as_of
    from public.investment_batches
    where portfolio_member is not null and reversed_at is null
    group by owner, portfolio_member
)
select a.*, coalesce((
    select jsonb_agg(jsonb_build_object(
        'symbol', h.symbol, 'quantity', h.quantity::text, 'currency', h.currency,
        'as_of', h.as_of, 'upload_id', h.upload_id, 'exit_on', h.exit_on, 'target', h.target, 'stop', h.stop
    ) order by h.symbol)
    from public.investment_corrida_holdings h
    where h.owner = a.owner and h.portfolio_member = a.portfolio_member
), '[]'::jsonb) as holdings
from accounts a;

revoke all on public.investment_corrida_holdings, public.investment_corrida_accounts from public, anon, authenticated;
grant select on public.investment_corrida_holdings, public.investment_corrida_accounts to authenticated, service_role;
revoke all on function public.confirm_corrida_holdings(uuid,text,text,jsonb,date,text) from public, anon;
grant execute on function public.confirm_corrida_holdings(uuid,text,text,jsonb,date,text) to authenticated;
-- Prior ledger data remains readable for audit. New actual positions require labeled portfolio uploads.
revoke execute on function public.confirm_investment_batch(uuid,text,jsonb,date),
    public.confirm_investment_snapshot(uuid,text,jsonb,date) from authenticated;
commit;
