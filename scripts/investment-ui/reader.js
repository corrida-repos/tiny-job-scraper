import ExcelJS from 'exceljs';
import { createWorker } from 'tesseract.js';
import { isOpenPositionsSheet } from '../../site/investment/imports.js';

export async function spreadsheet(bytes) {
    const workbook = new ExcelJS.Workbook();
    await workbook.xlsx.load(bytes);
    const positions = workbook.worksheets.filter(sheet => isOpenPositionsSheet(sheet.name));
    const sheets = positions.length ? positions : workbook.worksheets;
    return sheets.map(sheet => {
        if (sheet.rowCount > 2050 || sheet.columnCount > 80) throw new Error('Statement exceeds the import limit.');
        const rows = [];
        sheet.eachRow(row => {
            const cells = [];
            for (let index = 1; index <= sheet.columnCount; index++) {
                const value = row.getCell(index).value;
                if (value instanceof Date) cells.push(value.toISOString());
                else if (typeof value === 'string' || typeof value === 'number') cells.push(String(value));
                else cells.push('');
            }
            rows.push(cells);
        });
        return { name: sheet.name, rows };
    });
}

export async function recognise(files, assets, separate = false) {
    const worker = await createWorker('por+eng', 1, {
        workerPath: assets + '/worker.min.js',
        corePath: assets + '/core',
        langPath: assets + '/languages',
        cacheMethod: 'none',
        workerBlobURL: false,
        gzip: true,
    });
    try {
        const results = [];
        for (const file of files) {
            const { data } = await worker.recognize(file);
            results.push(data.text);
        }
        return separate ? results : results.join('\n\n');
    } finally { await worker.terminate(); }
}
