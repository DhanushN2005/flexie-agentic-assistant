"use strict";
/* Flexie mobile client. Talks only to the gateway that served this page (same origin).
   Everything coming from the PC is rendered with textContent only (never parsed as HTML). */
(() => {
  const $ = (id) => document.getElementById(id);
  const TOKEN_KEY = "flexie_token", TTS_KEY = "flexie_tts";
  const state = { token: localStorage.getItem(TOKEN_KEY) || "", me: null, ws: null, wsTry: 0, wsTimer: null,
                  live: null, pending: null, online: false, stopped: false, recog: null };

  // ── helpers ──
  async function api(path, opts = {}) {
    const headers = { "Content-Type": "application/json" };
    if (state.token) headers.Authorization = "Bearer " + state.token;
    let res;
    try { res = await fetch(path, { ...opts, headers }); }
    catch (e) { const err = new Error("Can't reach the gateway. Is Tailscale on?"); err.network = true; throw err; }
    let body = null;
    try { body = await res.json(); } catch (e) { /* no body */ }
    if (!res.ok) {
      const err = new Error((body && body.detail) || ("Error " + res.status));
      err.status = res.status;
      throw err;
    }
    return body;
  }
  const show = (el, on) => { el.hidden = !on; };
  function banner(text, bad) {
    const b = $("banner");
    if (!text) { show(b, false); return; }
    b.textContent = text; b.classList.toggle("bad", !!bad); show(b, true);
  }
  function addMsg(text, kind) {
    const el = document.createElement("div");
    el.className = "msg " + kind;
    el.textContent = text;
    const log = $("log");
    log.appendChild(el);
    while (log.children.length > 200) log.removeChild(log.firstChild);
    log.scrollTop = log.scrollHeight;
    return el;
  }
  function setOrb(name) { $("orb").className = "orb " + (name || ""); }
  function fmtDate(ts) { return ts ? new Date(ts * 1000).toLocaleDateString() : "-"; }

  // ── screens ──
  function showPair() {
    stopStream();
    show($("view-app"), false); show($("view-pair"), true);
    $("pair-name").value = $("pair-name").value || (/Android/i.test(navigator.userAgent) ? "My Android phone" : "My phone");
  }
  function showApp() {
    show($("view-pair"), false); show($("view-app"), true);
    const view = state.me && state.me.role === "view";
    show($("role-badge"), view);
    show($("composer"), !view); show($("chips"), !view);
    $("set-name").textContent = state.me.name;
    $("set-role").textContent = view ? "View only" : "Full control";
    $("set-expires").textContent = fmtDate(state.me.expires);
    startStream(); refreshStatus();
  }
  function logoutLocal(message) {
    state.token = ""; state.me = null; localStorage.removeItem(TOKEN_KEY);
    showPair();
    if (message) { const e = $("pair-error"); e.textContent = message; show(e, true); }
  }

  // ── pairing ──
  $("pair-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const btn = $("pair-btn"), err = $("pair-error");
    show(err, false); btn.disabled = true;
    try {
      const r = await api("/m/pair", { method: "POST",
        body: JSON.stringify({ code: $("pair-code").value, device_name: $("pair-name").value }) });
      state.token = r.token; localStorage.setItem(TOKEN_KEY, r.token);
      $("pair-code").value = "";
      state.me = await api("/m/me");
      showApp();
    } catch (e) { err.textContent = e.message; show(err, true); }
    finally { btn.disabled = false; }
  });

  // ── live stream ──
  function startStream() {
    stopStream(); state.stopped = false;
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    const ws = new WebSocket(proto + "//" + location.host + "/m/stream");
    state.ws = ws;
    ws.onopen = () => ws.send(JSON.stringify({ auth: state.token }));
    ws.onmessage = (m) => { let d; try { d = JSON.parse(m.data); } catch (e) { return; } onStream(d); };
    ws.onclose = (ev) => {
      if (state.ws !== ws || state.stopped) return;
      state.ws = null;
      if (ev.code === 4001) { logoutLocal("This phone was unpaired on the PC. Pair again."); return; }
      if (ev.code === 4003) { banner("Mobile access is switched off on the PC.", true); return; }
      setOnline(false);
      const wait = Math.min(15000, 1000 * 2 ** state.wsTry++);
      state.wsTimer = setTimeout(startStream, wait);
    };
    ws.onerror = () => { try { ws.close(); } catch (e) { /* ignore */ } };
  }
  function stopStream() {
    state.stopped = true; clearTimeout(state.wsTimer);
    if (state.ws) { const w = state.ws; state.ws = null; try { w.close(); } catch (e) { /* ignore */ } }
  }
  function onStream(d) {
    if (d.type === "hello") {
      state.wsTry = 0; banner("");
      $("log").textContent = "";
      (d.history || []).forEach((e) => { if (e.tag === "SAY") addMsg(e.value, "bot"); });
      setPending(d.pending_approval);
      const last = (d.history || []).filter((e) => e.tag === "STATE").pop();
      setOrb(last && last.value);
    } else if (d.type === "event") {
      handleEvent(d.tag, d.value);
    }
  }
  function handleEvent(tag, value) {
    if (tag === "STATE") { setOrb(value); $("status-line").textContent = value.toLowerCase(); }
    else if (tag === "STREAM") {
      if (!state.live) state.live = addMsg("", "bot live");
      state.live.textContent += value; $("log").scrollTop = $("log").scrollHeight;
    } else if (tag === "SAY") {
      if (state.live) { state.live.textContent = value; state.live.classList.remove("live"); state.live = null; }
      else addMsg(value, "bot");
      speak(value);
    } else if (tag === "MODE") { $("status-line").textContent = "mode: " + value; }
    else if (tag === "APPROVAL_REQUEST") { let p = null; try { p = JSON.parse(value); } catch (e) { /* ignore */ } setPending(p); notify(p); }
    else if (tag === "APPROVAL_RESOLVED") { setPending(null); addMsg("Action " + value, "sys"); }
  }

  // ── approvals ──
  function setPending(p) {
    state.pending = p && p.id ? p : null;
    const view = state.me && state.me.role === "view";
    show($("approval"), !!state.pending);
    if (state.pending) {
      $("approval-text").textContent = String(state.pending.action || "An action") + " (" + (state.pending.level || "needs approval") + ")";
    }
    show($("btn-approve"), !view); show($("btn-reject"), !view);
  }
  function notify(p) {
    if (navigator.vibrate) navigator.vibrate([120, 60, 120]);
    if (document.hidden && "Notification" in window && Notification.permission === "granted" && p) {
      try { new Notification("Flexie needs approval", { body: String(p.action || ""), icon: "/icon-192.png" }); } catch (e) { /* ignore */ }
    }
  }
  async function resolve(kind) {
    if (!state.pending) return;
    try {
      await api("/m/" + kind, { method: "POST", body: JSON.stringify({ request_id: state.pending.id }) });
      setPending(null);
    } catch (e) { addMsg(e.message, "sys"); }
  }
  $("btn-approve").addEventListener("click", () => resolve("approve"));
  $("btn-reject").addEventListener("click", () => resolve("reject"));

  // ── commands ──
  async function sendCommand(text) {
    text = (text || "").trim();
    if (!text) return;
    addMsg(text, "me");
    if ("Notification" in window && Notification.permission === "default") Notification.requestPermission().catch(() => {});
    try { await api("/m/command", { method: "POST", body: JSON.stringify({ command: text }) }); }
    catch (e) {
      if (e.status === 401) { logoutLocal("Session expired. Pair again."); return; }
      addMsg(e.status === 502 ? "Flexie isn't reachable on your PC. Is it running?" : e.message, "sys");
    }
  }
  $("composer").addEventListener("submit", (ev) => {
    ev.preventDefault();
    const i = $("input"); const t = i.value; i.value = ""; sendCommand(t);
  });
  $("chips").addEventListener("click", (ev) => { const c = ev.target.dataset && ev.target.dataset.cmd; if (c) sendCommand(c); });

  // ── voice ──
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (SR) {
    show($("mic"), true);
    $("mic").addEventListener("click", () => {
      if (state.recog) { state.recog.stop(); return; }
      const r = new SR(); state.recog = r;
      r.lang = navigator.language || "en-US"; r.interimResults = true; r.continuous = false;
      let finalText = "";
      r.onresult = (e) => {
        let t = ""; for (const res of e.results) { t += res[0].transcript; if (res.isFinal) finalText = t; }
        $("input").value = t;
      };
      r.onerror = () => { addMsg("Couldn't hear that. Check microphone permission.", "sys"); };
      r.onend = () => {
        state.recog = null; $("mic").classList.remove("rec");
        if (finalText.trim()) { $("input").value = ""; sendCommand(finalText); }
      };
      $("mic").classList.add("rec");
      try { r.start(); } catch (e) { state.recog = null; $("mic").classList.remove("rec"); }
    });
  }
  function speak(text) {
    if (localStorage.getItem(TTS_KEY) !== "1" || !("speechSynthesis" in window)) return;
    try { speechSynthesis.cancel(); speechSynthesis.speak(new SpeechSynthesisUtterance(String(text).slice(0, 600))); } catch (e) { /* ignore */ }
  }
  $("set-tts").checked = localStorage.getItem(TTS_KEY) === "1";
  $("set-tts").addEventListener("change", (e) => localStorage.setItem(TTS_KEY, e.target.checked ? "1" : "0"));

  // ── status / jobs ──
  function setOnline(on) { state.online = on; $("dot").className = "dot " + (on ? "on" : "off"); if (!on) $("status-line").textContent = "PC offline"; }
  async function refreshStatus() {
    try {
      const s = await api("/m/status");
      setOnline(!!s.online);
      if (s.online && s.flexie) $("status-line").textContent = [s.flexie.provider, s.flexie.model].filter(Boolean).join(" · ") || "online";
      if (s.pending_approval && !state.pending) setPending(s.pending_approval);
      if (!s.online) banner("Flexie isn't running on your PC (the gateway is reachable).", false);
      else if (!state.ws) banner("Reconnecting…", false);
      else banner("");
    } catch (e) {
      if (e.status === 401) { logoutLocal("Session expired. Pair again."); return; }
      if (e.status === 503) { banner(e.message, true); setOnline(false); return; }
      setOnline(false); banner(e.message, true);
    }
  }
  setInterval(() => { if (state.me && !document.hidden) refreshStatus(); }, 20000);
  document.addEventListener("visibilitychange", () => { if (!document.hidden && state.me) { refreshStatus(); if (!state.ws) startStream(); } });

  async function loadJobs() {
    const ul = $("jobs"); ul.textContent = "";
    try {
      const r = await api("/m/jobs");
      const jobs = (r && r.jobs) || [];
      if (!jobs.length) { const li = document.createElement("li"); li.textContent = "No jobs yet"; ul.appendChild(li); return; }
      jobs.slice().reverse().slice(0, 50).forEach((j) => {
        const li = document.createElement("li");
        const a = document.createElement("span"), b = document.createElement("span");
        a.textContent = String(j.title || j.name || j.goal || j.description || j.id || "job").slice(0, 80);
        b.textContent = String(j.status || j.state || "");
        li.append(a, b); ul.appendChild(li);
      });
    } catch (e) { const li = document.createElement("li"); li.textContent = e.message; ul.appendChild(li); }
  }
  $("jobs-refresh").addEventListener("click", loadJobs);

  // ── tabs / logout ──
  document.querySelector(".tabs").addEventListener("click", (ev) => {
    const t = ev.target.dataset && ev.target.dataset.tab; if (!t) return;
    document.querySelectorAll(".tabs button").forEach((b) => b.classList.toggle("active", b === ev.target));
    ["chat", "jobs", "settings"].forEach((n) => show($("tab-" + n), n === t));
    if (t === "jobs") loadJobs();
  });
  $("logout").addEventListener("click", async () => {
    if (!confirm("Unpair this phone? You will need a new code to reconnect.")) return;
    try { await api("/m/logout", { method: "POST" }); } catch (e) { /* revoke locally anyway */ }
    logoutLocal("");
  });

  // ── boot ──
  async function boot() {
    if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch(() => {});
    if (!state.token) { showPair(); return; }
    try { state.me = await api("/m/me"); showApp(); }
    catch (e) {
      if (e.status === 401) logoutLocal("Session expired. Pair again.");
      else if (e.status === 503) { showPair(); const x = $("pair-error"); x.textContent = e.message; show(x, true); }
      else { state.me = { name: "this phone", role: "control" }; showApp(); banner(e.message, true); }
    }
  }
  boot();
})();
