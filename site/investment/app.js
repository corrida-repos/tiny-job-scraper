import { isOpenPositionsSheet, mergeHoldingFiles, parseCsv, parseXtbOpenPositions, recognisedHoldings, reportedHoldingMetrics } from './imports.js';

const byId = id => document.getElementById(id);
const status = byId('status');
let settings, session, preview;
let recentReports = [], detailRequest = 0;
const uploadActions = { add: 'Added holdings', replace_upload: 'Corrected an upload', replace_all: 'Replaced portfolio' };
const show = text => { status.textContent = text; };

async function request(path, { method = 'GET', body, authenticated = true } = {}) {
    const headers = { apikey: settings.key, 'Content-Type': 'application/json' };
    if (authenticated) headers.Authorization = 'Bearer ' + session.access_token;
    const url = new URL(path, settings.url);
    const response = await fetch(url, { method, headers, body: body && JSON.stringify(body), redirect: 'error' });
    if (!response.ok) {
        if (response.status === 401 && authenticated) signOut();
        const error = await response.json().catch(() => ({}));
        if (error.code === 'PGRST202' && path.endsWith('/confirm_corrida_portfolio')) {
            throw new Error('Apply the single Corrida portfolio migration to enable uploads.');
        }
        throw new Error(error.message || 'The dashboard request failed.');
    }
    return response.status === 204 ? null : response.json();
}

function signOut() {
    session = null;
    preview = null;
    recentReports = [];
    clearRecommendation();
    byId('dashboard').hidden = true;
    byId('signin').hidden = false;
    for (const id of ['positions', 'account-coverage', 'batches', 'signals-list', 'preview', 'paper-performance', 'actual-performance', 'recommendation-history']) byId(id).replaceChildren();
    byId('imports').reset();
    showReplacement();
    byId('replace-upload').replaceChildren();
    byId('preferences').reset();
    byId('recommendation-filter').reset();
    byId('ocr-output').value = '';
    byId('ocr-label').hidden = true;
    byId('health').textContent = '';
    byId('strategy-health').textContent = '';
    byId('exit-list').replaceChildren();
    byId('holding-refresh-warning')?.remove();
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

function lisbonDate() {
    return new Intl.DateTimeFormat('sv-SE', { timeZone: 'Europe/Lisbon', dateStyle: 'short' }).format(new Date());
}

function recommendationLink(day, buy, label = buy.symbol) {
    const link = document.createElement('a');
    link.href = `#recommendation/${day}/${encodeURIComponent(buy.symbol)}`;
    link.textContent = label;
    return link;
}

async function reportBuys(day) {
    const recent = recentReports.find(item => item.report_date === day);
    if (recent) return recent.report.buys || [];
    const query = new URLSearchParams({ select: 'report_date,buys:report->buys', report_date: 'eq.' + day, limit: '1' });
    const [report] = await request('/rest/v1/investment_daily?' + query);
    return report?.buys || [];
}

function renderRecommendationHistory(rows) {
    const destination = byId('recommendation-history');
    if (rows.length) {
        table(destination, ['Report date', 'Symbol', 'Strategy', 'Planned exit'],
              rows.map(([day, buy]) => [day, recommendationLink(day, buy), buy.strategy, buy.exit_on]));
    } else destination.textContent = 'No verified buy recommendations for this period.';
}

function clearRecommendation() {
    detailRequest++;
    byId('recommendation-detail').hidden = true;
    byId('recommendation-title').textContent = 'Recommendation detail';
    byId('recommendation-content').replaceChildren();
}

async function displayRecommendation() {
    clearRecommendation();
    const match = /^#recommendation\/(\d{4}-\d{2}-\d{2})\/(.+)$/.exec(location.hash);
    if (!match || !session) return;
    const [, day, encoded] = match;
    let symbol;
    try { symbol = decodeURIComponent(encoded); } catch { return; }
    if (!/^[A-Z0-9][A-Z0-9._&-]{0,29}\.[A-Z]{2,3}$/.test(symbol)) return;
    const revision = detailRequest;
    const section = byId('recommendation-detail');
    const title = byId('recommendation-title');
    const body = byId('recommendation-content');
    section.hidden = false;
    body.textContent = 'Loading recommendation…';
    const addText = (tag, text) => {
        const element = document.createElement(tag);
        element.textContent = text;
        body.append(element);
        return element;
    };
    try {
        const buy = (await reportBuys(day)).find(row => row.symbol === symbol);
        if (revision !== detailRequest) return;
        body.replaceChildren();
        if (!buy) {
            addText('p', 'This recommendation is unavailable.');
            return;
        }
        title.textContent = `${buy.symbol} · ${buy.name}`;
        title.focus();
        addText('p', day === lisbonDate()
            ? `Report date ${day}`
            : `Historical recommendation from ${day}. Prices and assumptions reflect that report date.`);
        if (buy.symbol.includes(':')) {
            addText('p', 'Estimates use the stated cost model. Check availability and actual fees with your broker.');
        }
        table(body.appendChild(document.createElement('div')), ['Trade and valuation', 'Estimate or observation'], [
            ['Exchange', buy.exchange], ['Trading currency', buy.currency], ['ISIN', buy.isin],
            ['Verified market price', buy.price], ['Quote time', buy.quote_timestamp],
            ['Estimated entry range', `${buy.entry_low}–${buy.entry_high}`], [buy.forecast_only ? 'Forecast price' : 'Estimated fair value', buy.target],
            ['Valuation method', buy.valuation_method], ['Suggested quantity', buy.quantity],
            ['Maximum entry cost EUR', buy.max_entry_cost_eur], ['Estimated net upside EUR', buy.net_eur],
            ['Estimated entry fees EUR', buy.entry_fees_eur], ['Estimated exit fees EUR', buy.exit_fees_eur],
            ['EUR per unit of trading currency at entry', buy.entry_fx_eur], ['Exit FX scenario', buy.exit_fx_eur],
            ['Expected holding days', buy.holding_days], ['Planned exit date', buy.exit_on],
            ['Strategy version', buy.strategy], ['Strategy score', buy.score],
            ['Fundamentals available from', buy.fundamentals_available_at], ['Signal available from', buy.signal_available_at],
        ].filter(([, value]) => value != null));
        if (buy.financial_metrics && Object.keys(buy.financial_metrics).length) {
            const labels = { fcf_yield: 'Free cash flow yield', roic: 'Return on invested capital',
                momentum_126: '126-session momentum', revenue_growth: 'Revenue growth', interest_coverage: 'Interest coverage' };
            table(body.appendChild(document.createElement('div')), ['Financial input', 'Recorded value'],
                  Object.entries(buy.financial_metrics).map(([field, value]) => [labels[field] || field, value]));
        }
        const catalysts = Array.isArray(buy.catalysts) ? buy.catalysts.join(', ') : buy.catalysts;
        for (const [label, value] of [
            ['Investment thesis', buy.thesis], ['Upcoming catalysts', catalysts],
            ['Major risks', buy.risks], ['Downside scenario', buy.downside], ['Early exit conditions', buy.early_exit],
            ['Capital at risk', buy.capital_at_risk], ['Confidence and validation', buy.confidence],
        ]) {
            if (value) {
                addText('h3', label);
                addText('p', value);
            }
        }
        const sources = [...(Array.isArray(buy.sources) ? buy.sources : [buy.sources]), buy.fee_source].filter(Boolean);
        if (sources.length) {
            addText('h3', 'Supporting sources');
            const list = document.createElement('ul');
            for (const source of new Set(sources)) {
                const item = document.createElement('li');
                item.textContent = source;
                try {
                    const url = new URL(source);
                    if (url.protocol === 'https:' && !url.username && !url.password) {
                        const link = document.createElement('a');
                        link.href = url.href;
                        link.rel = 'noopener noreferrer';
                        link.target = '_blank';
                        link.textContent = source;
                        item.replaceChildren(link);
                    }
                } catch { /* source can be a publication title */ }
                list.append(item);
            }
            body.append(list);
        }
    } catch (error) {
        if (revision === detailRequest) body.textContent = 'This recommendation could not be loaded.';
    }
}

async function refresh() {
    const currentSession = session;
    const [accounts, batches, daily, preferences] = await Promise.all([
        request('/rest/v1/investment_corrida_accounts?order=portfolio_member.asc'),
        request('/rest/v1/investment_batches?portfolio_member=not.is.null&order=confirmed_at.desc,id.desc&limit=300'),
        request('/rest/v1/investment_daily?order=report_date.desc&limit=60'),
        request('/rest/v1/investment_preferences?limit=1'),
    ]);
    if (session !== currentSession) return;
    recentReports = daily;
    const replacement = byId('replace-upload');
    const selected = replacement.value;
    replacement.replaceChildren(new Option('Select an upload', ''));
    const activeScopes = new Set();
    for (const batch of batches) {
        if (batch.reversed_at || batch.portfolio_member !== 'corrida') continue;
        if (!activeScopes.has(batch.portfolio_scope)) {
            activeScopes.add(batch.portfolio_scope);
            const positions = batch.reconciliation?.positions || [];
            const symbols = positions.slice(0, 3).map(row => row.symbol).join(', ');
            const label = `${batch.as_of} · ${symbols || 'Empty holdings'}${positions.length > 3 ? '…' : ''} · ${batch.id.slice(0, 8)}`;
            replacement.append(new Option(label, batch.id));
        }
        if (batch.reconciliation?.action === 'replace_all') break;
    }
    if ([...replacement.options].some(option => option.value === selected)) replacement.value = selected;
    table(byId('batches'), ['Upload', 'Format', 'Confirmed', 'Holdings date', 'Exit plans', 'Status'], batches.map(batch => {
        const plans = (batch.reconciliation?.positions || []).filter(row => row.exit_on || row.target || row.stop);
        let planDetails;
        if (plans.length) {
            planDetails = document.createElement('details');
            const label = document.createElement('summary');
            label.textContent = 'View plans';
            planDetails.append(label);
            table(planDetails.appendChild(document.createElement('div')), ['Symbol', 'Exit date', 'Currency', 'Target', 'Stop'],
                  plans.map(row => [row.symbol, row.exit_on, row.currency, row.target, row.stop]));
        }
        const fields = [uploadActions[batch.reconciliation?.action] || 'Earlier upload', batch.reconciliation?.source,
                        batch.confirmed_at.slice(0, 10), batch.as_of, planDetails];
        if (batch.reversed_at) return [...fields, 'Reversed'];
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
        return [...fields, reverse];
    }));
    byId('preferences').elements.days.value = preferences[0]?.reconciliation_days || 7;
    const summary = daily[0]?.report;
    const portfolioSummary = daily.find(day => day.report.portfolio_reviewed !== false)?.report;
    const actualRows = accounts.flatMap(account => account.holdings);
    const reported = reportedHoldingMetrics(actualRows);
    const performance = byId('actual-performance');
    performance.textContent = 'A combined dated result requires EUR values from the same date for all confirmed holdings.';
    if (reported?.market_value_eur || reported?.open_profit_eur) {
        table(performance, ['Holdings date', 'Confirmed holdings value EUR', 'Reported open P/L EUR'],
              [[reported.as_of, reported.market_value_eur, reported.open_profit_eur]]);
    }
    if (summary?.paper) table(byId('paper-performance'), ['Signal date', 'Symbol', 'Entry', 'Exit', 'P/L EUR'],
        summary.paper.positions.map(x => [x.signal_date, x.symbol, x.filled_at, x.closed_at, x.pnl_eur]));
    else byId('paper-performance').textContent = 'Paper execution data unavailable.';
    if (!byId('recommendation-filter').elements.report_date.value) {
        renderRecommendationHistory(daily.flatMap(day => (day.report.buys || []).map(buy => [day.report_date, buy])));
    }
    const positions = new Map();
    for (const row of actualRows) {
        const [whole, fraction = ''] = row.quantity.split('.');
        const position = positions.get(row.symbol) || { quantity: 0n, rows: [], versions: new Set() };
        position.quantity += BigInt(whole + fraction.padEnd(8, '0'));
        position.versions.add(row.upload_id);
        position.rows.push(row);
        positions.set(row.symbol, position);
    }
    const displayQuantity = scaled => {
        if (!scaled) return '—';
        const padded = scaled.toString().padStart(9, '0');
        return padded.slice(0, -8) + ('.' + padded.slice(-8)).replace(/\.?0+$/, '');
    };
    const latestUpload = accounts.map(account => account.latest_as_of).filter(Boolean).sort().at(-1);
    const completeUpload = accounts.find(account => account.portfolio_member === 'corrida')?.complete_as_of;
    table(byId('account-coverage'), ['Latest holdings date', 'Last full replacement'],
          [[latestUpload || 'Awaiting upload', completeUpload]]);
    const currentHolding = ({ lot }) => {
        const versions = positions.get(lot.symbol)?.versions;
        return versions && Array.isArray(lot.upload_ids) && lot.upload_ids.length === versions.size
            && lot.upload_ids.every(id => versions.has(id));
    };
    const xetraReferences = new Map((portfolioSummary?.lots || [])
        .filter(lot => lot.xetra_price_eur && lot.xetra_quoted_at && currentHolding({ lot }))
        .map(lot => [lot.symbol, lot]));
    const euros = new Intl.NumberFormat('en-IE', { style: 'currency', currency: 'EUR' });
    const hasReportedMetrics = actualRows.some(row => row.market_value_eur || row.open_profit_eur);
    const positionHeaders = ['Symbol', 'Confirmed total', 'Planned exit'];
    if (hasReportedMetrics) positionHeaders.push('Reported as of', 'Value EUR', 'Open P/L EUR');
    if (xetraReferences.size) positionHeaders.push('Delayed Xetra reference');
    table(byId('positions'), positionHeaders,
          [...positions].sort(([a], [b]) => a.localeCompare(b))
              .map(([symbol, { quantity, rows }]) => {
                  const current = [...new Set(rows.map(row => row.exit_on).filter(Boolean))];
                  const original = [...new Set(rows.map(row => row.original_exit_on).filter(Boolean))]
                      .filter(day => !current.includes(day)).sort();
                  const planned = current.length > 1 ? 'Conflicting dates' : current[0];
                  const cells = [symbol, displayQuantity(quantity),
                      planned && original.length ? `${planned} (original ${original.join(', ')})` : planned];
                  if (hasReportedMetrics) {
                      const figures = reportedHoldingMetrics(rows);
                      cells.push(figures?.market_value_eur || figures?.open_profit_eur ? figures.as_of : null,
                                 figures?.market_value_eur, figures?.open_profit_eur);
                  }
                  if (xetraReferences.size) {
                      const lot = xetraReferences.get(symbol);
                      cells.push(lot ? euros.format(Number(lot.quantity) * Number(lot.xetra_price_eur))
                          + ' · ' + lot.xetra_quoted_at.slice(0, 16).replace('T', ' ') + ' UTC' : null);
                  }
                  return cells;
              }));
    byId('strategy-health').textContent = summary?.strategy?.version
        ? `${summary.strategy.version} · Independent evidence ${summary.strategy.evidence}`
        : 'No strategy has been promoted. Historical validation requires a licensed point-in-time dataset.';
    byId('holding-refresh-warning')?.remove();
    const sells = (portfolioSummary?.sells || []).filter(currentHolding);
    if (accounts.length && (portfolioSummary?.sells || []).length > sells.length) {
        const warning = document.createElement('p');
        warning.textContent = 'Holdings changed since the last report. Affected sell suggestions will be recalculated.';
        byId('health').after(warning);
        warning.id = 'holding-refresh-warning';
    }
    const signals = byId('signals-list');
    signals.replaceChildren();
    byId('health').textContent = summary?.status || 'No daily snapshot has been prepared.';
    if (accounts.length) {
        const sellHeading = document.createElement('h3');
        sellHeading.textContent = 'Sell recommendations';
        signals.append(sellHeading);
        const sellList = document.createElement('div');
        signals.append(sellList);
        table(sellList, ['Symbol', 'Sell quantity', 'Oldest holding date', 'Reason', 'Planned exit'],
              sells.map(x => [x.lot.symbol, x.lot.quantity, x.lot.as_of,
                              x.carried ? `${x.reason} on ${x.triggered_on}. Recheck before trading.` : x.reason,
                              x.lot.exit_on]));
    }
    const buyHeading = document.createElement('h3');
    buyHeading.textContent = 'Buy recommendations';
    signals.append(buyHeading);
    const today = lisbonDate();
    const buys = daily.find(day => day.report_date === today)?.report.buys || [];
    if (buys.length) {
        table(signals.appendChild(document.createElement('div')), ['Rank', 'Symbol', 'Company', 'Score', 'Planned exit'],
              buys.map(buy => [buy.rank, recommendationLink(today, buy), buy.name, buy.score, buy.exit_on]));
    } else signals.append('No verified buy recommendations.');
    byId('exits').hidden = !accounts.length;
    if (accounts.length) {
        table(byId('exit-list'), ['Symbol', 'Total quantity', 'Planned exit'],
              (portfolioSummary?.upcoming || []).filter(currentHolding).map(x => [x.lot.symbol, x.lot.quantity, x.lot.exit_on]));
    } else byId('exit-list').replaceChildren();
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
        await displayRecommendation();
    });
} catch {
    byId('signin').hidden = true;
    show('The private dashboard connection is awaiting setup.');
}
window.addEventListener('hashchange', displayRecommendation);
bind(byId('recommendation-filter'), async values => {
    const day = values.get('report_date');
    const activeSession = session;
    const rows = day ? (await reportBuys(day)).map(buy => [day, buy])
        : recentReports.flatMap(report => (report.report.buys || []).map(buy => [report.report_date, buy]));
    if (activeSession === session && byId('recommendation-filter').elements.report_date.value === day) {
        renderRecommendationHistory(rows);
    }
});
byId('logout').addEventListener('click', async () => {
    try { await request('/auth/v1/logout', { method: 'POST' }); } catch { /* local sign-out */ }
    signOut();
    show('Signed out.');
});
function clearPreview() {
    preview = null;
    byId('preview').replaceChildren();
    byId('confirm-import').hidden = true;
}

let importRevision = 0;
const actionInput = byId('portfolio-import-action');
const replaceInput = byId('replace-upload');
function showReplacement() {
    const replacing = actionInput.value === 'replace_upload';
    byId('replace-upload-label').hidden = !replacing;
    replaceInput.required = replacing;
}
actionInput.addEventListener('change', showReplacement);
byId('imports').addEventListener('input', () => {
    importRevision++;
    clearPreview();
});

bind(byId('imports'), async () => {
    clearPreview();
    const revision = ++importRevision;
    const currentSession = session;
    const action = actionInput.value;
    const replaces = action === 'replace_upload' ? replaceInput.value : null;
    const asOf = byId('as-of').value;
    const kind = action === 'add' ? 'partial_snapshot' : 'complete_snapshot';
    const normalized = byId('import-csv').value.trim();
    const files = [...byId('files').files];
    if (!files.length) throw new Error('Select the XTB spreadsheet or screenshots that show these holdings.');
    if (files.length > 10 || files.some(file => file.size > 8_000_000)) throw new Error('Select up to ten files of 8 MB each.');
    const images = files.filter(file => file.type.startsWith('image/'));
    if (images.length && images.length !== files.length) throw new Error('Review screenshots and spreadsheets as separate uploads.');
    if (!images.length && files.some(file => !/\.(?:csv|xlsx)$/i.test(file.name))) throw new Error('Select CSV, XLSX or supported screenshots.');
    if (!normalized && images.length) {
        const reader = await import('./reader-assets/reader.js');
        show('Reading screenshots locally…');
        const assets = new URL('./reader-assets', location.href).href;
        const texts = await reader.recognise(images, assets, true);
        if (session !== currentSession || importRevision !== revision) return;
        byId('ocr-output').value = texts.join('\n\n');
        const suggestions = mergeHoldingFiles(texts.map(recognisedHoldings));
        if (suggestions.length) {
            const fields = ['symbol', 'quantity', 'market_value_eur', 'open_profit_eur'];
            byId('import-csv').value = fields.join(',') + '\n' +
                suggestions.map(row => fields.map(field => row[field] || '').join(',')).join('\n');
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
        if (sheets.length !== 1) throw new Error('Use a workbook with one Open Positions worksheet or a single holdings sheet.');
        const [sheet] = sheets;
        if (isOpenPositionsSheet(sheet.name)) return parseXtbOpenPositions(sheet.rows);
        return parseCsv(toCsv(sheet.rows), kind);
    }));
    const fileHashes = await Promise.all(files.map(async file => {
        const digest = new Uint8Array(await crypto.subtle.digest('SHA-256', await file.arrayBuffer()));
        return [...digest].map(byte => byte.toString(16).padStart(2, '0')).join('');
    }));
    if (session !== currentSession || importRevision !== revision) return;
    if (new Set(fileHashes).size !== files.length) throw new Error('Select each file once.');
    const rows = mergeHoldingFiles(groups);
    if (action === 'add' && (!rows.length || rows.some(row => row.quantity === '0'))) {
        throw new Error('An additive upload needs a positive quantity for each holding.');
    }
    if (rows.length > 2000) throw new Error('Use up to 2,000 symbols per upload.');
    preview = { rows, asOf, action, replaces, fileHashes, source: images.length ? 'screenshot' : 'spreadsheet', id: crypto.randomUUID() };
    const headers = ['Symbol', 'Quantity', 'Currency', 'Planned exit', 'Target', 'Stop'];
    const hasMetrics = rows.some(row => row.market_value_eur || row.open_profit_eur);
    if (hasMetrics) headers.push('Reported value EUR', 'Reported open P/L EUR');
    table(byId('preview'), headers, rows.map(row => {
        const cells = [row.symbol, row.quantity, row.currency, row.exit_on, row.target, row.stop];
        if (hasMetrics) cells.push(row.market_value_eur, row.open_profit_eur);
        return cells;
    }));
    byId('confirm-import').hidden = false;
    const instructions = {
        add: 'These quantities will be added to Corrida’s portfolio.',
        replace_upload: 'These quantities will replace the selected upload.',
        replace_all: 'These quantities will replace Corrida’s entire portfolio.',
    };
    show(`Review holdings dated ${asOf}. ${instructions[action]}`);
});
byId('confirm-import').addEventListener('click', async event => {
    if (!preview) return;
    event.target.disabled = true;
    try {
        const upload = preview;
        const currentSession = session;
        if (upload.action === 'replace_all' && !confirm('Replace all saved holdings with this upload?')) return;
        const result = await request('/rest/v1/rpc/confirm_corrida_portfolio', {
            method: 'POST', body: { p_batch: upload.id, p_action: upload.action, p_rows: upload.rows,
                                    p_as_of: upload.asOf, p_source: upload.source, p_files: upload.fileHashes,
                                    p_replaces: upload.replaces },
        });
        if (session !== currentSession) return;
        if (preview === upload) {
            clearPreview();
            byId('imports').reset();
            showReplacement();
            byId('ocr-output').value = '';
            byId('ocr-label').hidden = true;
        }
        await refresh();
        show(`Confirmed ${result.confirmed} holdings rows for Corrida.`);
    } catch (error) { show(error.message); }
    finally { event.target.disabled = false; }
});

bind(byId('preferences'), async values => {
    await request('/rest/v1/rpc/save_investment_preferences', {
        method: 'POST', body: { p_reconciliation_days: Number(values.get('days')) },
    });
    show('Reminder saved.');
});
