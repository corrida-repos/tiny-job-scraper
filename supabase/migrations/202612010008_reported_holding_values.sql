begin;
alter function public.confirm_corrida_holdings(uuid,text,text,jsonb,date,text,text) rename to confirm_corrida_scoped_holdings;
alter function public.confirm_corrida_scoped_holdings(uuid,text,text,jsonb,date,text,text) set schema investment_private;
revoke all on function investment_private.confirm_corrida_scoped_holdings(uuid,text,text,jsonb,date,text,text)
    from public, anon, authenticated;

create function public.confirm_corrida_holdings(
    p_batch uuid, p_member text, p_kind text, p_rows jsonb, p_as_of date, p_source text,
    p_scope text default 'account'
) returns jsonb language plpgsql security definer set search_path = '' as $$
begin
    if not exists (select 1 from investment_private.owners where id = auth.uid()) then
        raise exception 'Portfolio access denied';
    end if;
    if jsonb_typeof(p_rows) is distinct from 'array' then
        raise exception 'Portfolio upload is invalid';
    end if;
    if jsonb_array_length(p_rows) > 2000 or exists (
        select 1 from jsonb_to_recordset(p_rows)
            as s(quantity numeric, market_value_eur text, open_profit_eur text)
        where (market_value_eur is not null and market_value_eur !~ '^\d{1,12}(\.\d{1,2})?$')
           or (open_profit_eur is not null and open_profit_eur !~ '^-?\d{1,12}(\.\d{1,2})?$')
           or (quantity = 0 and (market_value_eur is not null or open_profit_eur is not null))
    ) then
        raise exception 'Reported market value or open profit is invalid';
    end if;
    return investment_private.confirm_corrida_scoped_holdings(
        p_batch, p_member, p_kind, p_rows, p_as_of, p_source, p_scope
    );
end $$;
revoke all on function public.confirm_corrida_holdings(uuid,text,text,jsonb,date,text,text) from public, anon;
grant execute on function public.confirm_corrida_holdings(uuid,text,text,jsonb,date,text,text) to authenticated;

-- Money belongs to the exact upload that reported it. A more recent quantity
-- therefore never inherits market value or open profit from an earlier upload.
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
        'original_exit_on', h.original_exit_on, 'target', h.target, 'stop', h.stop,
        'market_value_eur', quote.market_value_eur, 'open_profit_eur', quote.open_profit_eur
    ) order by h.symbol, h.portfolio_scope)
    from public.investment_corrida_holdings h
    join public.investment_batches b on b.id = h.upload_id and b.owner = h.owner
    cross join lateral jsonb_to_recordset(b.reconciliation->'positions')
        as quote(symbol text, market_value_eur text, open_profit_eur text)
    where h.owner = a.owner and h.portfolio_member = a.portfolio_member and quote.symbol = h.symbol
), '[]'::jsonb) as holdings
from accounts a;

commit;
