import { parseCsv, recognisedHoldings } from './imports.js';

const byId = id => document.getElementById(id);
const status = byId('status');
let settings, session, preview;
let importId;
const show = text => { status.textContent = text; };

async function request(path, { method = 'GET', body, authenticated = true } = {}) {
    const headers = { apikey: settings.key, 'Content-Type': 'application/json' };
    if (authenticated) headers.Authorization = 'Bearer ' + session.access_token;
    const url = new URL(path, settings.url);
    const response = await fetch(url, { method, headers, body: body && JSON.stringify(body), redirect: 'error' });
    if (!response.ok) {
        if (response.status === 401 && authenticated) signOut();
        const error = await response.json().catch(() => ({}));
        throw new Error(error.message || 'The dashboard request failed.');
    }
    return response.status === 204 ? null : response.json();
}

function signOut() {
    session = null;
    preview = null;
    byId('dashboard').hidden = true;
    byId('signin').hidden = false;
    for (const id of ['positions', 'transactions', 'batches', 'signals-list', 'preview', 'paper-performance', 'actual-performance', 'recommendation-history', 'revisions']) byId(id).replaceChildren();
    byId('transaction').reset();
    byId('imports').reset();
    byId('preferences').reset();
    byId('plan').reset();
    byId('ocr-output').value = '';
    byId('ocr-label').hidden = true;
    byId('health').textContent = '';
    byId('strategy-health').textContent = '';
    byId('exit-list').replaceChildren();
    byId('confirm-import').hidden = true;
}

function table(container, headers, rows) {
    const wrapper = document.createElement('div');
    wrapper.className = 'table';
    const result = document.createElement('table');
    const head = result.createTHead().insertRow();
    for (const label of headers) {
        const th = document.createElement('th');
        th.textContent = label;
        th.scope = 'col';
        head.append(th);
    }
    const body = result.createTBody();
    for (const row of rows) {
        const tr = body.insertRow();
        for (const value of row) {
            const td = tr.insertCell();
            if (value instanceof Node) td.append(value);
            else td.textContent = value ?? '—';
        }
    }
    wrapper.append(result);
    container.replaceChildren(wrapper);
}

function bind(form, handler) {
    form.addEventListener('submit', async event => {
        event.preventDefault();
        const button = form.querySelector('button');
        button.disabled = true;
        try { await handler(new FormData(form)); }
        catch (error) { show(error.message); }
        finally { button.disabled = false; }
    });
}

async function loadLedger() {
    const rows = [];
    for (let offset = 0; offset < 100000; offset += 500) {
        const batch = await request(`/rest/v1/investment_ledger?select=*,decimal_quantity:quantity::text&order=occurred_at.desc,id.desc&limit=500&offset=${offset}`);
        rows.push(...batch);
        if (batch.length < 500) return rows;
    }
    throw new Error('Ledger history exceeds the dashboard retrieval limit.');
}

async function refresh() {
    const [ledger, batches, daily, preferences, revisions] = await Promise.all([
        loadLedger(),
        request('/rest/v1/investment_batches?order=confirmed_at.desc&limit=100'),
        request('/rest/v1/investment_daily?order=report_date.desc&limit=60'),
        request('/rest/v1/investment_preferences?limit=1'),
        request('/rest/v1/investment_plan_revisions?order=id.desc&limit=100'),
    ]);
    table(byId('transactions'), ['ID', 'Date', 'Symbol', 'Type', 'Quantity', 'Price', 'Currency', 'Fees EUR'],
          ledger.map(row => [row.id, row.occurred_at.slice(0, 10), row.symbol, row.kind, row.quantity, row.price, row.currency, row.fee_eur]));
    table(byId('batches'), ['Confirmed', 'Type', 'Coverage through', 'Status'], batches.map(batch => {
        if (batch.reversed_at) return [batch.confirmed_at.slice(0, 10), batch.kind, batch.as_of, 'Reversed'];
        const reverse = document.createElement('button');
        reverse.textContent = 'Reverse batch';
        reverse.addEventListener('click', async () => {
            if (!confirm('Reverse this batch? It will remain in the audit history.')) return;
            try {
                await request('/rest/v1/rpc/reverse_investment_batch', { method: 'POST', body: { p_batch: batch.id } });
                await refresh();
                show('Batch reversed.');
            } catch (error) { show(error.message); }
        });
        return [batch.confirmed_at.slice(0, 10), batch.kind, batch.as_of, reverse];
    }));
    byId('preferences').elements.days.value = preferences[0]?.reconciliation_days || 7;
    table(byId('revisions'), ['Purchase ID', 'Revised on', 'Revised exit', 'Reason'],
          revisions.map(x => [x.purchase_id, x.revised_at.slice(0, 10), x.exit_on, x.reason]));
    const summary = daily[0]?.report;
    if (summary?.actual) table(byId('actual-performance'), ['Invested EUR', 'Value EUR', 'Realised EUR', 'Dividends EUR'],
        [[summary.actual.invested_eur, summary.value_eur, summary.actual.realised_eur, summary.actual.dividends_eur]]);
    else byId('actual-performance').textContent = 'Actual valuation unavailable.';
    if (summary?.paper) table(byId('paper-performance'), ['Signal date', 'Symbol', 'Entry', 'Exit', 'P/L EUR'],
        summary.paper.positions.map(x => [x.signal_date, x.symbol, x.filled_at, x.closed_at, x.pnl_eur]));
    else byId('paper-performance').textContent = 'Paper execution data unavailable.';
    table(byId('recommendation-history'), ['Date', 'Symbol', 'Strategy', 'Planned exit'],
          daily.flatMap(d => (d.report.buys || []).map(x => [d.report_date, x.symbol, x.strategy, x.exit_on])));
    const currentQuantity = new Map();
    for (const row of ledger) {
        if (row.kind !== 'buy' && row.kind !== 'sell') continue;
        const [whole, fraction = ''] = (row.decimal_quantity || String(row.quantity)).split('.');
        const scaled = BigInt(whole + fraction.padEnd(8, '0'));
        const delta = row.kind === 'buy' ? scaled : -scaled;
        currentQuantity.set(row.symbol, (currentQuantity.get(row.symbol) || 0n) + delta);
    }
    const displayQuantity = scaled => {
        const padded = scaled.toString().padStart(9, '0');
        return padded.slice(0, -8) + ('.' + padded.slice(-8)).replace(/\.?0+$/, '');
    };
    table(byId('positions'), ['Symbol', 'Confirmed quantity'],
          [...currentQuantity].filter(([, value]) => value > 0n).sort().map(([symbol, value]) => [symbol, displayQuantity(value)]));
    byId('strategy-health').textContent = summary?.strategy?.version
        ? `${summary.strategy.version} · Independent evidence ${summary.strategy.evidence}`
        : 'No strategy has been promoted. Historical validation requires a licensed point-in-time dataset.';
    const signals = byId('signals-list');
    signals.replaceChildren();
    byId('health').textContent = summary?.status || 'No daily snapshot has been prepared.';
    const sellHeading = document.createElement('h3');
    sellHeading.textContent = 'Sell recommendations';
    signals.append(sellHeading);
    const sellList = document.createElement('div');
    signals.append(sellList);
    table(sellList, ['Symbol', 'Quantity', 'Reason', 'Planned exit'],
          (summary?.sells || []).map(x => [x.lot.symbol, x.lot.quantity, x.reason, x.lot.exit_on]));
    const buyHeading = document.createElement('h3');
    buyHeading.textContent = 'Buy recommendations';
    signals.append(buyHeading);
    for (const buy of summary?.buys || []) {
        const detail = document.createElement('details');
        const title = document.createElement('summary');
        title.textContent = `${buy.rank}. ${buy.symbol} · ${buy.name}`;
        detail.append(title);
        table(detail.appendChild(document.createElement('div')), ['Field', 'Evidence'],
              Object.entries(buy).map(([key, value]) => [key.replaceAll('_', ' '),
                                                         Array.isArray(value) ? value.join(', ') : value]));
        const confirmPurchase = document.createElement('button');
        confirmPurchase.type = 'button';
        confirmPurchase.textContent = 'Register a completed purchase';
        confirmPurchase.addEventListener('click', () => {
            const form = byId('transaction');
            form.elements.kind.value = 'buy';
            form.elements.symbol.value = buy.symbol;
            form.elements.currency.value = buy.currency;
            form.elements.fx_eur.value = buy.currency === 'EUR' ? '1' : '';
            form.elements.thesis.value = buy.thesis;
            form.elements.exit_on.value = buy.exit_on;
            form.elements.target.value = buy.target;
            form.elements.recommendation.value = [daily[0].report_date, buy.symbol, buy.strategy].join('/');
            form.scrollIntoView({ block: 'center' });
            form.elements.price.focus({ preventScroll: true });
        });
        detail.append(confirmPurchase);
        signals.append(detail);
    }
    if (!summary?.buys?.length) signals.append('No verified buy recommendations.');
    table(byId('exit-list'), ['Symbol', 'Quantity', 'Planned exit'],
          (summary?.upcoming || []).map(x => [x.lot.symbol, x.lot.quantity, x.lot.exit_on]));
}

async function save(kind, rows, id, asOf = null) {
    return request('/rest/v1/rpc/confirm_investment_batch', {
        method: 'POST', body: { p_batch: id, p_kind: kind, p_rows: rows, p_as_of: asOf },
    });
}

try {
    const response = await fetch('./settings.json', { cache: 'no-store', redirect: 'error' });
    settings = await response.json();
    if (!/^https:\/\/[a-z0-9]+\.supabase\.co$/.test(settings.url) || !settings.key.startsWith('sb_publishable_')) {
        throw new Error('Public dashboard configuration is missing.');
    }
    bind(byId('signin'), async values => {
        session = await request('/auth/v1/token?grant_type=password', {
            method: 'POST', authenticated: false, body: Object.fromEntries(values),
        });
        byId('signin').reset();
        try { await refresh(); } catch (error) { signOut(); throw error; }
        byId('signin').hidden = true;
        byId('dashboard').hidden = false;
        show('Signed in.');
    });
} catch {
    byId('signin').hidden = true;
    show('The private dashboard connection is awaiting setup.');
}
byId('logout').addEventListener('click', async () => {
    try { await request('/auth/v1/logout', { method: 'POST' }); } catch { /* local sign-out */ }
    signOut();
    show('Signed out.');
});
bind(byId('transaction'), async values => {
    const row = Object.fromEntries(values);
    if (Boolean(row.quantity) === Boolean(row.notional)) throw new Error('Enter either shares or an invested amount.');
    if (row.notional) row.quantity = (Number(row.notional) / Number(row.price)).toFixed(8);
    delete row.notional;
    row.occurred_at = new Date(row.occurred_at).toISOString();
    for (const field of ['exit_on', 'target', 'stop', 'thesis', 'recommendation', 'broker_id']) if (!row[field]) delete row[field];
    const id = byId('transaction').dataset.requestId ||= crypto.randomUUID();
    await save('manual', [row], id);
    delete byId('transaction').dataset.requestId;
    byId('transaction').reset();
    await refresh();
    show('Transaction confirmed.');
});
bind(byId('imports'), async () => {
    preview = null;
    byId('confirm-import').hidden = true;
    const kind = byId('import-kind').value;
    const normalized = byId('import-csv').value.trim();
    const files = [...byId('files').files];
    if (!normalized && !files.length) throw new Error('Select a file or enter reviewed transaction CSV.');
    if (files.length > 10 || files.some(file => file.size > 8_000_000)) throw new Error('Select up to ten files of 8 MB each.');
    const images = files.filter(file => file.type.startsWith('image/'));
    if (!normalized && images.length) {
        const reader = await import('./reader-assets/reader.js');
        show('Reading screenshots locally…');
        const assets = new URL('./reader-assets', location.href).href;
        const text = await reader.recognise(images, assets);
        byId('ocr-output').value = text;
        if (kind !== 'transactions') {
            const suggestions = recognisedHoldings(text);
            if (suggestions.length) {
                byId('import-csv').value = 'symbol,quantity\n' + suggestions.map(row => row.join(',')).join('\n');
            }
        }
        byId('ocr-label').hidden = false;
        show('Review the extracted data and complete the CSV fields before previewing.');
        return;
    }
    const groups = normalized ? [parseCsv(normalized, kind)] : await Promise.all(files.map(async file => {
        if (!file.name.toLowerCase().endsWith('.xlsx')) return parseCsv(await file.text(), kind);
        const reader = await import('./reader-assets/reader.js');
        const sheets = await reader.spreadsheet(await file.arrayBuffer());
        const toCsv = rows => rows.map(row => row.map(cell => '"' + cell.replaceAll('"', '""') + '"').join(',')).join('\n');
        if (sheets.length !== 1) throw new Error('Use a workbook containing a single transaction sheet.');
        return parseCsv(toCsv(sheets[0]), kind);
    }));
    preview = { rows: groups.flat(), asOf: byId('as-of').value, kind };
    importId = crypto.randomUUID();
    if (kind === 'transactions') {
        table(byId('preview'), ['Date', 'Symbol', 'Type', 'Quantity', 'Price', 'Currency'],
              preview.rows.map(row => [row.occurred_at, row.symbol, row.kind, row.quantity, row.price, row.currency]));
    } else table(byId('preview'), ['Symbol', 'Quantity'], preview.rows.map(row => [row.symbol, row.quantity]));
    byId('confirm-import').hidden = false;
    show('Review every row before confirming.');
});
byId('confirm-import').addEventListener('click', async event => {
    if (!preview) return;
    event.target.disabled = true;
    try {
        const result = preview.kind === 'transactions'
            ? await save('transactions', preview.rows, importId, preview.asOf)
            : await request('/rest/v1/rpc/confirm_investment_snapshot', {
                method: 'POST', body: { p_batch: importId, p_kind: preview.kind, p_rows: preview.rows, p_as_of: preview.asOf },
            });
        preview = null;
        byId('preview').replaceChildren();
        event.target.hidden = true;
        await refresh();
        if (result.discrepancies) {
            show(`Confirmed snapshot. ${result.discrepancies.length} quantities differ from the ledger.`);
            table(byId('preview'), ['Symbol', 'Ledger', 'Statement'], result.discrepancies.map(x => [x.symbol, x.ledger_quantity, x.statement_quantity]));
        } else show(`Confirmed ${result.inserted} new records and matched ${result.duplicates} existing records.`);
    } catch (error) { show(error.message); }
    finally { event.target.disabled = false; }
});

bind(byId('preferences'), async values => {
    await request('/rest/v1/rpc/save_investment_preferences', {
        method: 'POST', body: { p_reconciliation_days: Number(values.get('days')) },
    });
    show('Reminder saved.');
});
bind(byId('plan'), async values => {
    const body = Object.fromEntries([...values].map(([key, value]) => [key, value || null]));
    await request('/rest/v1/rpc/revise_investment_plan', { method: 'POST', body });
    byId('plan').reset();
    await refresh();
    show('Revised plan recorded.');
});
