insert into auth.users values ('33333333-3333-4333-8333-333333333333'), ('44444444-4444-4444-8444-444444444444');
insert into investment_private.owners values ('44444444-4444-4444-8444-444444444444');
insert into investment_private.daily_reporters values
    ('33333333-3333-4333-8333-333333333333', '11111111-1111-4111-8111-111111111111');
insert into public.investment_daily values
    ('44444444-4444-4444-8444-444444444444', '2020-07-07', '{"buys":["other account"]}');

set role authenticated;
select set_config('request.jwt.claim.sub', '33333333-3333-4333-8333-333333333333', false);
do $$
declare
    inputs jsonb := public.read_corrida_daily_inputs();
begin
    assert jsonb_array_length(inputs->'accounts') = 2;
    assert inputs->'accounts'->0->>'owner' is null;
    assert (select count(*) from public.investment_batches) = 0;
    assert (select count(*) from public.investment_daily) = 0;
    assert inputs->'archived' = '[]';
    perform public.save_corrida_daily_report('2020-07-07', '{"buys":["fixture"],"private_note":"fixture private"}');
    perform public.save_corrida_daily_report('2020-07-07', '{"buys":["duplicate overwrite"]}');
    inputs := public.read_corrida_daily_inputs();
    assert inputs->'archived' = '[{"buys":["fixture"],"report_date":"2020-07-07"}]';
    begin
        perform public.confirm_corrida_holdings('33333333-3333-4333-8333-333333333320',
            'tiny', 'complete_snapshot', '[]', '2020-07-07', 'spreadsheet');
        raise exception 'Reporter could mutate holdings' using errcode = 'PZ001';
    exception when raise_exception then
        assert sqlerrm = 'Portfolio access denied';
    end;
    begin
        perform public.reverse_investment_batch('11111111-1111-4111-8111-111111111190');
        raise exception 'Reporter could reverse holdings' using errcode = 'PZ001';
    exception when raise_exception then
        assert sqlerrm = 'Portfolio access denied';
    end;
    perform set_config('request.jwt.claim.sub', '11111111-1111-4111-8111-111111111111', false);
    assert (select report->>'private_note' from public.investment_daily where report_date = '2020-07-07') = 'fixture private';
    begin
        perform public.save_corrida_daily_report('2020-07-07', '{}');
        raise exception 'Portfolio owner could use the service identity' using errcode = 'PZ001';
    exception when raise_exception then
        assert sqlerrm = 'Daily portfolio reporter access denied';
    end;
end $$;
reset role;
