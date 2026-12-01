import assert from 'node:assert/strict';
import { parseCsv } from '../site/investment/imports.js';

assert.deepEqual(parseCsv('symbol,quantity\r\n"ABC.US","0.125"', 'partial_snapshot'),
                 [{ symbol: 'ABC.US', quantity: '0.125' }]);
assert.throws(() => parseCsv('symbol,quantity\n"ABC.US,0.125', 'partial_snapshot'));
const fields = 'broker_id,kind,symbol,occurred_at,currency,fx_eur,fee_eur,quantity,price';
assert.equal(parseCsv(fields + '\n7,buy,ABC.US,2026-12-01T16:00:00Z,USD,0.9,1,0.5,35')[0].quantity, '0.5');
assert.throws(() => parseCsv(fields + '\n7,buy,ABC.US,2026-12-01T16:00,USD,0.9,1,0.5,35'));
