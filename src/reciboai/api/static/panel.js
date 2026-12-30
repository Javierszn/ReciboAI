'use strict';

const endpoint = '/api/receipts';
const limit = 15;
const maxFileBytes = 8 * 1024 * 1024;
const statusLabels = {
    PendingConfirmation: 'Por confirmar', NeedsReview: 'En revisión',
    Confirmed: 'Confirmado', Discarded: 'Descartado',
};
const kinds = {
    PurchaseTicket: 'Ticket de compra', SpeiTransfer: 'Transferencia SPEI',
    InvoicePdf: 'Factura PDF', InvoiceXml: 'Factura CFDI 4.0', Other: 'Otro documento',
};
const categories = {
    Servicios: 'Servicios', Alimentos: 'Alimentos', Transporte: 'Transporte', Renta: 'Renta',
    Papeleria: 'Papelería', Mantenimiento: 'Mantenimiento', Otro: 'Otro',
};
const money = new Intl.NumberFormat('es-MX', {minimumFractionDigits: 2, maximumFractionDigits: 6});
const integer = new Intl.NumberFormat('es-MX');
const percent = new Intl.NumberFormat('es-MX', {style: 'percent', maximumFractionDigits: 1});
const shortDate = new Intl.DateTimeFormat('es-MX', {day: 'numeric', month: 'short', year: 'numeric', timeZone: 'UTC'});
const get = (id) => document.getElementById(id);
const fileInput = get('file-input');
const cameraInput = get('camera-input');
const dropzone = get('dropzone');
const dialog = get('review');
const connections = get('integrations');
const editForm = get('review-form');
const filterForm = get('ledger-filters');
const finalStatuses = new Set(['Confirmed', 'Discarded']);
let selected = null;
let activeReceipt = null;
let reviewTrigger = null;
let duplicateId = null;
let activeFilter = '';
let activeQuery = new URLSearchParams();
let filterTimer;
let offset = 0;
let loadVersion = 0;
let summaryVersion = 0;
let previewVersion = 0;
let pdf = null;
let minConfidence = .75;
let uploading = false;
let saving = false;

function feedback(id, message = '', isError = false) {
    const element = get(id);
    element.textContent = message;
    element.classList.toggle('error', isError);
}

async function request(url, options) {
    let response;
    try {
        response = await fetch(url, options);
    } catch {
        throw new Error('No se pudo conectar con ReciboAI. Intenta nuevamente.');
    }
    const body = await response.json().catch(() => ({}));
    if (!response.ok) {
        const error = new Error(body.detail || 'No se pudo completar la operación.');
        error.duplicateId = body.existing_receipt_id;
        throw error;
    }
    return body;
}

async function loadMode() {
    try {
        const channels = await request('/api/integrations');
        minConfidence = channels.min_confidence;
        const gemini = channels.extraction_mode === 'Gemini';
        setChannel('mode', 'mode-label', gemini ? 'Gemini activo' : channels.extraction_mode, gemini ? 'active' : 'local');
        setChannel('telegram-mode', 'telegram-label', channels.telegram_active ? 'Activo' : 'Inactivo', channels.telegram_active ? 'active' : 'idle');
        setChannel('webhook-mode', 'webhook-label', channels.webhook_active ? 'Activo' : 'Sin configurar', channels.webhook_active ? 'active' : 'idle');
        const help = get('mode-note');
        help.textContent = gemini
            ? 'Los XML CFDI 4.0 se leen localmente.'
            : 'Los PDF digitales y los XML se leen localmente. Las fotos usan datos de ejemplo en Modo Demo.';
        help.hidden = false;
    } catch {
        setChannel('mode', 'mode-label', 'No disponible', 'offline');
        setChannel('telegram-mode', 'telegram-label', 'Sin verificar', 'offline');
        setChannel('webhook-mode', 'webhook-label', 'Sin verificar', 'offline');
    }
}

function setChannel(id, label, value, mode) {
    get(label).textContent = value;
    get(id).dataset.mode = mode;
}

function amountLabel(receipt) {
    if (receipt.total_amount === null) return '—';
    const formatted = money.format(receipt.total_amount);
    return receipt.currency ? `${formatted} ${receipt.currency}` : formatted;
}

function renderRow(receipt) {
    const row = document.createElement('tr');
    const title = document.createElement('button');
    title.type = 'button';
    title.className = 'row-button';
    title.dataset.receiptId = receipt.id;
    title.textContent = receipt.merchant_or_bank || receipt.file_name;
    title.addEventListener('click', () => showReceipt(receipt.id, title, 'ledger-message'));
    const subtitle = document.createElement('span');
    subtitle.className = 'row-sub';
    const category = categories[receipt.category];
    subtitle.textContent = `${kinds[receipt.document_kind]} · ${category}`;
    if (receipt.extraction_mode === 'Modo Demo') subtitle.textContent += ' · Demo';
    if (receipt.extraction_mode === 'Extractor local') subtitle.textContent += ' · Local';
    const receiptCell = row.insertCell();
    receiptCell.append(title, subtitle);
    const dateCell = row.insertCell();
    if (receipt.receipt_date) {
        const time = document.createElement('time');
        time.dateTime = receipt.receipt_date;
        time.title = receipt.receipt_date;
        time.textContent = shortDate.format(new Date(`${receipt.receipt_date}T00:00:00Z`));
        dateCell.append(time);
        const mobileDate = time.cloneNode(true);
        mobileDate.className = 'row-sub mobile-date';
        receiptCell.append(mobileDate);
    } else {
        dateCell.textContent = '—';
    }
    row.insertCell().textContent = amountLabel(receipt);
    const state = document.createElement('span');
    state.className = 'status';
    state.dataset.status = receipt.status;
    state.textContent = statusLabels[receipt.status];
    row.insertCell().append(state);
    return row;
}

async function loadPage() {
    const version = ++loadVersion;
    const query = scopedQuery();
    query.set('limit', limit);
    query.set('offset', offset);
    const table = get('ledger-table');
    const rows = get('receipt-rows');
    const message = get('ledger-message');
    table.setAttribute('aria-busy', 'true');
    try {
        const page = await request(`${endpoint}?${query}`);
        if (version !== loadVersion) return;
        if (offset > 0 && offset >= page.total) {
            offset = Math.floor(Math.max(0, page.total - 1) / limit) * limit;
            return loadPage();
        }
        const focused = rows.contains(document.activeElement) ? document.activeElement : null;
        get('count').textContent = `${page.total} ${page.total === 1 ? 'registro' : 'registros'}`;
        rows.replaceChildren(...page.items.map(renderRow));
        table.hidden = page.items.length === 0;
        message.hidden = !table.hidden;
        if (table.hidden) {
            const heading = document.createElement('strong');
            const filtered = activeFilter || activeQuery.size;
            heading.textContent = filtered ? 'Sin comprobantes para estos filtros' : 'El registro está vacío';
            const caption = filtered ? 'Cambia la búsqueda, las fechas, la categoría o el estado.' : 'Carga un archivo para registrar tu primer comprobante.';
            message.replaceChildren(heading, document.createTextNode(caption));
        }
        get('pagination').hidden = page.total <= limit;
        get('page-number').textContent = `${offset + 1}–${Math.min(offset + limit, page.total)} de ${page.total}`;
        get('prev-page').disabled = offset === 0;
        get('next-page').disabled = offset + limit >= page.total;
        if (focused) restorePanelFocus(focused);
    } catch (error) {
        if (version !== loadVersion) return;
        const focused = rows.contains(document.activeElement) ? document.activeElement : null;
        message.hidden = false;
        message.textContent = error.message;
        table.hidden = true;
        get('pagination').hidden = true;
        get('count').textContent = '';
        if (focused) restorePanelFocus(focused);
    } finally {
        if (version === loadVersion) table.removeAttribute('aria-busy');
    }
}

function scopedQuery() {
    const query = new URLSearchParams(activeQuery);
    if (activeFilter) query.set('status', activeFilter);
    return query;
}

function renderSummary(summary) {
    get('kpi-total').textContent = money.format(summary.total_confirmed_mxn);
    get('kpi-confirmed').textContent = integer.format(summary.confirmed_count);
    get('kpi-pending').textContent = integer.format(summary.pending_count);
    get('kpi-duplicates').textContent = integer.format(summary.blocked_duplicates);
    const chart = get('category-chart');
    const message = get('chart-message');
    const total = Number(summary.total_confirmed_mxn);
    chart.hidden = total <= 0;
    message.hidden = !chart.hidden;
    if (chart.hidden) {
        chart.dataset.ready = 'false';
        message.textContent = 'El desglose se activa al confirmar importes en MXN.';
    }
    const totals = new Map(summary.categories.map(({category, total}) => [category, total]));
    for (const row of chart.children) {
        const amount = totals.get(row.dataset.category) || '0';
        const share = total > 0 ? Number(amount) / total : 0;
        row.dataset.empty = String(share === 0);
        row.querySelector('.category-value').textContent = money.format(amount);
        row.querySelector('.category-share').textContent = percent.format(share);
        row.querySelector('.category-fill').style.setProperty('--share', String(share));
    }
    if (!chart.hidden && chart.dataset.ready !== 'true') {
        requestAnimationFrame(() => requestAnimationFrame(() => {
            if (!chart.hidden) chart.dataset.ready = 'true';
        }));
    }
}

async function loadSummary() {
    const version = ++summaryVersion;
    const dashboard = get('dashboard');
    dashboard.setAttribute('aria-busy', 'true');
    try {
        const summary = await request(`${endpoint}/summary?${scopedQuery()}`);
        if (version === summaryVersion) renderSummary(summary);
    } catch (error) {
        if (version !== summaryVersion) return;
        for (const id of ['kpi-total', 'kpi-confirmed', 'kpi-pending', 'kpi-duplicates']) get(id).textContent = '—';
        get('category-chart').hidden = true;
        get('chart-message').hidden = false;
        get('chart-message').textContent = error.message;
    } finally {
        if (version === summaryVersion) dashboard.removeAttribute('aria-busy');
    }
}

function refreshWorkspace() {
    get('dashboard-scope').textContent = activeFilter || activeQuery.size ? 'Vista filtrada' : 'Todo el registro';
    for (const link of document.querySelectorAll('.downloads a')) {
        const query = new URLSearchParams(activeQuery);
        query.set('format', link.dataset.format);
        link.href = `${endpoint}/export?${query}`;
    }
    get('clear-filters').hidden = !activeFilter && !activeQuery.size;
    loadPage();
    loadSummary();
}

function applyFilters() {
    clearTimeout(filterTimer);
    const values = new FormData(filterForm);
    const from = values.get('from');
    const to = values.get('to');
    const invalid = Boolean(from && to && from > to);
    get('filter-error').hidden = !invalid;
    if (invalid) {
        get('clear-filters').hidden = false;
        return;
    }
    activeQuery = new URLSearchParams();
    for (const [key, raw] of values) {
        const value = raw.trim();
        if (value) activeQuery.set(key, value);
    }
    offset = 0;
    refreshWorkspace();
}

function selectFile(file) {
    if (uploading) return;
    selected = file || null;
    duplicateId = null;
    get('open-duplicate').hidden = true;
    feedback('upload-feedback');
    if (selected && selected.size > maxFileBytes) {
        feedback('upload-feedback', 'El archivo debe pesar como máximo 8 MB.', true);
        selected = null;
        fileInput.value = '';
    }
    syncUpload();
}

function syncUpload() {
    dropzone.dataset.state = uploading ? 'extracting' : selected ? 'selected' : 'empty';
    dropzone.setAttribute('aria-busy', String(uploading));
    fileInput.disabled = uploading;
    cameraInput.disabled = uploading;
    get('take-photo').disabled = uploading;
    get('selection').textContent = selected ? selected.name : 'Elige o arrastra un archivo';
    get('extract-button').disabled = uploading || !selected;
}

function reviewMarks(receipt) {
    const warn = receipt.status === 'NeedsReview';
    const fields = get('review-fields').elements;
    const primary = ['merchant_or_bank', 'receipt_date', 'total_amount', 'currency'];
    if (receipt.document_kind === 'SpeiTransfer') primary.push('reference_or_folio');
    if (receipt.document_kind === 'InvoicePdf' || receipt.document_kind === 'InvoiceXml') primary.push('tax_id_or_rfc');
    let marked = false;
    for (const field of fields) {
        if (!field.name) continue;
        const needsAttention = warn && primary.includes(field.name)
            && (receipt[field.name] == null || receipt.confidence < minConfidence);
        field.dataset.review = String(needsAttention);
        if (needsAttention) {
            field.setAttribute('aria-describedby', 'review-warning');
            marked = true;
        } else {
            field.removeAttribute('aria-describedby');
        }
    }
    get('review-warning').hidden = !marked;
}

function previewMessage(text, busy = false) {
    const target = get('preview-content');
    const message = document.createElement('p');
    message.className = 'preview-message';
    message.textContent = text;
    target.replaceChildren(message);
    target.setAttribute('aria-busy', String(busy));
}

function showFiscal(fiscal) {
    const list = document.createElement('dl');
    list.className = 'fiscal-preview';
    const rows = [
        ['Emisor', fiscal.issuer], ['RFC del emisor', fiscal.rfc],
        ['Total', `${money.format(fiscal.total)} ${fiscal.currency}`], ['Fecha de emisión', fiscal.issued_at.replace('T', ' ')],
        ['Folio fiscal (UUID)', fiscal.uuid], ['Versión del CFDI', fiscal.fiscal_version],
    ];
    if (fiscal.document_type) {
        const fiscalKinds = {I: 'Ingreso', E: 'Egreso', T: 'Traslado', N: 'Nómina', P: 'Pago'};
        rows.push(['Tipo fiscal', fiscalKinds[fiscal.document_type] || fiscal.document_type]);
    }
    for (const [name, value] of rows) {
        const group = document.createElement('div');
        if (name === 'Total') group.className = 'fiscal-amount';
        const label = document.createElement('dt');
        label.textContent = name;
        const description = document.createElement('dd');
        description.textContent = value;
        group.append(label, description);
        list.append(group);
    }
    get('preview-content').replaceChildren(list);
    get('preview-content').setAttribute('aria-busy', 'false');
}

function showPdfPage() {
    if (!pdf) return;
    const {url, page, count, zoom, frame} = pdf;
    get('preview-content').setAttribute('aria-busy', 'true');
    frame.title = `Vista previa del PDF, página ${page} de ${count}`;
    frame.src = `${url}/pdf?page=${page}&zoom=${zoom}`;
    get('preview-page').textContent = `${page} / ${count}`;
    get('prev-preview').disabled = page === 1;
    get('next-preview').disabled = page === count;
    get('zoom-preview').textContent = zoom ? 'Ajustar' : 'Ampliar';
    get('zoom-preview').setAttribute('aria-pressed', String(zoom));
}

async function showPreview(receipt) {
    const version = ++previewVersion;
    const url = `${endpoint}/${receipt.id}/preview`;
    const content = get('preview-content');
    pdf = null;
    get('preview-controls').hidden = true;
    previewMessage('Cargando original…', true);
    try {
        if (receipt.media_type === 'image/jpeg' || receipt.media_type === 'image/png') {
            const image = document.createElement('img');
            image.alt = `Original de ${receipt.file_name}`;
            image.decoding = 'async';
            image.src = `${url}/image`;
            await image.decode();
            if (version !== previewVersion) return;
            content.replaceChildren(image);
            content.setAttribute('aria-busy', 'false');
            return;
        }
        const preview = await request(url);
        if (version !== previewVersion) return;
        if (preview.fiscal) {
            showFiscal(preview.fiscal);
        } else if (preview.page_count > 0) {
            const frame = document.createElement('iframe');
            frame.className = 'preview-frame';
            frame.setAttribute('sandbox', '');
            frame.referrerPolicy = 'no-referrer';
            frame.addEventListener('load', () => {
                if (version === previewVersion) content.setAttribute('aria-busy', 'false');
            });
            pdf = {url, frame, page: 1, count: preview.page_count, zoom: false};
            showPdfPage();
            content.replaceChildren(frame);
            get('preview-controls').hidden = false;
        } else {
            previewMessage('Usa Descargar para abrir el original.');
        }
    } catch {
        if (version === previewVersion) previewMessage('No se pudo mostrar la vista previa. Puedes descargar el original.');
    }
}

function openReview(receipt, trigger = null) {
    const newPreview = activeReceipt?.id !== receipt.id || !dialog.open;
    activeReceipt = receipt;
    const locked = finalStatuses.has(receipt.status);
    const state = get('review-status');
    get('review-title').textContent = locked ? 'Detalle del comprobante' : 'Revisar comprobante';
    state.dataset.status = receipt.status;
    state.textContent = statusLabels[receipt.status];
    get('review-mode').textContent = `${receipt.extraction_mode} · ${Math.round(receipt.confidence * 100)}% de confianza`;
    get('folio-label').textContent = receipt.document_kind === 'InvoiceXml' ? 'Folio fiscal (UUID)' : 'Folio o clave de rastreo';
    get('original-link').href = `${endpoint}/${receipt.id}/file`;
    for (const field of get('review-fields').querySelectorAll('[name]')) {
        field.value = receipt[field.name] ?? '';
    }
    reviewMarks(receipt);
    get('review-fields').disabled = locked || saving;
    get('review-actions').hidden = locked;
    feedback('review-feedback');
    if (!dialog.open) {
        reviewTrigger = trigger;
        dialog.showModal();
    } else if (locked) {
        get('close-review').focus({preventScroll: true});
    }
    if (newPreview) showPreview(receipt);
}

function restorePanelFocus(previous) {
    const receiptId = previous?.dataset.receiptId;
    const trigger = receiptId
        ? get('receipt-rows').querySelector(`[data-receipt-id="${CSS.escape(receiptId)}"]`)
        : previous;
    if (trigger?.isConnected && !trigger.disabled && !trigger.closest('[hidden]')) {
        trigger.focus({preventScroll: true});
    } else {
        get('filters').querySelector('[aria-pressed="true"]').focus({preventScroll: true});
    }
}

async function showReceipt(id, trigger, feedbackId) {
    if (!id) return;
    trigger.disabled = true;
    try {
        const receipt = await request(`${endpoint}/${id}`);
        trigger.disabled = false;
        trigger.focus({preventScroll: true});
        openReview(receipt, trigger);
    } catch (error) {
        get(feedbackId).hidden = false;
        feedback(feedbackId, error.message, true);
    } finally {
        trigger.disabled = false;
    }
}

function setSaving(value) {
    saving = value;
    get('review-fields').disabled = value || finalStatuses.has(activeReceipt?.status);
    for (const button of dialog.querySelectorAll('#review-actions button, #close-review')) {
        button.setAttribute('aria-disabled', String(value));
    }
}

async function updateReceipt(action) {
    if (!activeReceipt || saving) return;
    const patch = {};
    if (action === 'discard') {
        patch.status = 'Discarded';
    } else {
        for (const [key, raw] of new FormData(editForm)) {
            const trimmed = raw.trim();
            const value = (key === 'currency' ? trimmed.toUpperCase() : trimmed) || null;
            if (value !== activeReceipt[key]) patch[key] = value;
        }
        if (action === 'confirm') patch.status = 'Confirmed';
    }
    if (Object.keys(patch).length === 0) {
        feedback('review-feedback', 'No hay cambios que guardar.');
        return;
    }
    setSaving(true);
    const progress = {confirm: 'Confirmando…', discard: 'Descartando…', save: 'Guardando…'};
    feedback('review-feedback', progress[action]);
    try {
        const receipt = await request(`${endpoint}/${activeReceipt.id}`, {
            method: 'PATCH', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(patch),
        });
        openReview(receipt);
        const labels = {confirm: 'Comprobante confirmado.', discard: 'Comprobante descartado.', save: 'Cambios guardados.'};
        feedback('review-feedback', labels[action]);
        refreshWorkspace();
    } catch (error) {
        feedback('review-feedback', error.message, true);
    } finally {
        setSaving(false);
    }
}

fileInput.addEventListener('change', () => selectFile(fileInput.files[0]));
cameraInput.addEventListener('change', () => {
    if (cameraInput.files[0]) selectFile(cameraInput.files[0]);
    cameraInput.value = '';
});
get('take-photo').addEventListener('click', () => cameraInput.click());
dropzone.addEventListener('dragover', (event) => {
    if (!event.dataTransfer.types.includes('Files')) return;
    event.preventDefault();
    if (!uploading) dropzone.classList.add('dragging');
});
dropzone.addEventListener('dragleave', (event) => {
    if (event.relatedTarget instanceof Node && dropzone.contains(event.relatedTarget)) return;
    dropzone.classList.remove('dragging');
});
dropzone.addEventListener('drop', (event) => {
    event.preventDefault();
    dropzone.classList.remove('dragging');
    if (!uploading) {
        fileInput.value = '';
        selectFile(event.dataTransfer.files[0]);
    }
});
get('upload-form').addEventListener('submit', async (event) => {
    event.preventDefault();
    if (!selected || uploading) return;
    uploading = true;
    dropzone.classList.remove('dragging');
    syncUpload();
    get('open-duplicate').hidden = true;
    feedback('upload-feedback', 'Extrayendo datos del comprobante…');
    const body = new FormData();
    body.set('file', selected);
    try {
        const receipt = await request(`${endpoint}/extract`, {method: 'POST', body});
        selected = null;
        fileInput.value = '';
        feedback('upload-feedback');
        openReview(receipt, fileInput);
        refreshWorkspace();
    } catch (error) {
        feedback('upload-feedback', error.message, true);
        duplicateId = error.duplicateId;
        get('open-duplicate').hidden = !duplicateId;
        if (duplicateId) loadSummary();
    } finally {
        uploading = false;
        syncUpload();
        loadMode();
    }
});

get('filters').addEventListener('click', (event) => {
    const button = event.target.closest('button[data-status]');
    if (!button || button.dataset.status === activeFilter) return;
    get('filters').querySelector('[aria-pressed="true"]').setAttribute('aria-pressed', 'false');
    button.setAttribute('aria-pressed', 'true');
    activeFilter = button.dataset.status;
    offset = 0;
    refreshWorkspace();
});
filterForm.addEventListener('input', (event) => {
    if (event.target.name !== 'q') return;
    clearTimeout(filterTimer);
    filterTimer = setTimeout(applyFilters, 220);
});
filterForm.addEventListener('change', (event) => { if (event.target.name !== 'q') applyFilters(); });
filterForm.addEventListener('submit', (event) => { event.preventDefault(); applyFilters(); });
filterForm.addEventListener('reset', (event) => {
    event.preventDefault();
    for (const field of filterForm.querySelectorAll('input, select')) field.value = '';
    activeFilter = '';
    get('filters').querySelector('[aria-pressed="true"]').setAttribute('aria-pressed', 'false');
    get('filters').querySelector('[data-status=""]').setAttribute('aria-pressed', 'true');
    filterForm.elements.q.focus();
    applyFilters();
});
get('prev-page').addEventListener('click', () => { offset = Math.max(0, offset - limit); loadPage(); });
get('next-page').addEventListener('click', () => { offset += limit; loadPage(); });
get('open-duplicate').addEventListener('click', (event) => showReceipt(duplicateId, event.currentTarget, 'upload-feedback'));
get('close-review').addEventListener('click', () => { if (!saving) dialog.close(); });
dialog.addEventListener('cancel', (event) => { if (saving) event.preventDefault(); });
dialog.addEventListener('close', () => {
    if (dialog.open) return;
    restorePanelFocus(reviewTrigger);
    reviewTrigger = null;
    activeReceipt = null;
    previewVersion += 1;
    pdf = null;
});
get('discard-button').addEventListener('click', () => updateReceipt('discard'));
editForm.addEventListener('submit', (event) => {
    event.preventDefault();
    updateReceipt(event.submitter?.value || 'save');
});
get('prev-preview').addEventListener('click', () => { if (pdf && pdf.page > 1) { pdf.page--; showPdfPage(); } });
get('next-preview').addEventListener('click', () => { if (pdf && pdf.page < pdf.count) { pdf.page++; showPdfPage(); } });
get('zoom-preview').addEventListener('click', () => { if (pdf) { pdf.zoom = !pdf.zoom; showPdfPage(); } });
get('open-integrations').addEventListener('click', () => connections.showModal());
get('close-integrations').addEventListener('click', () => connections.close());

for (const [value, label] of Object.entries(categories)) {
    get('category-filter').add(new Option(label, value));
    get('review-category').add(new Option(label, value));
    const row = document.createElement('li');
    row.className = 'category-row';
    row.dataset.category = value;
    const name = document.createElement('span');
    name.textContent = label;
    const amount = document.createElement('span');
    amount.className = 'category-value';
    const share = document.createElement('span');
    share.className = 'category-share';
    const track = document.createElement('span');
    track.className = 'category-track';
    track.setAttribute('aria-hidden', 'true');
    const fill = document.createElement('span');
    fill.className = 'category-fill';
    track.append(fill);
    row.append(name, amount, share, track);
    get('category-chart').append(row);
}

loadMode();
refreshWorkspace();
