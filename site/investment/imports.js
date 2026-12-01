// Parse RFC 4180 quoting without executing spreadsheet formulas.
export function parseCsv(text, kind = "transactions") {
    const rows = [];
    let line = [], cell = '', quoted = false, closed = false;
    for (let i = 0; i < text.length; i++) {
        const char = text[i];
        if (quoted) {
            if (char === '"' && text[i + 1] === '"') { cell += '"'; i++; }
            else if (char === '"') { quoted = false; closed = true; }
            else cell += char;
        } else if (char === ',' || char === '\n' || char === '\r') {
            line.push(cell);
            cell = '';
            closed = false;
            if (char !== ',') {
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
        ? ['quantity', 'price', 'cash', 'thesis', 'exit_on', 'target', 'stop', 'recommendation'] : [];
    if (!required.every(key => header.includes(key)) || header.some(key => ![...required, ...optional].includes(key))
        || new Set(header).size !== header.length || !rows.length || rows.length > 2000) {
        throw new Error('Select a supported transaction CSV with the documented fields.');
    }
    return rows.map(fields => {
        if (fields.length !== header.length) throw new Error('CSV row length does not match the header.');
        const row = Object.fromEntries(header.map((key, i) => [key, fields[i].trim() || null]));
        if (required.some(key => !row[key]) || (kind === 'transactions' && !/T.*(?:Z|[+-]\d\d:\d\d)$/.test(row.occurred_at))) {
            throw new Error('Each transaction needs a broker ID, an explicit timestamp and actual currency information.');
        }
        return row;
    });
}
