set role authenticated;
select set_config('request.jwt.claim.sub', '44444444-4444-4444-8444-444444444444', false);

do $$
declare
    add_one constant uuid := '44444444-4444-4444-8444-444444444430';
    add_two constant uuid := '44444444-4444-4444-8444-444444444431';
    revise constant uuid := '44444444-4444-4444-8444-444444444432';
    reset_id constant uuid := '44444444-4444-4444-8444-444444444433';
    rows_one constant jsonb := '[{"symbol":"MOCK.US","quantity":"0.25"}]';
begin
    assert (select portfolio_member from public.investment_corrida_accounts) = 'corrida';
    assert (select count(*) from public.investment_corrida_accounts) = 1;
    assert (select holdings->0->>'quantity' from public.investment_corrida_accounts) = '1.75';
    perform public.confirm_corrida_portfolio(add_one, 'add', rows_one, '2020-07-17', 'screenshot', array[repeat('a',64)]);
    perform public.confirm_corrida_portfolio(add_two, 'add', '[{"symbol":"MOCK.US","quantity":"1"}]',
        '2020-07-17', 'spreadsheet', array[repeat('b',64)]);
    perform public.confirm_corrida_portfolio(add_one, 'add', rows_one, '2020-07-17', 'screenshot', array[repeat('a',64)]);
    assert (select sum((h->>'quantity')::numeric) from public.investment_corrida_accounts,
            lateral jsonb_array_elements(holdings) h) = 3;

    begin
        perform public.confirm_corrida_portfolio(revise, 'add', rows_one, '2020-07-18', 'screenshot', array[repeat('a',64)]);
        raise exception 'Duplicate source bytes were added' using errcode = 'PZ001';
    exception when raise_exception then
        assert sqlerrm like 'A selected file has already been confirmed.%';
    end;

    perform public.confirm_corrida_portfolio(revise, 'replace_upload', '[{"symbol":"MOCK.US","quantity":"0.5"}]',
        '2020-07-18', 'screenshot', array[repeat('c',64)], add_one);
    assert (select sum((h->>'quantity')::numeric) from public.investment_corrida_accounts,
            lateral jsonb_array_elements(holdings) h) = 3.25;
    begin
        perform public.reverse_investment_batch(add_one);
        raise exception 'Reversed underneath an active correction' using errcode = 'PZ001';
    exception when raise_exception then
        assert sqlerrm = 'Reverse the more recent correction first.';
    end;
    perform public.reverse_investment_batch(revise);
    assert (select sum((h->>'quantity')::numeric) from public.investment_corrida_accounts,
            lateral jsonb_array_elements(holdings) h) = 3;

    perform public.confirm_corrida_portfolio(reset_id, 'replace_all', '[]',
        '2020-07-19', 'spreadsheet', array[repeat('d',64)]);
    assert (select holdings from public.investment_corrida_accounts) = '[]';
    assert (select complete_as_of from public.investment_corrida_accounts) = '2020-07-19';
    perform public.reverse_investment_batch(reset_id);
    assert (select sum((h->>'quantity')::numeric) from public.investment_corrida_accounts,
            lateral jsonb_array_elements(holdings) h) = 3;
    assert not has_function_privilege(current_user,
        'public.confirm_corrida_holdings(uuid,text,text,jsonb,date,text,text)', 'EXECUTE');

    perform set_config('request.jwt.claim.sub', '22222222-2222-4222-8222-222222222222', false);
    assert (select count(*) from public.investment_corrida_accounts) = 0;
    begin
        perform public.confirm_corrida_portfolio(add_one, 'add', rows_one, '2020-07-17', 'screenshot', array[repeat('a',64)]);
        raise exception 'Unapproved user could upload' using errcode = 'PZ001';
    exception when raise_exception then
        assert sqlerrm = 'Portfolio access denied';
    end;
end $$;
select set_config('request.jwt.claim.sub', '33333333-3333-4333-8333-333333333333', false);
do $$
declare inputs jsonb := public.read_corrida_daily_inputs('2020-07-10');
begin
    assert jsonb_array_length(inputs->'accounts') = 1;
    assert inputs->'accounts'->0->>'portfolio_member' = 'corrida';
    assert jsonb_array_length(inputs->'archived') = 3;
end $$;
reset role;
