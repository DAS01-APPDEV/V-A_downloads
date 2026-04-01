/* ========================================================
   MediaVault — Frontend App Logic
   Talks to Flask API: /api/info, /api/download, /api/batch, /api/status
   ======================================================== */

(function () {
  'use strict';

  // ── State ──────────────────────────────────────────────
  let mediaInfo = null;       // fetched metadata
  let selectedMode = 'video'; // video | audio | image
  let selectedFormatId = null;
  let pollInterval = null;

  const tasks = {};  // taskId -> { url, status, filename, ... }

  // ── DOM refs ────────────────────────────────────────────
  const $ = id => document.getElementById(id);

  const urlInput        = $('url-input');
  const btnFetch        = $('btn-fetch');
  const fetchLabel      = $('fetch-label');
  const fetchSpinner    = $('fetch-spinner');
  const urlError        = $('url-error');
  const infoCard        = $('info-card');
  const urlCard         = $('url-card');

  const infoThumb       = $('info-thumb');
  const infoPlatform    = $('info-platform');
  const infoTitle       = $('info-title');
  const infoUploader    = $('info-uploader');
  const infoDuration    = $('info-duration');
  const infoDesc        = $('info-desc');

  const modeToggle      = $('mode-toggle');
  const qualityGroup    = $('quality-group');
  const audioGroup      = $('audio-group');
  const qualitySelect   = $('quality-select');
  const audioFormat     = $('audio-format-select');
  const customFilename  = $('custom-filename');

  const formatsToggle   = $('formats-toggle');
  const formatsList     = $('formats-list');

  const btnDownload     = $('btn-download');
  const btnClear        = $('btn-clear');
  const btnPaste        = $('btn-paste');

  const batchTextarea   = $('batch-textarea');
  const batchModeToggle = $('batch-mode-toggle');
  const batchQuality    = $('batch-quality');
  const btnBatch        = $('btn-batch-download');

  const queueList       = $('queue-list');
  const queueEmpty      = $('queue-empty');
  const queueBadge      = $('queue-badge');

  const toastContainer  = $('toast-container');

  // ── Tab Navigation ─────────────────────────────────────
  document.querySelectorAll('.nav-btn[data-tab]').forEach(btn => {
    btn.addEventListener('click', () => {
      document.querySelectorAll('.nav-btn[data-tab]').forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      document.querySelectorAll('.panel').forEach(p => p.classList.add('hidden'));
      $('panel-' + btn.dataset.tab).classList.remove('hidden');
    });
  });

  // ── Mode Toggle (single) ───────────────────────────────
  modeToggle.querySelectorAll('.mode-btn').forEach(btn => {
    btn.addEventListener('click', () => {
      modeToggle.querySelectorAll('.mode-btn').forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      selectedMode = btn.dataset.mode;
      updateModeOptions();
    });
  });

  function updateModeOptions() {
    if (selectedMode === 'video') {
      qualityGroup.classList.remove('hidden');
      audioGroup.classList.add('hidden');
    } else if (selectedMode === 'audio') {
      qualityGroup.classList.add('hidden');
      audioGroup.classList.remove('hidden');
    } else {
      qualityGroup.classList.add('hidden');
      audioGroup.classList.add('hidden');
    }
  }

  // ── Batch Mode Toggle ─────────────────────────────────
  batchModeToggle.querySelectorAll('.mode-btn').forEach(btn => {
    btn.addEventListener('click', () => {
      batchModeToggle.querySelectorAll('.mode-btn').forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
    });
  });

  // ── Formats Toggle ────────────────────────────────────
  formatsToggle.addEventListener('click', () => {
    const isHidden = formatsList.classList.contains('hidden');
    formatsList.classList.toggle('hidden');
    formatsToggle.textContent = isHidden ? 'Hide formats ▴' : 'Show all formats ▾';
  });

  // ── Paste button ──────────────────────────────────────
  btnPaste.addEventListener('click', async () => {
    try {
      const text = await navigator.clipboard.readText();
      urlInput.value = text.trim();
      urlInput.dispatchEvent(new Event('input'));
    } catch {
      showToast('Clipboard access denied — paste manually', 'error');
    }
  });

  // ── Clear ─────────────────────────────────────────────
  btnClear.addEventListener('click', resetSingle);

  function resetSingle() {
    mediaInfo = null;
    selectedFormatId = null;
    urlInput.value = '';
    infoCard.classList.add('hidden');
    urlError.classList.add('hidden');
    formatsList.classList.add('hidden');
    formatsToggle.textContent = 'Show all formats ▾';
    customFilename.value = '';
  }

  // ── Fetch Media Info ──────────────────────────────────
  btnFetch.addEventListener('click', fetchInfo);
  urlInput.addEventListener('keydown', e => { if (e.key === 'Enter') fetchInfo(); });

  async function fetchInfo() {
    const url = urlInput.value.trim();
    if (!url) { showError('Please enter a URL.'); return; }
    if (!isValidUrl(url)) { showError('That doesn\'t look like a valid URL.'); return; }

    setFetchLoading(true);
    urlError.classList.add('hidden');

    try {
      const res = await fetch('/api/info', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ url })
      });
      const data = await res.json();
      if (!res.ok || data.error) throw new Error(data.error || 'Failed to fetch info');
      mediaInfo = data;
      renderInfoCard(data);
    } catch (err) {
      showError(err.message || 'Could not fetch media info. Check the URL and try again.');
    } finally {
      setFetchLoading(false);
    }
  }

  function setFetchLoading(on) {
    btnFetch.disabled = on;
    fetchLabel.classList.toggle('hidden', on);
    fetchSpinner.classList.toggle('hidden', !on);
  }

  function showError(msg) {
    urlError.textContent = msg;
    urlError.classList.remove('hidden');
  }

  function isValidUrl(str) {
    try { new URL(str); return true; } catch { return false; }
  }

  // ── Render Info Card ──────────────────────────────────
  function renderInfoCard(info) {
    infoThumb.src = info.thumbnail || '/static/placeholder.png';
    infoThumb.onerror = () => { infoThumb.style.display = 'none'; };
    infoPlatform.textContent = info.extractor || '';
    infoTitle.textContent = info.title || 'Unknown title';
    infoUploader.textContent = info.uploader || '';
    infoDuration.textContent = info.duration ? formatDuration(info.duration) : '';
    infoDesc.textContent = info.description || '';
    customFilename.placeholder = sanitizeFilename(info.title || 'download');

    renderFormats(info.formats || []);
    infoCard.classList.remove('hidden');
    infoCard.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
  }

  function formatDuration(secs) {
    const h = Math.floor(secs / 3600);
    const m = Math.floor((secs % 3600) / 60);
    const s = secs % 60;
    return h ? `${h}:${pad(m)}:${pad(s)}` : `${m}:${pad(s)}`;
  }
  function pad(n) { return String(n).padStart(2, '0'); }
  function sanitizeFilename(s) { return s.replace(/[^\w\s-]/g, '').trim().substring(0, 60); }

  function renderFormats(formats) {
    formatsList.innerHTML = '';
    selectedFormatId = null;

    if (!formats.length) {
      formatsList.innerHTML = '<span style="color:var(--text-3);font-size:.82rem">No format list available</span>';
      return;
    }

    formats.forEach(fmt => {
      const chip = document.createElement('div');
      chip.className = 'format-chip';
      chip.dataset.id = fmt.format_id;

      const label = `${fmt.ext?.toUpperCase() || '?'} ${fmt.height ? fmt.height + 'p' : fmt.abr ? fmt.abr + 'k' : ''}`.trim();
      const sizeStr = fmt.filesize ? formatBytes(fmt.filesize) : fmt.filesize_approx ? '~' + formatBytes(fmt.filesize_approx) : '—';

      chip.innerHTML = `<span class="format-label">${label}</span><span class="format-size">${sizeStr}</span>`;
      chip.addEventListener('click', () => {
        formatsList.querySelectorAll('.format-chip').forEach(c => c.classList.remove('selected'));
        chip.classList.add('selected');
        selectedFormatId = fmt.format_id;
      });
      formatsList.appendChild(chip);
    });
  }

  function formatBytes(bytes) {
    if (bytes < 1024) return bytes + ' B';
    if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(0) + ' KB';
    return (bytes / (1024 * 1024)).toFixed(1) + ' MB';
  }

  // ── Single Download ───────────────────────────────────
  btnDownload.addEventListener('click', startSingleDownload);

  async function startSingleDownload() {
    const url = urlInput.value.trim();
    if (!url || !mediaInfo) { showToast('Fetch media info first', 'error'); return; }

    const opts = {
      url,
      mode: selectedMode,
      quality: qualitySelect.value,
      audio_format: audioFormat.value,
      filename: customFilename.value.trim() || undefined,
      format_id: selectedFormatId || undefined
    };

    btnDownload.disabled = true;
    btnDownload.textContent = '⏳ Starting…';

    try {
      const res = await fetch('/api/download', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(opts)
      });
      const data = await res.json();
      if (!res.ok || data.error) throw new Error(data.error || 'Failed to start download');

      // Add to queue
      addTaskToQueue({
        id: data.task_id,
        url,
        title: mediaInfo.title || url,
        mode: selectedMode,
        status: 'pending'
      });

      // Switch to queue tab
      $('tab-queue').click();
      showToast('Download started!', 'success');
      resetSingle();
    } catch (err) {
      showToast(err.message || 'Download failed', 'error');
    } finally {
      btnDownload.disabled = false;
      btnDownload.textContent = '⬇ Download';
    }
  }

  // ── Batch Download ────────────────────────────────────
  btnBatch.addEventListener('click', startBatchDownload);

  async function startBatchDownload() {
    const raw = batchTextarea.value.trim();
    if (!raw) { showToast('Enter at least one URL', 'error'); return; }

    const urls = raw.split('\n').map(l => l.trim()).filter(l => l && isValidUrl(l));
    if (!urls.length) { showToast('No valid URLs found', 'error'); return; }

    const mode = batchModeToggle.querySelector('.mode-btn.active').dataset.mode;
    const quality = batchQuality.value;

    btnBatch.disabled = true;
    btnBatch.textContent = '⏳ Submitting…';

    try {
      const res = await fetch('/api/batch', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ urls, mode, quality })
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || 'Batch failed');

      data.tasks.forEach(t => {
        addTaskToQueue({ id: t.task_id, url: t.url, title: t.url, mode, status: 'pending' });
      });

      $('tab-queue').click();
      showToast(`${data.tasks.length} downloads queued!`, 'success');
      batchTextarea.value = '';
    } catch (err) {
      showToast(err.message, 'error');
    } finally {
      btnBatch.disabled = false;
      btnBatch.textContent = '⬇ Download All';
    }
  }

  // ── Queue Management ──────────────────────────────────
  function addTaskToQueue(task) {
    tasks[task.id] = task;
    renderQueueItem(task);
    updateQueueBadge();
    if (!pollInterval) startPolling();
  }

  function updateQueueBadge() {
    const active = Object.values(tasks).filter(t => t.status !== 'done' && t.status !== 'error').length;
    queueBadge.textContent = Object.keys(tasks).length;
    queueBadge.style.background = active ? 'var(--accent)' : 'var(--text-3)';
  }

  function renderQueueItem(task) {
    queueEmpty.classList.add('hidden');

    const el = document.createElement('div');
    el.className = 'queue-item';
    el.id = 'qi-' + task.id;
    el.innerHTML = buildQueueItemHTML(task);
    queueList.insertBefore(el, queueEmpty);
  }

  function buildQueueItemHTML(task) {
    const statusClass = 'status-' + task.status;
    const statusLabel = {
      pending: 'Pending',
      downloading: 'Downloading',
      processing: 'Processing',
      done: 'Done ✓',
      error: 'Error'
    }[task.status] || task.status;

    const progressVal = task.progress ?? (task.status === 'done' ? 100 : 0);
    const showProgress = ['downloading','processing'].includes(task.status);

    const errorHtml = task.error ? `<div class="qi-error-msg">⚠ ${escHtml(task.error)}</div>` : '';
    const dlBtn = task.status === 'done' && task.filename
      ? `<a class="qi-btn download-btn" href="/download-file/${encodeURIComponent(task.filename)}" download>⬇ Save</a>`
      : '';

    return `
      <div class="qi-top">
        <div class="qi-title">${escHtml(task.title || task.url)}</div>
        <span class="qi-status ${statusClass}">${statusLabel}</span>
      </div>
      <div class="qi-url">${escHtml(task.url)}</div>
      ${showProgress ? `
        <div class="progress-track">
          <div class="progress-fill" style="width:${progressVal}%"></div>
        </div>` : ''}
      ${errorHtml}
      <div class="qi-bottom">
        <div class="qi-meta">
          <span>${task.mode || ''}</span>
          ${task.speed ? `<span>${task.speed}</span>` : ''}
          ${task.eta ? `<span>ETA ${task.eta}s</span>` : ''}
          ${task.filename && task.status === 'done' ? `<span>✔ ${escHtml(task.filename)}</span>` : ''}
        </div>
        <div class="qi-actions">
          ${dlBtn}
          <button class="qi-btn remove-btn" data-id="${task.id}">✕</button>
        </div>
      </div>`;
  }

  function updateQueueItem(task) {
    const el = $('qi-' + task.id);
    if (!el) return;
    el.className = 'queue-item' + (task.status === 'done' ? ' done' : task.status === 'error' ? ' error' : task.status === 'downloading' ? ' downloading' : '');
    el.innerHTML = buildQueueItemHTML(task);
    wireQueueItem(el);
  }

  function wireQueueItem(el) {
    el.querySelectorAll('.remove-btn').forEach(btn => {
      btn.addEventListener('click', () => {
        const id = btn.dataset.id;
        el.remove();
        delete tasks[id];
        updateQueueBadge();
        if (!Object.keys(tasks).length) queueEmpty.classList.remove('hidden');
      });
    });
  }

  // ── Polling ───────────────────────────────────────────
  function startPolling() {
    pollInterval = setInterval(pollStatuses, 2500);
  }

  async function pollStatuses() {
    const activeIds = Object.keys(tasks).filter(id => !['done','error'].includes(tasks[id].status));
    if (!activeIds.length) {
      clearInterval(pollInterval);
      pollInterval = null;
      return;
    }

    try {
      const res = await fetch('/api/status', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ task_ids: activeIds })
      });
      if (!res.ok) return;
      const data = await res.json();

      data.forEach(s => {
        if (!tasks[s.task_id]) return;
        Object.assign(tasks[s.task_id], s);
        updateQueueItem(tasks[s.task_id]);
      });
      updateQueueBadge();
    } catch { /* network hiccup, retry next interval */ }
  }

  // ── Helpers ───────────────────────────────────────────
  function escHtml(str) {
    return String(str).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');
  }

  function showToast(msg, type = 'info') {
    const t = document.createElement('div');
    t.className = `toast ${type}`;
    t.textContent = msg;
    toastContainer.appendChild(t);
    setTimeout(() => t.remove(), 4000);
  }

  // Wire existing remove buttons on page load
  queueList.addEventListener('click', e => {
    const btn = e.target.closest('.remove-btn');
    if (!btn) return;
    const id = btn.dataset.id;
    const el = $('qi-' + id);
    if (el) el.remove();
    delete tasks[id];
    updateQueueBadge();
    if (!Object.keys(tasks).length) queueEmpty.classList.remove('hidden');
  });

})();
