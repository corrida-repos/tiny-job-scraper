set role authenticated;
select set_config('request.jwt.claim.sub', '11111111-1111-4111-8111-111111111111', false);

do $$
begin
    -- The prior fixture's purchases cannot feed the new combined portfolio.
    assert (select count(*) from public.investment_corrida_holdings) = 0;
    assert (select count(*) from public.investment_ledger) > 0;
    perform public.confirm_corrida_holdings('11111111-1111-4111-8111-111111111180', 'tiny',
        'complete_snapshot', '[{"symbol":"AAPL.US","quantity":"1.5"},{"symbol":"MSFT.US","quantity":"3"}]',
        '2020-07-01', 'spreadsheet');
    perform public.confirm_corrida_holdings('11111111-1111-4111-8111-111111111181', 'cucu',
        'complete_snapshot', '[{"symbol":"AAPL.US","quantity":"2.25"}]', '2020-07-01', 'spreadsheet');
    assert (select sum(quantity) from public.investment_corrida_holdings where symbol = 'AAPL.US') = 3.75;
    perform public.confirm_corrida_holdings('11111111-1111-4111-8111-111111111182', 'tiny',
        'partial_snapshot', '[{"symbol":"AAPL.US","quantity":"0"}]', '2020-07-02', 'screenshot');
    assert (select sum(quantity) from public.investment_corrida_holdings where symbol = 'AAPL.US') = 2.25;
    assert (select sum(quantity) from public.investment_corrida_holdings where symbol = 'MSFT.US') = 3;
    perform public.confirm_corrida_holdings('11111111-1111-4111-8111-111111111183', 'tiny',
        'complete_snapshot', '[]', '2020-07-03', 'spreadsheet');
    perform public.confirm_corrida_holdings('11111111-1111-4111-8111-111111111184', 'tiny',
        'partial_snapshot', '[{"symbol":"MSFT.US","quantity":"9"}]', '2020-07-02', 'screenshot');
    assert (select count(*) from public.investment_corrida_holdings where portfolio_member = 'tiny') = 0;
    assert (select holdings from public.investment_corrida_accounts where portfolio_member = 'tiny') = '[]';
    assert (select sum(quantity) from public.investment_corrida_holdings where portfolio_member = 'cucu') = 2.25;
    perform public.reverse_investment_batch('11111111-1111-4111-8111-111111111183');
    assert (select sum(quantity) from public.investment_corrida_holdings where portfolio_member = 'tiny') = 9;
    assert not has_function_privilege(current_user, 'public.confirm_investment_batch(uuid,text,jsonb,date)', 'EXECUTE');

    perform set_config('request.jwt.claim.sub', '22222222-2222-4222-8222-222222222222', false);
    assert (select count(*) from public.investment_corrida_accounts) = 0;
    assert (select count(*) from public.investment_corrida_holdings) = 0;
    begin
        perform public.confirm_corrida_holdings('22222222-2222-4222-8222-222222222222', 'cucu',
            'complete_snapshot', '[]', '2020-07-03', 'spreadsheet');
        raise exception 'Unapproved user could upload' using errcode = 'PZ001';
    exception when raise_exception then
        assert sqlerrm = 'Portfolio access denied';
    end;
end $$;
reset role;
