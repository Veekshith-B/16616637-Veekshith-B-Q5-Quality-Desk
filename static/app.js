/* ==========================================================================
   Quality Desk — Unit-2 Inspection & Containment
   Vanilla JS SPA connected to the existing FastAPI backend.
   ========================================================================== */
(() => {
  'use strict';

  // ------------------------------------------------------------- constants
  const PARTS = {
    'PN-20417': {
      name: 'Hydraulic Valve Body',
      dimension: 'Bore Diameter',
      nominal: '25.000',
      tol: '± 0.015',
      pass: '24.985 – 25.015',
      rework: '24.960 – 24.984 (Re-bore)',
    },
    'PN-20533': {
      name: 'Drive Shaft Pinion',
      dimension: 'Outer Diameter',
      nominal: '42.000',
      tol: '± 0.020',
      pass: '41.980 – 42.020',
      rework: '42.021 – 42.080 (Re-grind)',
    },
    'PN-20901': {
      name: 'Flange Housing',
      dimension: 'Flatness',
      nominal: '0.000',
      tol: '0.000 – 0.030',
      pass: '0.000 – 0.030',
      rework: '0.031 – 0.060 (Lapping)',
    },
  };

  const STATUS_LABELS = {
    IN_PROCESS: 'In process',
    IN_REWORK: 'In rework',
    QUARANTINED: 'Quarantined',
    RELEASED: 'Released',
    SCRAPPED: 'Scrapped',
    CLOSED: 'Closed',
  };

  const ROLE_LABELS = {
    inspector: 'Quality Inspector',
    production_lead: 'Production Lead',
    quality_head: 'Quality Head',
  };

  const BUCKET_LABELS = {
    in_process: 'In process',
    good: 'Good',
    rework: 'Rework',
    scrap: 'Scrap',
  };

  const BUCKET_FIELDS = {
    in_process: 'in_process_qty',
    good: 'good_qty',
    rework: 'rework_qty',
    scrap: 'scrap_qty',
  };

  const DISPATCH_REASON_LABELS = {
    released: 'The lot is released and eligible for dispatch.',
    quarantined: 'Quarantined — hard-blocked until Quality Head containment sign-off.',
    not_released: 'The lot is not released yet (in process, rework, or otherwise not verified).',
    blocked: 'The lot is blocked from dispatch.',
    unknown_lot: 'Unknown lot — denied (fail closed).',
    unauthorized: 'Missing or invalid scanner API key — denied.',
    service_unavailable: 'Dispatch cache/service unavailable — denied (fail closed).',
    ambiguous_state: 'Ambiguous state — denied (fail closed).',
    network_error: 'Could not reach the server — denied (fail closed).',
    invalid_response: 'Invalid server response — denied (fail closed).',
  };

  const state = {
    user: null,
    view: 'dashboard',
    lots: [],
    lot: null,
    lotId: null,
    filters: { search: '', status: 'ALL' },
    verdict: null,
    outlierWarning: null,
    readingDraft: null,
    containmentDraft: null,
    dispatchDraft: { lot_id: '', api_key: '' },
    dispatchResult: null,
  };

  const dom = {};

  // --------------------------------------------------------------- helpers
  const ESC_MAP = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };

  function esc(value) {
    return String(value ?? '').replace(/[&<>"']/g, (ch) => ESC_MAP[ch]);
  }

  function $(selector, root = document) {
    return root.querySelector(selector);
  }

  function $$(selector, root = document) {
    return Array.from(root.querySelectorAll(selector));
  }

  function partInfo(partNo) {
    return (
      PARTS[partNo] || {
        name: partNo || 'Unknown part',
        dimension: 'Critical dimension',
        nominal: '—',
        tol: '—',
        pass: '—',
        rework: '—',
      }
    );
  }

  function fmtDate(iso) {
    if (!iso) return '—';
    const date = new Date(iso);
    if (Number.isNaN(date.getTime())) return String(iso);
    return date.toLocaleString(undefined, {
      day: '2-digit',
      month: 'short',
      hour: '2-digit',
      minute: '2-digit',
      second: '2-digit',
    });
  }

  function statusBadge(status) {
    const cls = `status-${String(status || '').toLowerCase()}`;
    return `<span class="badge ${cls}">${esc(STATUS_LABELS[status] || status)}</span>`;
  }

  function verdictBadge(classification) {
    const cls = `verdict-${String(classification || '').toLowerCase()}`;
    return `<span class="badge ${cls}">${esc(classification)}</span>`;
  }

  function dispatchBadge(lot) {
    if (lot.dispatchable) {
      return '<span class="badge dispatch-ok">Allowed</span>';
    }
    if (lot.status === 'QUARANTINED') {
      return '<span class="badge dispatch-hard">Blocked</span>';
    }
    return '<span class="badge dispatch-deny">Not released</span>';
  }

  function bucketStrip(lot) {
    return [
      ['IP', lot.in_process_qty],
      ['G', lot.good_qty],
      ['RW', lot.rework_qty],
      ['S', lot.scrap_qty],
    ]
      .map(
        ([key, value]) =>
          `<span class="qty-pill ${value === 0 ? 'is-zero' : ''}">${key} <strong>${esc(value)}</strong></span>`
      )
      .join('');
  }

  function loadingHtml(label) {
    return `<div class="card loading-card"><div class="spinner" aria-hidden="true"></div><p class="muted">${esc(label || 'Loading…')}</p></div>`;
  }

  function errorHtml(title, message) {
    return `<div class="card error-panel"><div class="error-title">${esc(title)}</div><p class="error-text">${esc(message)}</p><button type="button" class="btn btn-primary" id="retry-btn">Try again</button></div>`;
  }

  function bindRetry(fn) {
    const btn = $('#retry-btn', dom.content);
    if (btn) btn.addEventListener('click', fn);
  }

  function showNodeError(node, message) {
    if (!node) return;
    node.textContent = message || 'Something went wrong.';
    node.hidden = false;
  }

  function setBusy(btn, busy, busyText) {
    if (!btn) return;
    if (busy) {
      if (!btn.dataset.originalText) btn.dataset.originalText = btn.textContent;
      btn.disabled = true;
      btn.textContent = busyText || 'Working…';
    } else {
      btn.disabled = false;
      if (btn.dataset.originalText) {
        btn.textContent = btn.dataset.originalText;
        delete btn.dataset.originalText;
      }
    }
  }

  function toast(message, type = 'success') {
    if (!dom.toastRegion) return;
    const item = document.createElement('div');
    item.className = `toast toast-${type}`;
    item.textContent = message;
    dom.toastRegion.appendChild(item);
    while (dom.toastRegion.children.length > 3) {
      dom.toastRegion.firstElementChild.remove();
    }
    window.setTimeout(() => item.remove(), 4500);
  }

  function navigateLot(lotId) {
    const target = `#/lots/${encodeURIComponent(lotId)}`;
    if (location.hash === target) {
      handleRoute();
    } else {
      location.hash = target;
    }
  }

  // ------------------------------------------------------------------ API
  class ApiError extends Error {
    constructor(status, code, message, extra) {
      super(message || 'Request failed');
      this.name = 'ApiError';
      this.status = status;
      this.code = code || 'ERROR';
      this.extra = extra || {};
    }
  }

  async function api(path, options = {}) {
    const { method = 'GET', body, headers = {} } = options;
    const opts = {
      method,
      credentials: 'same-origin',
      headers: { ...headers },
    };
    if (body !== undefined) {
      opts.headers['Content-Type'] = 'application/json';
      opts.body = JSON.stringify(body);
    }
    let response;
    try {
      response = await fetch(path, opts);
    } catch (err) {
      throw new ApiError(0, 'NETWORK_ERROR', 'Cannot reach the server. Check that the backend is running.');
    }
    const text = await response.text();
    let data = null;
    if (text) {
      try {
        data = JSON.parse(text);
      } catch (err) {
        data = text;
      }
    }
    if (!response.ok) {
      if (
        response.status === 401 &&
        state.user &&
        !path.startsWith('/auth/') &&
        !path.startsWith('/dispatch/')
      ) {
        expireSession();
      }
      const detail = data && typeof data === 'object' ? data.detail : null;
      let code = 'ERROR';
      let message = `Request failed (HTTP ${response.status})`;
      let extra = {};
      if (detail && typeof detail === 'object' && !Array.isArray(detail)) {
        code = detail.code || 'ERROR';
        message = detail.message || message;
        extra = detail;
      } else if (Array.isArray(detail) && detail.length) {
        code = 'VALIDATION_ERROR';
        message = detail
          .map((item) => {
            const loc = Array.isArray(item.loc) ? item.loc.slice(1).join('.') : '';
            return loc ? `${loc}: ${item.msg}` : item.msg;
          })
          .join('; ');
      } else if (typeof detail === 'string') {
        message = detail;
      } else if (typeof data === 'string' && data && data.length < 200) {
        message = data;
      }
      throw new ApiError(response.status, code, message, extra);
    }
    return data;
  }

  // ------------------------------------------------------------- auth / shell
  function expireSession() {
    if (!state.user) return;
    state.user = null;
    state.lots = [];
    state.lot = null;
    state.lotId = null;
    history.replaceState(null, '', '#/');
    showLogin('Your session expired. Please sign in again.');
  }

  function showLogin(message = '') {
    state.user = null;
    state.lot = null;
    state.lots = [];
    state.lotId = null;
    state.dispatchResult = null;
    closeModal();
    dom.mainView.hidden = true;
    dom.authView.hidden = false;
    document.title = 'Sign in — Quality Desk';
    if (message) {
      showNodeError(dom.loginError, message);
    } else {
      dom.loginError.hidden = true;
    }
  }

  function showMain() {
    dom.authView.hidden = true;
    dom.mainView.hidden = false;
    document.title = 'Quality Desk — Unit-2 Inspection & Containment';
    applyUserChrome();
  }

  function applyUserChrome() {
    if (!state.user) return;
    const roleLabel = ROLE_LABELS[state.user.role] || state.user.role;
    dom.userName.textContent = state.user.user;
    dom.userRole.textContent = roleLabel;
    dom.userAvatar.textContent = (state.user.user || '?').slice(0, 1).toUpperCase();
    dom.userName.title = `${state.user.user} · ${roleLabel}`;
  }

  function updateNav() {
    dom.navDashboard.classList.toggle('active', state.view === 'dashboard');
    dom.navDispatch.classList.toggle('active', state.view === 'dispatch');
    if (state.view === 'lot') {
      dom.navDashboard.classList.add('active');
    }
  }

  async function handleLoginSubmit(event) {
    event.preventDefault();
    const user = dom.loginUser.value;
    const pin = dom.loginPin.value.trim();
    dom.loginError.hidden = true;
    if (!pin) {
      showNodeError(dom.loginError, 'Enter your PIN to continue.');
      dom.loginPin.focus();
      return;
    }
    const btn = dom.loginSubmit;
    setBusy(btn, true, 'Signing in…');
    try {
      const session = await api('/auth/login', { method: 'POST', body: { user, pin } });
      state.user = { user: session.user, role: session.role };
      dom.loginPin.value = '';
      showMain();
      if (!location.hash || location.hash === '#/' || location.hash === '#/login') {
        history.replaceState(null, '', '#/');
      }
      await handleRoute();
    } catch (err) {
      showNodeError(dom.loginError, err.message || 'Sign in failed.');
    } finally {
      setBusy(btn, false);
    }
  }

  async function handleLogout() {
    try {
      await api('/auth/logout', { method: 'POST' });
    } catch (err) {
      // Local logout still proceeds if the server is unreachable.
    }
    history.replaceState(null, '', '#/');
    showLogin();
  }

  async function handleRoute() {
    if (!state.user) return;
    const hash = location.hash || '#/';
    if (hash.startsWith('#/lots/')) {
      let lotId = hash.slice('#/lots/'.length);
      try {
        lotId = decodeURIComponent(lotId);
      } catch (err) {
        // Keep the raw value if it was not valid encoding.
      }
      if (!lotId) {
        location.hash = '#/';
        return;
      }
      state.view = 'lot';
      updateNav();
      await loadLot(lotId);
    } else if (hash === '#/dispatch' || hash.startsWith('#/dispatch?')) {
      state.view = 'dispatch';
      state.lotId = null;
      state.lot = null;
      updateNav();
      renderDispatch();
      window.scrollTo(0, 0);
    } else {
      state.view = 'dashboard';
      state.lotId = null;
      state.lot = null;
      state.verdict = null;
      state.outlierWarning = null;
      state.readingDraft = null;
      state.containmentDraft = null;
      updateNav();
      await loadDashboard();
    }
  }

  // ------------------------------------------------------------- dashboard
  async function loadDashboard() {
    document.title = 'Production lots — Quality Desk';
    dom.content.innerHTML = loadingHtml('Loading production lots…');
    try {
      const lots = await api('/lots');
      if (state.view !== 'dashboard' || !state.user) return;
      state.lots = Array.isArray(lots) ? lots : [];
      renderDashboard();
    } catch (err) {
      if (!state.user || state.view !== 'dashboard') return;
      dom.content.innerHTML = errorHtml('Could not load production lots', err.message);
      bindRetry(() => loadDashboard());
    }
  }

  function filteredLots() {
    const query = state.filters.search.trim().toLowerCase();
    const status = state.filters.status;
    return state.lots.filter((lot) => {
      const matchesStatus = status === 'ALL' || lot.status === status;
      if (!matchesStatus) return false;
      if (!query) return true;
      const part = partInfo(lot.part_no);
      return [lot.lot_id, lot.part_no, part.name, lot.machine, lot.parent_id || '']
        .join(' ')
        .toLowerCase()
        .includes(query);
    });
  }

  function lotRowHtml(lot) {
    const part = partInfo(lot.part_no);
    const subLabel = lot.parent_id ? `Child of ${esc(lot.parent_id)}` : 'Root lot';
    return `<tr class="lot-row" data-lot-id="${esc(lot.lot_id)}" tabindex="0">
      <td>
        <a class="lot-link" href="#/lots/${encodeURIComponent(lot.lot_id)}" tabindex="-1">${esc(lot.lot_id)}</a>
        <div class="child-meta">${subLabel}</div>
      </td>
      <td>
        <div class="part-name">${esc(part.name)}</div>
        <div class="part-code">${esc(lot.part_no)} · <span class="machine-tag">${esc(lot.machine)}</span></div>
      </td>
      <td class="num">${esc(lot.original_qty)}</td>
      <td><div class="qty-strip">${bucketStrip(lot)}</div></td>
      <td>${statusBadge(lot.status)}</td>
      <td>${dispatchBadge(lot)}</td>
      <td class="row-arrow" aria-hidden="true">›</td>
    </tr>`;
  }

  function lotRowsHtml(lots) {
    if (!lots.length) {
      const hasLots = state.lots.length > 0;
      return `<tr><td colspan="7" class="empty-row">${
        hasLots ? 'No lots match the current filters.' : 'No production lots yet. Create the first lot to begin.'
      }</td></tr>`;
    }
    return lots.map(lotRowHtml).join('');
  }

  function bindLotRows(root) {
    $$('tr.lot-row', root).forEach((row) => {
      row.addEventListener('click', () => navigateLot(row.dataset.lotId));
      row.addEventListener('keydown', (event) => {
        if (event.key === 'Enter' || event.key === ' ') {
          event.preventDefault();
          navigateLot(row.dataset.lotId);
        }
      });
    });
  }

  function updateLotRows() {
    const list = filteredLots();
    const tbody = $('#lots-tbody', dom.content);
    if (tbody) {
      tbody.innerHTML = lotRowsHtml(list);
      bindLotRows(tbody);
    }
    const count = $('#lot-count', dom.content);
    if (count) {
      const total = state.lots.length;
      count.textContent = `${list.length} of ${total} lot${total === 1 ? '' : 's'}`;
    }
  }

  function renderDashboard() {
    const lots = state.lots;
    const openCount = lots.filter((l) => l.status === 'IN_PROCESS' || l.status === 'IN_REWORK').length;
    const quarantinedCount = lots.filter((l) => l.status === 'QUARANTINED').length;
    const readyCount = lots.filter((l) => l.dispatchable).length;
    const statusOptions = [
      ['ALL', 'All statuses'],
      ['IN_PROCESS', 'In process'],
      ['IN_REWORK', 'In rework'],
      ['QUARANTINED', 'Quarantined'],
      ['RELEASED', 'Released'],
      ['SCRAPPED', 'Scrapped'],
      ['CLOSED', 'Closed'],
    ]
      .map(
        ([value, label]) =>
          `<option value="${value}" ${state.filters.status === value ? 'selected' : ''}>${label}</option>`
      )
      .join('');
    const list = filteredLots();

    dom.content.innerHTML = `
      <div class="page-head">
        <div>
          <p class="eyebrow">Unit-2 Quality Lab</p>
          <h1>Production lots</h1>
          <p class="page-sub">Scan a lot, record readings, split controlled quantities, and track containment from one desk.</p>
        </div>
        <button type="button" class="btn btn-primary" id="btn-new-lot">+ New lot</button>
      </div>
      <div class="stats-grid" aria-label="Lot summary">
        <div class="stat-card">
          <span class="stat-label">Total lots</span>
          <span class="stat-value">${lots.length}</span>
          <span class="stat-sub">All production and child lots</span>
        </div>
        <div class="stat-card stat-warn">
          <span class="stat-label">In process / rework</span>
          <span class="stat-value">${openCount}</span>
          <span class="stat-sub">Awaiting inspection or final release</span>
        </div>
        <div class="stat-card ${quarantinedCount ? 'stat-danger' : ''}">
          <span class="stat-label">Quarantined</span>
          <span class="stat-value">${quarantinedCount}</span>
          <span class="stat-sub">Hard-blocked from dispatch</span>
        </div>
        <div class="stat-card stat-ok">
          <span class="stat-label">Ready to dispatch</span>
          <span class="stat-value">${readyCount}</span>
          <span class="stat-sub">Released and unblocked lots</span>
        </div>
      </div>
      <section class="card table-card" aria-label="Production lots">
        <div class="table-toolbar">
          <input id="lot-search" class="input search-input" type="search" placeholder="Search lot, part, or machine…" value="${esc(state.filters.search)}" aria-label="Search lots">
          <select id="lot-status-filter" class="input filter-select" aria-label="Filter by status">${statusOptions}</select>
          <span class="toolbar-count" id="lot-count"></span>
        </div>
        <div class="table-wrap">
          <table class="data-table">
            <thead>
              <tr>
                <th>Lot</th>
                <th>Part / Machine</th>
                <th class="num">Original</th>
                <th>Disposition</th>
                <th>Status</th>
                <th>Dispatch</th>
                <th><span class="sr-only">Open</span></th>
              </tr>
            </thead>
            <tbody id="lots-tbody">${lotRowsHtml(list)}</tbody>
          </table>
        </div>
      </section>`;

    $('#btn-new-lot', dom.content).addEventListener('click', openNewLotModal);
    const search = $('#lot-search', dom.content);
    const filter = $('#lot-status-filter', dom.content);
    search.addEventListener('input', () => {
      state.filters.search = search.value;
      updateLotRows();
    });
    filter.addEventListener('change', () => {
      state.filters.status = filter.value;
      updateLotRows();
    });
    bindLotRows(dom.content);
    updateLotRows();
  }

  // --------------------------------------------------------- create lot modal
  function openModal(html) {
    dom.modalPanel.innerHTML = html;
    dom.modalBackdrop.hidden = false;
    document.body.classList.add('modal-open');
    $$('[data-close-modal]', dom.modalPanel).forEach((btn) => {
      btn.addEventListener('click', closeModal);
    });
  }

  function closeModal() {
    if (!dom.modalBackdrop) return;
    dom.modalBackdrop.hidden = true;
    dom.modalPanel.innerHTML = '';
    document.body.classList.remove('modal-open');
  }

  function openNewLotModal() {
    const options = Object.entries(PARTS)
      .map(([code, part]) => `<option value="${esc(code)}">${esc(code)} — ${esc(part.name)}</option>`)
      .join('');
    openModal(`
      <div class="modal-head">
        <div><h2>Create production lot</h2><p>Register a new root lot for inspection.</p></div>
        <button type="button" class="btn-icon" data-close-modal aria-label="Close">×</button>
      </div>
      <form id="new-lot-form" class="form-stack" novalidate>
        <div class="form-grid-2">
          <label class="field" for="new-lot-id"><span>Lot ID</span><input id="new-lot-id" class="input" required maxlength="64" pattern="[A-Za-z0-9][A-Za-z0-9_\\-]{1,63}" placeholder="LOT-903" autocomplete="off"></label>
          <label class="field" for="new-machine"><span>Machine</span><input id="new-machine" class="input" required maxlength="32" placeholder="M05" autocomplete="off"></label>
        </div>
        <label class="field" for="new-part"><span>Part number</span><select id="new-part" class="input">${options}</select></label>
        <div class="spec-hint" id="new-part-hint"></div>
        <label class="field" for="new-qty"><span>Lot quantity</span><input id="new-qty" class="input" type="number" required min="1" step="1" placeholder="100"></label>
        <div class="form-error" id="new-lot-error" hidden></div>
        <div class="modal-actions">
          <button type="button" class="btn btn-ghost" data-close-modal>Cancel</button>
          <button type="submit" class="btn btn-primary" id="new-lot-submit">Create lot</button>
        </div>
      </form>`);

    const partSelect = $('#new-part', dom.modalPanel);
    const hint = $('#new-part-hint', dom.modalPanel);
    const updateHint = () => {
      const part = PARTS[partSelect.value];
      if (!part || !hint) return;
      hint.innerHTML = `<strong>${esc(part.dimension)} · ${esc(part.nominal)} mm (${esc(part.tol)})</strong><div class="spec-row"><span>PASS ${esc(part.pass)} mm</span><span>REWORK ${esc(part.rework)} mm</span></div>`;
    };
    partSelect.addEventListener('change', updateHint);
    updateHint();

    const form = $('#new-lot-form', dom.modalPanel);
    form.addEventListener('submit', async (event) => {
      event.preventDefault();
      const errorBox = $('#new-lot-error', dom.modalPanel);
      errorBox.hidden = true;
      const lotId = $('#new-lot-id', dom.modalPanel).value.trim();
      const machine = $('#new-machine', dom.modalPanel).value.trim();
      const partNo = partSelect.value;
      const qty = Number($('#new-qty', dom.modalPanel).value);
      if (!/^[A-Za-z0-9][A-Za-z0-9_-]{1,63}$/.test(lotId)) {
        showNodeError(errorBox, 'Lot ID must be 2–64 characters using letters, digits, underscore or hyphen.');
        return;
      }
      if (!machine) {
        showNodeError(errorBox, 'Machine is required.');
        return;
      }
      if (!Number.isInteger(qty) || qty <= 0) {
        showNodeError(errorBox, 'Quantity must be a positive whole number.');
        return;
      }
      const btn = $('#new-lot-submit', dom.modalPanel);
      setBusy(btn, true, 'Creating…');
      try {
        const lot = await api('/lots', {
          method: 'POST',
          body: { lot_id: lotId, part_no: partNo, machine, qty },
        });
        closeModal();
        toast(`Lot ${lot.lot_id} created.`, 'success');
        navigateLot(lot.lot_id);
      } catch (err) {
        if (!state.user) return;
        showNodeError(errorBox, err.message);
        setBusy(btn, false);
      }
    });
    window.setTimeout(() => {
      const input = $('#new-lot-id', dom.modalPanel);
      if (input) input.focus();
    }, 0);
  }

  // ------------------------------------------------------------- lot detail
  async function loadLot(lotId) {
    const changed = state.lotId !== lotId;
    state.lotId = lotId;
    if (changed) {
      state.verdict = null;
      state.outlierWarning = null;
      state.readingDraft = null;
      state.containmentDraft = null;
    }
    document.title = `${lotId} — Quality Desk`;
    dom.content.innerHTML = loadingHtml(`Loading ${lotId}…`);
    try {
      const lot = await api(`/lots/${encodeURIComponent(lotId)}`);
      if (state.lotId !== lotId || state.view !== 'lot' || !state.user) return;
      state.lot = lot;
      if (state.containmentDraft && state.containmentDraft.lot_id === lotId && lot.status !== 'QUARANTINED') {
        state.containmentDraft = null;
      }
      renderLot();
    } catch (err) {
      if (!state.user || state.lotId !== lotId || state.view !== 'lot') return;
      state.lot = null;
      if (err.status === 404) {
        dom.content.innerHTML = `<a class="back-link" href="#/">← All production lots</a>
          <div class="card empty-block">
            <div class="empty-title">Lot not found</div>
            <p class="empty-text">${esc(lotId)} does not exist in this desk.</p>
            <a class="btn btn-primary" href="#/">Back to production lots</a>
          </div>`;
      } else {
        dom.content.innerHTML = errorHtml('Could not load lot', err.message);
        bindRetry(() => loadLot(lotId));
      }
    }
  }

  function renderVerdict(lot) {
    const v = state.verdict;
    if (!v || v.lot_id !== lot.lot_id) return '';
    const cls = `verdict-${v.classification.toLowerCase()}`;
    const quarantine = v.quarantine_triggered
      ? `<div><strong>Quarantine triggered</strong> — ${esc((v.quarantined_lots || []).join(', '))}</div>`
      : '';
    return `<div class="verdict-panel ${cls}">
      <div>
        <span class="verdict-label">Latest result · ${esc(v.reading.insp_id)}</span>
        <div class="verdict-big">${esc(v.classification)}</div>
      </div>
      <div class="verdict-meta">
        <div><strong>${esc(v.reading.measured_mm)} mm</strong> · sample ${esc(v.reading.sample_no)}</div>
        <div>SCRAP streak: <strong>${esc(v.streak)}</strong>${v.outlier ? ' · outlier confirmed' : ''}</div>
        ${quarantine}
      </div>
    </div>`;
  }

  function readingCard(lot, part, canInspect) {
    const draft =
      state.readingDraft && state.readingDraft.lot_id === lot.lot_id
        ? state.readingDraft
        : { value: '', sample: '' };
    const outlier =
      state.outlierWarning && state.outlierWarning.lot_id === lot.lot_id ? state.outlierWarning : null;
    const outlierBox = outlier
      ? `<div class="outlier-box" id="outlier-box">
          <span class="outlier-title">Possible typo — confirmation required</span>
          ${esc(outlier.message)} Expected classification: <strong>${esc(outlier.classification)}</strong>.
          <div class="outlier-actions">
            <button type="button" class="btn btn-danger btn-sm" id="confirm-outlier-btn">Confirm ${esc(outlier.classification)} &amp; record</button>
            <button type="button" class="btn btn-ghost btn-sm" id="edit-outlier-btn">Edit value</button>
          </div>
        </div>`
      : '';
    return `<section class="card action-card" id="reading-card">
      <div class="card-head">
        <h2>Record reading</h2>
        <span class="badge badge-muted badge-plain">${esc(part.dimension)}</span>
      </div>
      ${renderVerdict(lot)}
      <form id="reading-form" class="form-stack" novalidate>
        <div class="reading-row">
          <label class="field grow" for="reading-value"><span>Measured value (mm)</span><input id="reading-value" class="input input-lg" type="text" inputmode="decimal" autocomplete="off" placeholder="e.g. 25.004" value="${esc(draft.value)}" required></label>
          <label class="field w-90" for="reading-sample"><span>Sample #</span><input id="reading-sample" class="input input-lg" type="number" min="1" step="1" placeholder="Auto" value="${esc(draft.sample)}"></label>
        </div>
        <div class="form-error" id="reading-error" hidden></div>
        ${outlierBox}
        <button type="submit" class="btn btn-primary btn-block" id="reading-submit">Classify &amp; record</button>
      </form>
      <p class="fine-print">Spec: PASS ${esc(part.pass)} mm · REWORK ${esc(part.rework)} mm. Two consecutive SCRAP readings quarantine open lots in the lineage.</p>
    </section>`;
  }

  function finalCard(lot, canInspect) {
    return `<section class="card action-card" id="final-card">
      <div class="card-head"><h2>Final inspection</h2></div>
      <p class="card-desc">PASS releases the remaining good quantity. FAIL quarantines open lots in this lineage${lot.rework_cycle >= 2 ? '; cycle-2 rework is force-scrapped' : ''}.</p>
      <form id="final-form" class="form-stack" novalidate>
        <label class="field" for="final-note"><span>Note (optional)</span><input id="final-note" class="input" placeholder="e.g. 100% visual &amp; dimensional check"></label>
        <div class="form-error" id="final-error" hidden></div>
        <div class="btn-row">
          <button type="button" class="btn btn-success" data-final-result="PASS">Record PASS &amp; release</button>
          <button type="button" class="btn btn-danger-outline" data-final-result="FAIL">Record FAIL</button>
        </div>
      </form>
    </section>`;
  }

  function splitCard(lot) {
    const canRework = lot.rework_cycle + 1 <= 2;
    const options = ['in_process', 'good', 'rework', 'scrap']
      .map((bucket) => {
        const field = BUCKET_FIELDS[bucket];
        return `<option value="${bucket}">${BUCKET_LABELS[bucket]} (${esc(lot[field])} available)</option>`;
      })
      .join('');
    return `<section class="card action-card" id="split-card">
      <div class="card-head">
        <h2>Split lot</h2>
        <span class="badge badge-muted badge-plain">Conserves total</span>
      </div>
      <p class="card-desc">Move parts into child lots. Total parts in the lineage never change.</p>
      <form id="split-form" class="form-stack" novalidate>
        <label class="field" for="split-source"><span>Source bucket</span><select id="split-source" class="input">${options}</select></label>
        <div class="form-grid-3">
          <label class="field" for="split-good"><span>Good qty</span><input id="split-good" class="input" type="number" min="0" step="1" value="0"></label>
          <label class="field" for="split-rework"><span>Rework qty</span><input id="split-rework" class="input" type="number" min="0" step="1" value="0" ${canRework ? '' : 'disabled'}></label>
          <label class="field" for="split-scrap"><span>Scrap qty</span><input id="split-scrap" class="input" type="number" min="0" step="1" value="0"></label>
        </div>
        ${canRework ? '' : `<p class="inline-note warn">Rework cap reached (${lot.rework_cycle}/2 cycles). Rework quantity is disabled; scrap the parts instead.</p>`}
        <div id="split-summary" class="split-summary"></div>
        <div class="form-error" id="split-error" hidden></div>
        <button type="submit" class="btn btn-primary btn-block" id="split-submit">Create child lot(s)</button>
      </form>
    </section>`;
  }

  function containmentCard(lot, canContain) {
    if (lot.status !== 'QUARANTINED') return '';
    if (!canContain) {
      return `<section class="card action-card" id="containment-card">
        <div class="card-head"><h2>Containment sign-off</h2></div>
        <p class="inline-note">Only the Quality Head (Vikram) can sign off a 100% containment sort for a quarantined lot.</p>
      </section>`;
    }
    const held = lot.held_qty;
    const draft =
      state.containmentDraft && state.containmentDraft.lot_id === lot.lot_id
        ? state.containmentDraft
        : { lot_id: lot.lot_id, good_qty: held, rework_qty: 0, scrap_qty: 0, note: '' };
    const canRework = lot.rework_cycle + 1 <= 2;
    return `<section class="card action-card" id="containment-card">
      <div class="card-head">
        <h2>Containment sign-off</h2>
        <span class="badge badge-muted badge-plain">Quality Head</span>
      </div>
      <p class="card-desc">100% sort required. Allocate all <strong>${esc(held)}</strong> held parts. Good quantity is released; rework and scrap become child lots.</p>
      <form id="containment-form" class="form-stack" novalidate>
        <div class="form-grid-3">
          <label class="field" for="contain-good"><span>Good qty</span><input id="contain-good" class="input" type="number" min="0" step="1" value="${esc(draft.good_qty)}"></label>
          <label class="field" for="contain-rework"><span>Rework qty</span><input id="contain-rework" class="input" type="number" min="0" step="1" value="${esc(canRework ? draft.rework_qty : 0)}" ${canRework ? '' : 'disabled'}></label>
          <label class="field" for="contain-scrap"><span>Scrap qty</span><input id="contain-scrap" class="input" type="number" min="0" step="1" value="${esc(draft.scrap_qty)}"></label>
        </div>
        ${canRework ? '' : `<p class="inline-note warn">Rework cap reached (${lot.rework_cycle}/2 cycles). Rework quantity is disabled.</p>`}
        <div id="containment-summary" class="alloc-summary"></div>
        <label class="field" for="contain-note"><span>Sign-off note</span><textarea id="contain-note" class="input" placeholder="e.g. 100% sorted; good released, rework sent for re-bore, remainder scrapped" required>${esc(draft.note)}</textarea></label>
        <div class="form-error" id="containment-error" hidden></div>
        <button type="submit" class="btn btn-primary btn-block" id="containment-submit">Sign off &amp; release good qty</button>
      </form>
    </section>`;
  }

  function readingsCard(lot, isOpen, canInspect) {
    const readings = lot.readings || [];
    let latestActiveSeq = 0;
    readings.forEach((r) => {
      if (!r.voided && Number(r.seq) > latestActiveSeq) latestActiveSeq = Number(r.seq);
    });
    const rows = readings.length
      ? readings
          .map((r) => {
            const canVoid =
              isOpen &&
              canInspect &&
              !r.voided &&
              Number(r.seq) === latestActiveSeq &&
              (state.user.role === 'quality_head' || r.inspector === state.user.user);
            const voidInfo = r.voided
              ? `<span class="void-reason"><strong>Voided</strong> by ${esc(r.voided_by || '—')} · ${esc(r.void_reason || '')}</span>`
              : '';
            const action = r.voided
              ? '<span class="badge badge-muted badge-plain">Voided</span>'
              : canVoid
                ? `<button type="button" class="btn btn-ghost btn-sm" data-void-insp="${esc(r.insp_id)}">Void…</button>`
                : '<span class="muted">—</span>';
            return `<tr class="${r.voided ? 'reading-voided' : ''}">
              <td class="num">${esc(r.sample_no)}</td>
              <td><span class="reading-value">${esc(r.measured_mm)} mm</span>${voidInfo}</td>
              <td>${verdictBadge(r.classification)}${r.outlier ? ' <span class="badge badge-outline badge-plain">Outlier</span>' : ''}</td>
              <td>${esc(r.inspector)}</td>
              <td class="time-cell">${esc(fmtDate(r.ts))}</td>
              <td>${action}</td>
            </tr>`;
          })
          .join('')
      : '<tr><td colspan="6" class="empty-row">No readings recorded yet.</td></tr>';
    const hint = isOpen
      ? 'Only the latest active reading can be voided, within 10 minutes and with a reason.'
      : 'Readings are locked once the lot leaves inspection.';
    return `<section class="card section-card" id="readings-card">
      <div class="card-head">
        <h2>Readings (${readings.length})</h2>
        <span class="muted">${esc(hint)}</span>
      </div>
      <div class="table-wrap compact">
        <table class="data-table">
          <thead>
            <tr><th class="num">Sample</th><th>Measured</th><th>Result</th><th>Inspector</th><th>Recorded</th><th>Action</th></tr>
          </thead>
          <tbody>${rows}</tbody>
        </table>
      </div>
    </section>`;
  }

  function lineageTreeHtml(nodes, currentId) {
    if (!Array.isArray(nodes) || !nodes.length) {
      return '<p class="inline-note">No lineage data.</p>';
    }
    const byId = new Map();
    nodes.forEach((node) => byId.set(node.lot_id, { ...node, children: [] }));
    const roots = [];
    byId.forEach((node) => {
      const parent = node.parent_id ? byId.get(node.parent_id) : null;
      if (parent) parent.children.push(node);
      else roots.push(node);
    });
    const renderList = (list) =>
      `<ul class="lineage-tree">${list
        .map(
          (node) => `<li>
            <a class="lineage-item ${node.lot_id === currentId ? 'current' : ''}" href="#/lots/${encodeURIComponent(node.lot_id)}">
              <span class="lineage-info"><span class="lineage-id">${esc(node.lot_id)}</span>${statusBadge(node.status)}</span>
              <span class="lineage-qty">qty ${esc(node.original_qty)} · cycle ${esc(node.rework_cycle)}</span>
            </a>
            ${node.children.length ? renderList(node.children) : ''}
          </li>`
        )
        .join('')}</ul>`;
    return renderList(roots);
  }

  function childCardHtml(child) {
    return `<a class="child-card" href="#/lots/${encodeURIComponent(child.lot_id)}">
      <div class="child-card-top">
        <span class="child-id">${esc(child.lot_id)}</span>
        ${statusBadge(child.status)}
      </div>
      <div class="child-meta">Qty ${esc(child.original_qty)} · cycle ${esc(child.rework_cycle)}</div>
      <div class="qty-strip">${bucketStrip(child)}</div>
      <span class="child-arrow">Open lot →</span>
    </a>`;
  }

  function childrenLineageCard(lot) {
    const children = lot.children || [];
    const lineage = lot.lineage || [];
    return `<section class="card section-card" id="lineage-card">
      <div class="card-head">
        <h2>Child lots</h2>
        <span class="muted">${children.length} direct child${children.length === 1 ? '' : 'ren'}</span>
      </div>
      ${
        children.length
          ? `<div class="children-grid">${children.map(childCardHtml).join('')}</div>`
          : '<p class="inline-note">No child lots yet. Use Split lot to separate good, rework, or scrap quantities.</p>'
      }
      <div class="lineage-block">
        <div class="card-head">
          <h2>Lot lineage</h2>
          <span class="muted">${lineage.length} lot${lineage.length === 1 ? '' : 's'} in root ${esc(lot.root_id)}</span>
        </div>
        ${lineageTreeHtml(lineage, lot.lot_id)}
      </div>
    </section>`;
  }

  function renderLot() {
    const lot = state.lot;
    if (!lot) return;
    const part = partInfo(lot.part_no);
    const isOpen = lot.status === 'IN_PROCESS' || lot.status === 'IN_REWORK';
    const canInspect = state.user.role === 'inspector' || state.user.role === 'quality_head';
    const canSplit = ['inspector', 'production_lead', 'quality_head'].includes(state.user.role);
    const canContain = state.user.role === 'quality_head';
    const children = lot.children || [];
    const totalChildren = children.reduce((sum, child) => sum + Number(child.original_qty), 0);
    const accounted =
      lot.in_process_qty + lot.good_qty + lot.rework_qty + lot.scrap_qty + totalChildren;
    const conservationOk = accounted === lot.original_qty;
    const parentText = lot.parent_id ? `Child of ${lot.parent_id}` : 'Root lot';

    const quarantineBanner =
      lot.status === 'QUARANTINED'
        ? `<div class="banner banner-danger">
            <span class="banner-icon" aria-hidden="true">⚠</span>
            <div>
              <strong>Lot quarantined — hard-blocked from dispatch</strong>
              ${esc(lot.quarantine_reason || 'Quarantine active')}. Trigger lot: ${esc(lot.quarantine_source || '—')} · ${esc(fmtDate(lot.quarantined_at))}. ${
                canContain
                  ? 'Complete a 100% containment sort below to release good quantity.'
                  : 'Only the Quality Head can sign off containment.'
              }
            </div>
          </div>`
        : '';

    const dispatchBadgeHtml = lot.dispatchable
      ? '<span class="badge dispatch-ok">Dispatch allowed</span>'
      : lot.status === 'QUARANTINED'
        ? '<span class="badge dispatch-hard">Dispatch blocked</span>'
        : '<span class="badge dispatch-deny">Dispatch denied</span>';

    const actionCards = [
      isOpen && canInspect ? readingCard(lot, part, canInspect) : '',
      containmentCard(lot, canContain),
      isOpen && canInspect ? finalCard(lot, canInspect) : '',
      isOpen && canSplit ? splitCard(lot) : '',
      !isOpen && lot.status !== 'QUARANTINED'
        ? `<section class="card action-card"><div class="card-head"><h2>Lot actions</h2></div><p class="inline-note">This lot is ${esc(STATUS_LABELS[lot.status] || lot.status)}. No further inspection, split, or containment actions are available.</p></section>`
        : '',
    ].join('');

    dom.content.innerHTML = `
      <a class="back-link" href="#/">← All production lots</a>
      <div class="lot-header">
        <div>
          <div class="lot-title-row">
            <h1 class="lot-title">${esc(lot.lot_id)}</h1>
            ${statusBadge(lot.status)}
          </div>
          <div class="lot-meta">
            <strong>${esc(part.name)}</strong>
            <span class="meta-dot">•</span><span class="mono">${esc(lot.part_no)}</span>
            <span class="meta-dot">•</span><span>Machine <strong>${esc(lot.machine)}</strong></span>
            <span class="meta-dot">•</span><span>${esc(parentText)}</span>
            <span class="meta-dot">•</span><span>Rework cycle <strong>${esc(lot.rework_cycle)}</strong>/2</span>
            <span class="meta-dot">•</span><span>Version ${esc(lot.version)}</span>
          </div>
        </div>
        <div class="header-badges">${dispatchBadgeHtml}</div>
      </div>
      ${quarantineBanner}
      <section class="card qty-card" aria-label="Quantity summary">
        <div class="qty-grid">
          <div class="qty-cell"><span class="qty-label">Original qty</span><span class="qty-value">${esc(lot.original_qty)}</span></div>
          <div class="qty-cell qty-process"><span class="qty-label">In process</span><span class="qty-value">${esc(lot.in_process_qty)}</span></div>
          <div class="qty-cell qty-good"><span class="qty-label">Good</span><span class="qty-value">${esc(lot.good_qty)}</span></div>
          <div class="qty-cell qty-rework"><span class="qty-label">Rework</span><span class="qty-value">${esc(lot.rework_qty)}</span></div>
          <div class="qty-cell qty-scrap"><span class="qty-label">Scrap</span><span class="qty-value">${esc(lot.scrap_qty)}</span></div>
        </div>
        <div class="conservation-note ${conservationOk ? 'ok' : ''}">
          <strong>Conservation:</strong>
          <span>${esc(lot.original_qty)} original = ${esc(lot.in_process_qty)} in process + ${esc(lot.good_qty)} good + ${esc(lot.rework_qty)} rework + ${esc(lot.scrap_qty)} scrap + ${esc(totalChildren)} in child lots ${conservationOk ? '✓' : '(mismatch)'}</span>
        </div>
      </section>
      <div class="detail-grid">
        <div class="action-stack">${actionCards}</div>
        <div class="detail-main">
          ${readingsCard(lot, isOpen, canInspect)}
          ${childrenLineageCard(lot)}
        </div>
      </div>`;

    bindLotEvents(lot);
  }

  // ------------------------------------------------------- lot action events
  function bindLotEvents(lot) {
    const isOpen = lot.status === 'IN_PROCESS' || lot.status === 'IN_REWORK';

    const readingForm = $('#reading-form', dom.content);
    if (readingForm) {
      readingForm.addEventListener('submit', (event) => {
        event.preventDefault();
        submitReading(false);
      });
      const confirmBtn = $('#confirm-outlier-btn', dom.content);
      if (confirmBtn) confirmBtn.addEventListener('click', () => submitReading(true));
      const editBtn = $('#edit-outlier-btn', dom.content);
      if (editBtn) {
        editBtn.addEventListener('click', () => {
          const keep = state.readingDraft || { value: '', sample: '' };
          state.outlierWarning = null;
          state.readingDraft = { lot_id: lot.lot_id, value: keep.value, sample: keep.sample };
          renderLot();
          window.setTimeout(() => {
            const input = $('#reading-value', dom.content);
            if (input) input.focus();
          }, 0);
        });
      }
    }

    $$('button[data-final-result]', dom.content).forEach((btn) => {
      btn.addEventListener('click', () => submitFinal(btn.dataset.finalResult, btn));
    });

    const splitForm = $('#split-form', dom.content);
    if (splitForm) {
      ['split-source', 'split-good', 'split-rework', 'split-scrap'].forEach((id) => {
        const input = $(`#${id}`, dom.content);
        if (input) input.addEventListener('input', updateSplitSummary);
      });
      const source = $('#split-source', dom.content);
      if (source) source.addEventListener('change', updateSplitSummary);
      updateSplitSummary();
      splitForm.addEventListener('submit', (event) => {
        event.preventDefault();
        submitSplit();
      });
    }

    const containmentForm = $('#containment-form', dom.content);
    if (containmentForm) {
      ['contain-good', 'contain-rework', 'contain-scrap', 'contain-note'].forEach((id) => {
        const input = $(`#${id}`, dom.content);
        if (input) input.addEventListener('input', () => {
          syncContainmentDraft(lot);
          updateContainmentSummary();
        });
      });
      updateContainmentSummary();
      containmentForm.addEventListener('submit', (event) => {
        event.preventDefault();
        submitContainment(lot);
      });
    }

    $$('[data-void-insp]', dom.content).forEach((btn) => {
      btn.addEventListener('click', () => {
        const inspId = btn.dataset.voidInsp;
        const reading = (lot.readings || []).find((r) => r.insp_id === inspId);
        if (reading) openVoidModal(lot, reading);
      });
    });

    if (!isOpen) return;
  }

  async function submitReading(forceConfirm) {
    const lot = state.lot;
    if (!lot) return;
    const valueInput = $('#reading-value', dom.content);
    const sampleInput = $('#reading-sample', dom.content);
    const errorBox = $('#reading-error', dom.content);
    const btn = $('#reading-submit', dom.content);
    if (!valueInput || !errorBox) return;
    const value = valueInput.value.trim();
    const sampleText = sampleInput ? sampleInput.value.trim() : '';
    errorBox.hidden = true;
    if (!value) {
      showNodeError(errorBox, 'Enter a measured value in millimetres.');
      valueInput.focus();
      return;
    }
    const outlier =
      state.outlierWarning && state.outlierWarning.lot_id === lot.lot_id ? state.outlierWarning : null;
    let confirmOutlier = Boolean(forceConfirm);
    if (outlier && !forceConfirm && outlier.measured_mm !== value) {
      state.outlierWarning = null;
      confirmOutlier = false;
    }
    const body = { measured_mm: value, confirm_outlier: confirmOutlier };
    if (sampleText) {
      const sampleNo = Number(sampleText);
      if (!Number.isInteger(sampleNo) || sampleNo < 1) {
        showNodeError(errorBox, 'Sample # must be a positive whole number.');
        if (sampleInput) sampleInput.focus();
        return;
      }
      body.sample_no = sampleNo;
    }
    state.readingDraft = { lot_id: lot.lot_id, value, sample: sampleText };
    setBusy(btn, true, 'Recording…');
    try {
      const result = await api(`/lots/${encodeURIComponent(lot.lot_id)}/readings`, {
        method: 'POST',
        body,
      });
      state.verdict = { lot_id: lot.lot_id, ...result };
      state.outlierWarning = null;
      state.readingDraft = null;
      const toastType = result.classification === 'PASS' ? 'success' : 'warn';
      const extra = result.quarantine_triggered ? ' — quarantine triggered' : '';
      toast(`${result.classification} recorded for ${lot.lot_id}${extra}.`, toastType);
      await loadLot(lot.lot_id);
    } catch (err) {
      if (!state.user) return;
      if (err.code === 'OUTLIER_CONFIRMATION_REQUIRED') {
        state.outlierWarning = {
          lot_id: lot.lot_id,
          measured_mm: err.extra.measured_mm || value,
          classification: err.extra.classification || 'SCRAP',
          message: err.message,
        };
        renderLot();
        toast('Outlier value needs confirmation.', 'warn');
        return;
      }
      if (err.code === 'LOT_QUARANTINED' || err.code === 'LOT_NOT_INSPECTABLE') {
        toast(err.message, 'error');
        await loadLot(lot.lot_id);
        return;
      }
      showNodeError(errorBox, err.message);
      setBusy(btn, false);
    }
  }

  async function submitFinal(result, btn) {
    const lot = state.lot;
    if (!lot) return;
    const noteInput = $('#final-note', dom.content);
    const errorBox = $('#final-error', dom.content);
    const note = noteInput ? noteInput.value.trim() : '';
    errorBox.hidden = true;
    if (result === 'FAIL') {
      const message =
        lot.rework_cycle >= 2
          ? 'Record FAILED final inspection? The rework cap is reached, so this lot will be forced to SCRAP.'
          : 'Record FAILED final inspection? Open lots in this lineage will be quarantined.';
      if (!window.confirm(message)) return;
    }
    setBusy(btn, true, 'Saving…');
    try {
      const out = await api(`/lots/${encodeURIComponent(lot.lot_id)}/final-inspection`, {
        method: 'POST',
        body: { result, note },
      });
      let message;
      if (out.forced_scrap) {
        message = `${lot.lot_id} failed after 2 rework cycles — forced to SCRAP.`;
      } else if (out.quarantine_triggered) {
        message = `Final inspection failed — quarantined: ${(out.quarantined_lots || []).join(', ')}.`;
      } else {
        message = `${lot.lot_id} released for dispatch.`;
      }
      toast(message, result === 'PASS' ? 'success' : 'warn');
      await loadLot(lot.lot_id);
    } catch (err) {
      if (!state.user) return;
      showNodeError(errorBox, err.message);
      setBusy(btn, false);
    }
  }

  function readSplitForm() {
    const source = $('#split-source', dom.content) ? $('#split-source', dom.content).value : 'in_process';
    const goodInput = $('#split-good', dom.content);
    const reworkInput = $('#split-rework', dom.content);
    const scrapInput = $('#split-scrap', dom.content);
    const good = goodInput ? Number(goodInput.value || 0) : 0;
    const rework = reworkInput && !reworkInput.disabled ? Number(reworkInput.value || 0) : 0;
    const scrap = scrapInput ? Number(scrapInput.value || 0) : 0;
    return { source, good, rework, scrap, total: good + rework + scrap };
  }

  function updateSplitSummary() {
    const lot = state.lot;
    if (!lot) return;
    const summary = $('#split-summary', dom.content);
    const submit = $('#split-submit', dom.content);
    if (!summary) return;
    const values = readSplitForm();
    const field = BUCKET_FIELDS[values.source];
    const available = Number(lot[field] || 0);
    const valuesOk = [values.good, values.rework, values.scrap].every(
      (n) => Number.isInteger(n) && n >= 0
    );
    const invalid = !valuesOk || values.total <= 0 || values.total > available;
    let cls = '';
    let text;
    if (values.total <= 0) {
      text = `Available in ${esc(BUCKET_LABELS[values.source])}: <strong>${esc(available)}</strong> · Enter at least one quantity.`;
    } else if (!valuesOk) {
      text = 'Quantities must be non-negative whole numbers.';
    } else if (values.total > available) {
      text = `Available in ${esc(BUCKET_LABELS[values.source])}: <strong>${esc(available)}</strong> · Moving <strong>${esc(values.total)}</strong> — exceeds available.`;
    } else {
      cls = 'valid';
      text = `Available: <strong>${esc(available)}</strong> · Moving: <strong>${esc(values.total)}</strong> · Remaining: <strong>${esc(available - values.total)}</strong>`;
    }
    if (invalid && values.total > 0) cls = 'invalid';
    summary.className = `split-summary ${cls}`.trim();
    summary.innerHTML = text;
    if (submit) submit.disabled = invalid;
  }

  async function submitSplit() {
    const lot = state.lot;
    if (!lot) return;
    const values = readSplitForm();
    const errorBox = $('#split-error', dom.content);
    const summary = $('#split-summary', dom.content);
    errorBox.hidden = true;
    const field = BUCKET_FIELDS[values.source];
    const available = Number(lot[field] || 0);
    const valuesOk = [values.good, values.rework, values.scrap].every(
      (n) => Number.isInteger(n) && n >= 0
    );
    if (!valuesOk || values.total <= 0) {
      showNodeError(errorBox, 'Enter at least one positive whole-number quantity.');
      return;
    }
    if (values.total > available) {
      showNodeError(errorBox, `Only ${available} parts are available in the selected bucket.`);
      return;
    }
    const btn = $('#split-submit', dom.content);
    setBusy(btn, true, 'Splitting…');
    try {
      const out = await api(`/lots/${encodeURIComponent(lot.lot_id)}/split`, {
        method: 'POST',
        body: {
          source_bucket: values.source,
          good_qty: values.good,
          rework_qty: values.rework,
          scrap_qty: values.scrap,
          expected_version: lot.version,
        },
      });
      const childIds = (out.children || []).map((c) => c.lot_id).join(', ');
      toast(`Created child lot${out.children.length === 1 ? '' : 's'}: ${childIds}.`, 'success');
      await loadLot(lot.lot_id);
    } catch (err) {
      if (!state.user) return;
      showNodeError(errorBox, err.message);
      if (summary) summary.classList.add('invalid');
      setBusy(btn, false);
      if (err.code === 'STALE_VERSION') {
        toast('Lot changed on the server. Refreshing…', 'warn');
        await loadLot(lot.lot_id);
      }
    }
  }

  function syncContainmentDraft(lot) {
    const goodInput = $('#contain-good', dom.content);
    const reworkInput = $('#contain-rework', dom.content);
    const scrapInput = $('#contain-scrap', dom.content);
    const noteInput = $('#contain-note', dom.content);
    state.containmentDraft = {
      lot_id: lot.lot_id,
      good_qty: goodInput ? goodInput.value : 0,
      rework_qty: reworkInput && !reworkInput.disabled ? reworkInput.value : 0,
      scrap_qty: scrapInput ? scrapInput.value : 0,
      note: noteInput ? noteInput.value : '',
    };
  }

  function readContainmentForm(lot) {
    const goodInput = $('#contain-good', dom.content);
    const reworkInput = $('#contain-rework', dom.content);
    const scrapInput = $('#contain-scrap', dom.content);
    const good = goodInput ? Number(goodInput.value || 0) : 0;
    const rework = reworkInput && !reworkInput.disabled ? Number(reworkInput.value || 0) : 0;
    const scrap = scrapInput ? Number(scrapInput.value || 0) : 0;
    return { good, rework, scrap, total: good + rework + scrap };
  }

  function updateContainmentSummary() {
    const lot = state.lot;
    if (!lot) return;
    const summary = $('#containment-summary', dom.content);
    const submit = $('#containment-submit', dom.content);
    if (!summary) return;
    const values = readContainmentForm(lot);
    const held = Number(lot.held_qty || 0);
    const valuesOk = [values.good, values.rework, values.scrap].every(
      (n) => Number.isInteger(n) && n >= 0
    );
    const balanced = valuesOk && values.total === held;
    summary.className = `alloc-summary ${balanced ? 'valid' : 'invalid'}`;
    if (!valuesOk) {
      summary.textContent = 'Quantities must be non-negative whole numbers.';
    } else if (values.total === held) {
      summary.innerHTML = `Allocated <strong>${esc(values.total)}</strong> of held <strong>${esc(held)}</strong> — balanced ✓`;
    } else if (values.total < held) {
      summary.innerHTML = `Allocated <strong>${esc(values.total)}</strong> of held <strong>${esc(held)}</strong> — ${esc(held - values.total)} unassigned.`;
    } else {
      summary.innerHTML = `Allocated <strong>${esc(values.total)}</strong> of held <strong>${esc(held)}</strong> — exceeds held by ${esc(values.total - held)}.`;
    }
    if (submit) submit.disabled = !balanced;
  }

  async function submitContainment(lot) {
    const errorBox = $('#containment-error', dom.content);
    errorBox.hidden = true;
    syncContainmentDraft(lot);
    const values = readContainmentForm(lot);
    const noteInput = $('#contain-note', dom.content);
    const note = noteInput ? noteInput.value.trim() : '';
    const held = Number(lot.held_qty || 0);
    if (values.total !== held) {
      showNodeError(errorBox, `Sort allocation must equal the held quantity (${held}).`);
      return;
    }
    if (!note) {
      showNodeError(errorBox, 'Enter a sign-off note describing the containment sort.');
      if (noteInput) noteInput.focus();
      return;
    }
    const btn = $('#containment-submit', dom.content);
    setBusy(btn, true, 'Signing off…');
    try {
      const out = await api(`/lots/${encodeURIComponent(lot.lot_id)}/containment`, {
        method: 'POST',
        body: {
          good_qty: values.good,
          rework_qty: values.rework,
          scrap_qty: values.scrap,
          note,
        },
      });
      state.containmentDraft = null;
      const released = out.lot.good_qty;
      toast(
        released > 0
          ? `Containment signed off — ${released} good part(s) released for dispatch.`
          : 'Containment signed off — no good quantity; lot closed.',
        'success'
      );
      await loadLot(lot.lot_id);
    } catch (err) {
      if (!state.user) return;
      showNodeError(errorBox, err.message);
      setBusy(btn, false);
      updateContainmentSummary();
    }
  }

  function openVoidModal(lot, reading) {
    openModal(`
      <div class="modal-head">
        <div>
          <h2>Void reading ${esc(reading.insp_id)}</h2>
          <p>The reading stays in history as voided and is excluded from the scrap streak.</p>
        </div>
        <button type="button" class="btn-icon" data-close-modal aria-label="Close">×</button>
      </div>
      <div class="modal-detail">
        <div><span>Measured</span><strong>${esc(reading.measured_mm)} mm</strong></div>
        <div><span>Result</span><strong>${esc(reading.classification)}</strong></div>
        <div><span>Sample</span><strong>#${esc(reading.sample_no)}</strong></div>
      </div>
      <form id="void-form" class="form-stack" novalidate>
        <label class="field" for="void-reason"><span>Reason (required)</span><textarea id="void-reason" class="input" required placeholder="e.g. Fat-finger typo: 250.04 entered instead of 25.004"></textarea></label>
        <div class="form-error" id="void-error" hidden></div>
        <div class="modal-actions">
          <button type="button" class="btn btn-ghost" data-close-modal>Cancel</button>
          <button type="submit" class="btn btn-danger" id="void-submit">Void reading</button>
        </div>
      </form>`);
    const input = $('#void-reason', dom.modalPanel);
    if (input) input.focus();
    const form = $('#void-form', dom.modalPanel);
    form.addEventListener('submit', async (event) => {
      event.preventDefault();
      const errorBox = $('#void-error', dom.modalPanel);
      errorBox.hidden = true;
      const reason = input ? input.value.trim() : '';
      if (!reason) {
        showNodeError(errorBox, 'Enter a reason for voiding this reading.');
        if (input) input.focus();
        return;
      }
      const btn = $('#void-submit', dom.modalPanel);
      setBusy(btn, true, 'Voiding…');
      try {
        const out = await api(
          `/lots/${encodeURIComponent(lot.lot_id)}/readings/${encodeURIComponent(reading.insp_id)}/void`,
          { method: 'POST', body: { reason } }
        );
        closeModal();
        toast(`${reading.insp_id} voided. Current SCRAP streak: ${out.streak}.`, 'success');
        await loadLot(lot.lot_id);
      } catch (err) {
        if (!state.user) return;
        showNodeError(errorBox, err.message);
        setBusy(btn, false);
      }
    });
  }

  // ------------------------------------------------------------ dispatch gate
  function dispatchResultHtml(result) {
    if (!result) return '';
    const allowed = result.allowed === true;
    const reason = DISPATCH_REASON_LABELS[result.reason] || result.reason || 'Unknown reason';
    const httpStatus = result.http_status === 0 ? 'network error' : result.http_status;
    const roundTrip = typeof result.ms === 'number' ? `${result.ms.toFixed(1)} ms` : '—';
    return `<div class="result-card ${allowed ? 'result-allow' : 'result-deny'}">
      <div class="result-head">
        <span class="result-verdict">${allowed ? 'ALLOW DISPATCH' : 'DENY DISPATCH'}</span>
        <span class="badge ${allowed ? 'dispatch-ok' : 'dispatch-hard'} badge-plain">HTTP ${esc(httpStatus)}</span>
      </div>
      <p class="result-reason">${esc(reason)}</p>
      <dl class="kv-list">
        <dt>Lot ID</dt><dd>${esc(result.lot_id || '—')}</dd>
        <dt>Status</dt><dd>${esc(result.status || 'UNKNOWN')}</dd>
        <dt>Reason code</dt><dd>${esc(result.reason || 'unknown')}</dd>
        <dt>Round trip</dt><dd>${esc(roundTrip)}</dd>
      </dl>
    </div>`;
  }

  async function checkDispatch(lotId, apiKey) {
    const started = performance.now();
    let httpStatus = 0;
    let body = null;
    try {
      const response = await fetch(`/dispatch/check/${encodeURIComponent(lotId)}`, {
        method: 'GET',
        credentials: 'same-origin',
        headers: apiKey ? { 'X-API-Key': apiKey } : {},
      });
      httpStatus = response.status;
      const text = await response.text();
      try {
        body = text ? JSON.parse(text) : null;
      } catch (err) {
        body = null;
      }
    } catch (err) {
      httpStatus = 0;
      body = null;
    }
    const elapsed = performance.now() - started;
    const payload = body && typeof body === 'object' ? body : {};
    const allowed = httpStatus === 200 && payload.allowed === true;
    let reason = payload.reason;
    if (!reason) {
      if (httpStatus === 0) reason = 'network_error';
      else if (httpStatus === 401) reason = 'unauthorized';
      else if (httpStatus >= 500) reason = 'service_unavailable';
      else if (body === null) reason = 'invalid_response';
      else reason = 'ambiguous_state';
    }
    return {
      lot_id: payload.lot_id || lotId,
      allowed,
      status: payload.status || 'UNKNOWN',
      reason,
      http_status: httpStatus,
      ms: elapsed,
    };
  }

  function renderDispatch() {
    document.title = 'Dispatch gate — Quality Desk';
    dom.content.innerHTML = `
      <div class="page-head">
        <div>
          <p class="eyebrow">Scanner integration</p>
          <h1>Dispatch gate check</h1>
          <p class="page-sub">Read-only check used by the dispatch dock PC before printing labels. Any error, unknown lot, or quarantined state denies dispatch.</p>
        </div>
      </div>
      <div class="dispatch-grid">
        <section class="card dispatch-card">
          <form id="dispatch-form" class="form-stack" novalidate>
            <div class="dispatch-form-row">
              <label class="field" for="dispatch-lot"><span>Lot ID</span><input id="dispatch-lot" class="input input-lg" placeholder="LOT-901" value="${esc(state.dispatchDraft.lot_id)}" autocomplete="off" required></label>
              <label class="field" for="dispatch-key"><span>Scanner API key</span><input id="dispatch-key" class="input input-lg" type="password" placeholder="dispatch-scanner-key" value="${esc(state.dispatchDraft.api_key)}" autocomplete="off"></label>
            </div>
            <div class="form-error" id="dispatch-error" hidden></div>
            <div>
              <button class="btn btn-primary btn-lg" type="submit" id="dispatch-submit">Check dispatch gate</button>
            </div>
          </form>
          <div class="dispatch-result" id="dispatch-result" aria-live="polite">${dispatchResultHtml(state.dispatchResult)}</div>
        </section>
        <aside class="card info-card">
          <h2>Endpoint contract</h2>
          <code class="endpoint-code">GET /dispatch/check/{lot_id}<br>X-API-Key: &lt;scanner key&gt;</code>
          <ul class="info-list">
            <li><span class="bullet">→</span><span>Allowed only when the lot status is <strong>RELEASED</strong> and not blocked.</span></li>
            <li><span class="bullet">→</span><span>Quarantined, scrapped, closed, and not-yet-released lots are denied.</span></li>
            <li><span class="bullet">→</span><span>Unknown lot, invalid key, or unavailable cache returns deny / error — fail-closed.</span></li>
            <li><span class="bullet">→</span><span>Served from an in-memory cache; target response is under 50 ms.</span></li>
          </ul>
          <div class="reason-legend">
            <span><code>released</code> — eligible for dispatch</span>
            <span><code>quarantined</code> — containment hold; deny</span>
            <span><code>not_released</code> — still in process/rework; deny</span>
            <span><code>unknown_lot</code> — not found; deny</span>
            <span><code>unauthorized</code> — invalid or missing API key</span>
          </div>
        </aside>
      </div>`;

    const form = $('#dispatch-form', dom.content);
    form.addEventListener('submit', async (event) => {
      event.preventDefault();
      const lotInput = $('#dispatch-lot', dom.content);
      const keyInput = $('#dispatch-key', dom.content);
      const errorBox = $('#dispatch-error', dom.content);
      const lotId = lotInput.value.trim();
      const apiKey = keyInput.value.trim();
      state.dispatchDraft = { lot_id: lotId, api_key: apiKey };
      errorBox.hidden = true;
      if (!lotId) {
        showNodeError(errorBox, 'Enter a lot ID to check.');
        lotInput.focus();
        return;
      }
      const btn = $('#dispatch-submit', dom.content);
      setBusy(btn, true, 'Checking…');
      const result = await checkDispatch(lotId, apiKey);
      state.dispatchResult = result;
      const resultBox = $('#dispatch-result', dom.content);
      if (resultBox) resultBox.innerHTML = dispatchResultHtml(result);
      setBusy(btn, false);
    });
  }

  // ------------------------------------------------------------------- boot
  function bindStaticEvents() {
    dom.loginForm.addEventListener('submit', handleLoginSubmit);
    dom.logoutBtn.addEventListener('click', handleLogout);
    dom.modalBackdrop.addEventListener('mousedown', (event) => {
      if (event.target === dom.modalBackdrop) closeModal();
    });
    document.addEventListener('keydown', (event) => {
      if (event.key === 'Escape' && !dom.modalBackdrop.hidden) closeModal();
    });
    window.addEventListener('hashchange', () => {
      if (state.user) handleRoute();
    });
  }

  async function init() {
    dom.authView = $('#auth-view');
    dom.mainView = $('#main-view');
    dom.content = $('#content');
    dom.loginForm = $('#login-form');
    dom.loginUser = $('#login-user');
    dom.loginPin = $('#login-pin');
    dom.loginError = $('#login-error');
    dom.loginSubmit = $('#login-submit');
    dom.logoutBtn = $('#logout-btn');
    dom.userName = $('#user-name');
    dom.userRole = $('#user-role');
    dom.userAvatar = $('#user-avatar');
    dom.navDashboard = $('#nav-dashboard');
    dom.navDispatch = $('#nav-dispatch');
    dom.toastRegion = $('#toast-region');
    dom.modalBackdrop = $('#modal-backdrop');
    dom.modalPanel = $('#modal-panel');

    bindStaticEvents();
    try {
      const me = await api('/auth/me');
      state.user = { user: me.user, role: me.role };
      showMain();
      await handleRoute();
    } catch (err) {
      showLogin();
    }
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
