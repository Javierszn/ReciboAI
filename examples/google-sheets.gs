function doPost(e) {
  const properties = PropertiesService.getScriptProperties();
  const secret = properties.getProperty('RECIBOAI_WEBHOOK_SECRET');
  const spreadsheetId = properties.getProperty('RECIBOAI_SPREADSHEET_ID');
  if (!secret || !spreadsheetId) return reply(false, 'missing_configuration');

  let payload;
  try {
    payload = JSON.parse(e.postData.contents);
  } catch (_) {
    return reply(false, 'invalid_json');
  }
  if (!payload || payload.secret !== secret) return reply(false, 'unauthorized');
  if (payload.event !== 'receipt.confirmed' || typeof payload.event_id !== 'string' || !payload.receipt) {
    return reply(false, 'invalid_event');
  }

  const lock = LockService.getScriptLock();
  lock.waitLock(10000);
  try {
    const book = SpreadsheetApp.openById(spreadsheetId);
    const sheet = book.getSheetByName('ReciboAI') || book.insertSheet('ReciboAI');
    const lastRow = sheet.getLastRow();
    if (lastRow === 0) {
      sheet.appendRow(['Evento', 'ID', 'Fecha', 'Comercio o banco', 'Importe', 'Moneda', 'Categoría', 'RFC', 'Folio', 'Extracción']);
      sheet.setFrozenRows(1);
    } else if (lastRow > 1 && sheet.getRange(2, 1, lastRow - 1, 1)
        .createTextFinder(payload.event_id).matchEntireCell(true).findNext()) {
      return reply(true, 'already_registered');
    }

    const receipt = payload.receipt;
    sheet.appendRow([
      spreadsheetText(payload.event_id), spreadsheetText(receipt.id), spreadsheetText(receipt.receipt_date),
      spreadsheetText(receipt.merchant_or_bank), Number(receipt.total_amount), spreadsheetText(receipt.currency),
      spreadsheetText(receipt.category), spreadsheetText(receipt.tax_id_or_rfc),
      spreadsheetText(receipt.reference_or_folio), spreadsheetText(receipt.extraction_mode),
    ]);
    SpreadsheetApp.flush();
    return reply(true, 'registered');
  } finally {
    lock.releaseLock();
  }
}

function spreadsheetText(value) {
  return value === null || value === undefined ? '' : "'" + String(value);
}

function reply(ok, code) {
  return ContentService.createTextOutput(JSON.stringify({ ok, code }))
    .setMimeType(ContentService.MimeType.JSON);
}
