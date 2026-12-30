// ==UserScript==
// @name         Soundcheck — автоусиление вывода (HTTP-коннектор)
// @namespace    soundcheck.local
// @version      6.1.0
// @description  Кнопка-подсказка у верхнего правого угла видео и клавиша N (вкл/выкл автоуровень — автоусиление звука Soundcheck). Работает в полноэкранном режиме. Основной канал — локальный HTTP-мост `soundcheck.py --bridge --bridge-http` (127.0.0.1:8765–8770, без загрузок файлов). Резерв: File System Access API (папка bridge) или GM_download. Требуется запущенный мост.
// @match        *://*/*
// @noframes
// @grant        GM_registerMenuCommand
// @grant        GM_notification
// @grant        GM_getValue
// @grant        GM_setValue
// @grant        GM_download
// @grant        GM_xmlhttpRequest
// @connect      127.0.0.1
// @grant        unsafeWindow
// @run-at       document-idle
// ==/UserScript==

(function () {
  'use strict';

  if (document.getElementById('sc-hint-host')) return;

  var W = (typeof unsafeWindow !== 'undefined' && unsafeWindow) ? unsafeWindow : window;

  var STORE_DB = 'soundcheck-bridge-db';
  var STORE_NAME = 'handles';
  var HANDLE_KEY = 'bridgeDir';
  var POLL_MS = 150;
  var FILE_TIMEOUT_MS = 5000;
  var HTTP_PORTS = [8765, 8766, 8767, 8768, 8769, 8770];
  var HTTP_PORT_KEY = 'httpPort';

  // ================= HTTP-транспорт (без файлов в «Загрузках») ==============
  function httpRequest(port, payload, timeoutMs) {
    return new Promise(function (resolve, reject) {
      if (typeof GM_xmlhttpRequest !== 'function') {
        reject(new Error('GM_xmlhttpRequest недоступен'));
        return;
      }
      var body = JSON.stringify(payload);
      GM_xmlhttpRequest({
        method: 'POST',
        url: 'http://127.0.0.1:' + port + '/cmd',
        headers: {
          'Content-Type': 'application/json',
          'X-Soundcheck-Client': 'tampermonkey'
        },
        data: body,
        timeout: timeoutMs || 4000,
        onload: function (r) {
          try {
            var json = JSON.parse(r.responseText || '{}');
            if (r.status !== 200 || json == null) {
              reject(new Error('HTTP ' + r.status));
              return;
            }
            resolve(json);
          } catch (e) {
            reject(new Error('HTTP ответ не JSON (' + r.status + ')'));
          }
        },
        onerror: function () { reject(new Error('сеть: мост не отвечает')); },
        ontimeout: function () { reject(new Error('таймаут моста')); }
      });
    });
  }

  // Пробует известный порт, затем 8765..8770; запоминает рабочий.
  function httpRequestAny(payload, timeoutMs) {
    var cached = null;
    try { cached = parseInt(GM_getValue(HTTP_PORT_KEY, ''), 10) || null; } catch (e) {}
    var ports = [];
    if (cached) ports.push(cached);
    HTTP_PORTS.forEach(function (p) { if (ports.indexOf(p) === -1) ports.push(p); });
    var i = 0;
    function next() {
      if (i >= ports.length) return Promise.reject(new Error('HTTP-мост не найден (soundcheck.py --bridge --bridge-http)'));
      var port = ports[i++];
      return httpRequest(port, payload, timeoutMs).then(function (json) {
        try { GM_setValue(HTTP_PORT_KEY, String(port)); } catch (e) {}
        return json;
      }, function () { return next(); });
    }
    return next();
  }

  function sendViaHttp(cmd, extra) {
    // status обычно быстрый, но мост обрабатывает команды по одной и toggle
    // может занимать до ~2-3 с — ждём достаточно, чтобы не получить ложное
    // «мост недоступен» сразу после переключения.
    return httpRequestAny(makePayload(cmd, extra), cmd === 'status' ? 6000 : 8000);
  }

  function hasHttpBridge() {
    return typeof GM_xmlhttpRequest === 'function';
  }

  function newId() {
    try {
      if (W.crypto && typeof W.crypto.randomUUID === 'function') {
        return W.crypto.randomUUID();
      }
    } catch (e) { /* ignore */ }
    return 'sc-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 8);
  }

  function makePayload(cmd, extra) {
    return Object.assign({
      id: newId(),
      cmd: cmd,
      ts: new Date().toISOString()
    }, extra || {});
  }

  // ================= Файловый транспорт 1: папка bridge (FSA) ==============
  function hasFilePicker() {
    return typeof (W.showDirectoryPicker || window.showDirectoryPicker) === 'function';
  }

  function openDb() {
    var idb = W.indexedDB || window.indexedDB;
    return new Promise(function (resolve, reject) {
      var req = idb.open(STORE_DB, 1);
      req.onupgradeneeded = function () {
        if (!req.result.objectStoreNames.contains(STORE_NAME)) {
          req.result.createObjectStore(STORE_NAME);
        }
      };
      req.onsuccess = function () { resolve(req.result); };
      req.onerror = function () { reject(req.error); };
    });
  }

  function idbGet(key) {
    return openDb().then(function (db) {
      return new Promise(function (resolve, reject) {
        var tx = db.transaction(STORE_NAME, 'readonly');
        var r = tx.objectStore(STORE_NAME).get(key);
        r.onsuccess = function () { resolve(r.result || null); };
        r.onerror = function () { reject(r.error); };
      });
    }).catch(function () { return null; });
  }

  function idbSet(key, value) {
    return openDb().then(function (db) {
      return new Promise(function (resolve, reject) {
        var tx = db.transaction(STORE_NAME, 'readwrite');
        tx.objectStore(STORE_NAME).put(value, key);
        tx.oncomplete = function () { resolve(); };
        tx.onerror = function () { reject(tx.error); };
      });
    });
  }

  function pickBridgeDir() {
    var picker = W.showDirectoryPicker || window.showDirectoryPicker;
    if (typeof picker !== 'function') {
      return Promise.reject(new Error('File System Access API недоступен в этом браузере'));
    }
    return picker.call(W, { mode: 'readwrite' }).then(function (handle) {
      return handle.getDirectoryHandle('inbox', { create: true }).then(function () {
        return handle.getDirectoryHandle('outbox', { create: true });
      }).catch(function () { /* уже внутри inbox/outbox */ }).then(function () {
        return idbSet(HANDLE_KEY, handle);
      }).then(function () { return handle; });
    });
  }

  function ensureBridgeDir(forcePick) {
    if (!forcePick) {
      return idbGet(HANDLE_KEY).then(function (handle) {
        if (!handle) return null;
        return handle.queryPermission({ mode: 'readwrite' }).then(function (perm) {
          if (perm === 'granted') return handle;
          return handle.requestPermission({ mode: 'readwrite' }).then(function (asked) {
            return asked === 'granted' ? handle : null;
          });
        }).catch(function () { return null; });
      }).then(function (h) {
        if (h) return h;
        return pickBridgeDir();
      });
    }
    return pickBridgeDir();
  }

  function safeGetDir(root, name) {
    return root.getDirectoryHandle(name).catch(function () { return root; });
  }

  function sendViaFolderBridge(cmd, extra, forcePick) {
    var root;
    return ensureBridgeDir(forcePick).then(function (r) {
      root = r;
      return safeGetDir(root, 'inbox');
    }).then(function (inbox) {
      return safeGetDir(root, 'outbox').then(function (outbox) {
        var payload = makePayload(cmd, extra);
        var id = payload.id;
        return inbox.getFileHandle(id + '.json', { create: true }).then(function (inFile) {
          return inFile.createWritable();
        }).then(function (wr) {
          return wr.write(JSON.stringify(payload)).then(function () { return wr.close(); });
        }).then(function () {
          var deadline = Date.now() + FILE_TIMEOUT_MS;
          function poll() {
            if (Date.now() > deadline) {
              throw new Error('файловый мост не ответил — запустите `soundcheck.py --bridge`');
            }
            return outbox.getFileHandle(id + '.json').then(function (outFile) {
              return outFile.getFile().then(function (file) { return file.text(); });
            }).then(function (text) {
              if (!text.trim()) throw new Error('not found');
              var resp = JSON.parse(text);
              return outbox.removeEntry(id + '.json').catch(function () { return null; }).then(function () { return resp; });
            }).catch(function (e) {
              if (e && e.name !== 'NotFoundError') throw e;
              return new Promise(function (r) { setTimeout(r, POLL_MS); }).then(poll);
            });
          }
          return poll();
        });
      });
    });
  }

  // ================= Файловый транспорт 2: GM_download (Firefox ESR) =======
  function sendViaDownload(cmd, extra) {
    return new Promise(function (resolve, reject) {
      if (typeof GM_download !== 'function') {
        reject(new Error('GM_download недоступен — разрешите его для этого скрипта в Tampermonkey'));
        return;
      }
      var payload = makePayload(cmd, extra);
      var id = payload.id;
      var name = 'soundcheck-cmd-' + id + '.json';
      var json = JSON.stringify(payload);
      var dataUrl = 'data:application/json;charset=utf-8,' + encodeURIComponent(json);

      function makeResult() {
        return { id: id, ok: true, queued: true, cmd: cmd };
      }

      function download(url, onFail) {
        try {
          GM_download({
            url: url,
            name: name,
            saveAs: false,
            onload: function () {
              resolve(makeResult());
            },
            onerror: function (err) {
              if (onFail) onFail(err);
              else reject(new Error('GM_download не сработал — разрешены ли загрузки в Tampermonkey?'));
            },
            ontimeout: function () { reject(new Error('GM_download: таймаут')); }
          });
        } catch (e) {
          if (onFail) onFail(e);
          else reject(e);
        }
      }

      download(dataUrl, function () {
        // Запасной вариант: blob-URL
        try {
          var blob = new Blob([json], { type: 'application/json' });
          var blobUrl = URL.createObjectURL(blob);
          download(blobUrl, null);
          setTimeout(function () { try { URL.revokeObjectURL(blobUrl); } catch (e) {} }, 15000);
        } catch (e) {
          reject(new Error('GM_download не сработал: ' + (e && e.message ? e.message : e)));
        }
      });
    });
  }

  // ================= Выбор транспорта ======================================
  // Приоритет: локальный HTTP-мост (без файлов) → папка bridge (FSA) →
  // GM_download (последний резерв, файл в «Загрузки»).
  function sendCommand(cmd, extra, forcePick) {
    if (hasHttpBridge()) {
      return sendViaHttp(cmd, extra);
    }
    if (hasFilePicker()) {
      return sendViaFolderBridge(cmd, extra, forcePick).catch(function (fsaErr) {
        return sendViaDownload(cmd, extra).catch(function (dlErr) {
          throw new Error('папка bridge: ' + fsaErr.message + '; загрузки: ' + dlErr.message);
        });
      });
    }
    return sendViaDownload(cmd, extra);
  }

  // ================= UI у верхнего правого угла видео ======================
  var ui = null;
  var hostEl = null;

  function buildUI() {
    var host = document.createElement('div');
    hostEl = host;
    host.id = 'sc-hint-host';
    host.style.cssText = 'all:initial;position:fixed;top:0;right:0;z-index:2147483647;';
    var shadow = host.attachShadow({ mode: 'open' });
    shadow.innerHTML = `
      <style>
        :host { all: initial; }
        .wrap {
          position: fixed; top: 12px; right: 12px;
          display: flex; align-items: flex-start; gap: 8px;
          font: 12px/1.4 system-ui, -apple-system, "Segoe UI", sans-serif;
          color: #e2e8f0; z-index: 2147483647;
        }
        .wrap.hidden { display: none; }
        .btn {
          display: inline-flex; align-items: center; justify-content: center;
          width: 38px; height: 38px; padding: 0; border-radius: 11px;
          border: 1.5px solid rgba(226,232,240,.45);
          background: rgba(15,23,42,.78); color: #cbd5e1;
          font: inherit; font-weight: 800; font-size: 19px; line-height: 1;
          cursor: pointer; opacity: .55;
          box-shadow: 0 4px 14px rgba(0,0,0,.35);
          backdrop-filter: blur(6px); user-select: none;
          transition: opacity .15s ease, border-color .15s ease, color .15s ease;
        }
        .btn:hover { background: rgba(30,41,59,.95); opacity: .85; }
        .btn:active { transform: translateY(1px); }
        .btn.enabled {
          opacity: 1; color: #ffffff; border-color: rgba(255,255,255,.9);
          background: rgba(15,23,42,.9);
        }
        .btn.busy { opacity: .75; animation: sc-pulse .9s ease-in-out infinite; }
        .btn.err { opacity: .3; border-style: dashed; }
        @keyframes sc-pulse { 50% { opacity: .35; } }
        .hint {
          position: absolute; right: 58px; top: 0; width: 260px;
          padding: 8px 10px; border-radius: 10px;
          background: rgba(15,23,42,.95); border: 1px solid rgba(148,163,184,.45);
          box-shadow: 0 8px 24px rgba(0,0,0,.45);
          opacity: 0; pointer-events: none; transition: opacity .15s ease;
          white-space: normal;
        }
        .hint.show { opacity: 1; }
        .hint b { color: #e2e8f0; }
        .hint .st { margin-top: 5px; color: #94a3b8; word-break: break-word; }
        .toast {
          position: absolute; right: 0; top: 46px; max-width: 300px;
          padding: 5px 9px; border-radius: 8px;
          background: rgba(15,23,42,.95); border: 1px solid rgba(148,163,184,.4);
          color: #f1f5f9; opacity: 0; transition: opacity .2s ease;
          pointer-events: none; white-space: normal;
        }
        .toast.show { opacity: 1; }
      </style>
      <div class="wrap" id="wrap">
        <div class="hint" id="hint">
          <b>Soundcheck</b><br>
          <b>N</b> — вкл/выкл автоуровень (автоусиление)<br>
          Клик по кнопке — тоже вкл/выкл автоуровень
          <div class="st" id="st">файловый мост: проверка…</div>
        </div>
        <button class="btn" id="btn" aria-label="Soundcheck: вкл/выкл автоуровень">N</button>
        <div class="toast" id="toast"></div>
      </div>`;
    document.documentElement.appendChild(host);

    function $(id) { return shadow.getElementById(id); }
    var toastEl = $('toast'), stEl = $('st'), wrap = $('wrap');
    var btnEl = $('btn'), hintEl = $('hint');
    var toastTimer = null;
    var hintTimer = null;
    var hintHideTimer = null;

    // Подсказка: появляется после удержания 4 с, затем висит 8 с (время на чтение).
    var HINT_DELAY_MS = 4000;
    var HINT_VISIBLE_MS = 8000;
    function cancelHint() {
      if (hintTimer) { clearTimeout(hintTimer); hintTimer = null; }
      if (hintHideTimer) { clearTimeout(hintHideTimer); hintHideTimer = null; }
      hintEl.classList.remove('show');
    }
    function showHint() {
      hintEl.classList.add('show');
      if (hintHideTimer) clearTimeout(hintHideTimer);
      hintHideTimer = setTimeout(function () {
        hintEl.classList.remove('show');
        hintHideTimer = null;
      }, HINT_VISIBLE_MS);
    }
    function armHint() {
      cancelHint();
      hintTimer = setTimeout(function () {
        hintTimer = null;
        if (wrap.matches(':hover')) showHint();
      }, HINT_DELAY_MS);
    }
    btnEl.addEventListener('mouseenter', armHint);
    btnEl.addEventListener('mousedown', cancelHint);
    btnEl.addEventListener('touchstart', cancelHint, { passive: true });
    // Пока курсор на кнопке/подсказке — элемент остаётся видимым.
    wrap.addEventListener('mouseenter', function () { if (typeof onActivity === 'function') onActivity(); });
    wrap.addEventListener('mouseleave', function () {
      if (hintTimer) { clearTimeout(hintTimer); hintTimer = null; }
      if (typeof scheduleHide === 'function') scheduleHide();
    });

    var api = {
      setDot: function (state) {
        btnEl.classList.remove('enabled', 'busy', 'err');
        if (state === 'on' || state === 'ok') btnEl.classList.add('enabled');
        else if (state === 'busy') btnEl.classList.add('busy');
        else if (state === 'err') btnEl.classList.add('err');
      },
      setStatus: function (text) { stEl.textContent = text; },
      setEnabled: function (on) {
        btnEl.classList.toggle('enabled', !!on);
        btnEl.setAttribute('aria-pressed', on ? 'true' : 'false');
      },
      toast: function (text) {
        toastEl.textContent = text;
        toastEl.classList.add('show');
        clearTimeout(toastTimer);
        toastTimer = setTimeout(function () { toastEl.classList.remove('show'); }, 3500);
      },
      setVisible: function (v) { wrap.classList.toggle('hidden', !v); },
      setAnchor: function (anchor) {
        if (anchor && anchor.width >= 80 && anchor.height >= 60) {
          var margin = 12;
          var top = Math.round(anchor.top + margin);
          var right = Math.round(window.innerWidth - anchor.right + margin);
          top = Math.max(4, Math.min(top, window.innerHeight - 54));
          right = Math.max(4, Math.min(right, window.innerWidth - 54));
          wrap.style.top = top + 'px';
          wrap.style.right = right + 'px';
        } else {
          wrap.style.top = '12px';
          wrap.style.right = '12px';
        }
      },
      isHovered: function () { return wrap.matches(':hover'); },
      cancelHint: cancelHint,
      onToggle: null
    };
    $('btn').addEventListener('click', function (e) {
      e.preventDefault();
      e.stopPropagation();
      if (api.onToggle) api.onToggle();
    });
    return api;
  }

  function getUI() {
    if (!ui) ui = buildUI();
    return ui;
  }

  function getFullscreenElement() {
    return document.fullscreenElement || document.webkitFullscreenElement ||
           document.mozFullScreenElement || document.msFullscreenElement || null;
  }

  function ensureHostPlacement() {
    if (!hostEl) return;
    var fs = getFullscreenElement();
    var target = document.documentElement;
    if (fs) {
      // В fullscreen отображается только поддерево fullscreen-элемента.
      // Если это контейнер плеера — переносим кнопку внутрь него.
      target = fs;
    }
    try {
      if (hostEl.parentNode !== target ||
          !document.documentElement.contains(hostEl)) {
        target.appendChild(hostEl);
      }
    } catch (e) {
      try { document.documentElement.appendChild(hostEl); } catch (e2) { /* ignore */ }
    }
    hostEl.style.position = 'fixed';
    hostEl.style.top = '0';
    hostEl.style.right = '0';
    hostEl.style.left = 'auto';
    hostEl.style.bottom = 'auto';
    hostEl.style.zIndex = '2147483647';
  }

  function getTargetVideo() {
    var fs = getFullscreenElement();
    var best = null, bestScore = -1;
    try {
      var vids = document.querySelectorAll('video');
      for (var i = 0; i < vids.length; i++) {
        var v = vids[i];
        var r = v.getBoundingClientRect();
        if (r.width < 80 || r.height < 60) continue;
        if (r.bottom <= 0 || r.right <= 0 ||
            r.top >= window.innerHeight || r.left >= window.innerWidth) continue;
        var inFs = fs && (fs === v || (fs.contains && fs.contains(v)));
        var score = r.width * r.height + (inFs ? 1e12 : 0) +
                    (isPlayingVideo(v) ? 1e9 : 0);
        if (score > bestScore) { bestScore = score; best = v; }
      }
    } catch (e) { /* ignore */ }
    return best;
  }

  var positionScheduled = false;
  function updateOverlayPosition() {
    ensureHostPlacement();
    var target = getTargetVideo();
    var rect = null;
    if (target) {
      var r = target.getBoundingClientRect();
      if (r.width >= 80 && r.height >= 60) rect = r;
    }
    var fs = getFullscreenElement();
    if (!rect && fs && fs.getBoundingClientRect) {
      var fr = fs.getBoundingClientRect();
      if (fr.width >= 80 && fr.height >= 60) rect = fr;
    }
    if (typeof getUI === 'function') getUI().setAnchor(rect);
  }

  function schedulePosition() {
    if (positionScheduled) return;
    positionScheduled = true;
    var raf = window.requestAnimationFrame || function (cb) { return setTimeout(cb, 16); };
    raf(function () {
      positionScheduled = false;
      updateOverlayPosition();
    });
  }

  function onFullscreenChange() {
    ensureHostPlacement();
    if (typeof onActivity === 'function') onActivity();
    schedulePosition();
    setTimeout(function () { ensureHostPlacement(); schedulePosition(); }, 120);
    setTimeout(function () { ensureHostPlacement(); schedulePosition(); }, 400);
  }

  // ================= Действия ==============================================
  function transportLabel() {
    if (hasHttpBridge()) return 'HTTP 127.0.0.1 (' + (lastHttpPort() || 'мост') + ')';
    return hasFilePicker() ? 'папка bridge (FSA)' : 'файл в Загрузки (GM_download)';
  }

  function lastHttpPort() {
    try { return GM_getValue(HTTP_PORT_KEY, ''); } catch (e) { return ''; }
  }

  function statusLine(st) {
    var es = st.easyeffects_status || {};
    var eeBit = es.installed === false ? ' | EasyEffects не установлен'
      : es.running ? (es.loaded && es.bypass === '2'
        ? ' | EasyEffects активен' : ' | EasyEffects выключен')
        : ' | EasyEffects остановлен';
    return 'Автоусиление: ' + (st.enabled ? 'ВКЛ' : 'ВЫКЛ') +
      eeBit +
      ' | громкость ' +
      (st.speaker_volume_pct != null ? st.speaker_volume_pct + '%' : '—') +
      (st.watcher_running != null
        ? ' | watcher ' + (st.watcher_running ? 'работает' : 'стоит') : '');
  }

  function applyState(st) {
    if (!st) return;
    var u = getUI();
    var enabled = !!st.enabled;
    var es = st.easyeffects_status;
    var active = enabled && (!es || (es.installed !== false &&
      es.running === true && es.loaded === true && es.bypass === '2'));
    u.setDot(enabled ? (active ? 'on' : 'busy') : 'off');
    u.setEnabled(enabled);
  }

  function runAction(cmd) {
    var u = getUI();
    u.setDot('busy');
    actionBusy = true;
    return sendCommand(cmd).then(function (resp) {
      if (resp && resp.ok === false) {
        var rerr = (resp.result && resp.result.error) ||
          resp.error || resp.status || 'ошибка моста';
        throw new Error(rerr);
      }
      if (resp && resp.queued) {
        // GM_download: ответа нет, команда выполнится mosтом из файла загрузок
        var txt = (cmd === 'toggle' ? 'Переключение автоусиления' : 'Нормализация') +
          ' — команда отправлена (файл в Загрузки)';
        u.toast(txt);
        u.setStatus('Отправлено. Мост: soundcheck.py --bridge');
        u.setDot(cmd === 'toggle' ? 'busy' : 'ok');
        try { GM_notification({ title: 'Soundcheck', text: txt }); } catch (e) {}
        return resp;
      }
      if (cmd === 'now') {
        var r = resp.result || {};
        if (!r.ok) throw new Error(r.error || 'не удалось нормализовать');
        var msg = r.message || (r.prev_volume_pct != null && r.new_volume_pct != null
          ? 'Громкость: ' + r.prev_volume_pct + '% → ' + r.new_volume_pct +
            '% (пик ' + (r.peak_pct != null ? r.peak_pct : '?') + '%)'
          : 'Нормализация включена');
        u.toast(msg);
        u.setStatus(msg);
        if (r.enabled != null) {
          applyState({ enabled: r.enabled !== false, easyeffects_status: r.status });
        } else {
          u.setDot('ok');
        }
        try { GM_notification({ title: 'Soundcheck', text: msg }); } catch (e) {}
      } else if (cmd === 'toggle') {
        var st = resp.state || {};
        var msg2 = 'Автоусиление ' + (st.enabled ? 'включено' : 'выключено') +
          (st.speaker_volume_pct != null ? ' (громкость ' + st.speaker_volume_pct + '%)' : '');
        u.toast(msg2);
        u.setStatus('Автоусиление: ' + (st.enabled ? 'ВКЛ' : 'ВЫКЛ'));
        applyState(st);
      }
      if (hasFilePicker() || hasHttpBridge()) setTimeout(tryInitStatus, 300);
      actionBusy = false;
      return resp;
    }).catch(function (e) {
      actionBusy = false;
      var emsg = e && e.message ? e.message : String(e);
      if (/тишин|нет сигнала/i.test(emsg)) {
        u.setDot('');
        u.toast('Нет сигнала — включите звук и повторите');
        u.setStatus('Нет сигнала на выходе');
      } else {
        u.setDot('err');
        u.toast(emsg);
        u.setStatus('Ошибка: ' + emsg);
      }
      return null;
    });
  }

  var statusBusy = false;
  var actionBusy = false;
  function tryInitStatus() {
    if (statusBusy || actionBusy) return;
    if (hasHttpBridge()) {
      statusBusy = true;
      sendViaHttp('status', null).then(function (resp) {
        if (resp && resp.state) {
          getUI().setStatus(statusLine(resp.state));
          applyState(resp.state);
        } else {
          throw new Error('пустой статус');
        }
      }).catch(function (e) {
        // если в этот момент шло переключение — не показываем ложную ошибку:
        // ответ переключения обновит состояние сам
        if (actionBusy) return;
        getUI().setStatus('мост недоступен: ' + (e.message || e));
        getUI().setDot('err');
      }).then(function () { statusBusy = false; });
      return;
    }
    if (hasFilePicker()) {
      statusBusy = true;
      idbGet(HANDLE_KEY).then(function (handle) {
        if (!handle) {
          getUI().setStatus('Файловый режим: ' + transportLabel() +
            ' — выберите папку bridge при первом N');
          return;
        }
        return handle.queryPermission({ mode: 'readwrite' }).then(function (perm) {
          if (perm !== 'granted') {
            getUI().setStatus('Нужно разрешение на папку bridge — нажмите N');
            return;
          }
          return sendViaFolderBridge('status', null).then(function (resp) {
            if (resp && resp.state) {
              var st = resp.state;
              getUI().setStatus(statusLine(st));
              applyState(st);
            }
          });
        });
      }).catch(function (e) {
        getUI().setStatus('мост недоступен: ' + (e.message || e));
        getUI().setDot('err');
      }).then(function () { statusBusy = false; });
    } else {
      getUI().setStatus('Файловый режим: ' + transportLabel());
    }
  }

  // ================= Клавиша N =============================================
  function isEditable(el) {
    if (!el) return false;
    var tag = (el.tagName || '').toLowerCase();
    if (tag === 'input' || tag === 'textarea' || tag === 'select') return true;
    if (el.isContentEditable) return true;
    try {
      if (el.closest && el.closest('[contenteditable="true"], [contenteditable=""], [role="textbox"]')) return true;
    } catch (e) { /* ignore */ }
    return false;
  }

  function onKeyDown(e) {
    if (e.repeat || e.isComposing) return;
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    var isN = (e.code === 'KeyN') || (e.key && e.key.toLowerCase() === 'n');
    if (!isN) return;
    if (isEditable(e.target) || isEditable(document.activeElement)) return;
    e.preventDefault();
    e.stopPropagation();
    runAction('toggle');
  }

  // ================= Меню Tampermonkey =====================================
  function registerMenus() {
    try {
      GM_registerMenuCommand('Soundcheck: нормализовать сейчас', function () { runAction('now'); });
      GM_registerMenuCommand('Soundcheck: вкл/выкл автоуровень (N)', function () { runAction('toggle'); });
      GM_registerMenuCommand('Soundcheck: выбрать папку bridge (запасной способ)…', function () {
        if (!hasFilePicker()) {
          getUI().toast('В этом браузере FSA нет — используется HTTP-мост или файл в Загрузки (GM_download)');
          return;
        }
        pickBridgeDir().then(function () {
          getUI().toast('Папка моста выбрана');
          tryInitStatus();
        }).catch(function (e) {
          getUI().toast(e.message || String(e));
        });
      });
      GM_registerMenuCommand('Soundcheck: скрыть/показать кнопку', function () {
        var visible = true;
        try { visible = GM_getValue('sc_hint_visible', true); } catch (e) {}
        visible = !visible;
        try { GM_setValue('sc_hint_visible', visible); } catch (e) {}
        if (visible) lastActivity = Date.now();
        updateVisibility();
        if (visible) scheduleHide();
      });
    } catch (e) { /* вне Tampermonkey */ }
  }

  // ================= Видимость: кнопка только при воспроизведении видео ====
  var IDLE_HIDE_MS = 8000;
  var lastActivity = Date.now();
  var hideTimer = null;
  var videoPlaying = false;

  function manualVisible() {
    try { return GM_getValue('sc_hint_visible', true); } catch (e) { return true; }
  }

  function isPlayingVideo(el) {
    return !!(el && el.tagName === 'VIDEO' && !el.paused && !el.ended &&
              el.readyState > 2);
  }
  function anyVideoPlaying() {
    try {
      var vids = document.querySelectorAll('video');
      for (var i = 0; i < vids.length; i++) {
        if (isPlayingVideo(vids[i])) return true;
      }
    } catch (e) { /* ignore */ }
    return false;
  }
  function updateVisibility() {
    var show = manualVisible() && videoPlaying &&
               (Date.now() - lastActivity < IDLE_HIDE_MS ||
                (typeof getUI === 'function' && getUI().isHovered()));
    if (typeof getUI === 'function') getUI().setVisible(show);
  }
  function scheduleHide() {
    clearTimeout(hideTimer);
    hideTimer = setTimeout(function () {
      updateVisibility();
      if (manualVisible() && videoPlaying && !getUI().isHovered() &&
          Date.now() - lastActivity < IDLE_HIDE_MS) {
        scheduleHide();
      }
    }, IDLE_HIDE_MS + 50);
  }
  function setVideoPlaying(on) {
    on = !!on;
    if (on === videoPlaying) return;
    videoPlaying = on;
    if (on) lastActivity = Date.now();
    if (!on && typeof getUI === 'function' && getUI().cancelHint) getUI().cancelHint();
    updateVisibility();
    schedulePosition();
    if (on) scheduleHide();
  }
  function onActivity() {
    lastActivity = Date.now();
    updateVisibility();
    schedulePosition();
    if (videoPlaying) scheduleHide();
  }
  function refreshVideoState() {
    setVideoPlaying(anyVideoPlaying());
    schedulePosition();
  }

  function bindVideo(el) {
    if (!el || el.__scBound) return;
    el.__scBound = true;
    ['play', 'playing', 'pause', 'ended', 'emptied'].forEach(function (ev) {
      el.addEventListener(ev, refreshVideoState, true);
    });
    ['timeupdate', 'loadedmetadata', 'loadeddata', 'resize'].forEach(function (ev) {
      el.addEventListener(ev, schedulePosition, true);
    });
    try {
      var RO = W.ResizeObserver || window.ResizeObserver;
      if (typeof RO === 'function' && !el.__scRO) {
        el.__scRO = new RO(schedulePosition);
        el.__scRO.observe(el);
      }
    } catch (e) { /* ignore */ }
  }
  var scanTimer = null;
  function scanVideos() {
    try {
      var vids = document.querySelectorAll('video');
      for (var i = 0; i < vids.length; i++) bindVideo(vids[i]);
    } catch (e) { /* ignore */ }
    refreshVideoState();
    schedulePosition();
  }
  function scheduleScan() {
    if (scanTimer) return;
    scanTimer = setTimeout(function () { scanTimer = null; scanVideos(); }, 200);
  }

  ['mousemove', 'mousedown', 'pointermove', 'wheel', 'scroll',
   'touchstart', 'keydown'].forEach(function (ev) {
    window.addEventListener(ev, onActivity, { capture: true, passive: true });
  });
  ['resize', 'scroll'].forEach(function (ev) {
    window.addEventListener(ev, schedulePosition, { capture: true, passive: true });
  });
  ['fullscreenchange', 'webkitfullscreenchange',
   'mozfullscreenchange', 'MSFullscreenChange'].forEach(function (ev) {
    document.addEventListener(ev, onFullscreenChange, true);
  });
  window.addEventListener('playing', function (e) { bindVideo(e.target); refreshVideoState(); }, true);
  window.addEventListener('pause', refreshVideoState, true);
  window.addEventListener('ended', refreshVideoState, true);
  document.addEventListener('visibilitychange', function () {
    if (!document.hidden) {
      refreshVideoState();
      onActivity();
      tryInitStatus();
    }
  });
  try {
    var mo = new MutationObserver(scheduleScan);
    mo.observe(document.documentElement, { childList: true, subtree: true });
  } catch (e) { /* ignore */ }

  // ================= Запуск ================================================
  var u = getUI();
  u.onToggle = function () { runAction('toggle'); };
  u.setVisible(false); // кнопка появляется только при воспроизведении видео
  ensureHostPlacement();
  schedulePosition();
  registerMenus();
  document.addEventListener('keydown', onKeyDown, true);
  scanVideos();
  scheduleHide();
  tryInitStatus();
  if (hasHttpBridge() || hasFilePicker()) {
    setInterval(function () {
      if (!document.hidden) tryInitStatus();
    }, 5000);
  }
})();
