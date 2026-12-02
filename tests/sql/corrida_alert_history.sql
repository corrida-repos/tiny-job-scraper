set role authenticated;
select set_config('request.jwt.claim.sub', '33333333-3333-4333-8333-333333333333', false);

do $$
declare
    unresolved constant jsonb :=
        '[{"lot":{"symbol":"AAPL.US","upload_ids":["11111111-1111-4111-8111-111111111190"]},"reason":"Recorded target reached"}]';
begin
    perform public.save_corrida_daily_report('2020-07-08', jsonb_build_object('portfolio_reviewed', true, 'sells', unresolved));
    perform public.save_corrida_daily_report('2020-07-09', '{"portfolio_reviewed":false,"sells":[]}');
    perform public.save_corrida_daily_report('2020-07-10', '{"portfolio_reviewed":true,"sells":[]}');
    assert public.read_corrida_daily_inputs('2020-07-08')->'previous_sells' = '[]';
    assert public.read_corrida_daily_inputs('2020-07-10')->'previous_sells' = unresolved;
    assert public.read_corrida_daily_inputs('2020-07-11')->'previous_sells' = '[]';
    assert jsonb_array_length(public.read_corrida_daily_inputs('2020-07-10')->'archived') = 3;

    perform set_config('request.jwt.claim.sub', '11111111-1111-4111-8111-111111111111', false);
    perform public.confirm_corrida_holdings('11111111-1111-4111-8111-111111111195', 'cucu',
        'partial_snapshot', '[{"symbol":"AAPL.US","quantity":"1.0"}]', '2020-07-08', 'screenshot', 'open_positions');
    perform set_config('request.jwt.claim.sub', '33333333-3333-4333-8333-333333333333', false);
    assert public.read_corrida_daily_inputs('2020-07-10')->'previous_sells' = unresolved;
    perform set_config('request.jwt.claim.sub', '11111111-1111-4111-8111-111111111111', false);
    perform public.confirm_corrida_holdings('11111111-1111-4111-8111-111111111196', 'cucu',
        'complete_snapshot', '[]', '2020-07-08', 'spreadsheet', 'open_positions');
    perform public.confirm_corrida_holdings('11111111-1111-4111-8111-111111111197', 'cucu',
        'partial_snapshot', '[{"symbol":"AAPL.US","quantity":"1.0"}]', '2020-07-09', 'screenshot', 'open_positions');
    assert (select sum(quantity) from public.investment_corrida_holdings
            where symbol = 'AAPL.US' and portfolio_scope = 'open_positions') = 1;
    perform set_config('request.jwt.claim.sub', '33333333-3333-4333-8333-333333333333', false);
    assert public.read_corrida_daily_inputs('2020-07-10')->'previous_sells' = '[]';
end $$;
reset role;
