set role authenticated;
select set_config('request.jwt.claim.sub', '44444444-4444-4444-8444-444444444444', false);

do $$
declare
    holding jsonb;
begin
    perform public.confirm_corrida_holdings('44444444-4444-4444-8444-444444444420', 'tiny',
        'complete_snapshot', '[{"symbol":"MOCK.US","quantity":"1.75","market_value_eur":"130.50","open_profit_eur":"-2.25"}]',
        '2020-07-15', 'screenshot');
    select holdings->0 into holding from public.investment_corrida_accounts;
    assert holding->>'market_value_eur' = '130.50' and holding->>'open_profit_eur' = '-2.25';
    assert holding->>'currency' is null;
    begin
        perform public.confirm_corrida_holdings('44444444-4444-4444-8444-444444444421', 'tiny',
            'partial_snapshot', '[{"symbol":"MOCK.US","quantity":"1.75","market_value_eur":"-20"}]',
            '2020-07-16', 'spreadsheet');
        raise exception 'Accepted a negative market value' using errcode = 'PZ001';
    exception when raise_exception then
        assert sqlerrm = 'Reported market value or open profit is invalid';
    end;

    perform public.confirm_corrida_holdings('44444444-4444-4444-8444-444444444422', 'tiny',
        'partial_snapshot', '[{"symbol":"MOCK.US","quantity":"1.50"}]', '2020-07-16', 'screenshot');
    select holdings->0 into holding from public.investment_corrida_accounts;
    assert holding->>'market_value_eur' is null and holding->>'open_profit_eur' is null;

    perform public.reverse_investment_batch('44444444-4444-4444-8444-444444444422');
    assert (select holdings->0->>'open_profit_eur' from public.investment_corrida_accounts) = '-2.25';
    perform set_config('request.jwt.claim.sub', '22222222-2222-4222-8222-222222222222', false);
    assert (select count(*) from public.investment_corrida_accounts) = 0;
end $$;
reset role;
