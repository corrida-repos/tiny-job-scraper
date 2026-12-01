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
        ? ['quantity', 'price', 'cash', 'thesis', 'exit_on', 'target', 'stop', 'recommendation'] : ['currency', 'exit_on', 'target', 'stop'];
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
        for (const field of ['quantity', 'price', 'cash', 'fx_eur', 'fee_eur', 'target', 'stop']) {
            if (row[field] && separator === ';') row[field] = row[field].replace(',', '.');
        }
        if (kind !== 'transactions' && (!/^[A-Z0-9][A-Z0-9._&-]{0,29}\.[A-Z]{2,3}$/.test(row.symbol)
            || !/^\d+(?:\.\d{1,8})?$/.test(row.quantity))) {
            throw new Error('Each holding needs an exact XTB symbol and a nonnegative share quantity.');
        }
        return row;
    });
}

// Propose holdings only when the symbol and quantity are visible together
// or the XTB open-position card has a readable volume column.
export function recognisedHoldings(text) {
    const suggestions = new Map();
    const label = /\b(?:quantity|quantidade|volume|qty)\s*[:=]?\s*(\d+(?:[.,]\d{1,8})?)(?![\d.,]|\s*%)/i;
    const symbolPattern = /\b([A-Z0-9][A-Z0-9._&-]*\.[A-Z]{2,3})\b/;
    const volumeHeader = /^volume\s+valor\s+de\s+mercado\b/i;
    const volumeRow = /^(\d+(?:[.,]\d{1,8})?)\s+\d+(?:[.,]\d{1,2})?\s+[A-Z]{3}\b/;
    const lines = text.split('\n').map(line => line.trim());

    for (const [index, line] of lines.entries()) {
        const symbol = symbolPattern.exec(line)?.[1];
        if (!symbol) continue;
        const inline = label.exec(line)?.[1];
        const fromCard = volumeHeader.test(lines[index + 1] || '')
            ? volumeRow.exec(lines[index + 2] || '')?.[1] : undefined;
        const quantity = (inline || fromCard)?.replace(',', '.');
        if (!quantity) continue;
        if (suggestions.has(symbol) && suggestions.get(symbol) !== quantity) suggestions.set(symbol, null);
        else if (!suggestions.has(symbol)) suggestions.set(symbol, quantity);
    }
    return [...suggestions].filter(([, quantity]) => quantity !== null);
}
