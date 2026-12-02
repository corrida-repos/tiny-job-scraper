// Parse RFC 4180 quoting without executing spreadsheet formulas.
export function parseCsv(text, kind = "transactions") {
    text = text.replace(/^\uFEFF/, '');
    // Supported headers contain only field names, so their delimiter is unambiguous.
    const separator = text.split(/\r?\n/, 1)[0].includes(';') ? ';' : ',';
    const rows = [];
    let line = [], cell = '', quoted = false, closed = false;
    for (let i = 0; i < text.length; i++) {
        const char = text[i];
        if (quoted) {
            if (char === '"' && text[i + 1] === '"') { cell += '"'; i++; }
            else if (char === '"') { quoted = false; closed = true; }
            else cell += char;
        } else if (char === separator || char === '\n' || char === '\r') {
            line.push(cell);
            cell = '';
            closed = false;
            if (char !== separator) {
                if (line.some(Boolean)) rows.push(line);
                line = [];
                if (char === '\r' && text[i + 1] === '\n') i++;
            }
        } else if (char === '"' && !cell && !closed) {
            quoted = true;
        } else {
            if (closed || char === '"') throw new Error('CSV has malformed quotes.');
            cell += char;
        }
    }
    if (quoted) throw new Error('CSV has an unclosed quoted field.');
    if (cell || line.length || closed) rows.push([...line, cell]);
    const header = (rows.shift() || []).map(h => h.trim().replace(/^\uFEFF/, ''));
    const required = kind === 'transactions'
        ? ['broker_id', 'kind', 'symbol', 'occurred_at', 'currency', 'fx_eur', 'fee_eur'] : ['symbol', 'quantity'];
    const optional = kind === 'transactions'
        ? ['quantity', 'price', 'cash', 'thesis', 'exit_on', 'target', 'stop', 'recommendation']
        : ['currency', 'exit_on', 'target', 'stop', 'market_value_eur', 'open_profit_eur'];
    if (!required.every(key => header.includes(key)) || header.some(key => ![...required, ...optional].includes(key))
        || new Set(header).size !== header.length || (!rows.length && kind !== 'complete_snapshot') || rows.length > 2000) {
        throw new Error('Select a supported transaction CSV with the documented fields.');
    }
    return rows.map(fields => {
        if (fields.length !== header.length) throw new Error('CSV row length does not match the header.');
        const row = Object.fromEntries(header.map((key, i) => [key, fields[i].trim() || null]));
        if (required.some(key => !row[key]) || (kind === 'transactions' && !/T.*(?:Z|[+-]\d\d:\d\d)$/.test(row.occurred_at))) {
            throw new Error('Each transaction needs a broker ID, an explicit timestamp and actual currency information.');
        }
        for (const field of ['quantity', 'price', 'cash', 'fx_eur', 'fee_eur', 'target', 'stop', 'market_value_eur', 'open_profit_eur']) {
            if (row[field] && separator === ';') row[field] = row[field].replace(',', '.');
        }
        if (kind !== 'transactions' && (!/^[A-Z0-9][A-Z0-9._&-]{0,29}\.[A-Z]{2,3}$/.test(row.symbol)
            || !/^\d+(?:\.\d{1,8})?$/.test(row.quantity))) {
            throw new Error('Each holding needs an exact XTB symbol and a nonnegative share quantity.');
        }
        if (row.open_profit_eur) row.open_profit_eur = row.open_profit_eur.replace(/^\+/, '');
        if ((row.market_value_eur && !/^\d{1,12}(?:\.\d{1,2})?$/.test(row.market_value_eur))
            || (row.open_profit_eur && !/^-?\d{1,12}(?:\.\d{1,2})?$/.test(row.open_profit_eur))) {
            throw new Error('Reported market value and open profit need explicit EUR amounts with up to two decimals.');
        }
        return row;
    });
}

const workbookLabel = value => String(value ?? '').normalize('NFD')
    .replace(/\p{Diacritic}/gu, '').trim().toLowerCase();
export const isOpenPositionsSheet = name => ['open positions', 'posicoes abertas'].includes(workbookLabel(name));

export function parseXtbOpenPositions(rows) {
    const aliases = {
        position: ['instrument/position', 'instrumento/posicao', 'position id', 'id da posicao', 'position', 'posicao'],
        symbol: ['ticker', 'symbol', 'simbolo'],
        category: ['category', 'categoria'],
        side: ['type', 'tipo'],
        quantity: ['volume', 'quantity', 'quantidade'],
    };
    const required = Object.keys(aliases);
    const headers = rows.map(row => {
        const cells = row.map(workbookLabel);
        return Object.fromEntries(required.map(key => [key, cells.findIndex(cell => aliases[key].includes(cell))]));
    });
    const matches = headers.flatMap((header, index) => required.every(key => header[key] >= 0) ? [index] : []);
    if (matches.length !== 1) throw new Error('The open-positions worksheet header was not recognised.');
    const [headerIndex] = matches;
    const columns = headers[headerIndex];
    const lots = new Map(), categories = new Map(), summaries = new Set();
    const symbolPattern = /^[A-Z0-9][A-Z0-9._&-]{0,29}\.[A-Z]{2,3}$/;
    const shareCategories = new Set(['stock', 'stocks', 'share', 'shares', 'acao', 'acoes', 'etf']);
    for (const cells of rows.slice(headerIndex + 1)) {
        if (!cells.some(cell => String(cell ?? '').trim())) continue;
        const get = key => String(cells[columns[key]] ?? '').trim();
        const symbol = get('symbol'), category = workbookLabel(get('category')), side = workbookLabel(get('side'));
        const position = get('position'), quantity = get('quantity').replace(',', '.');
        if (!symbolPattern.test(symbol) || !/^\d{1,9}(?:\.\d{1,8})?$/.test(quantity)) {
            throw new Error('An open-positions row is missing an exact XTB symbol or quantity.');
        }
        if (category) {
            if (!shareCategories.has(category)) throw new Error('Review any position outside long shares and ETFs separately.');
            categories.set(symbol, category);
        }
        if (!side) {
            summaries.add(symbol);
            continue;
        }
        if (!['buy', 'compra'].includes(side) || !/^\d+$/.test(position)) {
            throw new Error('Each detailed position needs a long buy and a position ID.');
        }
        const [units, fraction = ''] = quantity.split('.');
        const scaled = BigInt(units + fraction.padEnd(8, '0'));
        const previous = lots.get(position);
        if (previous && (previous.symbol !== symbol || previous.scaled !== scaled)) {
            throw new Error('The workbook contains conflicting rows for one position ID.');
        }
        lots.set(position, { symbol, scaled });
    }
    const totals = new Map();
    for (const { symbol, scaled } of lots.values()) {
        if (!categories.has(symbol) || scaled === 0n) throw new Error('Verify the product category and quantity for each open position.');
        totals.set(symbol, (totals.get(symbol) ?? 0n) + scaled);
    }
    if ([...summaries].some(symbol => !totals.has(symbol))) throw new Error('Some open-position summaries are missing detailed rows.');
    return [...totals].map(([symbol, scaled]) => {
        const digits = scaled.toString().padStart(9, '0');
        const units = digits.slice(0, -8), fraction = digits.slice(-8).replace(/0+$/, '');
        return { symbol, quantity: fraction ? units + '.' + fraction : units };
    });
}

// Propose holdings only when the symbol and quantity are visible together
// or the XTB open-position card has a readable volume column.
export function recognisedHoldings(text) {
    const suggestions = new Map();
    const label = /\b(?:quantity|quantidade|volume|qty)\s*[:=]?\s*(\d+(?:[.,]\d{1,8})?)(?![\d.,]|\s*%)/i;
    const symbolPattern = /\b([A-Z0-9][A-Z0-9._&-]*\.[A-Z]{2,3})\b/;
    const volumeHeader = /^volume\s+valor\s+de\s+mercado\b/i;
    const volumeRow = /^(\d+(?:[.,]\d{1,8})?)\s+(\d+(?:[.,]\d{1,2})?)\s+([A-Z]{3})\b(?:\s+([+-]?\d+(?:[.,]\d{1,2})?)\s+(EUR)\b)?/;
    const lines = text.split('\n').map(line => line.trim().replaceAll('−', '-'));

    for (const [index, line] of lines.entries()) {
        const symbol = symbolPattern.exec(line)?.[1];
        if (!symbol) continue;
        const inline = label.exec(line)?.[1];
        const header = lines[index + 1] || '';
        const fromCard = volumeHeader.test(header) ? volumeRow.exec(lines[index + 2] || '') : null;
        const quantity = (inline || fromCard?.[1])?.replace(',', '.');
        if (!quantity) continue;
        const row = { symbol, quantity };
        if (fromCard?.[3] === 'EUR' && fromCard[1].replace(',', '.') === quantity) {
            row.market_value_eur = fromCard[2].replace(',', '.');
            if (fromCard[5] && /\blucro\s+(?:neto|liquido)\b/.test(workbookLabel(header))) {
                row.open_profit_eur = fromCard[4].replace(',', '.').replace(/^\+/, '');
            }
        }
        if (!suggestions.has(symbol)) {
            suggestions.set(symbol, row);
        } else {
            const previous = suggestions.get(symbol);
            if (previous?.quantity !== quantity) suggestions.set(symbol, null);
            else for (const key of ['market_value_eur', 'open_profit_eur']) {
                if (previous[key] !== row[key]) delete previous[key];
            }
        }
    }
    return [...suggestions.values()].filter(Boolean);
}

export function reportedHoldingMetrics(rows) {
    if (!rows.length || !rows[0].as_of || rows.some(row => row.as_of !== rows[0].as_of)) return null;
    const totals = {};
    for (const key of ['market_value_eur', 'open_profit_eur']) {
        const format = key === 'market_value_eur' ? /^\d{1,12}(?:\.\d{1,2})?$/ : /^-?\d{1,12}(?:\.\d{1,2})?$/;
        if (!rows.every(row => typeof row[key] === 'string' && format.test(row[key]))) continue;
        const cents = rows.reduce((amount, row) => {
            const value = row[key];
            const [whole, fraction = ''] = value.replace(/^-/, '').split('.');
            return amount + BigInt(whole + fraction.padEnd(2, '0')) * (value.startsWith('-') ? -1n : 1n);
        }, 0n);
        const digits = (cents < 0n ? -cents : cents).toString().padStart(3, '0');
        totals[key] = (cents < 0n ? '-' : '') + digits.slice(0, -2) + '.' + digits.slice(-2);
    }
    return { as_of: rows[0].as_of, ...totals };
}

export function mergeHoldingFiles(groups) {
    const positions = new Map();
    for (const rows of groups) {
        if (new Set(rows.map(row => row.symbol)).size !== rows.length) {
            throw new Error('Review repeated symbols within a single file before continuing.');
        }
        for (const row of rows) {
            const existing = positions.get(row.symbol) || [];
            existing.push(row);
            positions.set(row.symbol, existing);
        }
    }
    return [...positions].map(([symbol, rows]) => {
        const quantity = rows.reduce((total, row) => {
            const [whole, fraction = ''] = row.quantity.split('.');
            return total + BigInt(whole + fraction.padEnd(8, '0'));
        }, 0n).toString().padStart(9, '0');
        const result = { symbol, quantity: quantity.slice(0, -8) + ('.' + quantity.slice(-8)).replace(/\.?0+$/, '') };
        for (const key of ['currency', 'exit_on', 'target', 'stop']) {
            const distinct = new Set(rows.map(row => row[key]).filter(value => value != null));
            if (distinct.size > 1) throw new Error(`Files give conflicting ${key.replace('_', ' ')} for ${symbol}.`);
            if (distinct.size) result[key] = [...distinct][0];
        }
        const amounts = reportedHoldingMetrics(rows.map(row => ({ ...row, as_of: 'same upload' })));
        for (const key of ['market_value_eur', 'open_profit_eur']) {
            if (amounts[key] != null) result[key] = amounts[key];
        }
        return result;
    });
}
