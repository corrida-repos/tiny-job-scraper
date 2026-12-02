begin;
-- Snapshot quantities and plan metadata advance independently until the confirmed source closes.
create or replace view public.investment_corrida_holdings with (security_invoker = true) as
with uploads as not materialized (
    select id, owner, portfolio_member, portfolio_scope, kind, as_of, confirmed_at, reconciliation
    from public.investment_batches
    where portfolio_member is not null and reversed_at is null
), complete as (
    select distinct on (owner, portfolio_member, portfolio_scope) owner, portfolio_member, portfolio_scope, as_of, confirmed_at, id
    from uploads where kind = 'complete_snapshot'
    order by owner, portfolio_member, portfolio_scope, as_of desc, confirmed_at desc, id desc
), latest as (
    select distinct on (u.owner, u.portfolio_member, u.portfolio_scope, s.symbol)
        u.owner, u.portfolio_member, u.as_of, u.confirmed_at, u.id as upload_id, s.symbol, s.quantity, u.portfolio_scope
    from uploads u
    left join complete c using (owner, portfolio_member, portfolio_scope)
    cross join lateral jsonb_to_recordset(u.reconciliation->'positions')
        as s(symbol text, quantity numeric)
    where c.id is null or (u.as_of, u.confirmed_at, u.id) >= (c.as_of, c.confirmed_at, c.id)
    order by u.owner, u.portfolio_member, u.portfolio_scope, s.symbol, u.as_of desc, u.confirmed_at desc, u.id desc
)
select h.owner, h.portfolio_member, h.as_of, h.upload_id, h.symbol, h.quantity,
       plan.currency, plan.exit_on, plan.target, plan.stop, h.portfolio_scope, plan.original_exit_on
from latest h
left join lateral (
    select u.as_of, u.confirmed_at, u.id
    from uploads u
    left join lateral jsonb_to_recordset(u.reconciliation->'positions') s(symbol text, quantity numeric)
      on s.symbol = h.symbol
    where u.owner = h.owner and u.portfolio_member = h.portfolio_member and u.portfolio_scope = h.portfolio_scope
      and (u.as_of, u.confirmed_at, u.id) < (h.as_of, h.confirmed_at, h.upload_id)
      and (s.quantity = 0 or (u.kind = 'complete_snapshot' and s.symbol is null))
    order by u.as_of desc, u.confirmed_at desc, u.id desc
    limit 1
) closed on true
left join lateral (
    with history as (
        select u.as_of, u.confirmed_at, u.id, s.currency, s.exit_on, s.target, s.stop
        from uploads u
        cross join lateral jsonb_to_recordset(u.reconciliation->'positions')
            as s(symbol text, currency text, exit_on date, target numeric, stop numeric)
        where u.owner = h.owner and u.portfolio_member = h.portfolio_member
          and u.portfolio_scope = h.portfolio_scope and s.symbol = h.symbol
          and (closed.id is null or (u.as_of, u.confirmed_at, u.id) > (closed.as_of, closed.confirmed_at, closed.id))
    ), current_currency as (
        select currency from history where currency is not null
        order by as_of desc, confirmed_at desc, id desc limit 1
    ), price_history as (
        select e.*
        from history e
        where (e.target is not null or e.stop is not null)
          and not exists (
              select 1 from history later
              where later.currency is not null and later.currency <> e.currency
                and (later.as_of, later.confirmed_at, later.id) > (e.as_of, e.confirmed_at, e.id)
          )
    )
    select (select currency from current_currency) as currency,
           (select exit_on from history where exit_on is not null order by as_of desc, confirmed_at desc, id desc limit 1) as exit_on,
           (select exit_on from history where exit_on is not null order by as_of, confirmed_at, id limit 1) as original_exit_on,
           (select target from price_history where target is not null order by as_of desc, confirmed_at desc, id desc limit 1) as target,
           (select stop from price_history where stop is not null order by as_of desc, confirmed_at desc, id desc limit 1) as stop
) plan on true
where h.quantity > 0;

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
        'scope', h.portfolio_scope, 'as_of', h.as_of, 'upload_id', h.upload_id, 'exit_on', h.exit_on,
        'original_exit_on', h.original_exit_on, 'target', h.target, 'stop', h.stop
    ) order by h.symbol, h.portfolio_scope)
    from public.investment_corrida_holdings h
    where h.owner = a.owner and h.portfolio_member = a.portfolio_member
), '[]'::jsonb) as holdings
from accounts a;

commit;
