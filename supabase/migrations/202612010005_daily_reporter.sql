begin;
create table investment_private.daily_reporters (
    id uuid primary key references auth.users on delete cascade,
    owner uuid not null references investment_private.owners on delete cascade,
    check (id <> owner)
);
revoke all on investment_private.daily_reporters from public, anon, authenticated;

create function investment_private.reporter_owner() returns uuid
language plpgsql stable set search_path = '' as $$
declare
    portfolio_owner uuid;
begin
    select owner into portfolio_owner from investment_private.daily_reporters where id = auth.uid();
    if portfolio_owner is null then
        raise exception 'Daily portfolio reporter access denied';
    end if;
    return portfolio_owner;
end $$;
revoke all on function investment_private.reporter_owner() from public, anon, authenticated;

create function public.read_corrida_daily_inputs() returns jsonb
language plpgsql stable security definer set search_path = '' as $$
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
                where owner = portfolio_owner order by report_date desc limit 366
            ) d
        ), '[]'::jsonb),
        'reminder', (
            select reconciliation_days from public.investment_preferences where owner = portfolio_owner
        )
    );
end $$;

create function public.save_corrida_daily_report(p_report_date date, p_report jsonb) returns void
language plpgsql security definer set search_path = '' as $$
declare
    portfolio_owner uuid := investment_private.reporter_owner();
begin
    if p_report_date is null or p_report_date > (now() at time zone 'Europe/Lisbon')::date
       or jsonb_typeof(p_report) is distinct from 'object' or pg_column_size(p_report) > 8000000 then
        raise exception 'Daily portfolio report is invalid';
    end if;
    insert into public.investment_daily(owner, report_date, report)
        values (portfolio_owner, p_report_date, p_report)
        on conflict (owner, report_date) do nothing;
end $$;

revoke all on function public.read_corrida_daily_inputs(), public.save_corrida_daily_report(date,jsonb)
    from public, anon, authenticated;
grant execute on function public.read_corrida_daily_inputs(), public.save_corrida_daily_report(date,jsonb)
    to authenticated;
commit;
