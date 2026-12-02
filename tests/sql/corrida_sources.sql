set role authenticated;
select set_config('request.jwt.claim.sub', '11111111-1111-4111-8111-111111111111', false);

do $$
declare
    direct_batch constant uuid := '11111111-1111-4111-8111-111111111190';
    plan_batch constant uuid := '11111111-1111-4111-8111-111111111191';
    closing_batch constant uuid := '11111111-1111-4111-8111-111111111192';
    late_batch constant uuid := '11111111-1111-4111-8111-111111111193';
    rows constant jsonb := '[{"symbol":"AAPL.US","quantity":"1.75"}]';
begin
    -- The prior migration's combined-account snapshots keep their meaning.
    assert (select portfolio_scope from public.investment_corrida_holdings where portfolio_member = 'cucu') = 'account';
    assert (select complete_as_of from public.investment_corrida_accounts where portfolio_member = 'cucu') = '2020-07-01';
    begin
        perform public.confirm_corrida_holdings(direct_batch, 'cucu',
            'partial_snapshot', rows, '2020-07-04', 'screenshot', 'open_positions');
        raise exception 'The same account must not combine overlapping upload sources' using errcode = 'PZ001';
    exception when raise_exception then
        assert sqlerrm like 'This account has uploads with overlapping coverage.%';
    end;

    perform public.reverse_investment_batch('11111111-1111-4111-8111-111111111181');
    perform public.confirm_corrida_holdings(direct_batch, 'cucu',
        'partial_snapshot', rows, '2020-07-04', 'screenshot', 'open_positions');
    perform public.confirm_corrida_holdings(plan_batch, 'cucu',
        'complete_snapshot', '[{"symbol":"AAPL.US","quantity":"2.25"}]', '2020-07-05', 'spreadsheet', 'plan:retirement');
    perform public.confirm_corrida_holdings(direct_batch, 'cucu',
        'partial_snapshot', rows, '2020-07-04', 'screenshot', 'open_positions');
    assert (select sum(quantity) from public.investment_corrida_holdings where symbol = 'AAPL.US') = 4;
    assert (select jsonb_array_length(holdings) from public.investment_corrida_accounts where portfolio_member = 'cucu') = 2;
    assert (select complete_as_of from public.investment_corrida_accounts where portfolio_member = 'cucu') is null;

    begin
        perform public.confirm_corrida_holdings(direct_batch, 'cucu',
            'partial_snapshot', rows, '2020-07-04', 'screenshot', 'plan:retirement');
        raise exception 'Upload retry cannot change scope' using errcode = 'PZ001';
    exception when raise_exception then
        assert sqlerrm = 'Upload ID has already been used with different details';
    end;

    perform public.confirm_corrida_holdings(closing_batch, 'cucu',
        'complete_snapshot', '[]', '2020-07-06', 'spreadsheet', 'plan:retirement');
    perform public.confirm_corrida_holdings(late_batch, 'cucu',
        'partial_snapshot', rows, '2020-07-04', 'screenshot', 'plan:retirement');
    assert (select sum(quantity) from public.investment_corrida_holdings where symbol = 'AAPL.US') = 1.75;
    perform public.reverse_investment_batch(closing_batch);
    assert (select sum(quantity) from public.investment_corrida_holdings where symbol = 'AAPL.US') = 4;
    assert not has_function_privilege(current_user, (
        select p.oid from pg_proc p join pg_namespace n on n.oid = p.pronamespace
        where n.nspname = 'investment_private' and p.proname = 'confirm_corrida_holdings'
    ), 'EXECUTE');

    perform set_config('request.jwt.claim.sub', '22222222-2222-4222-8222-222222222222', false);
    assert (select count(*) from public.investment_corrida_holdings) = 0;
    begin
        perform public.confirm_corrida_holdings(plan_batch, 'cucu',
            'complete_snapshot', '[]', '2020-07-06', 'spreadsheet', 'plan:retirement');
        raise exception 'Unapproved user could upload' using errcode = 'PZ001';
    exception when raise_exception then
        assert sqlerrm = 'Portfolio access denied';
    end;
end $$;
reset role;
