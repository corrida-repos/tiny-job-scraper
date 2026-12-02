import assert from 'node:assert/strict';
import { isOpenPositionsSheet, mergeHoldingFiles, parseCsv, parseXtbOpenPositions, reportedHoldingMetrics } from '../site/investment/imports.js';

assert.deepEqual(parseCsv('symbol,quantity\r\n"ABC.US","0.125"', 'partial_snapshot'),
                 [{ symbol: 'ABC.US', quantity: '0.125' }]);
assert.throws(() => parseCsv('symbol,quantity\n"ABC.US,0.125', 'partial_snapshot'));
const fields = 'broker_id,kind,symbol,occurred_at,currency,fx_eur,fee_eur,quantity,price';
assert.equal(parseCsv(fields + '\n7,buy,ABC.US,2026-12-01T16:00:00Z,USD,0.9,1,0.5,35')[0].quantity, '0.5');
assert.throws(() => parseCsv(fields + '\n7,buy,ABC.US,2026-12-01T16:00,USD,0.9,1,0.5,35'));

const { recognisedHoldings } = await import('../site/investment/imports.js');
assert.deepEqual(recognisedHoldings('AAPL.US Quantidade: 0,5000\nEUR.DE 2.50 100.25'),
                 [{ symbol: 'AAPL.US', quantity: '0.5000' }]);
assert.deepEqual(recognisedHoldings('AAPL.US Quantity: 1.0\nAAPL.US Quantity: 2.0'), []);

assert.deepEqual(parseCsv('\ufeffsymbol;quantity;currency;target\r\nABC.US;0,125;USD;123,45', 'partial_snapshot'),
                 [{ symbol: 'ABC.US', quantity: '0.125', currency: 'USD', target: '123.45' }]);
assert.deepEqual(parseCsv('symbol,quantity\n', 'complete_snapshot'), []);
assert.throws(() => parseCsv('symbol,quantity\n', 'partial_snapshot'));
assert.throws(() => parseCsv('symbol,quantity\nABC.US,-1', 'partial_snapshot'));

const openPositions = [
    'Example global fund ETF', 'TEST.DE, UCITS ACC EUR',
    'Volume Valor de Mercado Lucro neto',
    '1.2345 306.20 EUR +39.17 EUR', '@ 215.14',
    'Example domestic company Ação', 'SAMP.DE, Sample Corp',
    'Volume Valor de Mercado Lucro neto',
    '2 80.00 EUR -5.00 EUR',
].join('\n');
assert.deepEqual(recognisedHoldings(openPositions),
                 [{ symbol: 'TEST.DE', quantity: '1.2345', market_value_eur: '306.20', open_profit_eur: '39.17' },
                  { symbol: 'SAMP.DE', quantity: '2', market_value_eur: '80.00', open_profit_eur: '-5.00' }]);
assert.deepEqual(recognisedHoldings(openPositions.replaceAll('EUR', 'USD')),
                 [{ symbol: 'TEST.DE', quantity: '1.2345' }, { symbol: 'SAMP.DE', quantity: '2' }]);
assert.deepEqual(recognisedHoldings('TEST.DE\nVolume Valor de Mercado\n2 80 EUR +5 EUR'),
                 [{ symbol: 'TEST.DE', quantity: '2', market_value_eur: '80' }]);
assert.deepEqual(recognisedHoldings(openPositions + '\n' + openPositions.replace('306.20', '300.00'))[0],
                 { symbol: 'TEST.DE', quantity: '1.2345', open_profit_eur: '39.17' });
assert.deepEqual(recognisedHoldings('Example plan fund ETF\nTEST.DE, UCITS ACC EUR\nAtual: 24.0%\n721.99 EUR'), []);
assert.deepEqual(recognisedHoldings('TEST.DE, UCITS ACC EUR\nVolume Valor de Mercado\n306.20 EUR'), []);
assert.deepEqual(recognisedHoldings('TEST.DE Portfolio volume 24.0%'), []);
assert.deepEqual(parseCsv('symbol;quantity;market_value_eur;open_profit_eur\nTEST.DE;2;80,05;+1,25', 'partial_snapshot'),
                 [{ symbol: 'TEST.DE', quantity: '2', market_value_eur: '80.05', open_profit_eur: '1.25' }]);
assert.throws(() => parseCsv('symbol,quantity,market_value_eur\nTEST.DE,2,-1', 'partial_snapshot'));
const reported = [
    { as_of: '2026-12-01', market_value_eur: '80.05', open_profit_eur: '1.25' },
    { as_of: '2026-12-01', market_value_eur: '90.15', open_profit_eur: '-2.50' },
];
assert.deepEqual(reportedHoldingMetrics(reported),
                 { as_of: '2026-12-01', market_value_eur: '170.20', open_profit_eur: '-1.25' });
assert.equal(reportedHoldingMetrics([reported[0], { ...reported[1], as_of: '2026-11-30' }]), null);
assert.deepEqual(reportedHoldingMetrics([reported[0], { as_of: '2026-12-01' }]), { as_of: '2026-12-01' });
assert.deepEqual(mergeHoldingFiles([
    [{ symbol: 'TEST.DE', quantity: '0.125', market_value_eur: '80.01', open_profit_eur: '-2.50' }],
    [{ symbol: 'TEST.DE', quantity: '0.375', market_value_eur: '40.01', open_profit_eur: '10' }],
]), [{ symbol: 'TEST.DE', quantity: '0.5', market_value_eur: '120.02', open_profit_eur: '7.50' }]);
assert.throws(() => mergeHoldingFiles([[{ symbol: 'TEST.DE', quantity: '1' }, { symbol: 'TEST.DE', quantity: '1' }]]),
              /repeated symbols/);

assert.equal(isOpenPositionsSheet(' Posições abertas '), true);
assert.equal(isOpenPositionsSheet('Posições fechadas'), false);
const openPositionsWorkbook = [
    ['Account', '0'],
    ['Data as of report generated', '2026-11-30'],
    ['Product', 'Instrument/Position', 'Ticker', 'Category', 'Type', 'Volume'],
    ['Plan', 'Example fund', 'TEST.DE', 'ETF', '', '0.57'],
    ['Plan', '1', 'TEST.DE', '', 'Buy', '0.075'],
    ['Plan', '2', 'TEST.DE', '', 'Buy', '0,495'],
    ['Plan', '2', 'TEST.DE', '', 'Buy', '0,495'],
    ['Stock', '3', 'SAMP.US', 'Stock', 'Buy', '2'],
];
assert.deepEqual(parseXtbOpenPositions(openPositionsWorkbook),
                 [{ symbol: 'TEST.DE', quantity: '0.57' }, { symbol: 'SAMP.US', quantity: '2' }]);
assert.deepEqual(parseXtbOpenPositions(openPositionsWorkbook.slice(0, 3)), []);
assert.throws(() => parseXtbOpenPositions(openPositionsWorkbook.slice(0, 4)), /missing detailed rows/);
assert.throws(() => parseXtbOpenPositions([...openPositionsWorkbook, ['Plan', '2', 'TEST.DE', '', 'Buy', '9']]),
              /conflicting rows/);
assert.throws(() => parseXtbOpenPositions([...openPositionsWorkbook, ['Stock', '4', 'SAMP.US', 'CFD', 'Buy', '1']]),
              /long shares and ETFs/);
assert.throws(() => parseXtbOpenPositions([...openPositionsWorkbook, ['Stock', '4', 'SAMP.US', 'Stock', 'Sell', '1']]),
              /long buy/);
assert.deepEqual(parseXtbOpenPositions([['Posição', 'Símbolo', 'Categoria', 'Tipo', 'Volume'],
    ['4', 'SAMP.US', 'Ação', 'Compra', '0,0001']]), [{ symbol: 'SAMP.US', quantity: '0.0001' }]);
