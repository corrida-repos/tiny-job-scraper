set role authenticated;
select set_config('request.jwt.claim.sub', '44444444-4444-4444-8444-444444444444', false);

do $$
declare
    current_holding public.investment_corrida_holdings;
begin
    perform public.confirm_corrida_holdings('44444444-4444-4444-8444-444444444410', 'tiny',
        'complete_snapshot', '[{"symbol":"TEST.US","quantity":"2","currency":"USD","exit_on":"2020-07-14","target":"105","stop":"85"}]',
        '2020-07-08', 'spreadsheet');
    perform public.confirm_corrida_holdings('44444444-4444-4444-8444-444444444411', 'tiny',
        'partial_snapshot', '[{"symbol":"TEST.US","quantity":"1.75"}]', '2020-07-09', 'screenshot');
    select * into current_holding from public.investment_corrida_holdings where symbol = 'TEST.US';
    assert current_holding.quantity = 1.75;
    assert current_holding.currency = 'USD';
    assert current_holding.target = 105 and current_holding.stop = 85;
    assert current_holding.exit_on = '2020-07-14' and current_holding.original_exit_on = '2020-07-14';

    perform public.confirm_corrida_holdings('44444444-4444-4444-8444-444444444412', 'tiny',
        'complete_snapshot', '[{"symbol":"TEST.US","quantity":"1","exit_on":"2020-07-24"}]',
        '2020-07-10', 'spreadsheet');
    select * into current_holding from public.investment_corrida_holdings where symbol = 'TEST.US';
    assert current_holding.exit_on = '2020-07-24';
    assert current_holding.original_exit_on = '2020-07-14';
    assert current_holding.target = 105 and current_holding.stop = 85;
    assert (select holdings->0->>'original_exit_on' from public.investment_corrida_accounts) = '2020-07-14';

    perform public.confirm_corrida_holdings('44444444-4444-4444-8444-444444444413', 'tiny',
        'partial_snapshot', '[{"symbol":"TEST.US","quantity":"1","currency":"EUR"}]',
        '2020-07-11', 'spreadsheet');
    perform public.confirm_corrida_holdings('44444444-4444-4444-8444-444444444414', 'tiny',
        'partial_snapshot', '[{"symbol":"TEST.US","quantity":"1","currency":"USD"}]',
        '2020-07-12', 'spreadsheet');
    select * into current_holding from public.investment_corrida_holdings where symbol = 'TEST.US';
    assert current_holding.currency = 'USD';
    assert current_holding.target is null and current_holding.stop is null;
    assert current_holding.exit_on = '2020-07-24';

    perform public.confirm_corrida_holdings('44444444-4444-4444-8444-444444444415', 'tiny',
        'complete_snapshot', '[]', '2020-07-13', 'spreadsheet');
    perform public.confirm_corrida_holdings('44444444-4444-4444-8444-444444444416', 'tiny',
        'partial_snapshot', '[{"symbol":"TEST.US","quantity":"1"}]', '2020-07-14', 'screenshot');
    select * into current_holding from public.investment_corrida_holdings where symbol = 'TEST.US';
    assert current_holding.exit_on is null and current_holding.original_exit_on is null;
    assert current_holding.target is null and current_holding.stop is null;
    perform public.reverse_investment_batch('44444444-4444-4444-8444-444444444415');
    assert (select exit_on from public.investment_corrida_holdings where symbol = 'TEST.US') = '2020-07-24';
end $$;
reset role;
