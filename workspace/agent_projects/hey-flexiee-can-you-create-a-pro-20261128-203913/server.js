'use strict';

const http = require('http');
const fs = require('fs');
const path = require('path');

const PORT = Number(process.env.PORT) || 3000;
const HOST = process.env.HOST || '127.0.0.1';
const PUBLIC_DIR = path.join(__dirname, 'public');
const SETTINGS_FILE = path.join(__dirname, 'settings.json');
const UA =
  'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36 FlexieeChat/1.0';

const SEARCH_PROVIDERS = ['duckduckgo', 'tavily', 'serper', 'brave', 'none'];

const DEFAULT_SETTINGS = {
  llm: {
    baseUrl: 'https://api.openai.com/v1',
    apiKey: '',
    model: 'gpt-4o-mini',
    temperature: 0.7,
  },
  search: {
    provider: 'duckduckgo',
    apiKey: '',
    maxResults: 5,
  },
};

const SETUP_MESSAGE =
  "Hi! I'm ready to chat, but no AI model is configured yet.\n\n" +
  'Open **Settings** (top right) and add an API key for OpenAI, OpenRouter, Groq, Together, ' +
  'or point the base URL at a local Ollama server. ' +
  'Web search already works out of the box with DuckDuckGo — no key needed.';

/* ---------------------------------------------------------------- settings */

function deepMerge(base, over) {
  const out = { ...base };
  for (const key of Object.keys(over || {})) {
    const bv = base[key];
    const ov = over[key];
    if (
      ov &&
      typeof ov === 'object' &&
      !Array.isArray(ov) &&
      bv &&
      typeof bv === 'object' &&
      !Array.isArray(bv)
    ) {
      out[key] = deepMerge(bv, ov);
    } else if (ov !== undefined) {
      out[key] = ov;
    }
  }
  return out;
}

function readSettings() {
  try {
    const raw = fs.readFileSync(SETTINGS_FILE, 'utf8');
    return deepMerge(DEFAULT_SETTINGS, JSON.parse(raw));
  } catch (err) {
    if (err.code !== 'ENOENT') {
      console.warn('[settings] could not read settings.json, using defaults:', err.message);
    }
    return deepMerge(DEFAULT_SETTINGS, {});
  }
}

function writeSettings(settings) {
  fs.writeFileSync(SETTINGS_FILE, JSON.stringify(settings, null, 2), 'utf8');
}

function clamp(n, min, max) {
  return Math.min(max, Math.max(min, n));
}

function keyTail(key) {
  const k = String(key || '');
  return k.length > 4 ? k.slice(-4) : k ? 'set' : '';
}

function publicSettings(s) {
  return {
    llm: {
      baseUrl: s.llm.baseUrl,
      model: s.llm.model,
      temperature: s.llm.temperature,
      keySet: Boolean(String(s.llm.apiKey || '').trim()),
      keyTail: keyTail(s.llm.apiKey),
    },
    search: {
      provider: s.search.provider,
      maxResults: s.search.maxResults,
      keySet: Boolean(String(s.search.apiKey || '').trim()),
      keyTail: keyTail(s.search.apiKey),
    },
  };
}

function handleSaveSettings(raw) {
  let body;
  try {
    body = JSON.parse(raw || '{}');
  } catch (err) {
    return { code: 400, data: { error: 'Invalid JSON body' } };
  }

  const s = readSettings();
  const inLlm = body.llm || {};
  const inSearch = body.search || {};

  if (inLlm.baseUrl !== undefined) {
    const base = String(inLlm.baseUrl).trim().replace(/\/+$/, '');
    if (!/^https?:\/\/\S+$/.test(base)) {
      return { code: 400, data: { error: 'Base URL must start with http:// or https://' } };
    }
    s.llm.baseUrl = base;
  }
  if (inLlm.model !== undefined) {
    const model = String(inLlm.model).trim();
    if (!model) return { code: 400, data: { error: 'Model name cannot be empty' } };
    s.llm.model = model.slice(0, 120);
  }
  if (inLlm.temperature !== undefined) {
    const t = Number(inLlm.temperature);
    if (Number.isNaN(t)) return { code: 400, data: { error: 'Temperature must be a number' } };
    s.llm.temperature = clamp(t, 0, 2);
  }
  if (typeof inLlm.apiKey === 'string' && inLlm.apiKey.trim()) {
    s.llm.apiKey = inLlm.apiKey.trim();
  }
  if (inLlm.clearKey) s.llm.apiKey = '';

  if (inSearch.provider !== undefined) {
    const p = String(inSearch.provider).toLowerCase();
    if (!SEARCH_PROVIDERS.includes(p)) {
      return { code: 400, data: { error: 'Unknown search provider: ' + p } };
    }
    s.search.provider = p;
  }
  if (typeof inSearch.apiKey === 'string' && inSearch.apiKey.trim()) {
    s.search.apiKey = inSearch.apiKey.trim();
  }
  if (inSearch.clearKey) s.search.apiKey = '';
  if (inSearch.maxResults !== undefined) {
    const n = Number(inSearch.maxResults);
    if (Number.isNaN(n)) return { code: 400, data: { error: 'maxResults must be a number' } };
    s.search.maxResults = Math.round(clamp(n, 1, 10));
  }

  writeSettings(s);
  return { code: 200, data: publicSettings(s) };
}

function llmIsReady(llm) {
  if (String(llm.apiKey || '').trim()) return true;
  try {
    const host = new URL(llm.baseUrl).hostname;
    return ['localhost', '127.0.0.1', '::1', '0.0.0.0'].includes(host);
  } catch (err) {
    return false;
  }
}

/* ---------------------------------------------------------- http helpers */

function sendJson(res, code, data) {
  const payload = JSON.stringify(data);
  res.writeHead(code, {
    'Content-Type': 'application/json; charset=utf-8',
    'Content-Length': Buffer.byteLength(payload),
    'X-Content-Type-Options': 'nosniff',
    'Cache-Control': 'no-store',
  });
  res.end(payload);
}

function readBody(req, limit) {
  const max = limit || 1024 * 1024;
  return new Promise((resolve, reject) => {
    let size = 0;
    const chunks = [];
    req.on('data', (chunk) => {
      size += chunk.length;
      if (size > max) {
        reject(new Error('Request body too large'));
        req.destroy();
        return;
      }
      chunks.push(chunk);
    });
    req.on('end', () => resolve(Buffer.concat(chunks).toString('utf8')));
    req.on('error', reject);
  });
}

async function fetchWithTimeout(url, options, timeoutMs) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs || 15000);
  try {
    return await fetch(url, { ...options, signal: controller.signal });
  } finally {
    clearTimeout(timer);
  }
}

async function safeText(res, max) {
  try {
    const text = await res.text();
    return text.slice(0, max || 400);
  } catch (err) {
    return '';
  }
}

/* ------------------------------------------------------------ web search */

async function runSearch(cfg, query) {
  const max = cfg.maxResults || 5;
  switch (cfg.provider) {
    case 'tavily':
      return searchTavily(cfg, query, max);
    case 'serper':
      return searchSerper(cfg, query, max);
    case 'brave':
      return searchBrave(cfg, query, max);
    case 'duckduckgo':
      return searchDuckDuckGo(query, max);
    default:
      return [];
  }
}

function decodeEntities(str) {
  const named = { quot: '"', apos: "'", lt: '<', gt: '>', amp: '&', nbsp: ' ' };
  return String(str)
    .replace(/&#x([0-9a-f]+);/gi, (m, h) => String.fromCodePoint(parseInt(h, 16)))
    .replace(/&#(\d+);/g, (m, d) => String.fromCodePoint(Number(d)))
    .replace(/&(quot|apos|lt|gt|amp|nbsp);/g, (m, name) => (name in named ? named[name] : m));
}

function stripTags(html) {
  return String(html).replace(/<[^>]*>/g, '');
}

function resolveDdgUrl(href) {
  try {
    let href2 = href;
    if (href2.startsWith('//')) href2 = 'https:' + href2;
    const url = new URL(href2);
    if (/duckduckgo\.com$/.test(url.hostname) && url.pathname.startsWith('/l/')) {
      const target = url.searchParams.get('uddg');
      if (target) return target;
    }
    return href2;
  } catch (err) {
    return href;
  }
}

function parseDdgHtml(html, max) {
  const anchors = html.match(/<a\b[^>]*>[\s\S]*?<\/a>/g) || [];
  const items = [];
  for (const anchor of anchors) {
    if (!/class="[^"]*result__a/.test(anchor)) continue;
    const hrefMatch = anchor.match(/href="([^"]+)"/);
    if (!hrefMatch) continue;
    const title = decodeEntities(
      stripTags(anchor.replace(/^<a\b[^>]*>/, '').replace(/<\/a>$/, ''))
    ).trim();
    if (!title) continue;
    items.push({ title, url: resolveDdgUrl(decodeEntities(hrefMatch[1])), snippet: '' });
    if (items.length >= max) break;
  }
  if (!items.length) return items;

  const snippets = [];
  const re = /<a\b[^>]*class="[^"]*result__snippet[^"]*"[^>]*>([\s\S]*?)<\/a>/g;
  let m;
  while ((m = re.exec(html)) !== null && snippets.length < max) {
    snippets.push(decodeEntities(stripTags(m[1])).trim());
  }
  for (let i = 0; i < items.length; i++) {
    items[i].snippet = snippets[i] || '';
  }
  return items;
}

async function searchDuckDuckGo(query, max) {
  const res = await fetchWithTimeout(
    'https://html.duckduckgo.com/html/?q=' + encodeURIComponent(query),
    { headers: { 'User-Agent': UA, Accept: 'text/html' } },
    15000
  );
  if (!res.ok) throw new Error('DuckDuckGo search failed (HTTP ' + res.status + ')');
  const html = await res.text();
  const parsed = parseDdgHtml(html, max);
  if (parsed.length) return parsed;

  try {
    const iaRes = await fetchWithTimeout(
      'https://api.duckduckgo.com/?q=' +
        encodeURIComponent(query) +
        '&format=json&no_html=1&skip_disambig=1',
      { headers: { 'User-Agent': UA } },
      10000
    );
    if (iaRes.ok) {
      const data = await iaRes.json();
      const items = [];
      if (data.AbstractText && data.AbstractURL) {
        items.push({
          title: String(data.Heading || query).slice(0, 140),
          url: data.AbstractURL,
          snippet: String(data.AbstractText).slice(0, 400),
        });
      }
      const topics = [];
      for (const t of data.RelatedTopics || []) {
        if (t && Array.isArray(t.Topics)) topics.push(...t.Topics);
        else if (t) topics.push(t);
      }
      for (const t of topics) {
        if (items.length >= max) break;
        if (t.Text && t.FirstURL) {
          items.push({
            title: String(t.Text.split(' - ')[0]).slice(0, 140),
            url: t.FirstURL,
            snippet: String(t.Text).slice(0, 400),
          });
        }
      }
      if (items.length) return items;
    }
  } catch (err) {
    /* instant-answer fallback is best effort */
  }
  return [];
}

async function searchTavily(cfg, query, max) {
  const key = String(cfg.apiKey || '').trim();
  if (!key) throw new Error('Tavily API key missing - add it in Settings');
  const res = await fetchWithTimeout(
    'https://api.tavily.com/search',
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ api_key: key, query, max_results: max, include_answer: false }),
    },
    20000
  );
  if (!res.ok) throw new Error('Tavily failed (HTTP ' + res.status + '): ' + (await safeText(res)));
  const data = await res.json();
  return (data.results || []).slice(0, max).map((r) => ({
    title: String(r.title || '').slice(0, 160),
    url: r.url || '',
    snippet: String(r.content || '').slice(0, 400),
  }));
}

async function searchSerper(cfg, query, max) {
  const key = String(cfg.apiKey || '').trim();
  if (!key) throw new Error('Serper API key missing - add it in Settings');
  const res = await fetchWithTimeout(
    'https://google.serper.dev/search',
    {
      method: 'POST',
      headers: { 'X-API-KEY': key, 'Content-Type': 'application/json' },
      body: JSON.stringify({ q: query, num: max }),
    },
    20000
  );
  if (!res.ok) throw new Error('Serper failed (HTTP ' + res.status + '): ' + (await safeText(res)));
  const data = await res.json();
  return (data.organic || []).slice(0, max).map((r) => ({
    title: String(r.title || '').slice(0, 160),
    url: r.link || '',
    snippet: String(r.snippet || '').slice(0, 400),
  }));
}

async function searchBrave(cfg, query, max) {
  const key = String(cfg.apiKey || '').trim();
  if (!key) throw new Error('Brave API key missing - add it in Settings');
  const res = await fetchWithTimeout(
    'https://api.search.brave.com/res/v1/web/search?q=' + encodeURIComponent(query) + '&count=' + max,
    { headers: { 'X-Subscription-Token': key, Accept: 'application/json' } },
    20000
  );
  if (!res.ok) throw new Error('Brave failed (HTTP ' + res.status + '): ' + (await safeText(res)));
  const data = await res.json();
  return (((data.web || {}).results) || []).slice(0, max).map((r) => ({
    title: String(r.title || '').slice(0, 160),
    url: r.url || '',
    snippet: String(r.description || '').slice(0, 400),
  }));
}

/* ------------------------------------------------------------- llm calls */

function sanitizeMessages(input) {
  if (!Array.isArray(input)) return [];
  const allowed = ['system', 'user', 'assistant'];
  const out = [];
  for (const m of input.slice(-30)) {
    if (!m || typeof m !== 'object') continue;
    if (!allowed.includes(m.role)) continue;
    if (typeof m.content !== 'string' || !m.content.trim()) continue;
    out.push({ role: m.role, content: m.content.slice(0, 8000) });
  }
  return out;
}

function buildSystemPrompt(sources) {
  let sys =
    'You are Flexiee, a friendly, helpful assistant. Be clear, accurate and concise. ' +
    'Answer the user directly. When web search results are provided and relevant, ground your ' +
    'answer in them and cite sources inline as [1], [2] matching the numbered list. ' +
    'When they are not relevant, say so briefly and answer from your own knowledge. ' +
    'Format with short paragraphs, bullet points, and fenced code blocks for code.';
  if (sources.length) {
    sys +=
      '\n\nWeb search results:\n' +
      sources
        .map((s, i) => `[${i + 1}] ${s.title}\nURL: ${s.url}\n${s.snippet}`)
        .join('\n\n');
  } else {
    sys += '\n\nNo web search results are available for this turn.';
  }
  return sys;
}

async function callLLM(llm, systemPrompt, messages, maxTokens) {
  const base = String(llm.baseUrl).replace(/\/+$/, '');
  const payload = {
    model: llm.model,
    messages: [{ role: 'system', content: systemPrompt }, ...messages],
    temperature: Number(llm.temperature) || 0.7,
    stream: false,
  };
  if (maxTokens) payload.max_tokens = maxTokens;
  const headers = { 'Content-Type': 'application/json', Authorization: 'Bearer ' + llm.apiKey };
  let res;
  try {
    res = await fetchWithTimeout(
      base + '/chat/completions',
      { method: 'POST', headers, body: JSON.stringify(payload) },
      60000
    );
  } catch (err) {
    throw new Error(
      'Could not reach the model API at ' + base + ' (' + (err.name === 'AbortError' ? 'timed out' : err.message) + ')'
    );
  }
  if (!res.ok) {
    const detail = await safeText(res, 300);
    throw new Error('Model API returned HTTP ' + res.status + (detail ? ': ' + detail : ''));
  }
  let data;
  try {
    data = await res.json();
  } catch (err) {
    throw new Error('Model API returned invalid JSON');
  }
  const reply =
    data &&
    data.choices &&
    data.choices[0] &&
    data.choices[0].message &&
    data.choices[0].message.content;
  if (typeof reply !== 'string' || !reply.trim()) throw new Error('Model API returned no content');
  return reply.trim();
}

function searchOnlyReply(query, sources) {
  const list = sources
    .map((s, i) => `${i + 1}. ${s.title}${s.snippet ? '\n   ' + s.snippet : ''}\n   ${s.url}`)
    .join('\n\n');
  return (
    `Here's what I found on the web for "${query}":\n\n${list}\n\n` +
    '_Tip: add an AI model API key in Settings for full natural-language answers._'
  );
}

async function handleChat(raw) {
  let body;
  try {
    body = JSON.parse(raw || '{}');
  } catch (err) {
    return { code: 400, data: { error: 'Invalid JSON body' } };
  }

  const messages = sanitizeMessages(body.messages);
  if (!messages.length) {
    return { code: 400, data: { error: 'A "messages" array with at least one message is required' } };
  }

  const settings = readSettings();
  const lastUser = [...messages].reverse().find((m) => m.role === 'user');
  const query = lastUser ? lastUser.content : '';

  let sources = [];
  let searchWarning = null;
  if (settings.search.provider !== 'none' && query) {
    try {
      sources = await runSearch(settings.search, query);
    } catch (err) {
      searchWarning = err.message;
    }
  }

  if (!llmIsReady(settings.llm)) {
    if (sources.length) {
      return {
        code: 200,
        data: {
          reply: searchOnlyReply(query, sources),
          sources,
          mode: 'search-only',
          warning: searchWarning || 'No AI model configured - showing raw search results.',
        },
      };
    }
    return { code: 200, data: { reply: SETUP_MESSAGE, sources: [], mode: 'setup' } };
  }

  try {
    const reply = await callLLM(settings.llm, buildSystemPrompt(sources), messages);
    return { code: 200, data: { reply, sources, mode: 'llm', warning: searchWarning } };
  } catch (err) {
    if (sources.length) {
      return {
        code: 200,
        data: {
          reply:
            '_The model call failed: ' +
            err.message +
            '_\n\n' +
            searchOnlyReply(query, sources),
          sources,
          mode: 'search-only',
          warning: err.message,
        },
      };
    }
    return {
      code: 200,
      data: {
        reply:
          'I could not reach the AI model:\n\n```\n' +
          err.message +
          '\n```\n\nCheck the base URL and API key in **Settings**.',
        sources: [],
        mode: 'error',
        error: err.message,
        warning: searchWarning,
      },
    };
  }
}

async function handleTest(raw) {
  let body;
  try {
    body = JSON.parse(raw || '{}');
  } catch (err) {
    return { code: 400, data: { ok: false, message: 'Invalid JSON body' } };
  }
  const settings = readSettings();

  if (body.kind === 'llm') {
    if (!llmIsReady(settings.llm)) {
      return { code: 200, data: { ok: false, message: 'No API key configured for the model.' } };
    }
    try {
      await callLLM(
        settings.llm,
        'Reply with the single word OK.',
        [{ role: 'user', content: 'ping' }],
        1
      );
      return { code: 200, data: { ok: true, message: 'Model responded successfully.' } };
    } catch (err) {
      return { code: 200, data: { ok: false, message: err.message } };
    }
  }

  if (body.kind === 'search') {
    if (settings.search.provider === 'none') {
      return { code: 200, data: { ok: false, message: 'Search is disabled in Settings.' } };
    }
    try {
      const results = await runSearch(settings.search, 'OpenAI news');
      if (!results.length) {
        return { code: 200, data: { ok: false, message: 'Search returned no results.' } };
      }
      return {
        code: 200,
        data: { ok: true, message: 'Search works - ' + results.length + ' results returned.' },
      };
    } catch (err) {
      return { code: 200, data: { ok: false, message: err.message } };
    }
  }

  return { code: 400, data: { ok: false, message: 'Unknown test kind' } };
}

/* --------------------------------------------------------------- static */

const MIME = {
  '.html': 'text/html; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.png': 'image/png',
  '.ico': 'image/x-icon',
  '.woff2': 'font/woff2',
  '.txt': 'text/plain; charset=utf-8',
};

function serveStatic(pathname, res) {
  let rel = decodeURIComponent(pathname);
  if (rel === '/' || rel === '/settings' || rel === '/settings/') rel = '/index.html';
  const filePath = path.normalize(path.join(PUBLIC_DIR, rel));
  if (filePath !== PUBLIC_DIR && !filePath.startsWith(PUBLIC_DIR + path.sep)) {
    sendJson(res, 403, { error: 'Forbidden' });
    return;
  }
  fs.readFile(filePath, (err, buf) => {
    if (err) {
      sendJson(res, 404, { error: 'Not found' });
      return;
    }
    const type = MIME[path.extname(filePath).toLowerCase()] || 'application/octet-stream';
    res.writeHead(200, {
      'Content-Type': type,
      'Content-Length': buf.length,
      'Cache-Control': 'no-cache',
      'X-Content-Type-Options': 'nosniff',
    });
    res.end(buf);
  });
}

/* --------------------------------------------------------------- server */

const server = http.createServer(async (req, res) => {
  const url = new URL(req.url, 'http://' + (req.headers.host || 'localhost'));
  try {
    if (req.method === 'OPTIONS') {
      res.writeHead(204, {
        'Access-Control-Allow-Origin': '*',
        'Access-Control-Allow-Methods': 'GET,POST,OPTIONS',
        'Access-Control-Allow-Headers': 'Content-Type',
      });
      res.end();
      return;
    }

    if (url.pathname === '/api/health') {
      sendJson(res, 200, { ok: true, time: new Date().toISOString() });
      return;
    }

    if (url.pathname === '/api/settings' && req.method === 'GET') {
      sendJson(res, 200, publicSettings(readSettings()));
      return;
    }

    if (url.pathname === '/api/settings' && req.method === 'POST') {
      const result = handleSaveSettings(await readBody(req));
      sendJson(res, result.code, result.data);
      return;
    }

    if (url.pathname === '/api/test' && req.method === 'POST') {
      const result = await handleTest(await readBody(req));
      sendJson(res, result.code, result.data);
      return;
    }

    if (url.pathname === '/api/chat' && req.method === 'POST') {
      const result = await handleChat(await readBody(req));
      sendJson(res, result.code, result.data);
      return;
    }

    if (url.pathname.startsWith('/api/')) {
      sendJson(res, 404, { error: 'Unknown API endpoint' });
      return;
    }

    if (req.method === 'GET') {
      serveStatic(url.pathname, res);
      return;
    }

    sendJson(res, 405, { error: 'Method not allowed' });
  } catch (err) {
    console.error('[error]', err);
    if (!res.headersSent) sendJson(res, 500, { error: err.message || 'Server error' });
    else res.end();
  }
});

server.listen(PORT, HOST, () => {
  console.log('');
  console.log('  Flexiee Chat is running');
  console.log('  -> http://' + HOST + ':' + PORT);
  console.log('  -> Settings: http://' + HOST + ':' + PORT + '/#settings');
  console.log('');
});
