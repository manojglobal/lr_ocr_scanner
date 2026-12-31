/* Isolated UI module for Multiple LRs in a Single PDF (Web).
 * Relies only on existing global helpers in index.html without modifying them.
 */
(function (global) {
  'use strict';

  const BAR_IDS = ['multiLrBatchBar', 'multiLrBatchBar_custom'];

  let ctx = {
    getBatch: function () { return global.verifiedBatch || []; },
    getActive: function () { return global.activeItem || null; },
    setActive: function (v) { global.activeItem = v; },
    getScreen: function () { return global.currentActiveScreenId || ''; },
    getUser: function () { return global.currentUser || null; }
  };

  function configure(hooks) {
    if (hooks && typeof hooks === 'object') {
      ctx = Object.assign({}, ctx, hooks);
    }
  }

  function escapeHtml(str) {
    return String(str == null ? '' : str)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function isSinglePdfFile(file) {
    if (!file) return false;
    const name = String(file.name || '').toLowerCase();
    const type = String(file.type || '').toLowerCase();
    return name.endsWith('.pdf') || type === 'application/pdf';
  }

  function getSiblings(item) {
    const batch = ctx.getBatch();
    if (!item || !item.multi_lr_batch_id || !Array.isArray(batch)) return [];
    const batchId = item.multi_lr_batch_id;
    return batch
      .filter(function (b) { return b && b.multi_lr_batch_id === batchId; })
      .sort(function (a, b) {
        return Number(a.group_index == null ? 0 : a.group_index) -
          Number(b.group_index == null ? 0 : b.group_index);
      });
  }

  function renderBar(item) {
    const siblings = getSiblings(item);
    if (!item || siblings.length < 2) {
      BAR_IDS.forEach(function (id) {
        const el = document.getElementById(id);
        if (el) {
          el.classList.add('hidden');
          el.innerHTML = '';
        }
      });
      return;
    }

    const sourceName = item.source_filename || item.filename || 'Shipment.pdf';
    const totalPages = item.source_total_pages ||
      siblings.reduce(function (acc, s) { return acc + (Number(s.page_count) || 1); }, 0);
    const totalLrs = siblings.length;
    const verifiedCount = siblings.filter(function (s) { return Boolean(s.is_verified); }).length;
    const pct = Math.round((verifiedCount / totalLrs) * 100);

    const pillsHtml = siblings.map(function (s, idx) {
      const dataObj = s.data || s.record || {};
      const lrLabel = (typeof global.extractLrNoFromData === 'function'
        ? global.extractLrNoFromData(dataObj)
        : '') || ('LR ' + (idx + 1));
      const isActive = s.id === item.id;
      const isVerified = Boolean(s.is_verified);
      const safeId = escapeHtml(s.id);
      const safeLabel = escapeHtml(lrLabel);

      let cls = '';
      let iconHtml = '';
      let statusText = '';
      if (isActive) {
        cls = 'bg-blue-600 text-white border-blue-600 shadow-sm hover:bg-blue-700';
        statusText = isVerified ? 'Verified' : 'In review';
        iconHtml = isVerified ? '<i data-lucide="check-circle-2" class="w-4 h-4 shrink-0 text-white"></i>' : '';
      } else if (isVerified) {
        cls = 'bg-emerald-50 text-emerald-700 border-emerald-200 hover:bg-emerald-100';
        statusText = 'Verified';
        iconHtml = '<i data-lucide="check-circle-2" class="w-4 h-4 shrink-0 text-emerald-600"></i>';
      } else {
        cls = 'bg-slate-50 text-slate-600 border-slate-200 hover:bg-slate-100';
        statusText = 'Pending';
        iconHtml = '<i data-lucide="clock" class="w-4 h-4 shrink-0 text-slate-500"></i>';
      }

      return '<button type="button" data-mlr-id="' + safeId + '" ' +
        'class="flex-1 min-w-[140px] flex items-center justify-center gap-1.5 px-3 py-1.5 ' +
        'rounded-lg border text-xs font-bold transition whitespace-nowrap ' + cls + '">' +
        iconHtml + '<span>' + safeLabel + ' &middot; ' + statusText + '</span></button>';
    }).join('');

    const html =
      '<div class="bg-white rounded-2xl border border-slate-200/90 shadow-sm px-4 py-2.5">' +
        '<div class="flex flex-wrap items-center justify-between gap-2 mb-2">' +
          '<div class="flex items-center gap-2 min-w-0 text-xs sm:text-sm">' +
            '<span class="inline-flex items-center justify-center w-6 h-6 rounded-md bg-rose-500 text-white text-[8px] font-extrabold shrink-0">PDF</span>' +
            '<span class="font-bold text-slate-800 truncate max-w-[200px] sm:max-w-[320px]">' + escapeHtml(sourceName) + '</span>' +
            '<span class="text-slate-300">|</span>' +
            '<span class="text-slate-500 font-medium whitespace-nowrap">' + totalPages + ' pages</span>' +
            '<span class="text-slate-300">|</span>' +
            '<span class="font-bold text-slate-900 whitespace-nowrap">' + totalLrs + ' LRs detected</span>' +
          '</div>' +
          '<div class="flex items-center gap-2.5 shrink-0">' +
            '<span class="text-xs font-bold text-slate-700 whitespace-nowrap">' + verifiedCount + ' of ' + totalLrs + ' verified</span>' +
            '<div class="w-28 sm:w-36 h-2 rounded-full bg-slate-200 overflow-hidden">' +
              '<div class="h-full bg-emerald-500 rounded-full transition-all duration-300" style="width: ' + pct + '%;"></div>' +
            '</div>' +
          '</div>' +
        '</div>' +
        '<div class="flex items-center gap-2 overflow-x-auto pb-0.5">' + pillsHtml + '</div>' +
      '</div>';

    BAR_IDS.forEach(function (id) {
      const el = document.getElementById(id);
      if (el) {
        el.innerHTML = html;
        el.querySelectorAll('[data-mlr-id]').forEach(function (btn) {
          btn.addEventListener('click', function () {
            switchTo(btn.getAttribute('data-mlr-id'));
          });
        });
        el.classList.remove('hidden');
      }
    });
    if (global.lucide && typeof global.lucide.createIcons === 'function') {
      global.lucide.createIcons();
    }
  }

  function handleResponse(result, fallbackFilename) {
    const addedItems = [];
    const skippedDuplicates = [];
    const docs = Array.isArray(result && result.documents) ? result.documents : [];
    const batchId = result.batch_id || ('MB_' + Date.now());
    const sourceFilename = result.source_filename || fallbackFilename || 'Shipment.pdf';
    const totalPages = result.total_pages || docs.reduce(function (s, d) { return s + (d.page_count || 1); }, 0);
    const nowIso = new Date().toISOString();

    const user = ctx.getUser();
    const batch = ctx.getBatch();

    docs.forEach(function (doc, idx) {
      if (!doc || !doc.data) return;
      if (typeof global.enrichExtractedResultWeb === 'function') {
        global.enrichExtractedResultWeb(doc);
      }
      const extractedLrNo = typeof global.extractLrNoFromData === 'function'
        ? global.extractLrNoFromData(doc.data)
        : '';
      if (typeof global.isDuplicateWeb === 'function' &&
          global.isDuplicateWeb({ lrNo: extractedLrNo, data: doc.data })) {
        skippedDuplicates.push(extractedLrNo || ('LR ' + (idx + 1)));
        return;
      }

      const item = {
        id: doc.file_id || ('lr_' + Date.now() + '_' + idx),
        filename: doc.filename || sourceFilename,
        saved_filename: doc.saved_filename || null,
        file_url: doc.file_url || null,
        preview_url: doc.preview_url || null,
        preview_pages: Array.isArray(doc.preview_pages) ? doc.preview_pages : [],
        page_count: doc.page_count || 1,
        imageSrc: doc.preview_url || (doc.preview_pages && doc.preview_pages[0]) || null,
        preview_image: doc.preview_image || null,
        originalPdfSrc: doc.file_url || null,
        isPdf: true,
        data: doc.data || {},
        record: doc.data || {},
        ewaybill_enrichment: typeof global.normalizeEwbEnrichmentMetaWeb === 'function'
          ? global.normalizeEwbEnrichmentMetaWeb(doc.ewaybill_enrichment, doc.data, doc.ocr_engine)
          : (doc.ewaybill_enrichment || null),
        ewaybill_manual_fields: [],
        multi_lr_batch_id: doc.multi_lr_batch_id || batchId,
        source_filename: doc.source_filename || sourceFilename,
        source_total_pages: doc.source_total_pages || totalPages,
        source_file_url: doc.source_file_url || result.source_file_url || null,
        source_saved_filename: doc.source_saved_filename || result.source_saved_filename || null,
        group_index: doc.group_index != null ? doc.group_index : idx,
        group_count: doc.group_count || docs.length,
        created_at: doc.created_at || nowIso,
        editedAt: null,
        current_version: 1,
        pending_verification: true,
        is_verified: false,
        versions: doc.versions || [{
          version: 1,
          timestamp: nowIso,
          user: (user && user.name) || 'Logistics User',
          mobile: (user && user.mobile) || '',
          action: 'add',
          details: 'Consignment added (multi-LR PDF)'
        }]
      };

      if (typeof global.storeDocImage === 'function') {
        global.storeDocImage(
          item.id, item.filename, item.imageSrc, item.preview_image,
          item.originalPdfSrc, item.file_url, item.saved_filename,
          item.preview_url, item.preview_pages, item.page_count
        );
      }
      batch.push(item);
      if (typeof global.saveRecentUploadWeb === 'function') {
        global.saveRecentUploadWeb(item, true, true);
      }
      addedItems.push(item);
    });

    if (addedItems.length > 0 && typeof global.saveUserBatches === 'function') {
      global.saveUserBatches();
    }

    const hasFailedGroups = Array.isArray(result.failed_groups) && result.failed_groups.length > 0;
    const noticeParts = [];
    if (skippedDuplicates.length > 0 && (addedItems.length > 0 || hasFailedGroups)) {
      noticeParts.push(
        (addedItems.length > 0
          ? 'Skipped duplicate LR(s) already in your list: '
          : 'All extracted LRs already exist in your list: ') +
        skippedDuplicates.join(', ') + '.'
      );
    }
    if (hasFailedGroups) {
      const failedLabels = result.failed_groups.map(function (g) {
        const lr = g && g.lr_number ? 'LR ' + g.lr_number : '';
        const pages = g && Array.isArray(g.pages) && g.pages.length > 0 ? 'Pages ' + g.pages.join(', ') : '';
        const label = lr && pages ? (lr + ' (' + pages + ')') : (lr || pages || 'Unknown LR');
        return label + ': ' + ((g && g.error) || 'Failed');
      }).join('\n');
      noticeParts.push('The following LR(s) could not be extracted automatically:\n' + failedLabels);
    }
    if (noticeParts.length > 0 && typeof global.showAppInfoModal === 'function') {
      global.showAppInfoModal({
        title: 'Some LRs Need Attention',
        subtitle: addedItems.length > 0
          ? (addedItems.length + ' LR(s) added successfully')
          : 'No new LRs were added',
        message: noticeParts.join('\n\n'),
        iconType: 'warning'
      });
    }

    return addedItems;
  }

  function switchTo(itemId) {
    const batch = ctx.getBatch();
    if (!Array.isArray(batch)) return;
    const target = batch.find(function (b) { return b && b.id === itemId; });
    const current = ctx.getActive();
    if (!target || (current && target.id === current.id)) return;
    const screenId = ctx.getScreen();
    if (current && (screenId === 'screen4_edit' || screenId === 'screen4b_customization')) {
      try {
        if (screenId === 'screen4b_customization') {
          if (typeof global.syncCustomizationFormToActiveItem === 'function') {
            global.syncCustomizationFormToActiveItem();
          }
        } else if (typeof global.syncEditFormToActiveItem === 'function') {
          global.syncEditFormToActiveItem();
        }
      } catch (err) {
        console.warn('[MultiLrUI] Failed to sync form before switching LR:', err);
        return;
      }
    }
    target.current_page = 1;
    ctx.setActive(target);
    if (typeof global.saveUserBatches === 'function') global.saveUserBatches();
    if (screenId === 'screen4b_customization') {
      global.navigateTo('screen4_edit', { tab: 'basic' });
    } else {
      if (typeof global.populateEditForm === 'function') global.populateEditForm(target, { skipPreview: true });
      if (typeof global.populateCustomizationForm === 'function') global.populateCustomizationForm(target);
      if (typeof global.switchTab === 'function') global.switchTab('basic');
      renderBar(target);
      if (typeof global.loadLrImagePreview === 'function') global.loadLrImagePreview(target);
    }
  }

  function advanceToNextPending(currentItem) {
    const siblings = getSiblings(currentItem);
    const nextPending = siblings.find(function (s) { return !s.is_verified && s.id !== currentItem.id; });
    if (!nextPending) return false;
    nextPending.current_page = 1;
    ctx.setActive(nextPending);
    global.navigateTo('screen4_edit', { tab: 'basic' });
    return true;
  }

  global.MultiLrUI = {
    configure: configure,
    isSinglePdfFile: isSinglePdfFile,
    getSiblings: getSiblings,
    renderBar: renderBar,
    handleResponse: handleResponse,
    switchTo: switchTo,
    advanceToNextPending: advanceToNextPending
  };
})(window);
