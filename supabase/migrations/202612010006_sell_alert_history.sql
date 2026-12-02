begin;
drop function public.read_corrida_daily_inputs();
create function public.read_corrida_daily_inputs(p_before date default (now() at time zone 'Europe/Lisbon')::date)
returns jsonb language plpgsql stable security definer set search_path = '' as $$
declare
    portfolio_owner uuid := investment_private.reporter_owner();
begin
    return jsonb_build_object(
        'accounts', coalesce((
            select jsonb_agg(to_jsonb(a) - 'owner' order by a.portfolio_member)
            from public.investment_corrida_accounts a where a.owner = portfolio_owner
        ), '[]'::jsonb),
        'archived', coalesce((
            select jsonb_agg(to_jsonb(d) order by d.report_date desc)
            from (
                select report_date, report->'buys' as buys from public.investment_daily
                where owner = portfolio_owner and report_date < p_before order by report_date desc limit 366
            ) d
        ), '[]'::jsonb),
        'previous_sells', coalesce((
            select jsonb_agg(alert)
            from (
                select report->'sells' as alerts from public.investment_daily
                where owner = portfolio_owner and report_date < p_before and report->'portfolio_reviewed' = 'true'
                order by report_date desc limit 1
            ) previous
            cross join lateral jsonb_array_elements(
                case when jsonb_typeof(previous.alerts) = 'array' then previous.alerts end
            ) alert
            where exists (
                select 1
                from jsonb_array_elements_text(
                    case when jsonb_typeof(alert->'lot'->'upload_ids') = 'array' then alert->'lot'->'upload_ids' end
                ) original(id)
                join public.investment_batches b on b.owner = portfolio_owner and b.id::text = original.id
                where b.portfolio_member is not null and b.reversed_at is null
                  and not exists (
                      select 1 from public.investment_batches later
                      where later.owner = b.owner and later.portfolio_member = b.portfolio_member
                        and later.portfolio_scope = b.portfolio_scope and later.reversed_at is null
                        and (later.as_of, later.confirmed_at, later.id) > (b.as_of, b.confirmed_at, b.id)
                        and (
                            (later.kind = 'complete_snapshot' and not exists (
                                select 1 from jsonb_to_recordset(later.reconciliation->'positions') s(symbol text)
                                where s.symbol = alert->'lot'->>'symbol'
                            ))
                            or exists (
                                select 1 from jsonb_to_recordset(later.reconciliation->'positions') s(symbol text, quantity numeric)
                                where s.symbol = alert->'lot'->>'symbol' and s.quantity = 0
                            )
                        )
                  )
            )
        ), '[]'::jsonb),
        'reminder', (
            select reconciliation_days from public.investment_preferences where owner = portfolio_owner
        )
    );
end $$;
revoke all on function public.read_corrida_daily_inputs(date) from public, anon, authenticated;
grant execute on function public.read_corrida_daily_inputs(date) to authenticated;
commit;
