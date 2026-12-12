/* Flexie dashboard extras: Chat, Inbox, Agent steps, AI models, build details (live log, files, preview),
   customisable Home, first-run setup, shortcuts (?), Tamil/Hindi labels, sounds and the installable app.
   Uses the page's own helpers (h, $, sendRaw, ask, loadDash, DASH, toast...). Every value is set as text, never
   parsed as HTML. */
(function () {
  'use strict';
  if (typeof h !== 'function' || typeof $ !== 'function') return;
  var X = window.FlexieExtras = {};
  var LS = { get: function (k, d) { try { var v = localStorage.getItem(k); return v == null ? d : JSON.parse(v); } catch (e) { return d; } },
             set: function (k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch (e) { /* private mode */ } } };
  function svg(d) { var s = document.createElementNS('http://www.w3.org/2000/svg', 'svg'); s.setAttribute('viewBox', '0 0 24 24'); s.setAttribute('aria-hidden', 'true'); var p = document.createElementNS('http://www.w3.org/2000/svg', 'path'); p.setAttribute('d', d); s.appendChild(p); return s; }
  function btn(label, fn, cls, title) { var b = h('button', { class: 'btn sm' + (cls ? ' ' + cls : ''), type: 'button', text: label }); if (title) b.title = title; b.onclick = fn; return b; }
  function online() { return typeof DEMO !== 'undefined' && DEMO ? false : (typeof TOKEN_OK !== 'undefined' && TOKEN_OK); }
  async function getDash(section, params) {
    if (!online()) return null;
    var q = params ? '?' + Object.keys(params).map(function (k) { return encodeURIComponent(k) + '=' + encodeURIComponent(params[k]); }).join('&') : '';
    try { var r = await fetch('/dash/' + section + q, { headers: { 'X-Flexie-Token': AUTH_TOKEN }, cache: 'no-store' }); return r.ok ? await r.json() : null; } catch (e) { return null; }
  }
  X.getDash = getDash;

  /* ------------------------------------------------------------------ language (English, Tamil, Hindi) */
  var I18N = {
    ta: { 'Home': 'முகப்பு', 'Features': 'அம்சங்கள்', 'Builds': 'உருவாக்கங்கள்', 'Memory': 'நினைவகம்', 'Usage & cost': 'பயன்பாடு & செலவு', 'Routines': 'வழக்கங்கள்', 'Timeline': 'காலவரிசை', '3D models': '3D மாதிரிகள்', 'About': 'பற்றி', 'Settings': 'அமைப்புகள்', 'Chat': 'உரையாடல்', 'Inbox': 'உள்வரவு', 'Agent steps': 'முகவர் படிகள்', 'AI models': 'AI மாதிரிகள்', 'Refresh': 'புதுப்பி', 'Search...': 'தேடு...', 'Send': 'அனுப்பு', 'Welcome back,': 'மீண்டும் வருக,', 'Customize': 'தனிப்பயனாக்கு', 'Open folder': 'கோப்புறையைத் திற', 'Details': 'விவரங்கள்', 'Resume': 'தொடர்', 'Fix it': 'சரிசெய்', 'Continue': 'தொடர்க' },
    hi: { 'Home': 'होम', 'Features': 'सुविधाएँ', 'Builds': 'बिल्ड', 'Memory': 'मेमोरी', 'Usage & cost': 'उपयोग और लागत', 'Routines': 'रूटीन', 'Timeline': 'टाइमलाइन', '3D models': '3D मॉडल', 'About': 'परिचय', 'Settings': 'सेटिंग्स', 'Chat': 'चैट', 'Inbox': 'इनबॉक्स', 'Agent steps': 'एजेंट के चरण', 'AI models': 'AI मॉडल', 'Refresh': 'रीफ़्रेश', 'Search...': 'खोजें...', 'Send': 'भेजें', 'Welcome back,': 'फिर से स्वागत है,', 'Customize': 'अनुकूलित करें', 'Open folder': 'फ़ोल्डर खोलें', 'Details': 'विवरण', 'Resume': 'फिर शुरू करें', 'Fix it': 'ठीक करें', 'Continue': 'जारी रखें' }
  };
  X.I18N = I18N;
  function tr(en) { var lang = LS.get('flexieLang', 'en'); return (I18N[lang] && I18N[lang][en]) || en; }
  X.tr = tr;
  function lastText(el) { for (var i = el.childNodes.length - 1; i >= 0; i--) { var n = el.childNodes[i]; if (n.nodeType === 3 && n.nodeValue.trim()) return n; } return null; }
  function applyLang() {
    var lang = LS.get('flexieLang', 'en'); document.documentElement.lang = lang === 'en' ? 'en' : lang;
    document.querySelectorAll('.nav, .h1, button.btn, .welcome h1').forEach(function (el) {
      var n = lastText(el); if (!n) return;
      if (!el.dataset.en) el.dataset.en = n.nodeValue.trim();
      var t = tr(el.dataset.en); if (n.nodeValue.trim() !== t) n.nodeValue = (n.nodeValue.match(/^\s*/)[0]) + t + (el.classList.contains('h1') || el.matches('.welcome h1') ? ' ' : '');
    });
    document.querySelectorAll('input.in[placeholder]').forEach(function (i) { if (!i.dataset.en) i.dataset.en = i.placeholder; i.placeholder = tr(i.dataset.en); });
  }
  X.applyLang = applyLang;
  var LANGS = [['en', 'English'], ['ta', '\u0ba4\u0bae\u0bbf\u0bb4\u0bcd (Tamil)'], ['hi', '\u0939\u093f\u0928\u094d\u0926\u0940 (Hindi)']];
  X.LANGS = LANGS;
  X.setLang = function (l) {
    LS.set('flexieLang', I18N[l] ? l : 'en'); applyLang();
    var s = $('dLang'); if (s) s.value = LS.get('flexieLang', 'en');
    var tb = $('langTag'); if (tb) tb.textContent = { en: 'EN', ta: 'TA', hi: 'HI' }[LS.get('flexieLang', 'en')];
  };
  /* a language button in the top bar (next to the theme moon): reachable from every page, in any language */
  (function () {
    var theme = $('themeBtn'); if (!theme) return;
    var lb = h('button', { class: 'iconbtn', id: 'langBtn', type: 'button', title: 'Language / \u0bae\u0bca\u0bb4\u0bbf / \u092d\u093e\u0937\u093e' });
    lb.setAttribute('aria-label', 'Change the dashboard language'); lb.style.position = 'relative';
    lb.appendChild(svg('M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18zM3.6 9h16.8M3.6 15h16.8M12 3c-2.4 2.6-3.6 5.6-3.6 9s1.2 6.4 3.6 9M12 3c2.4 2.6 3.6 5.6 3.6 9s-1.2 6.4-3.6 9'));
    lb.appendChild(h('span', { id: 'langTag', class: 'lang-tag', text: 'EN' }));
    var menu = h('div', { class: 'pop', id: 'popLang' }); menu.style.minWidth = '190px';
    LANGS.forEach(function (x) { menu.appendChild(h('button', { type: 'button', class: 'link', text: x[1], style: 'display:block;width:100%;text-align:left;padding:8px 10px', onclick: function (e) { e.stopPropagation(); X.setLang(x[0]); menu.classList.remove('on'); } })); });
    lb.onclick = function (e) { e.stopPropagation(); var open = !menu.classList.contains('on'); document.querySelectorAll('.pop').forEach(function (p) { p.classList.remove('on'); }); if (open) menu.classList.add('on'); };
    var wrap = h('span', { style: 'position:relative;display:inline-flex' }, lb, menu);
    theme.parentNode.insertBefore(wrap, theme);
    if (typeof PAL !== 'undefined') LANGS.forEach(function (x) { PAL.push(['Language: ' + x[1], 'setting', function () { X.setLang(x[0]); }]); });
  })();

  /* ------------------------------------------------------------------ pages */
  var ICONS = { chat: 'M4 5h16v11H8l-4 4z', inbox: 'M3 13l3-8h12l3 8v6H3zM3 13h5l1 3h6l1-3h5', steps: 'M4 6h6M4 12h10M4 18h14M14 4v4M18 10v4M20 16v4', models: 'M12 2a4 4 0 0 1 4 4v1h2a3 3 0 0 1 0 6h-1v4a3 3 0 0 1-3 3H10a3 3 0 0 1-3-3v-4H6a3 3 0 0 1 0-6h2V6a4 4 0 0 1 4-4z' };
  function addPage(k, label, sub) {
    var about = document.querySelector('.nav[data-v="about"]');
    var nav = h('button', { class: 'nav', 'data-v': k }); nav.dataset.v = k; nav.appendChild(svg(ICONS[k])); nav.appendChild(document.createTextNode(label));
    nav.onclick = function () { showView(k); };
    about.parentNode.insertBefore(nav, about);
    var page = h('div', { class: 'page' });
    var search = h('input', { class: 'in', id: 'dq-' + k, placeholder: 'Search...' }); search.setAttribute('aria-label', 'Search ' + label); search.style.width = '220px';
    search.oninput = function () { renderDash(k); };
    var pic = h('div', { class: 'pic' }); pic.appendChild(svg(ICONS[k]));
    page.appendChild(h('div', { class: 'ph' }, pic, h('div', { class: 'pt' }, h('h1', { class: 'h1', text: label }), h('p', { class: 'sub', text: sub })),
      h('div', { class: 'r' }, search, btn('Refresh', function () { loadDash(k); }))));
    var body = h('div', { id: 'd-' + k, class: 'dash-body' }); body.setAttribute('aria-live', 'polite'); page.appendChild(body);
    var main = h('main', { class: 'view', id: 'v-' + k }); main.setAttribute('aria-label', label); main.appendChild(page);
    var aboutView = $('v-about'); aboutView.parentNode.insertBefore(main, aboutView);
    if (DASH_SECTIONS.indexOf(k) < 0) DASH_SECTIONS.push(k);
    if (typeof PAL !== 'undefined') PAL.push(['Go to ' + label, 'page', function () { showView(k); }]);
    return nav;
  }
  window.DASH_RENDER = window.DASH_RENDER || {};
  if (typeof DEMO_DASH !== 'undefined') {          // ?demo=1: sample data for the new pages too
    var ago = function (s) { return new Date(Date.now() - s * 1000).toISOString(); };
    DEMO_DASH.chat = { items: [{ who: 'you', text: 'what is the weather', ts: ago(600) }, { who: 'flexie', text: 'It is **31\u00b0C** and clear in Chennai.', ts: ago(598) },
      { who: 'you', text: 'write a python hello world', ts: ago(300) }, { who: 'flexie', text: 'Here you go:\n```python\nprint("Hello, world!")\n```', ts: ago(297) }] };
    DEMO_DASH.inbox = { items: [{ kind: 'build', id: 'd2', build_kind: 'agent', title: 'Zomato-Style Food App', body: 'stopped before it finished', status: 'interrupted' },
      { kind: 'reminder', id: 1, title: 'stretch', body: 'overdue', status: 'overdue' }] };
    DEMO_DASH.steps = { items: [{ cmd: 'play lofi beats', ok: true, ms: 2400, intent: 'play_youtube', t: Date.now() / 1000 - 120, cards: [],
      steps: [{ n: 1, label: 'understand the request', status: 'ok', at: 0, end: 0.3 }, { n: 2, label: 'search YouTube', status: 'ok', at: 0.3, end: 1.6 }, { n: 3, label: 'start playback', status: 'ok', at: 1.6, end: 2.4 }] }] };
    DEMO_DASH.models = { active: 'groq', rate_limits: 12, items: [{ id: 'groq', label: 'Groq', model: 'qwen/qwen3', models: ['qwen/qwen3'], has_key: true, active: true, calls: 330, failed: 20, fail_rate: 0.06, avg_latency: 1.05, cost: 0.052 },
      { id: 'ollama', label: 'Ollama (on this PC)', model: 'qwen3:4b', models: ['qwen3:4b'], has_key: true, active: false, calls: 32, failed: 1, fail_rate: 0.03, avg_latency: 4.2, cost: 0 }] };
  }
  var navChat = addPage('chat', 'Chat', 'Your whole conversation with Flexie. Search it, attach a file, or hold the mic to talk.');
  var navInbox = addPage('inbox', 'Inbox', 'Everything waiting for you: approvals, failed builds, due reminders and unread mail.');
  addPage('steps', 'Agent steps', 'What Flexie did for each command: every step, how long it took and how it ended.');
  addPage('models', 'AI models', 'Each AI model’s real speed, failures and cost from the last 7 days. Switch with one click.');
  void navChat;

  /* ------------------------------------------------------------------ markdown-lite (text nodes only) */
  function inline(parent, text) {
    String(text).split(/(\*\*[^*]+\*\*|`[^`]+`)/).forEach(function (part) {
      if (/^\*\*[^*]+\*\*$/.test(part)) parent.appendChild(h('b', { text: part.slice(2, -2) }));
      else if (/^`[^`]+`$/.test(part)) parent.appendChild(h('code', { text: part.slice(1, -1) }));
      else if (part) parent.appendChild(document.createTextNode(part));
    });
  }
  function codeBlock(code) {
    var pre = h('pre', { text: code });
    var cp = btn('Copy', function () { if (navigator.clipboard) navigator.clipboard.writeText(code).then(function () { toast('Copied', '', 'var(--green)', 1500); }); }, 'cp');
    return h('div', { class: 'codeb' }, cp, pre);
  }
  function renderMd(text) {
    var box = h('div'), parts = String(text || '').split(/```[\w+#.-]*[^\n]*\n?/);
    parts.forEach(function (seg, i) {
      if (i % 2 === 1) { box.appendChild(codeBlock(seg.replace(/\n$/, ''))); return; }
      var ul = null;
      seg.split('\n').forEach(function (line, j, arr) {
        var m = line.match(/^\s*[-*•]\s+(.*)$/);
        if (m) { if (!ul) { ul = h('ul'); box.appendChild(ul); } var li = h('li'); inline(li, m[1]); ul.appendChild(li); return; }
        ul = null; var span = h('span'); inline(span, line.replace(/^#{1,6}\s+/, '')); box.appendChild(span); if (j < arr.length - 1) box.appendChild(document.createTextNode('\n'));
      });
    });
    return box;
  }
  X.renderMd = renderMd;

  /* ------------------------------------------------------------------ chat */
  var chatLive = [], chatAttach = null;
  function chatAdd(who, text) {
    var last = chatLive[chatLive.length - 1];
    if (who === 'flexie' && last && last.who === 'flexie' && Date.now() - last.at < 4000) { last.text += ' ' + text; last.at = Date.now(); }
    else chatLive.push({ who: who, text: String(text), at: Date.now(), ts: new Date().toISOString() });
    if (chatLive.length > 200) chatLive.shift();
    if ($('v-chat').classList.contains('on')) renderDash('chat');
  }
  X.chatAdd = chatAdd;
  function chatItems() {
    var base = ((DASH.chat && DASH.chat.items) || []).slice(), seen = {};
    base.forEach(function (m) { seen[m.who + '|' + m.text.slice(0, 80)] = 1; });
    chatLive.forEach(function (m) { if (!seen[m.who + '|' + m.text.slice(0, 80)]) base.push(m); });
    return base;
  }
  DASH_RENDER.chat = function (box) {
    var q = ($('dq-chat').value || '').trim().toLowerCase();
    var items = chatItems().filter(function (m) { return !q || m.text.toLowerCase().indexOf(q) >= 0; });
    var log = h('div', { class: 'chat-log', id: 'chatLog' });
    if (!items.length) log.appendChild(h('div', { class: 'empty' }, h('b', { text: q ? 'No messages match' : 'No conversation yet' }), q ? '' : 'Type below or hold the mic to talk.'));
    items.slice(-300).forEach(function (m) {
      var b = h('div', { class: 'msg ' + (m.who === 'you' ? 'you' : 'flexie') });
      b.appendChild(m.who === 'you' ? h('span', { text: m.text }) : renderMd(m.text));
      var when = m.ts ? new Date(String(m.ts).replace(' ', 'T') + (/Z|[+-]\d\d:?\d\d$/.test(m.ts) || m.at ? '' : 'Z')) : null;
      if (when && !isNaN(when)) b.appendChild(h('span', { class: 'when', text: when.toLocaleString(undefined, { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' }) }));
      log.appendChild(b);
    });
    var ta = h('textarea', { id: 'chatIn', placeholder: 'Message Flexie…  (Enter to send, Shift+Enter for a new line)' }); ta.setAttribute('aria-label', 'Message Flexie');
    var prev = X._chatDraft || ''; ta.value = prev; ta.oninput = function () { X._chatDraft = ta.value; };
    var file = h('input', { type: 'file', accept: '.txt,.md,.csv,.json,.log,.py,.js,.ts,.html,.css,.pdf,.docx,.png,.jpg,.jpeg,.webp,.bmp,.gif' }); file.style.display = 'none';
    var attLabel = h('span', { class: 'att', text: chatAttach ? '📎 ' + chatAttach.name : '' });
    file.onchange = function () { var f = file.files[0]; if (!f) return; if (f.size > 3 * 1024 * 1024) { toast('Too big', 'Attach files up to 3 MB.', 'var(--orange)'); return; } chatAttach = f; attLabel.textContent = '📎 ' + f.name; };
    var mic = btn('🎙 Hold to talk', null, 'hold', 'Hold to talk to Flexie (its own microphone); release when done');
    function pttOn(e) { if (e) e.preventDefault(); if (sendRaw('PTT:start')) mic.classList.add('on'); }
    function pttOff() { if (mic.classList.contains('on')) { mic.classList.remove('on'); sendRaw('PTT:stop'); } }
    mic.onmousedown = pttOn; mic.ontouchstart = pttOn; mic.onmouseup = mic.onmouseleave = mic.ontouchend = pttOff;
    var send = btn('Send', function () { chatSend(ta); }, 'pri');
    ta.onkeydown = function (e) { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); chatSend(ta); } };
    box.appendChild(h('div', { class: 'chat-wrap' }, log, h('div', { class: 'composer' }, btn('📎', function () { file.click(); }, '', 'Attach a file (text, PDF, Word or a picture, up to 3 MB)'), attLabel, file, ta, mic, send)));
    setTimeout(function () { log.scrollTop = log.scrollHeight; }, 0);
  };
  async function chatSend(ta) {
    var text = (ta.value || '').trim();
    if (chatAttach) {
      var f = chatAttach; chatAttach = null; var payload = { name: f.name, question: text };
      if (/\.(txt|md|csv|json|log|py|js|ts|html|css)$/i.test(f.name) && f.size < 200000) payload.text = (await f.text()).slice(0, 12000);
      else if (!online()) { toast('Not connected', 'Open the dashboard from Flexie to attach files.', 'var(--orange)'); return; }
      else {
        try {
          var r = await fetch('/upload', { method: 'POST', headers: { 'X-Flexie-Token': AUTH_TOKEN, 'X-File-Name': encodeURIComponent(f.name) }, body: f });
          if (!r.ok) { toast('Couldn’t attach it', r.status === 415 ? 'That file type isn’t supported.' : 'Upload failed (' + r.status + ').', 'var(--orange)'); return; }
          payload.path = (await r.json()).path;
        } catch (e) { toast('Couldn’t attach it', 'Flexie isn’t reachable.', 'var(--orange)'); return; }
      }
      if (sendRaw('CHAT_FILE:' + JSON.stringify(payload))) { chatAdd('you', '📎 ' + f.name + (text ? '\n' + text : '')); ta.value = ''; X._chatDraft = ''; }
      return;
    }
    if (!text) return;
    if (sendRaw(text)) { if (typeof rememberCmd === 'function') rememberCmd(text); chatAdd('you', text); ta.value = ''; X._chatDraft = ''; }
  }
  X.chatSend = chatSend;

  /* ------------------------------------------------------------------ inbox */
  var approvals = [], unreadMail = 0;
  function inboxCount() { return ((DASH.inbox && DASH.inbox.items) || []).length + approvals.length + (unreadMail > 0 ? 1 : 0); }
  function badge() {
    var n = inboxCount(), b = navInbox.querySelector('.nbadge');
    if (!n) { if (b) b.remove(); return; }
    if (!b) { b = h('span', { class: 'nbadge' }); navInbox.appendChild(b); }
    b.textContent = n > 99 ? '99+' : String(n);
  }
  X.inboxCount = inboxCount;
  function row(icon, title, body, acts) { var a = h('div', { class: 'acts' }); (acts || []).forEach(function (b) { if (b) a.appendChild(b); }); return h('div', { class: 'ibox-row' }, h('div', { class: 'ic', text: icon }), h('div', { class: 'tx' }, h('b', { text: title }), h('div', { class: 'small dim', text: body || '' })), a); }
  DASH_RENDER.inbox = function (box, d) {
    var q = ($('dq-inbox').value || '').trim().toLowerCase(), p = h('article', { class: 'panel' }), n = 0;
    function show(t) { return !q || String(t).toLowerCase().indexOf(q) >= 0; }
    approvals.forEach(function (a) {
      if (!show(a.action)) return; n++;
      p.appendChild(row('🛡', 'Approve: ' + a.action, 'Level ' + (a.level || '?') + ' · Flexie is waiting for you',
        [btn('Approve', function () { if (sendRaw(a.id ? 'APPROVE:' + a.id : 'APPROVE')) dropApproval(a.id); }, 'pri'), btn('Reject', function () { if (sendRaw(a.id ? 'REJECT:' + a.id : 'CANCEL')) dropApproval(a.id); }, 'danger')]));
    });
    if (unreadMail > 0 && show('mail email unread')) { n++; p.appendChild(row('✉', unreadMail + ' unread email' + (unreadMail === 1 ? '' : 's'), 'In your inbox', [cmdBtn('Summarize', 'summarize my unread emails', 'pri'), cmdBtn('Read latest', 'read the latest email')])); }
    ((d && d.items) || []).forEach(function (it) {
      if (!show(it.title + ' ' + it.body)) return; n++;
      if (it.kind === 'build') {
        var acts = [btn('Details', function () { openBuild(it.id); })];
        if (it.build_kind === 'flexie') { acts.unshift(btn('Fix it', function () { dashAct({ act: 'job_fix', id: it.id }); })); acts.unshift(btn('Resume', function () { dashAct({ act: 'job_resume', id: it.id }); }, 'pri')); }
        else acts.unshift(btn('Continue', function () { dashAct({ act: 'agent_continue', id: it.id }); }, 'pri'));
        p.appendChild(row('🛠', it.title, it.status + ' · ' + it.body, acts));
      } else if (it.kind === 'reminder') {
        p.appendChild(row('⏰', it.title, it.body, [cmdBtn('Snooze 10 min', 'remind me in 10 minutes to ' + it.title), cmdBtn('My reminders', 'what are my reminders')]));
      }
    });
    if (!n) { box.appendChild(h('div', { class: 'empty' }, h('b', { text: q ? 'Nothing matches' : 'All clear' }), q ? '' : 'Nothing needs you right now.')); badge(); return; }
    box.appendChild(p); badge();
  };
  function dropApproval(id) { approvals = approvals.filter(function (a) { return a.id !== id; }); badge(); if ($('v-inbox').classList.contains('on')) renderDash('inbox'); }

  /* ------------------------------------------------------------------ agent steps */
  DASH_RENDER.steps = function (box, d) {
    var items = dashFilter('steps', d.items || [], ['cmd', 'intent']);
    if (!items.length) { dashEmpty(box, 'Nothing recorded yet', 'Give Flexie a command; its steps show up here.'); return; }
    items.slice(0, 60).forEach(function (t) {
      var ms = Math.max(1, t.ms || 1), card = h('article', { class: 'panel turn' });
      var gantt = h('div', { class: 'gantt' });
      (t.steps || []).forEach(function (s) {
        var lane = h('div', { class: 'lane' }), bar = h('i', { class: s.status === 'failed' ? 'failed' : s.status === 'ok' ? 'ok' : '' });
        var start = Math.min(100, (s.at * 1000) / ms * 100), width = Math.max(1.5, ((s.end - s.at) * 1000) / ms * 100);
        bar.style.left = start + '%'; bar.style.width = Math.min(100 - start, width) + '%'; bar.title = s.label + ' · ' + s.status + ' · ' + (s.end - s.at).toFixed(2) + ' s';
        lane.appendChild(bar);
        gantt.appendChild(h('div', { class: 'row' }, h('span', { text: s.n + '. ' + s.label }), lane));
      });
      if (!(t.steps || []).length) gantt.appendChild(h('div', { class: 'small dim', text: 'Answered in one step.' }));
      (t.cards || []).forEach(function (c) { gantt.appendChild(h('div', { class: 'small', text: '🗂 ' + c })); });
      var head = h('div', { class: 'head' }, h('span', { class: 'tag ' + (t.ok ? 'done' : 'failed'), text: t.ok ? 'done' : 'failed' }), h('b', { text: t.cmd }),
        h('span', { class: 'small dim', text: (t.intent || '') + ' · ' + (ms / 1000).toFixed(1) + ' s · ' + whenTs(t.t) }));
      gantt.hidden = items.indexOf(t) > 4; head.onclick = function () { gantt.hidden = !gantt.hidden; };
      card.appendChild(head); card.appendChild(gantt); box.appendChild(card);
    });
  };

  /* ------------------------------------------------------------------ AI models */
  function pct(x) { return x == null ? '–' : Math.round(x * 100) + '%'; }
  DASH_RENDER.models = function (box, d) {
    var items = dashFilter('models', d.items || [], ['label', 'model', 'id']);
    box.appendChild(h('div', { class: 'row-actions', style: '' }, h('span', { class: 'pill' + (d.active === 'auto' ? '' : ' n'), text: d.active === 'auto' ? 'Automatic: Flexie picks a working model' : 'Fixed provider: ' + d.active }),
      d.active === 'auto' ? null : btn('Use automatic', function () { saveSettings({ active: 'auto' }); }),
      h('span', { class: 'small dim', text: (d.rate_limits || 0) + ' rate-limit hits in 14 days' })));
    var g = h('div', { class: 'dgrid' }); g.style.marginTop = '14px';
    items.forEach(function (m) {
      var sel = h('select'); sel.setAttribute('aria-label', 'Model for ' + m.label);
      (m.models || []).forEach(function (x) { var o = h('option', { text: x }); o.value = x; if (x === m.model) o.selected = true; sel.appendChild(o); });
      var good = m.fail_rate == null ? 1 : 1 - m.fail_rate, meter = h('div', { class: 'meter' }, h('i')); meter.firstChild.style.width = Math.round(good * 100) + '%';
      meter.firstChild.style.background = good > 0.9 ? 'var(--green)' : good > 0.7 ? 'var(--orange)' : 'var(--bad)';
      var use = m.has_key ? btn(m.active ? 'In use' : 'Use this', function () { var pl = { active: m.id }; if (sel.value && sel.value !== m.model) { pl.models = {}; pl.models[m.id] = sel.value; } saveSettings(pl); }, m.active ? '' : 'pri')
                          : btn('Add a key', function () { showView('settings'); if (typeof showSection === 'function') showSection('providers'); });
      if (m.active) use.disabled = true;
      sel.onchange = function () { if (m.active || m.has_key) { use.disabled = false; use.textContent = 'Use ' + sel.value.split('/').pop(); use.className = 'btn sm pri'; } };
      g.appendChild(h('article', { class: 'panel mcard' },
        h('div', { class: 'top' }, h('b', { text: m.label }), m.active ? h('span', { class: 'pill', text: 'active' }) : (m.has_key ? null : h('span', { class: 'pill n', text: 'no key' }))),
        h('div', { class: 'stats' }, h('div', {}, h('b', { text: String(m.calls || 0) }), 'calls'), h('div', {}, h('b', { text: m.avg_latency ? m.avg_latency + ' s' : '–' }), 'avg reply'),
          h('div', {}, h('b', { text: pct(m.fail_rate) }), 'failed'), h('div', {}, h('b', { text: '$' + (m.cost || 0).toFixed(3) }), 'cost')),
        h('div', { class: 'small dim', text: 'Success rate' }), meter, h('div', { style: 'margin:10px 0 8px' }, sel), use));
    });
    box.appendChild(g);
  };
  function saveSettings(pl) {
    if (typeof DEMO !== 'undefined' && DEMO) { toast('Demo mode', 'Nothing was saved.', 'var(--orange)'); return; }
    if (sendRaw('SAVE_SETTINGS:' + JSON.stringify(pl))) toast('Switching model', 'Flexie applies it at once.', 'var(--cyan)', 2500);
  }

  /* ------------------------------------------------------------------ build details: live log, files, preview */
  var ov = h('div', { class: 'xov', id: 'bdetail' }); ov.setAttribute('role', 'dialog'); ov.setAttribute('aria-modal', 'true');
  document.body.appendChild(ov);
  var cur = { id: null, tab: 'log', file: null, timer: null, data: null };
  function closeBuild() { ov.classList.remove('on'); clearInterval(cur.timer); cur.id = null; }
  ov.onclick = function (e) { if (e.target === ov) closeBuild(); };
  async function openBuild(id) { cur.id = id; cur.file = null; cur.tab = 'log'; ov.classList.add('on'); await refreshBuild(); clearInterval(cur.timer); cur.timer = setInterval(function () { if (cur.data && cur.data.build && /running|starting|queued|pending/.test(cur.data.build.status)) refreshBuild(); }, 3000); }
  X.openBuild = openBuild;
  async function refreshBuild() {
    if (!cur.id) return;
    var d = await getDash('build_detail', { id: cur.id });
    if (!d && typeof DEMO !== 'undefined' && DEMO) d = { build: { title: 'Demo build', status: 'done', id: cur.id }, log: [{ n: 1, phase: 'scaffold', status: 'done', output: 'Created 6 files', error: '' }], items: [{ path: 'app.py', size: 1200, mtime: Date.now() / 1000 }] };
    cur.data = d; drawBuild();
  }
  X.refreshBuild = refreshBuild;
  function drawBuild() {
    var d = cur.data, box = h('div', { class: 'xbox' });
    ov.replaceChildren(box);
    if (!d || !d.build) { box.appendChild(h('div', { class: 'xhead' }, h('h3', { text: 'Build' }), btn('Close', closeBuild))); dashEmpty(box, (d && d.note) || 'Flexie isn’t answering', ''); return; }
    var b = d.build;
    box.appendChild(h('div', { class: 'xhead' }, h('h3', { text: b.title || 'Build' }), h('span', { class: 'tag st-' + b.status, text: b.status }),
      b.folder ? btn('Open folder', function () { sendRaw('open folder ' + b.folder); }) : null, btn('Refresh', refreshBuild), btn('Close', closeBuild)));
    var tabs = h('div', { class: 'xtabs' }); tabs.setAttribute('role', 'tablist');
    [['log', 'Live log'], ['files', 'Files (' + (d.items || []).length + ')'], ['preview', 'Preview']].forEach(function (t) {
      var tb = btn(t[1], function () { cur.tab = t[0]; drawBuild(); }); tb.setAttribute('role', 'tab'); tb.setAttribute('aria-selected', cur.tab === t[0] ? 'true' : 'false'); tabs.appendChild(tb);
    });
    box.appendChild(tabs);
    if (cur.tab === 'log') {
      if (!(d.log || []).length) dashEmpty(box, 'No log yet', '');
      (d.log || []).forEach(function (l) {
        var blk = h('div', { class: 'phase-log' }, h('div', {}, h('span', { class: 'tag ' + l.status, text: l.status }), ' ', h('b', { text: l.n + '. ' + String(l.phase).replace(/_/g, ' ') })));
        if (l.output) blk.appendChild(h('pre', { text: l.output }));
        if (l.error) blk.appendChild(h('pre', { class: 'err', text: l.error }));
        box.appendChild(blk);
      });
    } else if (cur.tab === 'files') {
      if (!d.folder_exists) { dashEmpty(box, 'The project folder is gone', ''); return; }
      var newest = Math.max.apply(null, (d.items || []).map(function (f) { return f.mtime; }).concat([0]));
      var tree = h('div', { class: 'tree' }), view = h('div', {}, h('div', { class: 'empty' }, h('b', { text: 'Pick a file' }), 'Files changed in the last 10 minutes are marked new.'));
      (d.items || []).forEach(function (f) {
        var depth = (f.path.match(/\//g) || []).length, fb = h('button', { type: 'button' }, h('span', { text: ' '.repeat(depth * 3) + f.path.split('/').pop() }));
        if (newest - f.mtime < 600) fb.appendChild(h('span', { class: 'new', text: 'NEW' }));
        fb.title = f.path + ' · ' + f.size + ' bytes'; if (cur.file === f.path) fb.className = 'sel';
        fb.onclick = async function () { cur.file = f.path; tree.querySelectorAll('button').forEach(function (x) { x.classList.toggle('sel', x === fb); }); view.replaceChildren(h('div', { class: 'small dim', text: 'Loading…' }));
          var r = await getDash('build_file', { id: cur.id, path: f.path });
          view.replaceChildren(h('div', { class: 'small dim', text: f.path + (r && r.truncated ? ' (first 200 KB)' : '') }), r && r.text != null ? codeBlock(r.text) : h('div', { class: 'empty' }, h('b', { text: (r && r.note) || 'Couldn’t open it' }))); };
        tree.appendChild(fb);
      });
      box.appendChild(h('div', { class: 'flist' }, tree, view));
    } else {
      if (!d.preview) { dashEmpty(box, 'No page to preview', 'This project has no index.html. Open the folder or ask Flexie to run it.'); box.appendChild(cmdBtn('Run the project', 'run the project', 'pri')); return; }
      box.appendChild(h('div', { class: 'small dim', text: d.preview + ' shown on its own (sandboxed). Pictures and scripts in other files need the app to run: use “Run the project”.' }));
      var frame = h('iframe', { class: 'pframe', title: 'Preview of ' + d.preview }); frame.setAttribute('sandbox', 'allow-scripts allow-forms');
      box.appendChild(frame); box.appendChild(h('div', { class: 'row-actions', style: 'margin-top:10px' }, cmdBtn('Run the project', 'run the project', 'pri')));
      getDash('build_file', { id: cur.id, path: d.preview }).then(function (r) { if (r && r.text != null) frame.src = URL.createObjectURL(new Blob([r.text], { type: 'text/html' })); });
    }
  }
  if (typeof renderBuilds === 'function') {
    var origBuilds = renderBuilds;
    DASH_RENDER.builds = function (box, d) {
      origBuilds(box, d);
      box.querySelectorAll('article.bcard[data-id]').forEach(function (card) {
        var acts = card.querySelector('.row-actions') || card; acts.appendChild(btn('Details', function () { openBuild(card.dataset.id); }, '', 'Live log, files and preview'));
      });
    };
  }

  /* ------------------------------------------------------------------ live events from Flexie */
  var lastCmd = '';
  window.flexieTag = function (tag, val) {
    var data = null; if (/^[{[]/.test(val)) { try { data = JSON.parse(val); } catch (e) { data = null; } }
    if (tag === 'TURN' && data && data.phase === 'start') { if (data.cmd && data.cmd !== lastCmd) { lastCmd = data.cmd; chatAdd('you', data.cmd); } }
    else if (tag === 'TURN' && data) { lastCmd = ''; if (!data.ok) sound('error'); if ($('v-steps').classList.contains('on')) setTimeout(function () { loadDash('steps', true); }, 400); }
    else if (tag === 'SAY') { chatAdd('flexie', val); sound('reply'); }
    else if (tag === 'APPROVAL_REQUEST' && data) { approvals = approvals.filter(function (a) { return a.id !== data.id; }); approvals.push(data); badge(); if ($('v-inbox').classList.contains('on')) renderDash('inbox'); sound('note'); }
    else if (tag === 'APPROVAL_RESOLVED') { approvals = approvals.slice(0, -1); badge(); if ($('v-inbox').classList.contains('on')) renderDash('inbox'); }
    else if (tag === 'MAIL_COUNT') { unreadMail = parseInt(val, 10) || 0; badge(); }
    else if (/^JOB_/.test(tag) || tag === 'CODING_AGENT') { if (cur.id) refreshBuild(); if (/JOB_(DONE|FAILED)/.test(tag)) getDash('inbox').then(function (d) { if (d) { DASH.inbox = d; badge(); } }); }
    else if (tag === 'SETTINGS_SAVED' && $('v-models').classList.contains('on')) loadDash('models', true);
    else if ((tag === 'LEVEL' || tag === 'PARTIAL') && X.wizardEvent) X.wizardEvent(tag, val, data);
    if (tag === 'TURN' && data && data.phase === 'start' && X.wizardEvent) X.wizardEvent(tag, val, data);
  };

  /* ------------------------------------------------------------------ sounds (WebAudio, off by default here) */
  var actx = null;
  function sound(kind) {
    if (!LS.get('flexieDashSounds', false) || document.hidden === false && kind === 'reply' && !document.hasFocus()) return;
    try {
      actx = actx || new (window.AudioContext || window.webkitAudioContext)();
      var f = { reply: [784, 1046], error: [330, 247], note: [1046], test: [880, 1175] }[kind] || [880];
      f.forEach(function (hz, i) { var o = actx.createOscillator(), g = actx.createGain(), t = actx.currentTime + i * 0.13; o.frequency.value = hz; g.gain.setValueAtTime(0.0001, t); g.gain.exponentialRampToValueAtTime(0.15, t + 0.01); g.gain.exponentialRampToValueAtTime(0.0001, t + 0.13); o.connect(g); g.connect(actx.destination); o.start(t); o.stop(t + 0.14); });
    } catch (e) { /* no audio */ }
  }
  X.sound = sound;

  /* ------------------------------------------------------------------ settings rows: language + sounds + install */
  (function () {
    var anchor = $('dTheme'); if (!anchor) return; var holder = anchor.closest('.disp-row'); if (!holder) return;
    var sel = h('select', { class: 'in', id: 'dLang' }); sel.setAttribute('aria-label', 'Language'); sel.style.width = '200px'; sel.style.flex = 'none';
    [['en', 'English'], ['ta', 'தமிழ் (Tamil)'], ['hi', 'हिन्दी (Hindi)']].forEach(function (x) { var o = h('option', { text: x[1] }); o.value = x[0]; if (LS.get('flexieLang', 'en') === x[0]) o.selected = true; sel.appendChild(o); });
    sel.onchange = function () { X.setLang(sel.value); };
    var snd = h('div', { class: 'seg', id: 'dSounds' }); [['1', 'On'], ['', 'Off']].forEach(function (x) { var b = h('button', { type: 'button', text: x[1] }); b.dataset.v = x[0]; b.setAttribute('aria-pressed', String(!!x[0] === !!LS.get('flexieDashSounds', false))); b.onclick = function () { LS.set('flexieDashSounds', !!x[0]); snd.querySelectorAll('button').forEach(function (y) { y.setAttribute('aria-pressed', String(y === b)); }); if (x[0]) sound('test'); }; snd.appendChild(b); });
    var after = holder;
    [[h('div', {}, h('b', { text: 'Language' }), h('div', { class: 'small dim', text: 'Menu and button labels. Flexie still understands you in any language.' })), sel],
     [h('div', {}, h('b', { text: 'Sounds' }), h('div', { class: 'small dim', text: 'A soft chime here when Flexie replies or something fails.' })), snd],
     [h('div', {}, h('b', { text: 'Setup' }), h('div', { class: 'small dim', text: 'Run the first-time setup again (mic, wake word, voice, AI key, theme).' })), btn('Run setup', function () { X.wizard(true); })]]
      .forEach(function (r) { var div = h('div', { class: 'disp-row' }, r[0], r[1]); after.parentNode.insertBefore(div, after.nextSibling); after = div; });
  })();

  /* ------------------------------------------------------------------ customisable home */
  (function () {
    var grid = document.querySelector('#v-home .home-grid'); if (!grid) return;
    var SIZES = ['c4', 'c6', 'c8', 'c12'];
    Array.prototype.forEach.call(grid.children, function (a, i) { a.dataset.wid = 'w' + i; a.dataset.orig = (a.className.match(/\bc(3|4|5|6|7|8|12)\b/) || ['c4'])[0]; });
    function widgets() { return Array.prototype.slice.call(grid.children).filter(function (a) { return a.dataset.wid; }); }
    function title(a) { var t = a.querySelector('h3'); return t ? t.textContent.trim().slice(0, 30) : (a.getAttribute('aria-label') || a.dataset.wid); }
    function current() { var L = { order: [], hidden: [], size: {} }; widgets().forEach(function (a) { L.order.push(a.dataset.wid); if (a.hidden) L.hidden.push(a.dataset.wid); var c = (a.className.match(/\bc(3|4|5|6|7|8|12)\b/) || [a.dataset.orig])[0]; if (c !== a.dataset.orig) L.size[a.dataset.wid] = c; }); return L; }
    function setSize(a, c) { a.className = a.className.replace(/\bc(3|4|5|6|7|8|12)\b/g, '').trim() + ' ' + c; }
    function apply(L) {
      L = L || { order: [], hidden: [], size: {} }; var byId = {}; widgets().forEach(function (a) { byId[a.dataset.wid] = a; });
      (L.order || []).forEach(function (id) { if (byId[id]) grid.appendChild(byId[id]); });
      widgets().forEach(function (a) { a.hidden = (L.hidden || []).indexOf(a.dataset.wid) >= 0; setSize(a, (L.size || {})[a.dataset.wid] || a.dataset.orig); });
      drawBar(); if (typeof drawAll === 'function') setTimeout(drawAll, 30);
    }
    function save() { LS.set('flexieHome', current()); drawBar(); }
    X.homeLayout = current; X.applyHome = apply;
    var bar = h('div', { class: 'home-bar', id: 'homeBar' }); grid.parentNode.insertBefore(bar, grid);
    function drawBar() {
      bar.replaceChildren(h('b', { text: 'Customize Home:' }), h('span', { class: 'small dim', text: 'drag panels, ↕ size, ✕ hide.' }));
      widgets().filter(function (a) { return a.hidden; }).forEach(function (a) { bar.appendChild(btn('+ ' + title(a), function () { a.hidden = false; save(); })); });
      var layouts = LS.get('flexieHomeLayouts', {}), sel = h('select', { class: 'in' }); sel.appendChild(h('option', { text: 'Saved layouts…' }));
      Object.keys(layouts).forEach(function (n) { var o = h('option', { text: n }); o.value = n; sel.appendChild(o); });
      sel.onchange = function () { if (layouts[sel.value]) { apply(layouts[sel.value]); save(); toast('Layout loaded', sel.value, 'var(--green)', 1800); } };
      bar.appendChild(sel);
      bar.appendChild(btn('Save as…', function () { var n = (prompt('Name this layout') || '').trim().slice(0, 30); if (!n) return; var all = LS.get('flexieHomeLayouts', {}); all[n] = current(); LS.set('flexieHomeLayouts', all); drawBar(); toast('Layout saved', n, 'var(--green)', 1800); }));
      bar.appendChild(btn('Reset', function () { LS.set('flexieHome', null); widgets().sort(function (a, b) { return +a.dataset.wid.slice(1) - +b.dataset.wid.slice(1); }).forEach(function (a) { grid.appendChild(a); }); apply(null); }));
      bar.appendChild(btn('Done', function () { document.body.classList.remove('home-edit'); widgets().forEach(function (a) { a.draggable = false; }); }, 'pri'));
    }
    var dragging = null;
    widgets().forEach(function (a) {
      var tools = h('div', { class: 'wtools' },
        h('button', { type: 'button', text: '↕', title: 'Change width', onclick: function () { var c = (a.className.match(/\bc(3|4|5|6|7|8|12)\b/) || ['c4'])[0], i = SIZES.indexOf(c); setSize(a, SIZES[(i + 1) % SIZES.length]); save(); if (typeof drawAll === 'function') setTimeout(drawAll, 30); } }),
        h('button', { type: 'button', text: '✕', title: 'Hide this panel', onclick: function () { a.hidden = true; save(); } }));
      a.appendChild(tools);
      a.addEventListener('dragstart', function (e) { dragging = a; e.dataTransfer.effectAllowed = 'move'; });
      a.addEventListener('dragover', function (e) { if (dragging && dragging !== a) { e.preventDefault(); a.classList.add('drag-over'); } });
      a.addEventListener('dragleave', function () { a.classList.remove('drag-over'); });
      a.addEventListener('drop', function (e) { e.preventDefault(); a.classList.remove('drag-over'); if (!dragging || dragging === a) return; var rect = a.getBoundingClientRect(); grid.insertBefore(dragging, e.clientX > rect.left + rect.width / 2 ? a.nextSibling : a); dragging = null; save(); });
    });
    var wr = document.querySelector('#v-home .welcome .r');
    if (wr) wr.appendChild(btn('Customize', function () { var on = !document.body.classList.contains('home-edit'); document.body.classList.toggle('home-edit', on); widgets().forEach(function (a) { a.draggable = on; }); drawBar(); }, '', 'Rearrange, resize or hide Home panels'));
    apply(LS.get('flexieHome', null));
  })();

  /* ------------------------------------------------------------------ shortcuts overlay (?) and g-sequences */
  var SHORT = [['Ctrl+K', 'Command palette: find any page or command'], ['?', 'This list'], ['g then h', 'Home'], ['g then c', 'Chat'], ['g then i', 'Inbox'], ['g then b', 'Builds'],
    ['g then m', 'AI models'], ['g then t', 'Agent steps'], ['g then s', 'Settings'], ['/', 'Chat: jump to the message box'], ['Enter / Shift+Enter', 'Chat: send / new line'], ['Esc', 'Close any dialog'],
    ['Alt+Space (on the PC)', 'Flexie Spotlight from anywhere'], ['Ctrl+Alt+Space (hold)', 'Push to talk'], ['Ctrl+Alt+S', 'Snip and ask']];
  X.SHORTCUTS = SHORT;
  var kov = h('div', { class: 'xov', id: 'kbdHelp' }); kov.setAttribute('role', 'dialog'); kov.setAttribute('aria-label', 'Keyboard shortcuts'); document.body.appendChild(kov);
  function showKeys() { var grid = h('div', { class: 'kbd-grid' }); SHORT.forEach(function (s) { grid.appendChild(h('kbd', { text: s[0] })); grid.appendChild(h('span', { text: s[1] })); }); kov.replaceChildren(h('div', { class: 'xbox', style: 'width:min(620px,100%)' }, h('div', { class: 'xhead' }, h('h3', { text: 'Keyboard shortcuts' }), btn('Close', function () { kov.classList.remove('on'); })), grid)); kov.classList.add('on'); }
  X.showKeys = showKeys;
  kov.onclick = function (e) { if (e.target === kov) kov.classList.remove('on'); };
  var gWait = 0;
  document.addEventListener('keydown', function (e) {
    var tgt = e.target, typing = tgt && (tgt.tagName === 'INPUT' || tgt.tagName === 'TEXTAREA' || tgt.tagName === 'SELECT' || tgt.isContentEditable);
    if (e.key === 'Escape') { if (kov.classList.contains('on')) kov.classList.remove('on'); else if (ov.classList.contains('on')) closeBuild(); return; }
    if (typing || e.ctrlKey || e.metaKey || e.altKey) return;
    if (e.key === '?') { e.preventDefault(); showKeys(); return; }
    if (e.key === '/' && $('v-chat').classList.contains('on') && $('chatIn')) { e.preventDefault(); $('chatIn').focus(); return; }
    if (e.key === 'g') { gWait = Date.now(); return; }
    if (gWait && Date.now() - gWait < 1200) { var m = { h: 'home', c: 'chat', i: 'inbox', b: 'builds', m: 'models', t: 'steps', s: 'settings' }[e.key]; gWait = 0; if (m) { e.preventDefault(); showView(m); } }
  });
  if (typeof PAL !== 'undefined') { PAL.push(['Keyboard shortcuts', 'help', showKeys]); PAL.push(['Run first-time setup', 'help', function () { X.wizard(true); }]); }

  /* ------------------------------------------------------------------ first-run setup wizard */
  var wov = h('div', { class: 'xov', id: 'wizard' }); wov.setAttribute('role', 'dialog'); wov.setAttribute('aria-label', 'Set up Flexie'); document.body.appendChild(wov);
  var W = { i: 0, heard: '', level: 0 };
  var STEPS = [
    ['Welcome to Flexie', function (b) { b.appendChild(h('p', { text: 'Five quick checks so Flexie hears you and answers well: microphone, wake word, voice, an AI key and the look. You can skip any of them and run this again from Settings.' })); }],
    ['Microphone', function (b) { b.appendChild(h('p', { text: 'Say anything. The bar shows what Flexie’s own microphone hears.' })); var l = h('div', { class: 'lvl' }, h('i', { id: 'wzLvl' })); b.appendChild(l); b.appendChild(h('div', { class: 'small dim', id: 'wzHeard', text: W.heard ? 'Heard: ' + W.heard : 'Waiting for sound… (if the bar never moves, check the Windows microphone settings)' })); }],
    ['Wake word', function (b) { b.appendChild(h('p', { text: 'Say: “Flexie, what time is it?”' })); b.appendChild(h('div', { class: 'pill' + (W.cmd ? '' : ' n'), id: 'wzCmd', text: W.cmd ? '✓ Flexie heard: ' + W.cmd : 'Listening for the wake word…' })); b.appendChild(h('p', { class: 'small dim', text: 'Tip: you can also hold Ctrl+Alt+Space and talk without the wake word.' })); }],
    ['Voice', function (b) { b.appendChild(h('p', { text: 'Flexie speaks its answers. Test it, or turn the voice off and read answers on screen instead.' })); b.appendChild(h('div', { class: 'row-actions' }, btn('Test the voice', function () { ask('say hello, I can hear you'); }, 'pri'), btn('Voice off', function () { sendRaw('VOICE_MUTE:1'); toast('Voice off', 'Answers appear on screen.', 'var(--cyan)', 2000); }), btn('Voice on', function () { sendRaw('VOICE_MUTE:0'); }))); }],
    ['AI key', function (b) {
      var have = typeof snap !== 'undefined' && snap && snap.providers ? snap.providers.filter(function (p) { return p.has_key; }).map(function (p) { return p.label; }) : [];
      b.appendChild(h('p', { text: have.length ? 'Ready: ' + have.join(', ') + '. Flexie also runs offline with Ollama.' : 'No AI key yet. A free Groq or Gemini key makes Flexie much smarter; without one it uses Ollama on this PC.' }));
      b.appendChild(btn(have.length ? 'Manage keys' : 'Add a key', function () { wov.classList.remove('on'); showView('settings'); if (typeof showSection === 'function') showSection('providers'); }, have.length ? '' : 'pri'));
    }],
    ['Look', function (b) {
      b.appendChild(h('p', { text: 'Pick a theme and the language for menus.' }));
      var row = h('div', { class: 'row-actions' }); [['dark', 'Dark'], ['light', 'Light'], ['system', 'Follow Windows']].forEach(function (t) { row.appendChild(btn(t[1], function () { if (typeof setDisplay === 'function') setDisplay('theme', t[0]); })); });
      b.appendChild(row); var lr = h('div', { class: 'row-actions', style: 'margin-top:10px' }); [['en', 'English'], ['ta', 'தமிழ்'], ['hi', 'हिन्दी']].forEach(function (l) { lr.appendChild(btn(l[1], function () { X.setLang(l[0]); var s = $('dLang'); if (s) s.value = l[0]; })); }); b.appendChild(lr);
    }]
  ];
  function drawWizard() {
    var s = STEPS[W.i], body = h('div', { class: 'wiz-body' }), bar = h('div', { class: 'wiz-steps' });
    STEPS.forEach(function (_, i) { bar.appendChild(h('i', { class: i <= W.i ? 'on' : '' })); });
    s[1](body);
    var foot = h('div', { class: 'wiz-foot' }, btn('Skip setup', finish), W.i ? btn('Back', function () { W.i--; drawWizard(); }) : null,
      btn(W.i === STEPS.length - 1 ? 'Finish' : 'Next', function () { if (W.i === STEPS.length - 1) finish(); else { W.i++; drawWizard(); } }, 'pri'));
    wov.replaceChildren(h('div', { class: 'xbox', style: 'width:min(620px,100%)' }, bar, h('h3', { text: (W.i + 1) + '. ' + s[0] }), body, foot));
  }
  function finish() { LS.set('flexieSetupDone', Date.now()); wov.classList.remove('on'); toast('All set', 'Run setup again any time from Settings.', 'var(--green)', 2500); }
  X.wizard = function (force) { if (!force && (LS.get('flexieSetupDone', 0) || (typeof DEMO !== 'undefined' && DEMO))) return false; W = { i: 0, heard: '', level: 0, cmd: '' }; drawWizard(); wov.classList.add('on'); return true; };
  X.wizardEvent = function (tag, val, data) {
    if (!wov.classList.contains('on')) return;
    if (tag === 'LEVEL') { var lv = $('wzLvl'); if (lv) lv.style.width = Math.min(100, Math.round((parseFloat(val) || 0) * 100)) + '%'; }
    else if (tag === 'PARTIAL') { var t = String(val).trim(); if (t && !/^listening/i.test(t)) { W.heard = t; var e = $('wzHeard'); if (e) e.textContent = 'Heard: ' + t; } }
    else if (tag === 'TURN' && data && data.cmd) { W.cmd = data.cmd; var c = $('wzCmd'); if (c) { c.textContent = '✓ Flexie heard: ' + data.cmd; c.className = 'pill'; } }
  };
  wov.addEventListener('keydown', function (e) { if (e.key === 'Escape') finish(); });

  /* ------------------------------------------------------------------ installable app (PWA) */
  var installEvt = null;
  if ('serviceWorker' in navigator && /^https?:$/.test(location.protocol) && !(typeof DEMO !== 'undefined' && DEMO)) {
    navigator.serviceWorker.register('/sw.js', { scope: '/' }).catch(function () { /* not installable here */ });
  }
  window.addEventListener('beforeinstallprompt', function (e) {
    e.preventDefault(); installEvt = e;
    if (typeof PAL !== 'undefined') PAL.push(['Install Flexie as an app', 'app', function () { X.install(); }]);
    var r = document.querySelector('#v-home .welcome .r'); if (r && !$('installBtn')) { var b = btn('Install app', function () { X.install(); }, '', 'Open the dashboard in its own window with a taskbar icon'); b.id = 'installBtn'; r.appendChild(b); }
  });
  X.install = function () { if (!installEvt) { toast('Install', 'Use the browser menu: Apps → Install this site as an app.', 'var(--cyan)', 5000); return; } installEvt.prompt(); installEvt.userChoice.then(function () { installEvt = null; var b = $('installBtn'); if (b) b.remove(); }); };

  /* ------------------------------------------------------------------ start */
  X.setLang(LS.get('flexieLang', 'en'));
  if (online()) { getDash('inbox').then(function (d) { if (d) { DASH.inbox = d; badge(); } }); }
  setTimeout(function () { X.wizard(false); }, 1200);
})();
