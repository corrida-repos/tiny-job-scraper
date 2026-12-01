insert into investment_private.owners values ('11111111-1111-4111-8111-111111111111');
set role authenticated;
select set_config('request.jwt.claim.sub', '11111111-1111-4111-8111-111111111111', false);
do $$
declare
    purchase jsonb := '[{"symbol":"AAPL.US","kind":"buy","occurred_at":"2020-06-03T08:00:00Z","quantity":0.5,
        "price":100,"currency":"USD","fx_eur":0.9,"fee_eur":1,"thesis":"fixture","exit_on":"2020-06-30"}]';
    sale jsonb := '[{"symbol":"AAPL.US","kind":"sell","occurred_at":"2020-06-04T08:00:00Z","quantity":0.2,
        "price":110,"currency":"USD","fx_eur":0.9,"fee_eur":1}]';
    outcome jsonb;
begin
    outcome := public.confirm_investment_batch('11111111-1111-4111-8111-111111111112','manual',purchase);
    assert (outcome->>'inserted')::int = 1;
    outcome := public.confirm_investment_batch('11111111-1111-4111-8111-111111111113','transactions',
        jsonb_build_array(purchase->0 || '{"broker_id":"fixture"}'), '2020-06-04');
    assert (outcome->>'duplicates')::int = 1;
    perform public.confirm_investment_batch('11111111-1111-4111-8111-111111111114','manual',sale);
    assert (select count(*) from public.investment_ledger) = 2;
    perform public.reverse_investment_batch('11111111-1111-4111-8111-111111111114');
    assert (select count(*) from public.investment_ledger) = 1;
    assert (select count(*) from public.investment_transactions) = 2;
    perform set_config('request.jwt.claim.sub', '22222222-2222-4222-8222-222222222222', false);
    assert (select count(*) from public.investment_transactions) = 0;
    begin
        perform public.confirm_investment_batch('22222222-2222-4222-8222-222222222222','manual',purchase);
        raise exception 'Authorisation fixture failed' using errcode = 'PZ001';
    exception when raise_exception then
        assert sqlerrm = 'Portfolio access denied';
    end;
end $$;
reset role;

set role authenticated;
select set_config('request.jwt.claim.sub', '11111111-1111-4111-8111-111111111111', false);
do $$
declare summary jsonb;
begin
    summary := public.confirm_investment_snapshot('11111111-1111-4111-8111-111111111115',
        'partial_snapshot', '[{"symbol":"OTHER.US","quantity":0.0}]', '2020-06-05');
    assert jsonb_array_length(summary->'discrepancies') = 0;
    summary := public.confirm_investment_snapshot('11111111-1111-4111-8111-111111111116',
        'complete_snapshot', '[]', '2020-06-05');
    assert jsonb_array_length(summary->'discrepancies') = 1;
    assert (select count(*) from public.investment_ledger) = 1;
end $$;
reset role;

set role authenticated;
select set_config('request.jwt.claim.sub', '11111111-1111-4111-8111-111111111111', false);
do $$
declare purchase bigint;
begin
    select id into purchase from public.investment_ledger where kind = 'buy' limit 1;
    perform public.save_investment_preferences(14);
    perform public.revise_investment_plan(purchase, '2020-07-14', 'Updated fixture', 'Review fixture', 120, 80);
    assert (select reconciliation_days from public.investment_preferences) = 14;
    assert (select exit_on from public.investment_plan_revisions) = '2020-07-14';
    assert (select exit_on from public.investment_ledger where id = purchase) = '2020-06-30';
    perform set_config('request.jwt.claim.sub', '22222222-2222-4222-8222-222222222222', false);
    assert (select count(*) from public.investment_preferences) = 0;
    assert (select count(*) from public.investment_plan_revisions) = 0;
end $$;
reset role;

set role authenticated;
select set_config('request.jwt.claim.sub', '11111111-1111-4111-8111-111111111111', false);
do $$
declare outcome jsonb;
begin
    outcome := public.confirm_investment_batch('11111111-1111-4111-8111-111111111117','transactions',
      '[{"broker_id":"fixture","symbol":"AAPL.US","kind":"buy","occurred_at":"2020-06-03T08:00:00Z",
         "quantity":0.5,"price":100,"currency":"USD","fx_eur":0.9,"fee_eur":1}]', '2020-06-04');
    assert (outcome->>'duplicates')::int = 1;
    outcome := public.confirm_investment_batch('11111111-1111-4111-8111-111111111118','transactions',
      '[{"broker_id":"another-trade","symbol":"AAPL.US","kind":"buy","occurred_at":"2020-06-03T09:00:00Z",
         "quantity":0.5,"price":100,"currency":"USD","fx_eur":0.9,"fee_eur":1}]', '2020-06-04');
    assert (outcome->>'inserted')::int = 1;
    assert (select sum(quantity) from public.investment_ledger where kind = 'buy') = 1;
end $$;
reset role;
