// Session Master Kit dashboard v2: a thin Alpine.js client of /api/v2 (DASHBOARD-API.md).
// Layout: Tabler (Bootstrap 5) cards and modals; charts: ECharts; panel drag order: SortableJS.
'use strict';

const API = '/api/v2';
const PAGE_VERSION = document.querySelector('meta[name="smk-page-version"]')?.content;
const VERSION_CHECK_MS = 60000;
const LIBS = { Alpine: 'Alpine.js', bootstrap: 'Tabler', echarts: 'ECharts', Sortable: 'SortableJS' };
const CDN_HOST = 'cdn.jsdelivr.net';
const charts = new Map();	// chart DOM id -> ECharts instance (kept outside Alpine's reactive state)
const drawn = new Map();	// panel id -> what its charts last showed: an unchanged refresh skips the redraw
const narrowed = new WeakMap();	// loaded panel data -> filter choice -> what it shows
// Loaded rows are never added, moved to another project or given another state in place: a refresh makes a new data object.
const LIVE = ['context', 'tasks', 'questions', 'speed', 'ledger', 'projects'];	// matches LIVE_PANELS of the API
const USAGE_WORK = { all: 'All', master: 'Master session', tasks: 'Tasks (coding)', reviews: 'Reviews',
  research: 'Research', other: 'Other agents', unknown: 'Unknown' };
const PROJECT_PANELS = ['tasks', 'questions', 'context', 'usage-recent', 'models', 'sqlite'];
// Panels of older versions: a saved layout may still name them.
const RETIRED_PANELS = ['task-groups', 'agents', 'efficiency', 'activities', 'refusals', 'test-timings', 'processes', 'locks', 'usage-history'];
const LABEL_PANELS = ['tasks', 'questions'];	// their rows carry a project name
const VIEW_FILTERS = [...PROJECT_PANELS.map(id => [id, 'project', '']), ['questions', 'topic', '']];
let viewPatch = {}, viewTimer, viewWrite = Promise.resolve();
let opener = null;	// element that had the focus before the dialog opened; gets it back when the dialog closes
if (!window.bootstrap && window.tabler) window.bootstrap = window.tabler.bootstrap;	// Tabler's bundle exports Bootstrap as tabler.bootstrap

// New panel data keeps every object of the old data that has the same content, so Alpine re-runs only the rows that changed.
// List items with an id are matched by id (a new task at the top does not shift the others); the new data is changed in place.
function share(old, data) {
  if (old === data || !old || !data || typeof old !== 'object' || typeof data !== 'object' || Array.isArray(old) !== Array.isArray(data)) return old === data ? old : data;
  let same = true;
  if (Array.isArray(data)) {
    const byId = old.length && old[0] && old[0].id != null ? new Map(old.map(function (x) { return [x && x.id, x]; })) : null;
    if (old.length !== data.length) same = false;
    for (let i = 0; i < data.length; i++) {
      const before = byId && data[i] && data[i].id != null ? byId.get(data[i].id) : old[i];
      data[i] = share(before, data[i]);
      if (data[i] !== old[i]) same = false;
    }
  } else {
    const keys = Object.keys(data);
    if (keys.length !== Object.keys(old).length) same = false;
    for (const k of keys) {
      data[k] = share(old[k], data[k]);
      if (data[k] !== old[k]) same = false;
    }
  }
  return same ? old : data;
}

// Libraries are checked after the page loaded; a missing one shows the notice and nothing else starts.
window.addEventListener('load', function () {
  const missing = Object.keys(LIBS).filter(function (k) { return !window[k]; }).map(function (k) { return LIBS[k]; });
  if (!getComputedStyle(document.documentElement).getPropertyValue('--tblr-primary')) missing.push('Tabler CSS');
  if (!missing.length) return;
  const el = document.getElementById('cdn-notice');
  el.textContent = 'Dashboard libraries could not load from ' + CDN_HOST + ' (' + missing.join(', ') + '); check the network.';
  el.hidden = false;
});

// The cache lifetime choice of a role row: "" = no choice.
function cacheChoice(r) {
  const v = (r.cache && r.cache.offered && r.cache.chosen) || '';
  return { cacheValue: v, cacheOrig: v };
}

// ---- Markdown in questions (marked) ----
// marked does not clean its output: raw HTML is not tokenized, every text is escaped here, only http(s) and the page's
// own file links become anchors. Message links and characters Markdown would take as marks wait in placeholders.
const MD_KEPT = /\uE000(\d+)\uE001/g;
const MD_LINK = /!?\[([^\[\]\r\n]*)\]\([ \t]*(<[^<>\r\n]+>|(?:[^\s()<>]|\([^\r\n()]*\))+)(?:[ \t]+(?:"[^"\r\n]*"|'[^'\r\n]*'|\([^\r\n()]*\)))?[ \t]*\)/g;
const MD_ROWS_MAX = 500;
const mdCache = new Map();	// text and links -> HTML, so that an unchanged text is rendered once
let mdKept = [], mdParser = null;

function mdEscape(text) {
  return String(text).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]);
}
function mdKeep(html, plain) { return '\uE000' + (mdKept.push({ html, plain }) - 1) + '\uE001'; }
function mdPlain(text) { return String(text).replace(MD_KEPT, (_, i) => mdKept[i].plain); }
function mdAnchor(href, label, extra = '') {
  return '<a href="' + mdEscape(href) + '"' + extra + ' target="_blank" rel="noopener">' + label + '</a>';
}
function mdUnquoted(dest) {
  if (dest[0] === '<') dest = dest.slice(1, -1);
  if (/^(file:|https?:\/\/)/i.test(dest)) return dest;
  try { return decodeURIComponent(dest); } catch (e) { return dest; }
}

// The server's link parts, found again in the message's own text and put into placeholders.
function mdLinks(text, parts, fileUrl) {
  let out = '', pos = 0;
  for (const part of parts || []) {
    let target = part.url || part.reference;
    if (!target) continue;
    let start = text.indexOf(target, pos), end = start + target.length, label = part.text;
    MD_LINK.lastIndex = pos;
    for (let m; (m = MD_LINK.exec(text));) {
      const dest = mdUnquoted(m[2]);
      if (dest !== target || (m[1] || dest) !== part.text) continue;
      if (start < 0 || m.index < start) { start = m.index; end = MD_LINK.lastIndex; }
      break;
    }
    if (start < 0) continue;
    // A bare address in a table row ends at the next cell border.
    if (part.url && target.includes('|') && text.slice(start, end) === target && /^\s*\|/.test(text.slice(text.lastIndexOf('\n', start) + 1, start + 1))) {
      target = label = target.slice(0, target.indexOf('|'));
      end = start + target.length;
    }
    const html = part.url
      ? mdAnchor(target, mdEscape(label))
      : mdAnchor(fileUrl(part.reference), mdEscape(label), ' data-ref="' + mdEscape(part.reference) + '"');
    out += text.slice(pos, start) + mdKeep(html, label);
    pos = end;
  }
  return out + text.slice(pos);
}

// Characters that stay as written: a single "~", every "_" and the "*" of file patterns and products.
function mdLiterals(text) {
  return text.replace(/~+|_+|\*+/g, (run, at) => {
    if (run[0] === '~' && run.length !== 1) return run;
    if (run[0] === '*') {
      const before = text[at - 1] || ' ', after = text[at + run.length] || ' ';
      const inWord = /[\p{L}\p{N}]/u.test(before) && /[\p{L}\p{N}]/u.test(after);
      const path = /[\/\\]/.test(before + after);
      const pattern = run === '*' && (/[-._]/.test(before) && !/\s/.test(after) || /^\.[\p{L}\p{N}]/u.test(text.slice(at + 1, at + 3)));
      if (!(inWord || path || pattern)) return run;
    }
    return mdKeep(mdEscape(run), run);
  }).replace(/(?<![^\s"'`(|])(?:[A-Za-z]:\\|\\\\)(?:(?!\\\|)[^\s|`])*/g, (path) => path.replace(/\\/g, (b) => mdKeep(b, b)));	// no escapes in a Windows path
}

// Choices "(a) ..." keep a line of their own, also after a list or a table (which would otherwise take them in).
function mdChoiceLines(text) {
  const choices = new Set((text.match(/(?<!\S)\([a-e]\)(?=\s)/gi) || []).map((c) => c.toLowerCase())).size >= 2;
  const out = [];
  let fence = false;
  for (let line of text.split('\n')) {
    if (/^\s*(```|~~~)/.test(line)) fence = !fence;
    if (!fence) {
      line = line.replace(/^([ \t]*)• /, '$1- ');
      if (choices && !/^\s*\|/.test(line)) line = line.replace(/([^\s*-])[ \t]+(?=\([a-e]\)\s)/gi, '$1\n');
      if (/^\s*\([a-e]\)\s/i.test(line) && /^\s*([-*+]\s|\d+[.)]\s|\|)/.test(out[out.length - 1] || '')) out.push('');
    }
    out.push(line);
  }
  return out.join('\n');
}

function mdBuildParser() {
  const none = () => undefined;
  const parser = new window.marked.Marked({ gfm: true, breaks: true });
  const link = function (token, label) {
    const href = mdPlain(token.href);
    if (!/^https?:\/\//i.test(href)) return mdEscape(mdPlain(token.raw));
    return mdAnchor(href, label, token.title ? ' title="' + mdEscape(mdPlain(token.title)) + '"' : '');
  };
  parser.use({
    tokenizer: { html: none, tag: none, url: none, autolink: none, def: none },
    renderer: {
      html(token) { return mdEscape(token.text); },
      text(token) { return token.tokens ? this.parser.parseInline(token.tokens) : mdEscape(token.type === 'escape' ? token.text : token.raw); },
      code(token) { return '<pre><code>' + mdEscape(token.text) + '</code></pre>\n'; },
      codespan(token) { return '<code>' + mdEscape(token.text) + '</code>'; },
      // A kept link inside the label stands there as its plain text: an anchor cannot hold another one.
      link(token) { return link(token, this.parser.parseInline(token.tokens).replace(MD_KEPT, (_, i) => mdEscape(mdKept[i].plain))); },
      image(token) { return link(token, mdEscape(mdPlain(token.text || token.href))); },	// no remote pictures
    },
  });
  return parser;
}

function mdRender(text, parts, fileUrl) {
  const links = (parts || []).filter((p) => p.url || p.reference);
  const key = JSON.stringify([text, links, links.length ? fileUrl('') : '']);
  let html = mdCache.get(key);
  if (html !== undefined) return html;
  mdParser = mdParser || mdBuildParser();
  mdKept = [];
  const source = mdLiterals(mdChoiceLines(mdLinks(String(text || '').replace(/\r\n?/g, '\n').replace(/[\uE000\uE001]/g, ''), links, fileUrl)));
  try {
    html = mdParser.parse(source).replace(MD_KEPT, (_, i) => mdKept[i].html);
  } catch (e) {
    html = '<div class="pre-wrap">' + mdEscape(text) + '</div>';	// a text marked cannot read is shown as it is
  }
  if (mdCache.size >= MD_ROWS_MAX) mdCache.delete(mdCache.keys().next().value);
  mdCache.set(key, html);
  return html;
}

function fmtK(n) {
  n = Number(n || 0);
  if (Math.abs(n) >= 1e9) return (n / 1e9).toFixed(1) + 'B';
  if (Math.abs(n) >= 1e6) return (n / 1e6).toFixed(1) + 'M';
  if (Math.abs(n) >= 1e3) return (n / 1e3).toFixed(1) + 'k';
  return String(Math.round(n));
}
// Axis labels: round steps without a trailing ".0" ("500k", "1M", "1.5M").
function fmtAxisK(n) { return fmtK(n).replace(/\.0(?=[kMB]$)/, ''); }
// Row labels of the heat map; the longer ranges add the total of each day.
function heatRows(data, all) {
  if (data.bucket !== '1d') return data.heatmap.rows;
  return data.heatmap.rows.map(function (label, row) {
    return label + ' · ' + fmtAxisK(data.heatmap.cells.reduce(function (sum, c) { return c[1] === row ? sum + (all ? c[3] : c[2]) : sum; }, 0));
  });
}
// "claude / claude-opus-5-5" -> "claude-opus-5-5": the provider is left out when the model name starts with it already.
function modelName(provider, model) {
  provider = String(provider == null ? '' : provider);
  model = String(model == null ? '' : model);
  return !provider || model.toLowerCase().startsWith(provider.toLowerCase()) ? model : provider + ' / ' + model;
}
// Short provider name for tight places: "OpenAI / Codex (GPT)" -> "GPT", "Gemini / Antigravity" -> "Gemini", "Claude Code" stays.
function shortProvider(label) {
  label = String(label == null ? '' : label);
  const m = /\(([^)]+)\)\s*$/.exec(label);
  return m ? m[1] : label.split(' / ')[0];
}
function fmtSeconds(s, unit = true) {
  return s == null || !isFinite(s) ? '—' : Number(s).toFixed(2) + (unit ? ' s' : '');
}
function fmtDur(s) {
  if (s == null || !isFinite(s)) return '—';
  if (s < 60) return fmtSeconds(Math.max(0, s));
  s = Math.round(s);
  const d = Math.floor(s / 86400), h = Math.floor(s % 86400 / 3600), m = Math.floor(s % 3600 / 60);
  return d ? d + 'd ' + h + 'h' : h ? h + 'h ' + m + 'm' : m + 'm';
}
function fmtBytes(n) {
  n = Number(n || 0);
  const u = ['B', 'KB', 'MB', 'GB', 'TB'];
  let i = 0;
  while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
  return (i ? n.toFixed(n < 10 ? 2 : 1) : Math.round(n)) + ' ' + u[i];
}
// Display label of a status, priority, category or similar tag: "in_progress" -> "In Progress", "prerelease" -> "Done (pre-release)", "RUNNING" -> "Running".
// Model, project, agent and file names never go through it.
function cap(s) {
  s = String(s == null ? '' : s);
  if (s === 'idle') return 'Not started';
  if (s === 'prerelease') return 'Done (pre-release)';
  if (s === 'postrelease') return 'Paused (post-release)';
  if (s === s.toUpperCase()) s = s.toLowerCase();
  return s.replace(/_/g, ' ').replace(/\b[a-z]/g, function (c) { return c.toUpperCase(); });
}
// Quick filter of the Tasks and Questions lists: quickFilter(text)(fields) is true when any comma-separated term matches a field.
// Case and spaces are ignored. A plain term matches from the start of any word of a field on, across spaces ("threat table" = "threattable");
// with * (any letters) or ? (one letter) the term must match a whole field ("*fix*" = anywhere). Every other character is literal.
let quickCache = { text: null, test: null };
function quickFilter(text) {
  text = String(text == null ? '' : text);
  if (quickCache.text === text) return quickCache.test;
  const squash = s => String(s).replace(/\s+/g, '').toLowerCase();
  const terms = squash(text).split(',').filter(Boolean).map(function (term) {
    if (/[*?]/.test(term)) {
      const re = new RegExp('^' + Array.from(term, c => c === '*' ? '.*' : c === '?' ? '.' : c.replace(/[\\^$.+()[\]{}|/]/, '\\$&')).join('') + '$', 'su');
      return field => re.test(squash(field));
    }
    return function (field) { const w = wordStarts(field); return w.at.some(i => w.flat.startsWith(term, i)); };
  });
  // The field without spaces and the positions of its word starts: the first character, one after a space, a letter or digit after another sign.
  function wordStarts(field) {
    const word = /[\p{L}\p{N}]/u, at = [];
    let flat = '', prev = ' ';
    for (const c of String(field).toLowerCase()) {
      if (/\s/.test(c)) { prev = c; continue; }
      if (/\s/.test(prev) || (word.test(c) && !word.test(prev))) at.push(flat.length);
      flat += c;
      prev = c;
    }
    return { flat, at };
  }
  const test = terms.length ? fields => fields.some(f => f != null && f !== '' && terms.some(t => t(f))) : () => true;
  quickCache = { text, test };
  return test;
}
// Tooltip texts of the tags, by kind and value.
const HINTS = {
  state: {
    idle: 'Not started yet',
    in_progress: 'Work on the task is running',
    blocked: 'The task cannot go on until the problem in its note is solved',
    review: 'The work is done and waits for a check',
    paused: 'On hold until somebody resumes the task',
    prerelease: 'The work is finished and waits for the next release. The task closes by itself when the release is completed',
    postrelease: 'On hold until the next release of its project is completed. The task is then reopened by itself',
    done: 'Finished', cancelled: 'Closed without doing the work', superseded: 'Closed: another task replaces it',
    duplicate: 'Closed: the same task exists already', failed: 'Closed without success',
  },
  priority: {
    critical: 'Priority: started before all other tasks', high: 'Priority: started after the critical tasks',
    medium: 'Priority: the default, started after critical and high tasks', low: 'Priority: started last',
  },
  process: {
    running: 'The process or agent is running', done: 'The agent is finished, or the process is no longer running',
    'done (no status line)': 'The agent is marked as done, but its status file has no final STATUS line',
    orphaned: 'The session that started the agent ended before the agent was done',
    failed: 'The agent reported a failure',
    blocked: 'The agent reported a blocker',
    partial: 'The agent reported partial completion',
    handoff: 'The agent stopped at its context limit; a new agent continues its job',
  },
  note: { open: 'The note waits for somebody to work on it', doing: 'Somebody works on the note', blocked: 'The note cannot go on until its problem is solved', done: 'The note is finished' },
  database: {
    ok: 'The database can be read, without problems', error: 'The database cannot be read',
    warn: 'Needs attention: 25 % or more unused space, failed queries or a large write-ahead log',
  },
};
// Tooltip of a tag; a value without a text of its own shows its kind and label.
function hint(kind, value) {
  const key = String(value == null ? '' : value).toLowerCase();
  return (HINTS[kind] || {})[key] || cap(kind) + ': ' + cap(key);
}
function fmtUsd(n, unpriced) {
  const value = Number(n);
  if (n == null || Number.isNaN(value)) return '—';
  const text = '$' + value.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  if (!unpriced || !unpriced.length) return text;
  const note = 'no price: ' + unpriced.join(', ');
  return value >= 0.005 ? text + ' + ' + note : note;
}
// Session start as stored (UTC, no zone) shown in the browser's local time as YYYY-MM-DD HH:MM; anything unparseable stays as it is.
function fmtStart(s) {
  if (!s) return '';
  const raw = String(s).trim(), d = new Date(/(Z|[+-]\d\d:?\d\d)$/i.test(raw) ? raw : raw.replace(' ', 'T') + 'Z');
  if (isNaN(d.getTime())) return raw;
  const p = function (n) { return (n < 10 ? '0' : '') + n; };
  return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate()) + ' ' + p(d.getHours()) + ':' + p(d.getMinutes());
}
// The dates of a question row: the first day it was asked and the last change as local YYYY-MM-DD HH:MM:SS. A last change which the
// records hold as a day only leaves the days as they are.
function questionDates(q) {
  const asked = String(q.asked || ''), m = /^(\S+) \(last: (.+)\)$/.exec(asked), at = m ? m[2] : asked;
  const d = new Date(at.replace(' ', 'T'));
  if (!/\d\d:\d\d/.test(at) || isNaN(d.getTime())) return m && m[1] === m[2] ? m[1] : asked;
  const p = function (n) { return (n < 10 ? '0' : '') + n; };
  const day = d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate());
  const full = day + ' ' + p(d.getHours()) + ':' + p(d.getMinutes()) + ':' + p(d.getSeconds());
  return m && m[1] !== day ? m[1] + ' (last: ' + full + ')' : full;
}
// The time of something said, to the second; a date alone stays as it is.
function fmtMoment(s) { return s && s.length > 10 ? fmtStart(s) + ':' + String(new Date(s).getSeconds()).padStart(2, '0') : s; }
// The page's one date format, YYYY-MM-DD HH:MM in local time, for epoch seconds, times with a zone (converted) and local-state
// times without one (already local, only cut to minutes); anything else stays as it is.
function fmtWhen(v) {
  if (v == null || v === '') return '';
  if (typeof v === 'number') return isFinite(v) ? fmtStart(new Date(v * 1000).toISOString()) : '';
  const raw = String(v).trim();
  if (/(Z|[+-]\d\d:?\d\d)$/i.test(raw)) return fmtStart(raw);
  return /^\d{4}-\d\d-\d\d[ T]\d\d:\d\d/.test(raw) ? raw.slice(0, 16).replace('T', ' ') : raw;
}

// Plain words for the drift codes of the task loop.
const DRIFT_WORDS = {
  'future-heartbeat': 'Heartbeat dated in the future',
  'stale-heartbeat': 'No heartbeat for a minute or more',
  'missing-heartbeat': 'Worker sends no heartbeat',
  'worker-unverified': 'Worker process cannot be verified',
  'missing-exit': 'Worker ended without an exit record',
  'exit-conflict': 'Reported done, but the worker failed',
  'missing-outcome': 'Closed without a result',
  'missing-worker': 'Launcher ended before a worker started',
  'unverified': 'No worker can be verified',
  'unassigned': 'Running agent has no task',
  'closed-or-unmatched': 'Running agent on a closed or foreign task',
  'held-with-worker': 'Task on hold while an agent works on it',
  'closed-task': 'Closed task still marked in progress',
  'no-verified-worker': 'Task in progress with no working agent',
};
function driftText(reason) { return DRIFT_WORDS[reason] || reason; }
function driftCounts(items) {
  const counts = {};
  for (const item of items) counts[item.reason] = (counts[item.reason] || 0) + 1;
  return Object.entries(counts).map(([reason, count]) => ({ reason, count }));
}
// The last compaction tooltip uses the known details only.
function compactionTitle(last) {
  if (!last) return null;
  const details = [];
  if (last.timestamp) details.push(fmtStart(last.timestamp));
  if (last.pre_tokens != null) details.push(last.pre_tokens.toLocaleString() + ' tokens before');
  if (last.post_tokens != null) details.push(last.post_tokens.toLocaleString() + ' tokens after');
  return details.length ? 'Last compaction · ' + details.join(' · ') : null;
}
// One history row as display strings; unknown values show a dash, estimated sizes a leading "~".
function compactionRow(e) {
  const k = function (n) { return n == null ? '—' : (e.approximate ? '~' : '') + n.toLocaleString(); };
  return { time: fmtStart(e.timestamp) || '—', before: k(e.pre_tokens), after: k(e.post_tokens),
           drop: e.reduction_tokens == null ? '—' : (e.approximate ? '~' : '') + e.reduction_tokens.toLocaleString(),
           pct: e.reduction_pct == null ? '—' : e.reduction_pct + '%', trigger: compactionTrigger(e) || '—',
           duration: e.duration_ms == null ? '—' : fmtDur(e.duration_ms / 1000) };
}
// The trigger of one history row in words; null when it is unknown.
function compactionTrigger(e) { return { auto: 'Auto-compaction', manual: 'Manual', self: 'Self-compaction', 'safety-net': 'Safety-net' }[e.kind] || null; }
const CHOICES_CHANGED = 'The choices changed. Choose again.';
const QUESTION_CHANGED = 'New question above. Press Send again to send your text as your answer.';

// The first message shown when a question opens: the start of the fifth exchange from the end. An exchange is the messages of the
// user and the answers of the master to them; a script line belongs to the exchange it stands in.
function firstShownMessage(messages) {
  const starts = [0];
  let side = null;
  messages.forEach(function (m, i) {
    if (m.side === 'script') return;
    if (m.side === 'author' && side && side !== 'author') starts.push(i);
    side = m.side;
  });
  return starts[Math.max(0, starts.length - 5)];
}
function compactionHeadline(d) {
  const s = d.summary, names = { auto: 'auto-compaction', manual: 'manual', self: 'self-compaction', 'safety-net': 'safety-net', unknown: 'unknown' };
  const kinds = Object.keys(names).filter(function (k) { return s.kinds[k]; }).map(function (k) { return s.kinds[k] + ' ' + names[k]; });
  const head = s.count + (s.count === 1 ? ' compaction' : ' compactions') + (kinds.length ? ' (' + kinds.join(', ') + ')' : '');
  if (!s.measured) return head + ' · sizes unknown';
  return head + ' · average ' + fmtK(s.avg_pre_tokens) + ' → ' + fmtK(s.avg_post_tokens) + ' · ' + fmtK(s.total_reduction_tokens) + ' tokens dropped in total'
    + (s.measured < s.count ? ' (' + s.measured + ' with known sizes)' : '') + (s.approximate ? ' · sizes estimated from token counts' : '');
}
// Time left until a quota reset: "resets in 2 d 19 h", "reset is due" when it has passed, '' when the time cannot be read.
// The server writes its local time without a zone; a number is epoch seconds.
function fmtIn(s, now) {
  const raw = String(s || '').trim();
  const t = /^\d+(\.\d+)?$/.test(raw) ? Number(raw) * 1000 : new Date(raw.length === 10 ? raw + 'T00:00' : raw.replace(' ', 'T')).getTime();
  if (!raw || isNaN(t)) return '';
  const min = Math.ceil((t - now) / 60000), d = Math.floor(min / 1440), h = Math.floor(min % 1440 / 60), m = min % 60;
  if (min <= 0) return 'reset is due';
  return 'resets in ' + (d ? d + ' d ' + h + ' h' : h ? h + ' h ' + m + ' min' : m + ' min');
}
// Where the percentage of a task comes from, in words.
function sourceText(s) { return { 'estimate-derived': 'from the time estimate', time: 'from the time estimate', explicit: 'reported', similar: 'est. from similar tasks' }[s] || s; }
// Phone layout: every table cell carries the title of its column; app.css shows it when the rows are stacked.
function labelCells(row) {
  const head = row.closest('table').tHead;
  if (head) Array.from(row.cells).forEach(function (td, i) { if (head.rows[0].cells[i]) td.dataset.label = head.rows[0].cells[i].textContent; });
}
new MutationObserver(function (changes) {
  changes.forEach(function (c) {
    c.addedNodes.forEach(function (n) {
      if (n.nodeName === 'TR') labelCells(n);
      else if (n.querySelectorAll) n.querySelectorAll('tbody tr').forEach(labelCells);
    });
  });
}).observe(document.body, { childList: true, subtree: true });
// Names the dialog after its title and ties each field label to the field after it, for screen readers.
function nameDialog(dlg) {
  const title = dlg.querySelector('.modal-title');
  if (title) dlg.setAttribute('aria-label', title.textContent);
  dlg.querySelectorAll('label.form-label:not([for])').forEach(function (label, i) {
    const field = label.nextElementSibling;
    if (!field || !field.matches('input, select, textarea')) return;
    if (!field.id) field.id = 'dlg-field-' + i;
    label.htmlFor = field.id;
  });
}
// Puts the cursor into the first visible field of the dialog. Not on touch screens: the on-screen keyboard would cover the dialog.
function focusField(dlg) {
  if (matchMedia('(pointer: coarse)').matches) return;
  const field = Array.from(dlg.querySelectorAll('.modal-body input, .modal-body select, .modal-body textarea')).find(function (el) { return !el.disabled && el.getClientRects().length; });
  if (field) field.focus({ preventScroll: true });
}
function fmtPct(n) { return n == null ? '—' : n + '%'; }
function fmtMs(ms) {
  if (ms == null || isNaN(Number(ms))) return '—';
  const v = Number(ms);
  return v < 10 ? v.toFixed(2) + ' ms' : v < 100 ? v.toFixed(1) + ' ms' : Math.round(v) + ' ms';
}

// Fixed panel heights, whole card. Each is a multiple of one grid row (app.css), so panels stack without gaps and nothing has to be measured.
const HEIGHTS = ['small', 'medium', 'large', 'extra_large'];

// Page panels in default display order. `data` is the API panel id; chart panels add range and provider from their options. `height` defaults to medium.
const PANELS = [
  { id: 'questions', title: 'Questions', height: 'large' },
  { id: 'tasks', title: 'Tasks', height: 'large' },
  { id: 'task-loop', title: 'Task Loop', data: 'tasks', height: 'large', wide: true },
  { id: 'queue', title: 'Machines and queue', height: 'large', wide: true },
  { id: 'context', title: 'Context window', height: 'large' },
  { id: 'providers', title: 'Providers', height: 'large' },
  { id: 'usage-recent', title: 'Token Usage', data: 'usage', chart: true, range: '24h', wide: true },
  { id: 'models', title: 'Agent results by model', hidden: true, wide: true },	// hidden: true = hidden until shown, unless a hidden list is saved
  { id: 'sqlite', title: 'SQLite', wide: true },
  { id: 'notes', title: 'Self-improvement notes', height: 'small', hidden: true },
  { id: 'ledger', title: 'Ledger' },
  { id: 'projects', title: 'Projects' },
  { id: 'speed', title: 'Speed', height: 'medium', optin: true },	// optin: shown only after the user picks it, also with a saved hidden list
];

// "Machines and queue": its data come from GET /queue, not from /panels.
// The curves of one machine as SVG text: shares of the processors, the disks and the memory, then operations and KB of each disk, then
// the jobs that ran, each as a bar below. A value that was not measured leaves a gap.
function useChart(m) {
  const points = m.busy.length, width = 300, x = (i) => (points < 2 ? 0 : i * width / (points - 1)).toFixed(1);
  const escape = (t) => String(t).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
  const known = (lines) => lines.flatMap((l) => l.values.filter((v) => v !== null));
  const plot = (title, lines, peak) => {
    const paths = lines.map((l) => {
      let d = '', pen = 'M';
      l.values.forEach((v, i) => {
        if (v === null) { pen = 'M'; return; }
        d += pen + x(i) + ' ' + (38 - 36 * Math.min(v / peak, 1)).toFixed(1) + (pen === 'M' ? 'h.1' : '');
        pen = 'L';
      });
      return `<path class="use-line ${l.css}" d="${d}"><title>${escape(l.name)}</title></path>`;
    }).join('');
    const legend = lines.map((l) => `<span class="use-key ${l.css}">${escape(l.name)}</span>`).join(' ');
    return `<div class="use-plot"><div class="d-flex flex-wrap gap-2 small"><span class="me-auto">${escape(title)}${known(lines).length ? '' : ': not measured'}</span>${legend}</div>`
      + `<svg viewBox="0 0 ${width} 40" preserveAspectRatio="none" role="img" aria-label="${escape(title + ': ' + lines.map((l) => l.name).join(', '))}">${paths}</svg></div>`;
  };
  const top = (lines) => Math.max(1, Math.ceil(Math.max(0, ...known(lines))));
  let out = plot('Share of 100 %', [{ name: 'busy', css: 'use-a', values: m.busy }, { name: 'disk wait', css: 'use-b', values: m.disk }, { name: 'memory', css: 'use-c', values: m.memory }], 1);
  for (const d of m.disks || []) {
    const label = (d.kind === 'disk' ? 'Disk' : d.kind) + ' ' + d.name;
    for (const [unit, read, write] of [['operations/s', d.riops, d.wiops], ['KB/s', d.read_kbs, d.write_kbs]]) {
      const lines = [{ name: 'read', css: 'use-a', values: read }, { name: 'write', css: 'use-b', values: write }];
      out += plot(`${label}, ${unit} (up to ${top(lines)})`, lines, top(lines));
    }
  }
  if (m.jobs.length) {
    out += '<div class="use-jobs small">' + m.jobs.map((j) => `<div><span class="use-bar" style="margin-left:${(100 * j.from / points).toFixed(1)}%;width:${(100 * (j.to - j.from + 1) / points).toFixed(1)}%"></span><span class="text-secondary">${escape(j.title)}</span></div>`).join('') + '</div>';
  }
  return out;
}

const QUEUE_HINTS = { online: 'Ready for work', busy: 'All its places are taken', offline: 'It does not answer', paused: 'Paused: takes no new job', over_limit: 'Over its load or disk limit: takes no new job',
  done: 'Finished without a fault', reported: 'Report written without a standalone STATUS: DONE line', failed: 'Ended with a fault', cancelled: 'Stopped before it finished', lost: 'The machine stopped answering while it ran', running: 'Runs now', copying: 'Its files are being copied to the machine', waiting: 'Not started yet' };
const QUEUE_STATES = { online: ['Free', 'bg-success-lt'], busy: ['Busy', 'bg-primary-lt'], offline: ['Offline', 'bg-secondary-lt'], paused: ['Paused', 'bg-warning-lt'], over_limit: ['Too full', 'bg-danger-lt'] };
const QUEUE_RESULTS = { reported: ['Report without STATUS: DONE', 'bg-warning-lt'], done: ['Done', 'bg-success-lt'], failed: ['Failed', 'bg-danger-lt'], cancelled: ['Cancelled', 'bg-secondary-lt'], lost: ['Lost', 'bg-warning-lt'],
  running: ['Running', 'bg-primary-lt'], copying: ['Copying files', 'bg-primary-lt'], waiting: ['Waiting', 'bg-secondary-lt'] };
// Panels work on demand: the page asks only for the panels on the screen (PANELS, with SCREEN_MARGIN px around it) and for the small
// data of the strip at the top and the tab title; a hidden tab asks for nothing. A new panel needs no code here: wantedPanels() is the
// only place.
const STRIP = ['context', 'questions', 'tasks'];	// and the providers: the panel's data when it is on the screen, else 'providers:strip'
const SCREEN_MARGIN = 200;

const LOOP_SECTIONS = [{ kind: 'reminder', label: 'Inbox reminders' }, { kind: 'task', label: 'Scheduled tasks' }];
// A configured delay in the largest unit that holds it exactly; under two minutes stays in seconds.
function fmtGap(s) { return s % 60 || s < 180 ? s + ' s' : s / 60 + ' min'; }

// State filter of the Tasks panel.
const DEPENDENCY_BLOCK_LABEL = 'Blocked by';
const TASK_GROUPS = [
  { id: 'active', label: 'Active', hint: 'Running, in review or not started' },
  { id: 'blocked', label: DEPENDENCY_BLOCK_LABEL, hint: 'Blocked on questions, tasks or a kit version' },
  { id: 'waiting', label: 'Waiting', states: ['blocked'], hint: 'Blocked until a problem is solved or a provider can be used' },
  { id: 'paused', label: 'Paused', states: ['paused', 'postrelease'], hint: 'Paused, also until the next release' },
  { id: 'prerelease', label: 'Pre-release', states: ['prerelease'], hint: 'Finished, waits for the next release' },
  { id: 'all', label: 'All', hint: 'Every open task' },
];
function taskGroup(t) {
  if (t.blocked_by?.length) return 'blocked';
  return (TASK_GROUPS.find(function (g) { return g.states && g.states.indexOf(t.state) >= 0; }) || TASK_GROUPS[0]).id;
}
// "review" is no filter button: the "N in review" counter opens the tasks in review, the same count as the server's in_review.
function inTaskGroup(t, group) { return group === 'all' || (group === 'review' ? t.state === 'review' : taskGroup(t) === group); }

// Every table sorts by its headers, in the page only: one value per header cell, taken from the row of the table's x-for.
// A new table needs an entry here and x-sorting="'id'" on its <thead>.
const sortTime = v => { const n = Date.parse(v); return Number.isNaN(n) ? v : n; };
const judgedShare = (r, key) => r.judged ? r.shares[key] : null;
const TABLE_COLUMNS = {
  providers: [r => r.label, r => r.sessions, r => r.fresh, r => r.total_in, r => r.est_usd],
  models: [r => modelName(r.provider, r.model), r => r.runs, r => judgedShare(r, 'good'), r => r.median_tokens],
  'models-wide': [r => modelName(r.provider, r.model), r => r.kind, r => r.runs, r => r.judged, r => judgedShare(r, 'good'), r => judgedShare(r, 'fixed'),
    r => judgedShare(r, 'partial'), r => judgedShare(r, 'bad'), r => r.median_tokens, r => r.median_seconds, r => r.notes.join(' · ')],
  ledger: [r => r.name, r => r.avg, r => r.p95],
  speed: [r => r.name, r => r.p95, r => r.own_p95, r => r.longest, r => r.timeouts],
  sqlite: [r => r.label || r.name, (r, page) => page.dbProject(r), r => r.total_bytes, r => r.total_rows, r => r.wasted_pct || 0,
    r => r.query_count || 0, r => r.avg_query_ms, r => r.p95_query_ms, r => ['ok', 'warn', 'error'].indexOf(r.status)],
  rag: [r => r.tool, r => r.read_count, r => r.yield_pct, r => r.reuse_pct, r => r.avg_command_ms, r => r.last_refresh && sortTime(r.last_refresh)],
  history: [h => sortTime(h.time), h => h.actor, h => h.state, h => h.progress_pct, h => h.est_seconds, h => h.remaining_seconds, h => h.note],
  compactions: [e => e.timestamp && sortTime(e.timestamp), e => e.pre_tokens, e => e.post_tokens, e => e.reduction_tokens, e => e.reduction_pct,
    compactionTrigger, e => e.duration_ms],
  'db-tables': [t => t.name, t => t.rows],
  'db-queries': [r => sortTime(r.time), r => r.tool, r => r.op, r => r.ms, r => r.ok ? 1 : 0],
};
// By value: numbers as numbers, text with its numbers in order; empty values last in both directions; equal rows keep their order.
function compareCells(x, y, sign) {
  const empty = v => v == null || v === '' || v === '—' || Number.isNaN(v);
  if (empty(x) || empty(y)) return empty(x) - empty(y);
  return sign * (typeof x === 'number' && typeof y === 'number' ? x - y : String(x).localeCompare(String(y), undefined, { numeric: true }));
}
const rowKeys = new WeakMap();

// Per-panel sort choices (panel options): id -> default and {choice: [field, 'asc'|'desc']}; labels for the options dialog.
const LIMITED = ['tasks', 'questions'];	// panels that honour "Rows shown"
const SORTS = {
  providers: { def: 'provider', label: 'Sort usage table by', opts: [['provider', 'Provider (A-Z)'], ['est_usd', 'Est. USD (high)'], ['fresh', 'Fresh tokens (high)'], ['total_in', 'Total In (high)'], ['sessions', 'Sessions (high)']],
    by: { provider: ['label', 'asc'], est_usd: ['est_usd', 'desc'], fresh: ['fresh', 'desc'], total_in: ['total_in', 'desc'], sessions: ['sessions', 'desc'] },
    cols: { provider: 0, est_usd: 4, fresh: 2, total_in: 3, sessions: 1 } },
  sqlite: { def: 'bytes', label: 'Sort databases by', opts: [['bytes', 'Size (largest)'], ['avg_ms', 'Avg query ms (slowest)'], ['queries', 'Query count (most)'], ['rows', 'Rows (most)'], ['name', 'Name (A-Z)']],
    by: { bytes: ['total_bytes', 'desc'], avg_ms: ['avg_query_ms', 'desc'], queries: ['query_count', 'desc'], rows: ['total_rows', 'desc'], name: ['label', 'asc'] },
    cols: { bytes: 2, avg_ms: 6, queries: 5, rows: 3, name: 0 } },
};

// Speed log: what the user waits for, sent in one small bundle a minute and on leaving. Numbers and fixed names only.
const ERROR_NAMES = ['Error', 'TypeError', 'ReferenceError', 'RangeError', 'SyntaxError'];
const measured = { on: false, server: '', page: Array.from(crypto.getRandomValues(new Uint8Array(4)), b => b.toString(16).padStart(2, '0')).join(''),
  start: 0, gotData: false, filled: false, first: [], all: [], refresh: [], age: [], timeouts: {}, timedOut: 0, errors: [] };
function measure(kind, ms) { if (measured.on && Number.isFinite(ms) && ms >= 0 && measured[kind].length < 120) measured[kind].push(Math.round(Math.min(ms, 86400000))); }
function measureError(error, where) {	// kind and place only, never the message
  if (measured.errors.length >= 20) return;
  const found = /(app\.js|dashboard)(?:\?[^:\s]*)?:(\d+)/.exec(where || '');
  measured.errors.push([ERROR_NAMES.includes(error?.name) ? error.name : 'other', found ? (found[1] === 'app.js' ? 'app.js' : 'index.html') : 'other', found ? Math.min(+found[2], 99999) : 0]);
}
window.addEventListener('error', (ev) => measureError(ev.error, ev.filename ? ev.filename + ':' + ev.lineno : ev.error?.stack));
window.addEventListener('unhandledrejection', (ev) => { if (!(ev.reason instanceof ApiFailure)) measureError(ev.reason, ev.reason?.stack); });
function sendMeasured() {
  if (!measured.on) return;
  const body = { server_id: measured.server, page: measured.page, first: measured.first, all: measured.all, refresh: measured.refresh, age: measured.age,
    timeouts: measured.timeouts, timed_out: measured.timedOut, errors: measured.errors };
  Object.assign(measured, { first: [], all: [], refresh: [], age: [], timeouts: {}, timedOut: 0, errors: [] });
  api('POST', '/perf', body, true).catch(function () {});	// a lost bundle is not sent again
}

class ApiFailure extends Error {
  constructor(status, code, message, dropped = []) { super(message); this.status = status; this.code = code; this.dropped = dropped; }
}

const READ_TIMEOUT_MS = 30000;	// a read that has not finished (headers and body) by then is aborted
const WRITE_TIMEOUT_MS = 60000;
const SAVE_WAITS_MS = [1000, 3000];	// before the second and the third try of a save
const IN_USE_MS = 60000, IDLE_SECONDS = 15;	// a page unused this long reads this seldom
const STATS_TIMEOUT_MS = 90000;	// the statistics phase of a refresh can read every transcript on a cold start

// A read and the timing log are sent once; every other request is a save.
function api(method, path, body, keepalive = false, timeoutMs = READ_TIMEOUT_MS, owner, recover) {
  if (method === 'GET' || path === '/perf') return request(method, path, body, keepalive, timeoutMs, null, null, owner);
  return save(method, path, body, keepalive, recover);
}

// The request id of a save that got no answer, by request: sent again, the server writes it once.
const heldIds = new Map();
let saveUi = null;	// the page's note and "Try again" message
// `unavailable` can follow a write, so it is never sent again.
const passingFailure = (e) => e.code === 'network' || e.code === 'timeout' || [502, 504].includes(e.status) || (e.status === 503 && e.code !== 'unavailable');
const backgroundSave = (path) => path === '/view-settings' || path.endsWith('/context-limits-seen');

async function save(method, path, body, keepalive, recover) {
  const route = method + ' ' + path + ' ', key = route + JSON.stringify(body);
  for (const held of heldIds.keys()) if (held !== key && held.startsWith(route)) heldIds.delete(held);	// changed in between
  const held = heldIds.get(key);
  const [id, made] = held || [Array.from(crypto.getRandomValues(new Uint8Array(16)), (b) => b.toString(16).padStart(2, '0')).join(''), performance.now()];
  heldIds.set(key, [id, made]);
  let resend = !!held;	// later tries say how old the save is
  const ui = backgroundSave(path) ? null : saveUi;
  const button = ui && document.activeElement?.tagName === 'BUTTON' ? document.activeElement : null;
  ui?.cancel(route);
  for (;;) {
    let failure;
    for (let attempt = 1; attempt <= SAVE_WAITS_MS.length + 1; attempt++) {
      if (attempt > 1) {
        ui?.trying(attempt, button);
        await new Promise((resolve) => setTimeout(resolve, SAVE_WAITS_MS[attempt - 2]));
      }
      try {
        const age = resend ? Math.max(1, Math.round(performance.now() - made)) : 0;
        resend = true;
        const response = request(method, path, body, keepalive, WRITE_TIMEOUT_MS, id, age);
        const data = await (recover ? response.catch(async (e) => {
          if (!await recover(e)) throw e;
          return {};
        }) : response);
        heldIds.delete(key);
        // After another save, an older one that got no answer is a new wish when it is sent again.
        if (!backgroundSave(path)) for (const held of heldIds.keys()) if (!held.startsWith('PATCH /view-settings ')) heldIds.delete(held);
        ui?.trying(0, button);
        return data;
      } catch (e) {
        failure = e;
        if (!passingFailure(e)) { heldIds.delete(key); ui?.trying(0, button); throw e; }
      }
    }
    ui?.trying(0, button);
    failure.message = 'Saving failed after 3 tries: ' + failure.message;
    if (!ui || !await ui.ask(route, failure.message)) throw failure;
  }
}

async function request(method, path, body, keepalive, timeoutMs, id, age, owner) {
  const init = { method: method, headers: { Accept: 'application/json' }, keepalive: keepalive };
  if (id) init.headers['X-SMK-Request-Id'] = id;
  if (age) init.headers['X-SMK-Request-Age'] = String(age);
  if (body !== undefined) { init.headers['Content-Type'] = 'application/json'; init.body = JSON.stringify(body); }
  const control = owner || (typeof AbortController === 'function' && path !== '/perf' ? new AbortController() : null);
  const timer = control ? setTimeout(function () { control.abort(); }, timeoutMs) : 0;
  if (control) init.signal = control.signal;
  try {
    let resp, json;
    try {
      resp = await fetch(API + path, init);
      json = await resp.json();
    } catch (e) {
      if (control && control.signal.aborted) throw new ApiFailure(0, 'timeout', 'Dashboard request timed out');
      if (!resp) throw new ApiFailure(0, 'network', 'dashboard server not reachable');
    }
    if (!resp.ok || !json || !json.ok) {
      const err = (json && json.error) || {};
      throw new ApiFailure(resp.status, err.code || 'error', err.message || ('HTTP ' + resp.status), err.dropped);
    }
    return json.data;
  } finally { clearTimeout(timer); }
}

async function viewDigest(value) {
  const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(value));
  return Array.from(new Uint8Array(digest), (byte) => byte.toString(16).padStart(2, '0')).join('');
}

// A view object comes from JSON, so arrays and null are the only other object types.
function isViewObject(value) { return value !== null && typeof value === 'object' && !Array.isArray(value); }

// Keep filter labels in the browser. Without Web Crypto they remain local-only.
async function sharedLayout(layout) {
  const copy = JSON.parse(layout);
  for (const [panel, key, empty] of VIEW_FILTERS) {
    const opts = copy.opts?.[panel], value = opts?.[key];
    if (typeof value !== 'string' || value === empty) continue;
    if (window.crypto?.subtle) opts[key] = { sha256: await viewDigest(value) };
    else delete opts[key];
  }
  return copy;
}

// Apply the server's JSON Pointers to the local snapshot, keeping edits made during the request.
function withoutDroppedLayout(layout, sent, dropped) {
  function clean(value, original, path) {
    if (dropped.includes(path)) return JSON.stringify(value) === JSON.stringify(original) ? undefined : value;
    if (!dropped.some((entry) => entry.startsWith(path + '/'))) return value;
    if (Array.isArray(value)) {
      return JSON.stringify(value) === JSON.stringify(original)
        ? value.filter((_, index) => !dropped.includes(path + '/' + index)) : value;
    }
    if (!isViewObject(value)) return value;
    return Object.fromEntries(Object.entries(value).map(([key, child]) => {
      const childPath = path + '/' + key.replace(/~/g, '~0').replace(/\//g, '~1');
      return [key, clean(child, original?.[key], childPath)];
    }).filter(([, child]) => child !== undefined));
  }
  return clean(layout, sent, '/layout');
}

// LATEST with the changes this page made between SEEN and MINE; what it did not change stays as it is.
function mergeLayout(latest, seen, mine) {
  const out = { ...latest };
  for (const key of new Set([...Object.keys(seen), ...Object.keys(mine)])) {
    if (JSON.stringify(seen[key]) === JSON.stringify(mine[key])) continue;
    if (key === 'hidden' && Array.isArray(out[key]) && Array.isArray(mine[key])) {	// panels another page hid or showed stay so
      const before = seen[key] || [];
      out[key] = out[key].filter((id) => mine[key].includes(id) || !before.includes(id)).concat(mine[key].filter((id) => !before.includes(id) && !out[key].includes(id)));
    } else if (mine[key] === undefined) delete out[key];
    else if (isViewObject(mine[key])) out[key] = mergeLayout(isViewObject(out[key]) ? out[key] : {}, isViewObject(seen[key]) ? seen[key] : {}, mine[key]);
    else out[key] = mine[key];
  }
  return out;
}

// ---- guided tour (the Tour button in the top bar) ----
// One list, most useful first. `sel` is a CSS selector of the highlighted area, `menu` marks a header area that is only visible while the narrow-screen menu is open.
// A step whose target is not visible (panel hidden or absent) is skipped. The tour changes no data, setting or layout.
const TOUR_STEPS = [
  { sel: '#top', title: 'Welcome', text: 'This page follows one project: its master session, questions, tasks and quota. It refreshes by itself.' },
  { sel: '.needs-strip', title: 'What needs you', text: 'Open questions, answers to read, blocked and running tasks, agents, quota and the inbox. Click a button to jump there.' },
  { sel: '[data-panel="questions"]', title: 'Questions', text: 'Questions the master asks you. Open one to answer, take the default OK, reply or mark it as read. Add question writes to the master.' },
  { sel: '[data-panel="tasks"]', title: 'Tasks', text: 'The work queue. Add a task, start it, pause it or set an estimate from the row buttons. Search and the filters narrow the list.' },
  { sel: '[data-panel="context"]', title: 'Context window and agents', text: 'How full the master context is, how often it was compacted, and the sub-agents that run now. Click an agent for its messages.' },
  { sel: '[data-panel="providers"]', title: 'Providers and quota', text: 'The AI providers, how much quota is left, and the limits and model tiers. Change the limits here.' },
  { sel: '[data-panel="usage-recent"]', title: 'Token usage', text: 'Tokens used over time and by hour of day, so you can see when the work happened. The panel options pick the range.' },
  { sel: '#top .ms-auto', menu: true, title: 'Make it yours', text: 'Pick a project, the refresh interval, which panels show, and the dark or light theme. Drag a panel header to move it.' },
];
const TOUR = { active: null };

// Start the tour from `button`; a second call does nothing. `view` is the page data (its narrow-screen menu is opened for header steps and put back).
function startTour(view, button) {
  if (TOUR.active) return;
  const tour = {
    view: view, opener: button, scroll: [window.scrollX, window.scrollY], menu: view.menuOpen, index: -1, steps: [], timer: null
  };
  const el = (tag, cls, attrs) => { const e = document.createElement(tag); e.className = cls; Object.assign(e, attrs || {}); return e; };
  const dim = el('div', 'tour-dim'), ring = el('div', 'tour-ring'), card = el('div', 'tour-card');
  card.setAttribute('role', 'dialog'); card.setAttribute('aria-modal', 'true'); card.setAttribute('aria-labelledby', 'tour-title'); card.setAttribute('aria-describedby', 'tour-text'); card.tabIndex = -1;
  const title = el('h4', 'tour-title', { id: 'tour-title' }), text = el('p', 'tour-text', { id: 'tour-text' }), count = el('span', 'tour-count text-secondary small');
  const back = el('button', 'btn btn-sm', { type: 'button', textContent: 'Back' }), next = el('button', 'btn btn-sm btn-primary', { type: 'button' }), close = el('button', 'btn btn-sm btn-ghost-secondary', { type: 'button', textContent: 'Close' });
  back.setAttribute('aria-label', 'Previous step'); close.setAttribute('aria-label', 'Close the tour');
  const row = el('div', 'tour-buttons'); row.append(count, back, next, close);
  card.append(title, text, row);
  const target = (step) => { const e = document.querySelector(step.sel); return e && e.getClientRects().length && e.getBoundingClientRect().height ? e : null; };
  const available = (step) => !!target(step) || (!!step.menu && !!document.querySelector(step.sel));

  // Put the card beside the area (right, left, below, above); when none fits, dock it at the bottom and clip the ring to what stays visible above it.
  function place() {
    const step = tour.steps[tour.index], e = target(step), vw = document.documentElement.clientWidth, vh = window.innerHeight, gap = 12;
    if (!e) { ring.style.display = 'none'; return; }
    const r = e.getBoundingClientRect(), cw = card.offsetWidth, ch = card.offsetHeight;
    let left, top, bottom = r.bottom;
    const fits = [[vw - r.right - gap * 2 >= cw, () => [r.right + gap, Math.max(gap, Math.min(r.top, vh - ch - gap))]],
      [r.left - gap * 2 >= cw, () => [r.left - gap - cw, Math.max(gap, Math.min(r.top, vh - ch - gap))]],
      [vh - r.bottom - gap * 2 >= ch, () => [Math.max(gap, Math.min(r.left, vw - cw - gap)), r.bottom + gap]],
      [r.top - gap * 2 >= ch, () => [Math.max(gap, Math.min(r.left, vw - cw - gap)), r.top - gap - ch]]].find((f) => f[0]);
    if (fits) [left, top] = fits[1]();
    else { left = Math.max(gap, (vw - cw) / 2); top = vh - ch - gap; bottom = Math.min(bottom, top - gap); }
    card.style.left = left + 'px'; card.style.top = top + 'px';
    const t = Math.max(0, r.top), b = Math.max(t, Math.min(bottom, vh));
    Object.assign(ring.style, { display: 'block', left: r.left + 'px', top: t + 'px', width: r.width + 'px', height: (b - t) + 'px' });
  }
  function show(i) {
    const step = tour.steps[i];
    tour.index = i;
    view.menuOpen = !!step.menu || tour.menu;
    title.textContent = step.title; text.textContent = step.text;
    count.textContent = (i + 1) + ' of ' + tour.steps.length;
    back.disabled = i === 0; next.textContent = i === tour.steps.length - 1 ? 'Done' : 'Next';
    const reveal = () => {
      if (tour.steps[tour.index] !== step) return;
      const e = document.querySelector(step.sel);
      if (!e) return;
      const r = e.getBoundingClientRect(), vh = window.innerHeight, narrow = window.innerWidth <= 576;
      const top = window.scrollY + r.top, room = narrow ? vh - card.offsetHeight - 40 : vh;	// a phone keeps the start of the area above the docked card
      window.scrollTo({ left: window.scrollX, top: Math.max(0, r.height <= room - 24 ? top - (room - r.height) / 2 : top - 12), behavior: 'instant' });
      place();
    };
    view.$nextTick(reveal);
    setTimeout(reveal, 150);	// once more after the page settled (menu opened, charts drawn)
  }
  const go = (d) => { const i = tour.index + d; if (i >= tour.steps.length) finish(); else if (i >= 0) show(i); };
  function finish() {
    clearInterval(tour.timer);
    document.removeEventListener('keydown', keys, true); window.removeEventListener('resize', place); window.removeEventListener('scroll', place);
    dim.remove(); ring.remove(); card.remove();
    view.menuOpen = tour.menu;
    window.scrollTo({ left: tour.scroll[0], top: tour.scroll[1], behavior: 'instant' });
    TOUR.active = null;
    if (tour.opener && tour.opener.focus) tour.opener.focus({ preventScroll: true });
  }
  function keys(ev) {
    const onButton = ev.target.closest && ev.target.closest('.tour-card button');
    if (ev.key === 'Escape') finish();
    else if (ev.key === 'ArrowRight' || (ev.key === 'Enter' && !onButton)) go(1);
    else if (ev.key === 'ArrowLeft') go(-1);
    else if (ev.key === 'Tab') {	// focus stays in the card
      const items = [back, next, close].filter((b) => !b.disabled), at = items.indexOf(document.activeElement);
      items[(at + (ev.shiftKey ? items.length - 1 : 1)) % items.length].focus();
    } else return;
    ev.preventDefault(); ev.stopPropagation();
  }
  back.addEventListener('click', () => go(-1)); next.addEventListener('click', () => go(1)); close.addEventListener('click', finish);
  tour.steps = TOUR_STEPS.filter(available);
  if (!tour.steps.length) return;
  TOUR.active = tour;
  document.body.append(dim, ring, card);
  document.addEventListener('keydown', keys, true); window.addEventListener('resize', place); window.addEventListener('scroll', place, { passive: true });
  tour.timer = setInterval(() => { if (tour.index >= 0) place(); }, 250);	// a data refresh may resize the area
  show(0);
  next.focus({ preventScroll: true });
}

document.addEventListener('alpine:init', function () {
  Alpine.data('questionPreview', function () {
    let observer;
    return {
      expanded: false, wraps: false, lines: 4,
      init() {
        this.$nextTick(() => {
          const text = this.$refs.previewText;
          if (!text?.isConnected) return;
          observer = new ResizeObserver(() => this.measure());
          observer.observe(text);
        });
      },
      destroy() { observer?.disconnect(); },
      setPreviewLines(lines) {
        this.lines = lines;
        this.$nextTick(() => this.measure());
      },
      previewOptions(q) {
        return (q.options || []).map((text, index) => ({ text, index, revision: q.revision, prompt: q.prompt }));
      },
      isTruncated(q) { return this.wraps || (q.preview_question != null && q.preview_question !== (q.display_question ?? q.question)); },
      // Measure the natural text height, including lines wrapped at the current panel width.
      measure() {
        const text = this.$refs.previewText;
        if (!text?.isConnected) return;
        this.wraps = text.getBoundingClientRect().height > this.lines * parseFloat(getComputedStyle(text).lineHeight) + 0.5;
      }
    };
  });
  Alpine.directive?.('sorting', (head, { expression }, { evaluate, effect }) => {
    const page = Alpine.$data(head), id = evaluate(expression), cells = Array.from(head.rows[0].cells), titles = cells.map(th => th.title);
    cells.forEach((th, column) => {
      th.tabIndex = 0;
      th.addEventListener('click', () => page.headerSort(id, column));
      th.addEventListener('keydown', (ev) => {
        if (ev.key !== 'Enter' && ev.key !== ' ') return;
        ev.preventDefault();
        page.headerSort(id, column);
      });
    });
    effect(() => {
      const state = page.sortState(id), note = page.partialNote(id);
      cells.forEach((th, column) => {
        if (state && state[0] === column) th.setAttribute('aria-sort', state[1] > 0 ? 'ascending' : 'descending');
        else th.removeAttribute('aria-sort');
        const title = [titles[column], note].filter(Boolean).join(' · ');
        if (title) th.title = title; else th.removeAttribute('title');
      });
    });
  });
  Alpine.data('dash', function () {
    // Requests and their status belong to this view, one per phase and project.
    const flights = new Map(), results = new Map(), wanted = new Map(), savedStars = new Map();	// savedStars: task number -> last bookmark saved on this page
    let request = 0, lastContext = 0, lastMeta = 0, lastRevision = 0;
    return {
      TASK_GROUPS: TASK_GROUPS, taskQuery: '', questionQuery: '', showClosed: false,	// quick filter texts of the Tasks and Questions panels, not stored
      tasksReview: false,	// "N in review" of the overview strip: a passing filter over the saved task group, not stored (the view settings keep only real groups)
      questionSearch: null, showSearchResults: false, sendingQuestions: {}, progressRows: {},
      taskError: '', tasksRefreshing: false, snapshotPending: false,
      PANELS: PANELS, LOOP_SECTIONS: LOOP_SECTIONS, fmtGap: fmtGap, SORTS: SORTS, cap: cap, hint: hint, fmtK: fmtK, fmtDur: fmtDur, fmtSeconds: fmtSeconds, fmtBytes: fmtBytes, fmtUsd: fmtUsd, fmtMs: fmtMs, fmtStart: fmtStart, fmtMoment: fmtMoment, fmtPct: fmtPct, HEIGHTS: HEIGHTS, LIMITED: LIMITED,
      meta: { project: '', kit_version: '', providers: [], panels: [], usage_ranges: [], task_categories: [], task_priorities: [],
        task_outcomes: [], quota_windows: [], complexity_levels: [] },	// replaced by GET /meta
      panels: {}, receivedAt: {}, generatedAt: '', online: true, timedOut: false, timeoutClosed: false, error: '', menuOpen: false, sourceText: sourceText, seq: 0, now: Date.now(),
      layout: { order: [], hidden: [], opts: {}, refresh: null },	// null = the server's refresh_seconds (set by loadLayout)
      queue: { data: null, at: 0, error: '', busy: false, request: 0, range: '1h', use: null },	// Machines and queue panel: the last good answer
      tableSort: {}, rowCount: 0,	// header sorting per table; the counter numbers rows without an identity of their own
      kitUpdate: null, toasts: [], modal: { kind: null }, busy: false, timer: null,
      saveTry: '', saveFail: null,	// a save being tried again, or one that failed three times
      loop: { rows: null, saved: null, config: null, edits: {}, errors: {}, request: 0, today: [], todayError: '', cronSeen: {} },	// Task Loop panel: rows as edited, as saved, provider switches not saved yet
      usedAt: Date.now(), revision: null, turn: 0,	// pace of the reads: last use, the revision last shown
      pristine: null, skipConfirm: false, planned: false, hiding: false,	// dialog input snapshot (unsaved-change check), planned page reload
      theme: document.documentElement.dataset.bsTheme,	// Tabler colour mode; set in the page head
      shownPanels: [], stripOnly: false,
      pending: false,	// a timed refresh came due while the tab was hidden; done when it becomes visible
      versionCheckedAt: null, newVersion: '', restartError: '',
      machineKey: '', machineData: null,

      async init() {
        if (!window.bootstrap || !window.echarts || !window.Sortable) return;
        if (document.hidden) { measured.waited = true; document.addEventListener('visibilitychange', () => this.init(), { once: true }); return; }
        this.watchSaves();
        this.versionCheckedAt = performance.now();
        measured.start = measured.waited ? performance.now() : 0;	// a page opened in the background waits from when it is seen
        try { this.meta = await api('GET', '/meta'); } catch (e) { this.toast(e.message, 'danger'); setTimeout(() => this.init(), 5000); return; }	// retry: a failed first load must not leave the page dead
        // The local filter and creation forms only route within the serving ledger.
        for (const key of Object.keys(this.meta.machine_projects || {})) delete this.meta.projects[key];
        measured.on = !!this.meta.perf_log;
        measured.server = this.meta.server_id;
        setInterval(() => { if (!document.hidden) sendMeasured(); }, 60000);
        this.loadLayout();
        this.loadSorting();
        await this.restoreViewFilters().catch(function () {});
        this.$nextTick(() => this.mountGrid());
        setInterval(() => { this.now = Date.now(); this.checkVersion(); this.pollScripts(); }, 1000);
        window.addEventListener('resize', function () { charts.forEach(function (c) { c.resize(); }); });
        for (const type of ['mousemove', 'mousedown', 'keydown', 'touchstart', 'wheel']) window.addEventListener(type, () => this.used(), { passive: true });
        document.addEventListener('visibilitychange', () => {
          if (document.hidden) return;
          this.checkVersion();
          if (this.pending) { this.pending = false; this.poll(); }
        });
        const dlg = document.getElementById('dlg');
        dlg.addEventListener('hide.bs.modal', (ev) => {
          if (!this.skipConfirm && this.isDirty() && !confirm('Discard unsaved changes?')) ev.preventDefault();
          else this.hiding = true;
        });
        dlg.addEventListener('hide.bs.modal', () => { if (this.modal.kind === 'questionSearch') this.cancelQuestionSearch(); });
        dlg.addEventListener('hidden.bs.modal', () => { this.modal = { kind: null }; this.pristine = null; this.hiding = false; });
        dlg.addEventListener('shown.bs.modal', () => {	// a title field opened while the dialog faded in keeps the focus
          const title = this.modal.titleEdit && document.getElementById('question-title');
          if (title) title.focus({ preventScroll: true }); else focusField(dlg);
        });
        dlg.addEventListener('hidden.bs.modal', function () { if (opener && opener.isConnected) opener.focus({ preventScroll: true }); });
        window.addEventListener('beforeunload', (ev) => {
          if (this.planned || !(this.isDirty() || document.querySelector('[data-dirty="1"]'))) return;
          ev.preventDefault();
          ev.returnValue = '';
        });
        window.addEventListener('pagehide', () => { this.saveDialog(); this.flushView().catch(() => {}); sendMeasured(); });
        await this.restoreDialog();
        if (location.hash) this.openDependency(location.hash.slice(1));
        if (this.serverChanged(this.meta)) return;
        this.refresh();
        api('GET', '/kit/update').then((d) => { this.kitUpdate = d; }).catch(function () {});
      },

      // ---- layout and theme (localStorage with project defaults) ----
      storageKey() { return 'smk-v2-layout-' + this.meta.project_key; },
      applyLayout(saved) {
        this.layout = { order: [], opts: {}, refresh: this.meta.refresh_seconds, ...saved };
        const listed = (id) => !RETIRED_PANELS.includes(id);
        for (const key of ['order', 'hidden']) if (Array.isArray(this.layout[key])) this.layout[key] = this.layout[key].filter(listed);
        if (isViewObject(this.layout.opts)) this.layout.opts = Object.fromEntries(Object.entries(this.layout.opts).filter(([id]) => listed(id)));
        const usage = this.layout.opts?.['usage-recent'];
        if (isViewObject(usage) && typeof usage.masterOnly === 'boolean') {
          const { masterOnly, ...savedUsage } = usage;
          this.layout.opts['usage-recent'] = { work: masterOnly ? 'master' : 'all', ...savedUsage };
        }
        if (!Array.isArray(this.layout.hidden)) this.layout.hidden = PANELS.filter(p => p.hidden).map(p => p.id);	// no saved list: the default one; a saved list, even empty, wins
        this.layoutSeen = JSON.parse(JSON.stringify(this.layout));
      },
      loadLayout() {
        let saved = viewSettings.layout;
        try {
          const local = localStorage.getItem(this.storageKey());
          if (local !== null) {
            const parsed = JSON.parse(local);
            if (isViewObject(parsed)) saved = parsed;
            else {
              localStorage.removeItem(this.storageKey());
              this.toast('Removed invalid dashboard view settings at /layout', 'warning');
            }
          } else if (saved) this.storeLayout(JSON.stringify(saved));
        } catch (e) { /* use available settings */ }
        this.applyLayout(saved);
      },
      storeLayout(layout) {
        try { localStorage.setItem(this.storageKey(), layout); } catch (e) { /* storage unavailable */ }
      },
      discardViewPaths(layout, paths) {
        if (layout !== undefined && paths.some((path) => path.startsWith('/layout/'))) {
          const sent = JSON.parse(layout);
          this.applyLayout(withoutDroppedLayout(this.layout, sent, paths));
          this.storeLayout(JSON.stringify(this.layout));
          if (viewPatch.layout !== undefined) {
            viewPatch.layout = JSON.stringify(withoutDroppedLayout(JSON.parse(viewPatch.layout), sent, paths));
          }
          this.schedule();
        }
        this.toast('Removed invalid dashboard view settings at ' + paths.join(', '), 'warning');
      },
      queueView(key, value) {
        viewPatch[key] = value;
        clearTimeout(viewTimer);
        viewTimer = setTimeout(() => this.flushView().catch(() => {}), 250);
      },
      flushView() {
        clearTimeout(viewTimer);
        if (!Object.keys(viewPatch).length) return viewWrite;
        const write = viewWrite.then(async () => {
          if (!Object.keys(viewPatch).length) return;
          const patch = viewPatch;
          viewPatch = {};
          try {
            const body = { ...patch };
            if (patch.layout !== undefined) body.layout = await sharedLayout(patch.layout);
            const result = await api('PATCH', '/view-settings', body, true);
            if (result.dropped?.length) this.discardViewPaths(patch.layout, result.dropped);
          } catch (e) {
            if (e.dropped?.length) this.discardViewPaths(patch.layout, e.dropped);
            if (e.status === 0 || e.status === 409 || e.status >= 500) viewPatch = { ...patch, ...viewPatch };
            throw e;
          }
        });
        viewWrite = write.catch((e) => { if (!e.dropped?.length) this.toast(e.message, 'danger'); });
        return write;
      },
      saveLayout() {
        let latest = null;
        try { latest = JSON.parse(localStorage.getItem(this.storageKey())); } catch (e) { /* this page's own layout */ }
        const mine = JSON.parse(JSON.stringify(this.layout)), seen = this.layoutSeen;
        if (isViewObject(latest) && JSON.stringify(latest) !== JSON.stringify(seen)) this.applyLayout(mergeLayout(latest, seen, mine));
        else this.layoutSeen = mine;
        const layout = JSON.stringify(this.layout);
        this.storeLayout(layout);
        this.queueView('layout', layout);
        this.schedule();
      },
      resetLayout() { this.askConfirm('Reset layout', 'Restore the default panel order, visibility, options and refresh interval? The page reloads.', 'Reset layout', () => this.doResetLayout()); },
      async doResetLayout() {
        this.queueView('layout', '{}');
        try { await this.flushView(); } catch (e) { return; }
        try { localStorage.removeItem(this.storageKey()); } catch (e) { /* storage unavailable */ }
        this.storeSorting({});
        this.planned = true;
        location.reload();
      },
      resetPanel(id) {
        delete this.layout.opts?.[id];
        this.dropSorting(id);
        this.saveLayout();
        this.closeModal();
        this.refresh();
      },
      opt(id, key, dflt) { const value = this.layout.opts?.[id]?.[key]; return value === undefined ? dflt : value; },
      setOpt(id, key, value) {
        if (id === 'tasks' && key === 'group') this.tasksReview = false;
        if (this.opt(id, key) === value) return;
        if (!isViewObject(this.layout.opts)) this.layout.opts = {};
        const opts = this.layout.opts[id];
        this.layout.opts[id] = { ...(isViewObject(opts) ? opts : {}), [key]: value };
        if (id === 'questions' && key === 'project') delete this.layout.opts[id].topic;	// another project has other topics
        this.saveLayout();
        this.$nextTick(() => this.drawCharts());
        if (key === 'range' && !this.loaded(id)) this.refresh();	// data not loaded yet; every other filter works on the loaded data
      },
      toggleTheme() {
        this.theme = this.theme === 'dark' ? 'light' : 'dark';
        document.documentElement.dataset.bsTheme = this.theme;
        try { localStorage.setItem('smk-v2-theme', this.theme); } catch (e) { /* storage unavailable */ }
        this.queueView('theme', this.theme);
        charts.forEach(function (c) { c.dispose(); });	// ECharts takes its theme at init
        charts.clear();
        this.$nextTick(() => this.drawCharts());
      },
      async restoreViewFilters() {
        if (!window.crypto?.subtle) return;
        let changed = false;
        for (const [panel, key] of VIEW_FILTERS) {
          const stored = this.opt(panel, key);
          if (!stored?.sha256) continue;
          // 15.0.0 saved the folder key; with a list of names it stands for its name.
          const keys = key === 'project' && this.meta.project_names ? ['home', ...this.meta.project_names.filter(p => p.folder).map(p => p.key)] : [];
          const labels = key === 'project' ? this.projectOptions().map((p) => p.id).concat(keys) : key === 'topic' ? this.questionTopics() : this.d(panel)?.models || [];
          if (!labels.length) continue;
          const digests = await Promise.all(labels.map(viewDigest));
          const index = digests.indexOf(stored.sha256);
          if (index >= 0 && this.opt(panel, key) === stored) {
            this.layout.opts[panel][key] = key === 'project' ? this.listedProject(labels[index])?.name || labels[index] : labels[index];
            changed = true;
          }
        }
        if (changed) this.$nextTick?.(() => this.drawCharts());
      },
      isHidden(id) {
        if (PANELS.find(p => p.id === id)?.optin) return this.opt(id, 'shown', false) !== true;
        return Array.isArray(this.layout.hidden) && this.layout.hidden.includes(id);
      },
      toggleHidden(id) {
        if (PANELS.find(p => p.id === id)?.optin) { this.setOpt(id, 'shown', this.isHidden(id)); this.refresh(); return; }
        const hidden = Array.isArray(this.layout.hidden) ? this.layout.hidden : [];
        this.layout.hidden = hidden.includes(id) ? hidden.filter((x) => x !== id) : hidden.concat(id);
        this.saveLayout();
        this.refresh();
      },
      isWide(p) { return this.opt(p.id, 'wide', !!p.wide); },
      speedS(ms) { return (ms / 1000).toFixed(2) + ' s'; },
      speedTimes(v) { return v ? this.speedS(v.median) + ' / ' + this.speedS(v.p95) : 'no data'; },
      panelHeight(p) { const height = this.opt(p.id, 'height'); return HEIGHTS.includes(height) ? height : p.height || 'medium'; },
      panelClass(id) {
        const p = PANELS.find(p => p.id === id);
        return 'panel-' + this.panelHeight(p).replace('_', '-') + (this.isWide(p) ? ' panel-wide' : '') + (p.chart ? ' panel-chart' : '')
          + (id !== 'tasks' && id !== 'queue' && !this.error && !this.panels[this.panelKey(p)] ? ' panel-waiting' : '');	// Tasks has its own loading and retry message.
      },
      mountGrid() {
        const grid = document.getElementById('grid');
        const panels = new Map(Array.from(grid.querySelectorAll(':scope > [data-panel]'), el => [el.dataset.panel, el]));
        const defaults = PANELS.map(p => p.id);
        const saved = Array.isArray(this.layout.order) ? this.layout.order.filter(id => defaults.includes(id)) : [];
        const order = saved.length ? saved : [...defaults, ...panels.keys()];
        defaults.forEach((id, i) => {	// a panel the saved order does not know follows its nearest default predecessor
          if (!order.includes(id)) order.splice(order.indexOf(defaults.slice(0, i).reverse().find(p => order.includes(p))) + 1, 0, id);
        });
        new Set(order).forEach(id => { if (panels.has(id)) grid.appendChild(panels.get(id)); });
        this.watchScreen(panels.values());
        Sortable.create(grid, {
          handle: '.card-header', draggable: '[data-panel]', animation: 150, filter: 'select,input,button,a,label', preventOnFilter: false,
          delay: 250, delayOnTouchOnly: true, touchStartThreshold: 5,	// touch: a swipe over a card header scrolls, a long press drags
          onEnd: () => {
            const ids = Array.from(grid.querySelectorAll(':scope > [data-panel]'), (el) => el.dataset.panel);
            this.layout.order = [...new Set(ids.filter(id => defaults.includes(id)))];
            this.saveLayout();
          },
        });
      },

      // ---- data refresh ----
      onScreen(id) {
        const box = document.querySelector('[data-panel="' + id + '"]')?.getBoundingClientRect();
        return !!box && box.height > 0 && box.bottom > -SCREEN_MARGIN && box.top < window.innerHeight + SCREEN_MARGIN && !this.isHidden(id);
      },
      // shown: ids of the panels on the screen; ids: what a refresh asks for.
      wantedPanels() {
        const shown = PANELS.map(p => p.id).filter(id => this.onScreen(id));
        return { shown, ids: [...new Set([...STRIP, ...shown, shown.includes('providers') ? 'providers' : 'providers:strip'])] };
      },
      // A panel that comes onto the screen (scrolled, shown, moved) loads at once.
      watchScreen(panels) {
        if (typeof IntersectionObserver === 'undefined') return;	// without it a panel loads at the next refresh
        const observer = new IntersectionObserver(() => {
          clearTimeout(this.screenTimer);
          this.screenTimer = setTimeout(() => {
            if (this.seq && !this.machineKey && this.wantedPanels().shown.some(id => !this.shownPanels.includes(id))) this.poll();
          }, 100);
        }, { rootMargin: SCREEN_MARGIN + 'px 0px' });
        for (const el of panels) observer.observe(el);
      },
      async checkVersion() {
        const now = performance.now();
        if (document.hidden || this.planned || (this.versionCheckedAt !== null && now - this.versionCheckedAt < VERSION_CHECK_MS)) return;
        this.versionCheckedAt = now;
        try {
          const meta = await api('GET', '/meta');
          this.meta.machine_projects = meta.machine_projects;
          if (!this.serverChanged(meta)) this.applyProjects(meta);
        } catch (e) { /* retry at the next check */ }
      },
      async loadProjects() {
        if (this.loadingProjects) return;
        this.loadingProjects = true;
        try { this.applyProjects(await api('GET', '/meta')); } catch (e) { /* the next refresh asks again */ }
        this.loadingProjects = false;
      },
      // Projects registered, renamed or removed while the page is open. A chosen filter follows its project to a new name; open forms keep their values.
      applyProjects(meta) {
        if (!meta.projects_version || meta.projects_version === this.meta.projects_version) return;
        // The local filter and creation forms only route within the serving ledger.
        for (const key of Object.keys(meta.machine_projects || {})) delete meta.projects[key];
        const chosen = this.projectPanels().map(id => [id, this.opt(id, 'project', '')]).filter(([, value]) => value)
          .map(([id, value]) => [id, this.listedProject(value)]);
        for (const key of ['project_names', 'projects', 'project', 'project_name', 'project_folder', 'default_project', 'projects_version']) this.meta[key] = meta[key];
        let renamed = false;
        for (const [id, old] of chosen) {
          const now = old && old.folder && !this.listedProject(this.opt(id, 'project', '')) && (this.meta.project_names || []).find(p => p.folder && p.key === old.key);
          if (now) { this.layout.opts[id].project = now.name; renamed = true; }
        }
        if (renamed) this.saveLayout();
        const m = this.modal;
        if (m.projects) m.projects = this.projectNames(m.form.project, m.adding);
        this.refresh();
      },
      machineOptions() {
        const rows = Object.entries(this.meta.machine_projects || {});
        if (this.machineKey && !rows.some(([id]) => id === this.machineKey)) rows.push([this.machineKey, 'Project unavailable']);
        return rows.map(([id, name]) => ({ id, label: rows.some(([k, n]) => k !== id && n === name) ? name + ' · ' + id.slice(-8) : name }));
      },
      machineName() {
        return this.machineOptions().find(p => p.id === (this.machineKey || this.meta.machine_home))?.label || 'Project unavailable';
      },
      switchMachine(key) {
        this.machineKey = key === this.meta.machine_home ? '' : key;
        this.machineData = null;
        this.error = this.generatedAt = '';
        this.timedOut = false;
        this.online = true;
        this.menuOpen = false;
        this.refresh();
      },
      async refreshMachine(seq) {
        try {
          const result = await api('GET', '/panels?ids=context,tasks,questions&project=' + encodeURIComponent(this.machineKey));
          if (seq !== this.seq || this.serverChanged(result)) return;
          this.meta.machine_projects = result.machine_projects;
          this.revision = result.revision;
          this.machineData = result.panels;
          this.generatedAt = result.generated_at;
          this.error = '';
          this.online = true;
          this.timedOut = false;
        } catch (e) {
          if (seq !== this.seq) return;
          this.timedOut = e.status === 0 && e.code === 'timeout';
          this.online = e.status > 0 || e.code !== 'network';
          this.error = e.message;
          if (!this.timedOut) { this.machineData = null; this.generatedAt = ''; }
        } finally {
          if (seq === this.seq) this.schedule();
        }
      },
      spec(p) {
        return p.data === 'usage' ? 'usage:' + this.opt(p.id, 'range', p.range) + ':*' : (p.data || p.id);	// '*': every provider
      },
      panelKey(p) { return this.spec(p); },	// one entry holds all projects
      refreshInterval() {
        const value = this.layout.refresh;
        return Number.isInteger(value) && value >= 0 && value <= 86400 ? value : this.meta.refresh_seconds;
      },
      // Used (mouse, keys, touch or a dialog in the last 60 s) or a running time on the screen: the chosen interval, else at least 15 s.
      pageInUse() {
        return Date.now() - this.usedAt < IN_USE_MS || !!this.modal.kind
          || this.shownPanels.includes('queue') && (this.queue.data?.jobs || []).some((j) => j.state === 'running' || j.state === 'copying');
      },
      pace() {
        const seconds = this.refreshInterval();
        return seconds > 0 && !this.pageInUse() ? Math.max(seconds, IDLE_SECONDS) : seconds;
      },
      used() {
        const waiting = !this.pageInUse();
        this.usedAt = Date.now();
        if (waiting && this.timer && !document.hidden) this.poll();
      },
      later(fn, ms) { return setTimeout(fn, ms); },
      schedule() {
        clearTimeout(this.timer);
        const step = this.refreshInterval();
        if (step > 0) this.wait(++this.turn, step, this.pace());
      },
      // A waiting page asks each STEP whether anything changed, and reads its panels when it did or LEFT is over.
      wait(turn, step, left) {
        this.timer = this.later(async () => {
          const quiet = !document.hidden && left > step && !(await this.changed());
          if (turn !== this.turn) return;	// a newer read set its own timer
          if (quiet) this.wait(turn, step, left - step); else if (document.hidden) this.pending = true; else this.poll();
        }, Math.min(step, left) * 1000);
      },
      async changed() {
        try {
          const now = await api('GET', '/revision');
          return this.serverChanged(now) || now.revision !== this.revision;
        } catch (e) { return true; }	// the read of the panels shows the fault
      },
      // A write, filter change or explicit reload invalidates older replies. Timer ticks do not.
      async refresh() {
        clearTimeout(this.timer);
        ++this.turn;
        results.clear();
        ++this.seq;
        if (this.machineKey && !document.hidden) return this.refreshMachine(this.seq);
        return this.poll();
      },
      async poll() {
        if (document.hidden) { this.pending = true; return; }	// asked for when the tab is shown again
        if (this.machineKey) return this.refresh();
        const { shown, ids } = this.wantedPanels(), specs = ids.filter(id => id !== 'queue');	// the queue has its own read
        this.shownPanels = shown;
        this.stripOnly = !shown.includes('providers');
        this.schedule();
        // Timed only when no earlier read is still under way (this one would not wait for it) and the page stays visible.
        const start = performance.now(), seq = this.seq, timed = !flights.size && !document.hidden;
        let hidden = false;
        const watch = () => { hidden = hidden || document.hidden; };
        document.addEventListener('visibilitychange', watch);
        await Promise.all([
          shown.includes('queue') && this.loadQueue(),
          shown.includes('task-loop') && this.loadLoop(),
          this.load(specs.filter(s => s === 'questions'), 'questions', READ_TIMEOUT_MS),	// a saved answer is shown before the tasks and gauges are ready
          this.load(specs.filter(s => LIVE.includes(s) && s !== 'questions' || s === 'task-loop'), 'live', READ_TIMEOUT_MS),
          this.load(specs.filter(s => s === 'sqlite'), 'sqlite', READ_TIMEOUT_MS),
          this.load(specs.filter(s => s === 'context' ? shown.includes(s) : !LIVE.includes(s) && s !== 'sqlite' && s !== 'task-loop'), 'stats', STATS_TIMEOUT_MS),
        ]);
        document.removeEventListener('visibilitychange', watch);
        if (!timed || hidden || seq !== this.seq || !this.online || ![...results.values()].every(s => s.ok)) return;	// a failed poll has no time
        if (!measured.filled) { measured.filled = true; measure('all', performance.now() - measured.start); }
        else measure('refresh', performance.now() - start);
        measure('age', Date.now() - Date.parse(this.generatedAt));
      },
      async load(ids, phase, timeoutMs) {
        if (!ids.length) { results.delete(phase); wanted.delete(phase); }	// no panel of this phase on the screen: no old time or error, no waiting read
        const batches = new Map();
        for (const id of ids) {
          const panel = PANELS.find(p => p.id === id) || { id }, query = '';	// one entry holds all projects and providers
          if (!batches.has(query)) batches.set(query, new Set());
          const specs = batches.get(query);
          specs.add(this.spec(panel));
        }
        const seq = this.seq;
        await Promise.all(Array.from(batches, async ([query, specs]) => {
          const key = phase + query;
          if (!results.has(key)) results.set(key, {});
          wanted.set(key, specs);
          let previous = flights.get(key);
          if (previous) {
            if (previous.seq === seq && [...specs].every(s => previous.specs.has(s))) return;
            do {
              await previous.promise;
              if (seq !== this.seq || wanted.get(key) !== specs) return;	// a later poll asks for other panels
              previous = flights.get(key);
            } while (previous);
            // Hidden or scrolled on while waiting: a new poll looks at what is shown now.
            if (document.hidden || String(this.wantedPanels().shown) !== String(this.shownPanels)) return this.poll();
          }
          const versions = [...specs].filter(s => this.panels[s + query]).map(s => s + '=' + this.panels[s + query].version);
          const result = {};
          const promise = this.loadBatch([...specs], versions, seq, query, timeoutMs, ++request, result);
          flights.set(key, {seq, promise, specs});
          try { result.ok = await promise; } finally { flights.delete(key); }
          if (seq !== this.seq || !wanted.has(key)) return;	// outdated, or no panel of this phase is on the screen any more
          results.set(key, result);
          // A fast success must not clear an unrelated error or date the oldest panel as current.
          const states = [...results.values()];
          this.online = !states.some(s => s.offline);
          this.timedOut = states.some(s => s.timedOut);
          const failed = states.find(s => s.error);
          if (failed) this.error = failed.error;
          if (states.every(s => s.ok)) {
            this.error = '';
            this.generatedAt = states.map(s => s.at).sort()[0];
          }
        }));
      },
      // An unchanged tasks panel brings only what the clock moved: it goes into the rows already held.
      applyClock(key, clock) {
        const data = this.panels[key].data;
        const apply = (own, now) => {
          for (const row of own.open || []) if (now.rows?.[row.id]) { delete row.progress_elapsed_seconds; Object.assign(row, now.rows[row.id]); }
          if (own.task_loop && now.observed) own.task_loop.observed = now.observed;
          for (const r of own.task_loop?.recurring || []) Object.assign(r, now.recurring?.[r.id]);
          if (own.verification && 'verified' in now) own.verification.last_verified = now.verified;
        };
        apply(data, clock);
        for (const [project, own] of Object.entries(data.by_project || {})) apply(own, clock.by_project?.[project] || {});
        this.receivedAt[key] = Date.now();
      },
      async loadBatch(specs, known, seq, query, timeoutMs, order, result) {
        const tasks = specs.includes('tasks');
        if (tasks) { this.tasksRefreshing = true; this.taskError = ''; }
        try {
          const res = await api('GET', '/panels?ids=' + encodeURIComponent(specs.join(',')) + '&known=' + encodeURIComponent(known.join(',')) + query + (this.meta.projects?.home ? '&projects=all' : ''), undefined, false, timeoutMs);
          if (seq !== this.seq) return false;	// an older answer must not overwrite a newer one
          const got = res?.panels && typeof res.panels === 'object' ? res.panels : {};
          const failed = specs.filter((s) => {	// a panel with an error entry or no usable answer keeps its last good data
            const p = got[s];
            return !p || typeof p !== 'object' || p.error || p.version === 'error' || (p.unchanged ? !this.panels[s + query] : p.data == null || (s === 'tasks' && (!Array.isArray(p.data.open) || !Array.isArray(p.data.recent_done))));
          });	// null or incomplete task data is a failed panel: it never replaces the stored entry nor discards the healthy panels
          if (!failed.length && !res.generated_at) throw new ApiFailure(200, 'incomplete', 'The dashboard returned no refresh time.');	// no time to show: report it and retry
          if (order > lastMeta) {
            lastMeta = order;
            if (this.serverChanged(res)) return false;
            if (res.machine_projects) this.meta.machine_projects = res.machine_projects;
            if (res.projects_version && res.projects_version !== this.meta.projects_version) this.loadProjects();
          }
          // The revision a waiting page compares with is that of the live panels: a later read of the statistics must not move it past them.
          if (order > lastRevision && (specs.some(s => LIVE.includes(s) && s !== 'questions' || s === 'task-loop') || !wanted.has('live'))) {
            lastRevision = order;
            this.revision = res.revision;
          }
          specs.forEach((s) => {	// only the requested specs; healthy ones are stored even when another panel failed
            const p = got[s];
            if (s === 'context' && !failed.includes(s)) {
              if (order < lastContext) return;	// live and statistics both carry context
              lastContext = order;
            }
            if (!failed.includes(s) && p.clock) this.applyClock(s + query, p.clock);
            if (!failed.includes(s) && !p.unchanged) {
              const old = this.panels[s + query];
              if (old) p.data = share(Alpine.raw(old).data, p.data);
              this.panels[s + query] = p; this.receivedAt[s + query] = Date.now();
            }
            if (measured.on && !measured.gotData && this.panels[s + query]) { measured.gotData = true; measure('first', performance.now() - measured.start); }
          });
          if (!failed.includes('questions') && got.questions && !got.questions.unchanged) {
            for (const sent of Object.values(this.sendingQuestions)) {
              if (this.questionRow(sent.id)?.revision > sent.revision) delete this.sendingQuestions[sent.id];
            }
            this.refreshQuestion();
          }
          if (!failed.includes('tasks') && got.tasks) this.refreshTaskStar();
          this.restoreViewFilters().catch(function () {});
          if (!failed.length) result.at = res.generated_at;
          if (!this.generatedAt && !failed.length) this.generatedAt = res.generated_at;	// first load: nothing older to mislead
          if (specs.some((s) => s.indexOf('usage') === 0)) this.$nextTick(() => this.drawCharts());
          if (failed.length) {	// the header badge stays until a later refresh succeeds for every panel (the schedule retries)
            result.error = 'panel ' + failed.join(', ') + ' unavailable' + (failed.every((s) => this.panels[s + query]) ? ' (showing last data)' : '');
            if (failed.includes('tasks')) this.taskError = result.error;
            return false;
          }
          return true;
        } catch (e) {
          if (seq !== this.seq) return false;
          if (e.status === 0 && e.code === 'network') result.offline = true;
          if (e.status === 0 && e.code === 'timeout') {
            result.timedOut = true;
            ++measured.timedOut;	// one request, whatever it asked for
            for (const id of new Set(specs.map(s => s.split(':')[0]))) measured.timeouts[id] = (measured.timeouts[id] || 0) + 1;
          }
          result.error = e.message || 'error';
          if (tasks) this.taskError = result.error;
          return false;
        } finally {
          if (tasks && seq === this.seq) this.tasksRefreshing = false;
        }
      },
      serverChanged(server) {
        this.restartError = server.restart_error || '';
        const changed = (server.server_id && server.server_id !== this.meta.server_id)
          || (PAGE_VERSION && server.page_version && server.page_version !== PAGE_VERSION);
        this.newVersion = changed ? [server.server_id, server.page_version].join('.') : '';
        return this.reloadVersion(false);
      },
      reloadBlocked() {
        return document.hidden || !!this.modal.kind || this.busy || this.snapshotPending || !!this.taskQuery || !!this.questionQuery || !!document.querySelector('[data-dirty="1"]');
      },
      reloadVersion(manual) {
        if (!this.newVersion || this.planned || this.reloadBlocked()) return false;
        const key = 'smk-v2-reloaded-' + this.meta.project_key + '-' + this.newVersion;
        try {
          if (!manual && sessionStorage.getItem(key)) return false;
          sessionStorage.setItem(key, '1');
        } catch (e) { if (!manual) return false; }
        this.planned = true;
        this.reloadPage();
        return true;
      },
      reloadPage() { location.reload(); },
      loaded(id) {
        const p = PANELS.find(function (x) { return x.id === id; });
        let entry = this.panels[this.panelKey(p)];
        if (id === 'providers') {	// off the screen only the strip's data is refreshed
          const strip = this.panels['providers:strip'];
          entry = this.stripOnly ? strip || entry : entry || strip;
        }
        return entry ? entry.data : null;
      },
      // Panels are loaded for all projects and providers; the panel's filters are applied here.
      d(id) {
        const data = this.loaded(id);
        return this.filtered(id === 'questions' && data ? this.withSentQuestions(data) : data, id);
      },
      filtered(data, id) {
        if (!data) return data;
        const label = LABEL_PANELS.includes(id), chart = PANELS.find(p => p.id === id)?.data === 'usage';
        const choice = label ? this.projectParam(id, false, true) && this.projectChoice(id) : this.projectKey(id);
        const provider = chart ? this.opt(id, 'provider', 'all') : '';
        if (!choice && !chart) return data;
        const work = chart ? this.opt(id, 'work', 'all') : '';
        const known = narrowed.get(data) || new Map(), key = choice + '|' + provider + '|' + work;
        if (!known.has(key)) narrowed.set(data, known.set(key, this.narrow(id, data, choice, provider, work)));
        return known.get(key);
      },
      projectKey(id) { return decodeURIComponent(this.projectParam(id).slice('&project='.length)); },
      narrow(id, data, key, provider, work) {
        if (LABEL_PANELS.includes(id)) {
          const mine = rows => (rows || []).filter(x => this.inProject(x, id));
          if (id === 'questions') return { ...data, open: mine(data.open), other: mine(data.other) };
          const open = mine(data.open);
          return { ...data, open, recent_done: mine(data.recent_done), in_review: open.filter(t => t.state === 'review').length };
        }
        const own = rows => (rows || []).filter(x => (x.project_id || 'home') === key);
        if (key && id === 'context') {
          const master = data.master, unread = data.by_project?.[key]?.inbox_unread;
          return { ...data, context: { ...data.context, subagents: own(data.context?.subagents) },
            master: master?.inbox_unread == null ? master : { ...master, inbox_unread: unread ?? 0 } };
        }
        // Sums: the server sends the fields that differ per project. A project it does not know yet waits for the next refresh.
        if (key && data.by_project) {
          if (!data.by_project[key]) return null;
          data = { ...data, ...data.by_project[key] };
        }
        if (!provider || !data.by_provider) return data;
        const all = data.by_provider[provider] || data.by_provider.all;
        const groups = data.by_work?.[all.provider] || {};
        if (work === 'unknown' && !groups.unknown) work = 'all';
        const selected = work === 'all' ? all : groups[work];
        const columns = Object.entries((selected || all).series);
        const series = ((selected || all).series.label || []).map((_, i) => Object.fromEntries(
          columns.map(([name, values]) => [name, selected || name === 'label' || name === 'epoch' ? values[i] : 0])));
        const totals = selected ? selected.totals : Object.fromEntries(Object.keys(all.totals).map(name => [name, 0]));
        return { ...all, series, totals, heatmap: selected ? selected.heatmap : { ...all.heatmap, cells: [] }, work, groups };
      },
      usageChoices(id) {
        return Object.entries(USAGE_WORK).filter(([work]) => work !== 'unknown' || this.d(id)?.groups?.unknown);
      },
      usageWorkLabel(id) {
        return USAGE_WORK[this.d(id)?.work || this.opt(id, 'work', 'all')];
      },
      usageShares(id) {
        const data = this.d(id);
        if (!data) return '';
        const all = this.opt(id, 'mode', 'fresh') === 'all';
        const counts = Object.entries(data.groups).map(([work, { totals }]) =>
          [work, totals.fresh + (all ? totals.cache_read : 0)]).filter(([, n]) => n > 0).sort((a, b) => b[1] - a[1]);
        const total = counts.reduce((sum, [, n]) => sum + n, 0);
        return counts.map(([work, n]) => (work === 'tasks' ? 'Tasks' : USAGE_WORK[work]) + ' ' +
          Math.round(n * 100 / total) + ' %').join(' · ') || 'No token usage';
      },


      // ---- overview: the strip at the top and the tab title use the same numbers (null = not loaded) ----
      overview() {
        const tasks = this.d('tasks'), questions = this.d('questions'), ctx = this.d('context');
        const quotas = this.catalog().filter(function (p) { return (p.enabled || p.is_master) && p.quota_view.known; });
        const o = {
          questions: questions ? questions.open.length : null,
          unreadQuestions: questions ? questions.open.filter(q => q.read !== true).length : null,
          answers: questions ? (questions.other || []).filter(q => q.turn === 'answered' && !q.info && q.read !== true).length : null,
          blocked: tasks ? tasks.open.filter((t) => taskGroup(t) === 'blocked').length : null,
          inReview: tasks ? (tasks.in_review ?? tasks.ready_to_merge) : null,	// ready_to_merge: key of older servers
          running: tasks ? tasks.open.filter(function (t) { return t.live_workers ? t.live_workers.length > 0 : t.state === 'in_progress'; }).length : null,
          agents: ctx ? (ctx.context.subagents || []).filter(function (a) { return ['RUNNING', 'WAITING', 'FINISHING'].includes(a.state); }).length : null,
          inbox: ctx ? ctx.master.inbox_unread : null,
          quota: quotas.reduce(function (low, p) { return low && low.quota_view.left_pct <= p.quota_view.left_pct ? low : p; }, null),
        };
        o.needs = questions && tasks ? o.unreadQuestions + o.blocked + o.answers + o.inReview : null;
        return o;
      },
      countText(n, one, many) { return (n == null ? '—' : n) + ' ' + (n === 1 ? one : many); },
      tabTitle() {
        if (this.machineKey) return this.machineName() + ' · Session Master Kit';
        const n = this.overview().unreadQuestions;
        return this.meta.project ? (n ? '(' + n + ') ' : '') + this.meta.project + ' · Session Master Kit' : 'Session Master Kit dashboard';
      },
      startTour(ev) { startTour(this, ev.currentTarget); },
      goTo(id) {
        if (this.isHidden(id)) this.toggleHidden(id);
        setTimeout(function () {	// x-show displays a panel that was hidden one frame later
          const el = document.querySelector('[data-panel="' + id + '"]');
          el.tabIndex = -1;
          el.focus({ preventScroll: true });
          el.scrollIntoView({ block: 'start' });
        }, 50);
      },
      // A counter leads to a list with the same number of rows: filters that hide some of them are cleared.
      goToQuestions() {
        this.showClosed = false;
        this.showSearchResults = false;
        this.goTo('questions');
      },
      goToTasks(group) {
        this.taskQuery = '';
        if (this.onlyTaskBookmarks()) this.setOpt('tasks', 'onlyBookmarks', false);
        if (this.opt('tasks', 'onlyJoint', false)) this.setOpt('tasks', 'onlyJoint', false);
        if (group === 'review') this.tasksReview = true;
        else this.setOpt('tasks', 'group', group);
        if (this.d('tasks') && this.tasksShown().length < this.d('tasks').open.filter(function (t) { return inTaskGroup(t, group); }).length) {
          this.setOpt('tasks', 'project', '');
          this.setOpt('tasks', 'onlyProvider', '');
        }
        this.goTo('tasks');
      },

      // ---- charts ----
      drawCharts() {
        PANELS.filter((p) => p.chart && !this.isHidden(p.id)).forEach((p) => {
          const data = this.d(p.id);
          const heat = document.getElementById('heat-' + p.id);
          if (!data || !heat) return;
          const bar = document.getElementById('chart-' + p.id), entry = this.panels[this.panelKey(p)];
          const seen = [Alpine.raw(data), entry.version, this.opt(p.id, 'mode', 'fresh'), document.documentElement.dataset.bsTheme, bar, heat, bar && bar.clientWidth, heat.clientWidth, bar && bar.clientHeight];
          const last = drawn.get(p.id);
          if (last && charts.get('chart-' + p.id) && charts.get('heat-' + p.id) && last.every(function (v, i) { return v === seen[i]; })) return;
          drawn.set(p.id, seen);
          // Set the heatmap height before ECharts measures the bar's remaining space in the flex column.
          heat.style.height = (30 + 22 * data.heatmap.rows.length) + 'px';
          const all = this.opt(p.id, 'mode', 'fresh') === 'all';
          const keys = all ? ['input', 'cache_creation', 'output', 'cache_read'] : ['input', 'cache_creation', 'output'];
          const names = { input: 'Input', cache_creation: 'Cache creation', output: 'Output', cache_read: 'Cache read' };
          const colors = { input: '#4299e1', cache_creation: '#0ca678', output: '#f76707', cache_read: '#ae3ec9' };
          this.chart('chart-' + p.id, {
            tooltip: { trigger: 'axis', valueFormatter: fmtAxisK }, legend: { type: 'scroll', top: 0, itemWidth: 14, itemGap: 8 },
            grid: { left: 50, right: 10, top: 30, bottom: 30 },
            xAxis: { type: 'category', data: data.series.map(function (b) { return b.label; }) },
            yAxis: { type: 'value', minInterval: 1, axisLabel: { formatter: fmtAxisK } },
            series: keys.map(function (k) { return { name: names[k], type: 'bar', stack: 'tokens', itemStyle: { color: colors[k] }, data: data.series.map(function (b) { return b[k]; }) }; }),
          });
          // Colour by the square root of the hour's tokens (dimension 4) so one busy hour does not flatten the rest; tooltip and labels keep the true tokens.
          const dark = document.documentElement.dataset.bsTheme === 'dark';
          const top = Math.sqrt(Math.max(1, ...data.heatmap.cells.map(function (c) { return all ? c[3] : c[2]; })));
          // Last 24 h: the hour strip starts at the bars' first full hour, so both read in the same time order; day rows keep 00-23.
          const first = data.bucket !== '1d' && /^(\d\d):(\d\d)/.exec(String((data.series[0] || {}).label || ''));
          const start = first ? (Number(first[1]) + (Number(first[2]) > 0 ? 1 : 0)) % 24 : 0;
          const cells = data.heatmap.cells.map(function (c) {
            const tokens = all ? c[3] : c[2], share = Math.sqrt(tokens) / top;
            return { value: [(c[0] - start + 24) % 24, c[1], tokens, c[4], Math.sqrt(tokens), c[0]], label: { color: dark ? (share < 0.6 ? '#ffffff' : '#0b1b2e') : (share < 0.5 ? '#1b2a4a' : '#ffffff') } };
          });
          const roomy = function () { return heat.clientWidth >= 800; };	// 24 numbers do not fit a narrow chart
          this.chart('heat-' + p.id, {
            tooltip: { formatter: function (x) { return data.heatmap.rows[x.value[1]] + ' ' + String(x.value[5]).padStart(2, '0') + ':00 — ' + fmtAxisK(x.value[2]) + ' tokens, ' + x.value[3] + ' requests'; } },
            grid: { left: data.bucket === '1d' ? 110 : 70, right: 10, top: 5, bottom: 25 },
            xAxis: { type: 'category', data: Array.from({ length: 24 }, function (_, i) { return String((start + i) % 24).padStart(2, '0'); }) },
            yAxis: { type: 'category', data: heatRows(data, all), inverse: true },
            visualMap: { show: false, dimension: 4, min: 0, max: top, inRange: { color: dark ? ['#1b3a5c', '#3b82c4', '#9fd3ff'] : ['#e8f0fe', '#6b8fe8', '#1e3a8a'] } },
            series: [{ type: 'heatmap', data: cells, label: { show: data.heatmap.rows.length <= 7, formatter: function (x) { return roomy() ? fmtAxisK(x.value[2]) : ''; }, fontSize: 9 } }],
          });
        });
      },
      chart(id, option) {
        const el = document.getElementById(id);
        if (!el) return;
        let c = charts.get(id);
        if (!c || c.getDom() !== el) { c = echarts.init(el, document.documentElement.dataset.bsTheme === 'dark' ? 'dark' : null); charts.set(id, c); }
        c.setOption(Object.assign({ backgroundColor: 'transparent', animation: false }, option), true);
        c.resize();
      },

      // ---- feedback ----
      // The running try shows on the pressed button and in a quiet note. After the third failure the text stays where it is,
      // the other buttons work again and the message offers another round.
      watchSaves() {
        saveUi = {
          trying: (attempt, button) => {
            this.saveTry = attempt ? 'Saving, try ' + attempt + ' of 3' : '';
            if (attempt) button?.setAttribute('data-saving', 'try ' + attempt + ' of 3'); else button?.removeAttribute('data-saving');
          },
          ask: (route, text) => new Promise((resolve) => {
            this.saveFail?.answer(false);
            const busy = this.busy;
            this.busy = false;
            this.saveFail = { route, text, answer: (again) => { this.saveFail = null; if (again) this.busy = busy; resolve(again); } };
          }),
          cancel: (route) => { if (this.saveFail?.route === route) this.saveFail.answer(false); },
        };
      },
      // Same text = one message with a count. Errors stay until closed; success messages go away after 6 s.
      toast(text, kind) {
        kind = kind || 'success';
        let t = this.toasts.find(function (x) { return x.text === text && x.kind === kind; });
        if (t) t.count++; else { t = { id: Date.now() + Math.random(), text: text, kind: kind, count: 1 }; this.toasts.push(t); }
        if (kind === 'danger') return;
        clearTimeout(t.timer);
        t.timer = setTimeout(() => { this.dismissToast(t.id); }, 6000);
      },
      dismissToast(id) { this.toasts = this.toasts.filter(function (x) { return x.id !== id; }); },
      // The page's own confirmation dialog; `go` runs after the dialog is closed.
      askConfirm(title, text, okLabel, go) { this.openModal('confirm', { title: title, text: text, okLabel: okLabel, go: go }); },
      confirmGo() {
        const go = this.modal.go;
        document.getElementById('dlg').addEventListener('hidden.bs.modal', go, { once: true });
        this.closeModal();
      },
      // The box shows the saved value: it changes only when the server has saved the new one.
      setCommit(row, box) {
        const on = box.checked;
        box.checked = row.git === 'commit';
        const post = (stamp) => api('POST', '/git-setting', { server_id: this.meta.server_id, project: row.key, commit: on, stamp });
        const send = async () => {
          this.busy = true;	// no click before the rows carry the new stamp
          try {
            let data;
            try { data = await post(row.stamp); } catch (e) {
              if (e.status !== 409) throw e;
              const rows = (await api('GET', '/panels/projects')).rows, now = rows.find(r => r.key === row.key);
              this.showProjects(rows);
              // Only the stamp was old: the project is as the author saw it, so the click is sent once more.
              if (!now || now.archived || now.git !== row.git || now.path !== row.path || now.stamp === row.stamp) throw e;
              data = await post(now.stamp);
            }
            this.toast(data.message || 'Saved');
            this.showProjects(data.rows);
          } catch (e) { this.toast(e.message, 'danger'); } finally { this.busy = false; }
          this.refresh();	// a read that started before the write is dropped
        };
        if (on) this.askConfirm('Commit and push', 'SMK will commit and push in ' + row.name + ' (' + row.path + ').', 'Switch on', send);
        else send();
      },
      showProjects(rows) { if (rows) this.panels.projects = { version: '', data: { rows } }; },
      // Runs an API write, shows its message, refreshes the panels. Returns the data, or null on failure (message shown).
      // The two requests of a "hooks missing" warning: the answer or the refusal stays beside the button.
      async hookFix(write, body) {
        this.busy = true;
        try { return { data: await (write ? api('POST', '/hooks/apply', body) : api('POST', '/hooks/preview', body)) }; }
        catch (e) { return { error: e.message }; }
        finally { this.busy = false; }
      },
      ignoredWarnings(field) { return this.loaded('context')?.context?.ignored_warnings?.[field]?.ignore || []; },
      warningIgnored(field, names) {
        const saved = this.ignoredWarnings(field);
        return names?.length && names.every(n => saved.includes(n));
      },
      warningName(field, name) {
        if (field === 'tool_hints') return ({ rg: 'ripgrep', 'smk-exclude': '.smk backup and indexing',
          'smk-compress': 'Agent work file compression' })[name] || name;
        const [host, hook] = name.includes(':') ? name.split(':', 2) : ['', name];
        const label = host && this.providerLabel(host);
        const hostLabel = label === host ? cap(host.replaceAll('-', ' ')) : shortProvider(label);
        return (hostLabel ? hostLabel + ' · ' : '') + cap(hook.replaceAll('-', ' '));
      },
      async changeWarning(field, names, ignore) {
        this.busy = true;
        try {
          const body = { server_id: this.meta.server_id, [field]: { ignore: names } };
          const saved = ignore ? await api('POST', '/context/ignore', body) : await api('POST', '/context/show-again', body);
          this.loaded('context').context.ignored_warnings = saved;
          this.refresh();
        } catch (e) { this.toast(e.message, 'danger'); }
        finally { this.busy = false; }
      },
      // The Apply button of a kit command: preview, then run; the preview reports the run until it has ended.
      async commandPreview(box, name) {
        box.error = '';
        const answer = await this.toolFix(false, { server_id: this.meta.server_id, tool: name });
        box.p = answer.data || null;
        box.error = answer.error || '';
      },
      async commandApply(box, name) {
        const plan = box.p;
        const sent = await this.toolFix(true, { server_id: this.meta.server_id, tool: name, token: plan.token });
        box.p = null;
        box.error = sent.error || '';
        if (!sent.data) return;
        box.r = { running: true };
        for (let wait = 200; box.r.running; wait = Math.min(wait * 2, 2000)) {
          await new Promise((resolve) => setTimeout(resolve, wait));
          if (this.warningIgnored('tool_hints', [name])) return;
          try { box.r = (await api('POST', '/tools/preview', { server_id: this.meta.server_id, tool: name })).last || { running: false, exit_code: null }; }
          catch (e) { box.r = null; box.error = e.message; return; }
        }
        const success = box.r.exit_code === 0;
        const result = success && name === 'smk-compress' ? 'Compression enabled for new agent work files.'
          : plan.command + ': exit code ' + (box.r.exit_code ?? 'none');
        this.toast(result, success ? undefined : 'danger');
        this.refresh();
      },
      // The same two requests of a hint for a missing developer tool.
      async toolFix(write, body) {
        this.busy = true;
        try { return { data: await (write ? api('POST', '/tools/apply', body) : api('POST', '/tools/preview', body)) }; }
        catch (e) { return { error: e.message }; }
        finally { this.busy = false; }
      },

      async act(method, path, body, okText, submitted) {
        this.busy = true;
        const reply = method === 'POST' && path.match(/^\/questions\/(\d+)\/(?:answer|followup|review)$/);
        const id = reply && (body.owner || Number(reply[1]));
        if (id) {
          const q = this.questionRow(id) || this.modal.tabs?.[id] || this.modal.question;
          if (q?.id === id) this.sendingQuestion({ ...q, revision: body.other_revision ?? body.revision });
        }
        const m = this.modal, sent = method + path + JSON.stringify(body);
        const allowed = m.warnedSend === sent;
        if (!allowed && m.warnedSend) delete m.warnedSend;
        try {
          const recover = submitted && (async (e) => {
            submitted.uncertain ||= passingFailure(e) || e.code === 'unavailable' || e.status === 200 || e.status === 409;
            if (!submitted.seen && submitted.uncertain && this.modal === m) await this.refreshQuestion(true);
            return submitted.seen;
          });
          const data = await api(method, path, allowed ? { ...body, allow_trigger: true } : body, false, undefined, undefined, recover);
          delete m.warnedSend;
          if (method === 'POST' && path === '/questions' && data.question_id && !this.questionRow(data.question_id)) {
            this.sendingQuestion({ id: data.question_id, revision: 0, starter: 'author', title: body.text.trim().split('\n')[0].slice(0, 90),
              project: body.project, topic: body.topic, bookmarked: !!body.bookmarked, exchange_count: 1 });
          }
          if (!submitted?.seen) this.toast(okText || (data && data.message) || 'Saved');
          if (submitted) submitted.acknowledged = true;
          this.refresh();
          return data || {};
        } catch (e) {
          if (id) delete this.sendingQuestions[id];
          if (submitted?.seen) return {};
          if (submitted) {
            submitted.error = e.message;
            submitted.status = e.status;
            if (!submitted.uncertain && m.pendingAnswer === submitted) m.pendingAnswer = null;
          }
          if (e.code === 'trigger_words') m.warnedSend = sent;
          if (this.modal === m && m.kind) m.error = e.message; else this.toast(e.message, 'danger');
          return null;
        } finally { this.busy = false; }
      },

      canSnapshot(stats) {
        return !this.machineKey && !this.busy && !this.snapshotPending && !!this.meta.server_id && stats.active_bytes != null;
      },
      async createSnapshot(stats) {
        if (!this.canSnapshot(stats)) return;
        this.snapshotPending = true;
        try {
          const result = await api('POST', '/ledgers/' + stats.id + '/snapshot', { server_id: this.meta.server_id });
          this.toast(result.created ? 'Ledger snapshot created.' : 'No active revisions to snapshot.');
          this.refresh();
        } catch (e) { this.toast(e.message, 'danger'); }
        finally { this.snapshotPending = false; }
      },

      // ---- modals ----
      openModal(kind, fields) {
        if (this.modal.kind === 'questionSearch') this.cancelQuestionSearch();	// no "hide" event when the dialog only changes
        this.modal = Object.assign({ kind: kind, error: '' }, fields || {});
        this.pristine = null;
        this.skipConfirm = false;
        const el = document.getElementById('dlg'), mine = this.modal, open = el.classList.contains('show');
        if (!open) {	// the item of a drop-down menu is hidden when the dialog closes: its menu button gets the focus back
          const menu = document.activeElement.closest('.dropdown-menu');
          opener = menu ? menu.parentElement.querySelector('[data-bs-toggle]') : document.activeElement;
        }
        const show = () => {
          bootstrap.Modal.getOrCreateInstance(el).show();
          setTimeout(() => { this.pristine ??= this.inputsState(); nameDialog(el); if (open) focusField(el); }, 50);	// an open dialog that changes its content sends no "shown" event
        };
        // A dialog still fading out (its "hidden" event comes later and resets the state): show the new one after it.
        if (this.hiding) el.addEventListener('hidden.bs.modal', () => { this.modal = mine; this.$nextTick(show); }, { once: true });
        else this.$nextTick(show);
      },
      closeModal() { this.skipConfirm = true; bootstrap.Modal.getOrCreateInstance(document.getElementById('dlg')).hide(); },
      // Typed input of the open dialog as one string; the panel-options dialog applies its choices at once and is never "unsaved".
      inputsState() {
        if (this.modal.kind === 'panel' || this.modal.kind === 'questionSearch') return '';
        if (this.modal.kind === 'question') {
          const m = this.modal;
          return JSON.stringify([m.answer, m.replies, m.option, m.topic.trim() === m.question.topic ? null : m.topic, m.titleEdit && m.titleDraft.trim() !== m.question.title ? m.titleDraft : null]);
        }
        if (this.modal.kind === 'agent') return this.modal.text;
        return JSON.stringify(Array.from(document.querySelectorAll('#dlg .modal-body input, #dlg .modal-body textarea, #dlg .modal-body select:not([data-agent-launch])'), function (el) { return [el.value, el.checked]; }));
      },
      isDirty() { return this.modal.kind && this.pristine !== null && this.inputsState() !== this.pristine; },
      // The open task or question dialog (and the typed answer) survives a page reload.
      dialogKey() { return 'smk-v2-dialog-' + this.meta.project_key; },
      saveDialog() {
        if (this.planned) return;
        const m = this.modal;
        try {
          if (m.kind === 'task') sessionStorage.setItem(this.dialogKey(), JSON.stringify({ kind: 'task', id: m.task.id }));
          else if (m.kind === 'question' || m.kind === 'addQuestion') {
            sessionStorage.setItem(this.dialogKey(), JSON.stringify({ kind: m.kind, id: m.question?.id, answer: m.answer, project: m.project,
              topic: m.topic, bookmarked: m.bookmarked, option: m.option, revision: m.draft ? m.draft.revision : m.question?.revision,
              prompt: m.draft ? m.draft.prompt : m.question?.prompt, chosen: m.chosen, replies: m.replies,
              showEarlier: m.showEarlier, from: m.from,
              scroll: document.querySelector('#dlg .modal-body')?.scrollTop || 0 }));
          }
        } catch (e) { /* storage disabled: the unsaved-input warning still applies */ }
      },
      async restoreDialog() {
        let s = null;
        try { s = JSON.parse(sessionStorage.getItem(this.dialogKey()) || 'null'); sessionStorage.removeItem(this.dialogKey()); } catch (e) { /* none */ }
        if (!s) return;
        if (s.kind === 'task') await this.openTask(s.id);
        else if (s.kind === 'question' || s.kind === 'addQuestion') {
          // The dialog can scroll only once it is shown.
          document.getElementById('dlg').addEventListener('shown.bs.modal', () => {
            if (this.modal.kind !== s.kind || this.modal.question?.id !== s.id) return;
            document.querySelector('#dlg .modal-body').scrollTop = s.scroll;
          }, { once: true });
          if (s.kind === 'question') {
            await this.openQuestion(s.id, '', false);
            if (s.from != null) this.modal.from = s.from;
            if (s.showEarlier) this.modal.showEarlier = true;	// before the dialog shows: the position counts from the first message
          } else this.openModal('addQuestion', { answer: '', project: s.project ?? this.UNDECIDED, topic: '', bookmarked: false });
          setTimeout(() => {
            if (this.modal.kind !== s.kind || this.modal.question?.id !== s.id) return;
            this.pristine ??= this.inputsState();
            this.modal.answer = s.answer;
            if (s.id && s.replies) this.modal.replies = s.replies;
            if (s.id && s.answer?.trim()) {
              const m = this.modal;
              const q = m.question;
              m.draft = { ...this.questionDraft(q), revision: s.revision, prompt: s.prompt, unseen: s.revision !== q.revision };
              this.reviewQuestionDraft(m);
            }
            if (s.topic !== undefined && (!s.id || s.revision === this.modal.question.revision)) this.modal.topic = s.topic;
            if (s.option && s.revision === this.modal.question?.revision) this.modal.option = s.option;
            if (s.bookmarked === true && !s.id) this.modal.bookmarked = true;
          }, 100);	// after the snapshot: counts as typed
        }
      },
      async submitModal(method, path, body, okText) {
        if (await this.act(method, path, body, okText)) this.closeModal();
      },

      // ---- machines and queue ----
      async loadQueue() {
        if (this.isHidden('queue')) return;
        const order = ++this.queue.request;
        try {
          const range = this.queue.range, data = await (range === '1h' ? api('GET', '/queue') : api('GET', '/queue?range=' + range));
          if (order !== this.queue.request) return;	// an older answer must not overwrite a newer one
          if (!Array.isArray(data?.machines) || !Array.isArray(data?.jobs)) throw new ApiFailure(200, 'incomplete', 'incomplete answer');
          Object.assign(this.queue, { data: data, at: Date.now(), error: '' });
          if (Array.isArray(data.use?.machines) && data.use.machines.every((m) => Array.isArray(m.busy))) this.queue.use = data.use;
        } catch (e) {
          if (order === this.queue.request) this.queue.error = e.message || 'error';
        }
      },
      // The curves of the machines come with the queue's answer; another range is another read of it.
      loadUse(range) { this.queue.range = range; return this.loadQueue(); },
      useChart(machine) { return useChart(machine); },
      useName(name) { return name === 'here' ? 'This computer' : this.queueMachineName(name); },
      useLine(m) { return 'Used today: ' + m.used_h + ' of ' + m.have_h + ' processor hours, ' + m.idle_waiting_h + ' idle while jobs waited' + (m.idle_waiting_24h == null ? '' : '. Idle while jobs waited, last 24 h: ' + m.idle_waiting_24h.toFixed(2) + ' processor hours'); },
      // Buttons act only on a current answer.
      queueStale() { return !!this.queue.error || this.queue.busy; },
      queueState(state) { return QUEUE_STATES[state] || [cap(state), 'bg-secondary-lt']; },
      queueHint(state) { return QUEUE_HINTS[state] || cap(state); },
      queueResult(job) {
        const [label, tone] = QUEUE_RESULTS[job.state] || [cap(job.state), 'bg-secondary-lt'];
        return [job.state === 'failed' && job.exit_code != null ? label + ' (code ' + job.exit_code + ')' : label, tone];
      },
      queueMachineName(name) { if (name === '@agents') return 'agents'; const m = this.queue.data?.machines.find((x) => x.name === name); return m?.label || name || ''; },
      // The reason of a machine, or those of a waiting job ("Label: reason; ..."), with two decimals in every measured number.
      // The free disk and the total memory are the card's own values: the text has them rounded. Load and free memory arrive with two
      // decimals, rounded as on the card.
      queueWhy(text, machine) {
        return String(text ?? '').split('; ').map((part) => {
          const m = machine || this.queue.data?.machines.find((x) => part.startsWith((x.label || x.name) + ': '));
          return part.replace(/(?<=\bload |\blimit |free, at least |GB memory, the job needs )\d+(?:\.\d+)?|\d+(?:\.\d+)?(?= GB (?:memory free|memory,|disk free))/g,
            (value, at) => {
              const after = part.slice(at + value.length), own = after.startsWith(' GB disk free') ? m?.disk_free_gb : after.startsWith(' GB memory,') ? m?.mem_total_gb : null;
              return fmtSeconds(own ?? value, false);
            });
        }).join('; ');
      },
      queueJob(id) { return this.queue.data?.jobs.find((j) => j.id === id); },
      // Running jobs, then waiting ones in queue order, then the finished ones, newest first.
      queueSections() {
        const jobs = this.queue.data?.jobs || [], ended = (j) => Date.parse(j.ended) || 0, place = (j) => j.position ?? Number.MAX_SAFE_INTEGER;
        return [
          { id: 'running', title: 'Running', jobs: jobs.filter((j) => j.state === 'running' || j.state === 'copying') },
          { id: 'waiting', title: 'Waiting', jobs: jobs.filter((j) => j.state === 'waiting').sort((a, b) => (place(a) - place(b)) || (a.id - b.id)) },
          { id: 'finished', title: 'Finished', jobs: jobs.filter((j) => !['running', 'copying', 'waiting'].includes(j.state)).sort((a, b) => ended(b) - ended(a)) },
        ];
      },
      // Time since START by the queue's clock, running on between refreshes while the queue answers.
      queueElapsed(start) {
        const q = this.queue, s = (Date.parse(q.data?.now) - Date.parse(start) + (q.error ? 0 : Math.max(0, this.now - q.at))) / 1000;
        return isFinite(s) ? fmtDur(Math.max(0, s)) : '—';
      },
      queueFacts(job) {
        const facts = ['#' + job.id];
        if (job.project) facts.push(job.project);
        if (job.task != null) facts.push('T' + job.task);
        if (job.attempt > 1) facts.push('attempt ' + job.attempt);
        return facts.join(' · ');
      },
      queueWhen(job) {
        if (job.state === 'waiting') return job.added ? 'added ' + fmtWhen(job.added) : '';
        const where = job.machine ? 'on ' + this.queueMachineName(job.machine) : 'no machine';
        if (job.state === 'running' || job.state === 'copying') {
          return where + (job.started ? ' for ' + this.queueElapsed(job.started) : '') + (job.expected_s ? ', usually ' + fmtDur(job.expected_s) : '');
        }
        const took = job.started && job.ended ? ', took ' + fmtDur((Date.parse(job.ended) - Date.parse(job.started)) / 1000) : '';
        return where + took + (job.ended ? ', ended ' + fmtWhen(job.ended) : '');
      },
      async queueAction(action, fields) {
        this.queue.busy = true;
        try {
          await api('POST', '/queue/action', { server_id: this.meta.server_id, action: action, ...fields });
        } catch (e) { this.toast(e.message, 'danger'); }
        // The panel may be out of sight by now: it then asks when it is seen again.
        if (document.hidden) this.pending = true;
        else if (this.onScreen('queue')) await this.loadQueue();
        else this.shownPanels = (this.shownPanels || []).filter((id) => id !== 'queue');
        this.queue.busy = false;
      },
      // The agent jobs and reminders that wait ("Next agents").
      queueAgentFacts(row) {
        const facts = ['#' + row.id];
        if (row.project) facts.push(row.project);
        if (row.task != null) facts.push('T' + row.task);
        if (row.providers?.length) facts.push(row.providers.join(' or '));
        return facts.join(' · ');
      },
      queueAgentHeld(row) { return String(row.why || '').startsWith('held: '); },
      queueAgentWhy(row) { return String(row.why || '').replace(/^./, (c) => c.toUpperCase()) + (this.queueAgentHeld(row) && !row.by_hand ? '. The master must release it.' : ''); },
      removeAgent(row) {
        this.askConfirm('Remove from the queue?', '"' + row.title + '" leaves the queue.', 'Remove', () => this.queueAction('cancel', { job: row.id }));
        this.modal.backLabel = 'Keep it';
      },
      cancelJob(job) {
        const running = job.state !== 'waiting';
        this.askConfirm('Cancel this job?', '"' + job.title + '" ' + (running ? 'is stopped now.' : 'leaves the queue.'), 'Cancel job', () => this.queueAction('cancel', { job: job.id }));
        this.modal.backLabel = 'Keep it';
      },
      giveUpJob(job) {
        this.askConfirm('Give up this job?', 'Runs: master.py queue cancel ' + job.id + ' --give-up. "' + job.title + '" counts as cancelled; it may still run on its machine, and running it again can then run it twice.', 'Give up job', () => this.queueAction('give_up', { job: job.id }));
        this.modal.backLabel = 'Keep it';
      },
      async openQueueLog(job) {
        this.openModal('queueLog', { id: job.id, title: job.title, text: job.log_tail || '', loading: true });
        const show = (fields) => { if (this.modal.kind === 'queueLog' && this.modal.id === job.id) Object.assign(this.modal, fields); };
        try {
          show({ text: (await api('GET', '/queue/log?job=' + encodeURIComponent(job.id))).text || '', loading: false });
          this.$nextTick(() => { const el = document.querySelector('#dlg .queue-log'); if (el) el.scrollTop = el.scrollHeight; });
        } catch (e) { show({ error: 'The log could not be read: ' + e.message, loading: false }); }
      },

      // ---- tasks ----
      // The global value is derived from saved panel choices, including hidden panels.
      projectPanels() { return this.meta.projects?.home ? PROJECT_PANELS : ['tasks', 'questions']; },
      projectChoice(id) {
        const value = this.opt(id, 'project', '');
        if (typeof value !== 'string') return '';
        if (this.meta.project_names) {
          // A name without a folder is offered only where rows carry a project name.
          const p = this.listedProject(value);
          return p && (LABEL_PANELS.includes(id) || p.folder) ? p.name : '';
        }
        return this.meta.projects?.home ? (Object.hasOwn(this.meta.projects, value) ? value : '') : this.displayProject(value);
      },
      globalProject() {
        const stored = id => this.listedProject(this.opt(id, 'project', ''))?.name || this.projectChoice(id);
        const choices = new Set(this.projectPanels().map(stored));
        return choices.size === 1 ? choices.values().next().value : null;
      },
      setGlobalProject(value) {
        if (!isViewObject(this.layout.opts)) this.layout.opts = {};
        for (const id of this.projectPanels()) {
          this.layout.opts[id] = { ...this.layout.opts[id], project: value };
          if (id === 'questions') delete this.layout.opts[id].topic;
        }
        this.saveLayout();
        this.$nextTick(() => this.drawCharts());
      },
      // Native options keep project names as text. Rebuild only when the available projects change.
      syncProjectSelect(select, id) {
        const choices = this.projectOptions(id), signature = JSON.stringify(choices);
        if (select.dataset.choices !== signature) {
          select.replaceChildren(new Option('All projects', ''), ...choices.map(p => new Option(p.label, p.id)));
          if (!id) select.add(new Option('Mixed', '__mixed__'));
          select.dataset.choices = signature;
        }
        const value = id ? this.projectChoice(id) : this.globalProject();
        if (!id) {
          const mixed = select.lastElementChild;
          mixed.disabled = true;
          mixed.hidden = value !== null;
        }
        if (value === null) select.selectedIndex = select.options.length - 1;
        else select.value = value;
      },
      // The topics of the questions the project selector shows, by name, each once.
      questionTopics() {
        const d = this.d('questions');
        if (!d) return [];
        const rows = d.open.concat(d.other || []).filter(q => q.topic && this.inProject(q, 'questions'));
        return [...new Set(rows.map(q => q.topic))].sort((a, b) => a.localeCompare(b));
      },
      topicChoice() { const value = this.opt('questions', 'topic', ''); return typeof value === 'string' ? value : ''; },
      inTopic(q) { const topic = this.topicChoice(); return !topic || q.topic === topic; },
      syncTopicSelect(select) {
        const topics = this.questionTopics(), signature = JSON.stringify(topics);
        if (select.dataset.choices !== signature) {
          // Options are added and removed one by one: the chosen one, and an open list, stay.
          const wanted = ['', ...topics];
          for (const option of [...select.options]) if (!wanted.includes(option.value)) option.remove();
          wanted.forEach((t, i) => { if (select.options[i]?.value !== t) select.add(new Option(t || '(All topics)', t), i); });
          select.dataset.choices = signature;
        }
        const value = this.topicChoice();
        if (value && this.d('questions') && !topics.includes(value)) this.setOpt('questions', 'topic', '');	// the topic is gone
        if (select.value !== this.topicChoice()) select.value = this.topicChoice();
      },
      // The topics of one project, offered in the topic fields of the dialogs.
      topicsFor(project) {
        const d = this.d('questions');
        if (!d) return [];
        const name = this.questionProject({ project });
        const rows = d.open.concat(d.other || []).filter(q => q.topic && this.questionProject(q) === name);
        return [...new Set(rows.map(q => q.topic))].sort((a, b) => a.localeCompare(b));
      },
      UNDECIDED: '(master decides)',	// ledger.PROJECT_UNDECIDED
      // The server is asked for one project only where the page cannot filter the rows itself (`server`: a search, too).
      projectParam(id, first = false, server = false) {
        let key = PROJECT_PANELS.includes(id) && (server || !LABEL_PANELS.includes(id)) && this.projectChoice(id);
        // With a list of names the label panels ask by name; the others only know folders and ask by key.
        const named = !!(key && this.meta.project_names);
        if (named && !LABEL_PANELS.includes(id)) key = this.folderKey(key);
        const known = key && (named && LABEL_PANELS.includes(id) || Object.hasOwn(this.meta.projects || {}, key));
        return known ? (first ? '?' : '&') + 'project=' + encodeURIComponent(key) : '';
      },
      // With a list of project names (meta.project_names) filters and forms use names; a key or an alias stands for its name.
      listedProject(value) {
        const list = this.meta.project_names || [], fold = x => String(x).toLowerCase().replace(/[\s_-]+/g, '');
        return list.find(p => p.name === value) || list.find(p => p.folder && p.key === value)
          || list.find(p => [p.name, ...(p.aliases || [])].some(x => fold(x) === fold(value)));
      },
      folderKey(name) { return this.listedProject(name)?.key || 'home'; },
      displayProject(key) {
        if (this.meta.project_names) return this.listedProject(key)?.name || this.meta.projects?.[key] || key;
        const home = this.meta.projects?.home ? 'home' : this.meta.project_folder;
        return key === home && this.meta.project_name ? this.meta.project_name : key;
      },
      projectTag(x) { return this.meta.projects?.home && x.project_id ? '[' + (this.meta.project_names ? this.projectOf(x) : this.displayProject(x.project_id)) + '] ' : ''; },
      projectOf(x) {
        if (this.meta.project_names) return x.project ? this.listedProject(x.project)?.name || x.project : this.displayProject(x.project_id || 'home');
        return x.project_id || this.displayProject(x.project) || this.meta.project;
      },
      inProject(x, panel = 'tasks') {
        const p = this.projectChoice(panel);
        return !p || this.projectOf(x) === p || (panel === 'questions' && this.projectOf(x) === this.UNDECIDED);
      },
      catLabel(c) { return c === 'kit' ? 'Session Master Kit' : cap(c); },
      // The category chip is left out when the project tag already says the same.
      showCategory(t) { return !!t.category && this.catLabel(t.category) !== this.projectOf(t); },
      projectOptions(id) {
        if (this.meta.project_names) return this.meta.project_names.filter(p => !id || LABEL_PANELS.includes(id) || p.folder).map(p => ({ id: p.name, label: p.name }));
        if (this.meta.projects?.home) return Object.entries(this.meta.projects).map(([id, name]) => ({ id, label: id === name ? id : id + ' · ' + name }));
        const t = this.d('tasks'), q = this.d('questions');
        const items = (t ? t.open.concat(t.recent_done) : []).concat(q ? q.open.concat(q.other || []) : []);
        return Array.from(new Set(items.map((x) => this.projectOf(x)))).sort().map(n => ({ id: n, label: this.projectLabel(n) }));
      },
      defaultProjectChoice() { return this.meta.default_project ? '' : this.UNDECIDED; },
      projectLabel(name) {
        if (name === this.UNDECIDED) return 'Master decides';
        return name === '' ? this.meta.default_project : this.displayProject(name);
      },
      projectNames(current, adding = false) {
        const home = this.meta.project_names ? this.meta.project_names[0].name : this.meta.projects?.home && this.meta.project_name ? 'home' : this.meta.project;
        const names = new Set([this.UNDECIDED].concat(this.projectOptions().map(p => p.id).concat(home, current).sort()));
        if (adding && this.meta.default_project) {
          names.add('');
          if (current !== home && this.meta.default_project === this.projectLabel(home)) names.delete(home);
        }
        return Array.from(names);
      },
      // The quick filter (quickFilter) on the number, title, project, category, note or last updater.
      inSearch(t) {
        return quickFilter(this.taskQuery)(['T' + t.id, t.id, t.title, this.projectOf(t), this.displayProject(this.projectOf(t)), t.category && this.catLabel(t.category), t.topic, t.note, t.updated_by]);
      },
      // The quick filter on a row already in the Questions list: number, title, topic or project. It hides rows only; counts stay.
      questionMatch(q) {
        return quickFilter(this.questionQuery)(['Q' + q.id, q.id, q.title, q.topic, this.questionProject(q), this.projectOf(q)]);
      },
      questionsMatching() { return this.questionRows().filter(q => this.questionMatch(q)); },
      // Open tasks after the project, provider and search filters, before the state filter.
      tasksMatching() {
        const d = this.d('tasks'), only = this.opt('tasks', 'onlyProvider', '');
        const marked = this.onlyTaskBookmarks();
        return d ? d.open.filter((t) => this.inProject(t) && this.inSearch(t) && this.inJointFilter(t) && (!marked || t.bookmarked) && (!only || (only === '*' ? !!t.only_provider : t.only_provider === only))) : [];
      },
      // A browser that stored "Hide paused" switched off keeps seeing every task.
      taskFilter() {
        if (this.tasksReview) return 'review';
        const group = this.opt('tasks', 'group', this.opt('tasks', 'hidePaused') === false ? 'all' : 'active');
        return group === 'question' ? 'blocked' : group;
      },
      onlyTaskBookmarks() { return this.opt('tasks', 'onlyBookmarks', false); },
      // ---- joint review: the tag of a task in a batch and the switch that keeps only those tasks ----
      joint(id) { return this.loaded('tasks')?.joint_review?.[id]; },
      inJointFilter(t) { return !this.opt('tasks', 'onlyJoint', false) || !!this.joint(t.id); },
      jointText(id) {
        const j = this.joint(id);
        if (!j) return '';
        return 'Joint review: ' + j.state + (j.state === 'waiting' && j.start ? ' (starts ' + fmtWhen(j.start) + ')' : '');
      },
      jointTitle(id) { return this.joint(id) ? 'Batch ' + this.joint(id).batch + ' of the joint review. Click to list its tasks' : ''; },
      openBatch(id) {
        const batch = this.joint(id).batch, all = this.loaded('tasks').joint_review;
        this.openModal('batch', { batch, tasks: Object.keys(all).map(Number).filter(n => all[n].batch === batch) });
      },
      batchTaskText(id) {
        const data = this.loaded('tasks'), t = data && data.open.concat(data.recent_done).find(x => x.id === id);
        return 'T' + id + (t ? ' ' + t.title : '');
      },
      // "Bookmarks only" shows every bookmarked task whatever its state; the review filter of the overview strip still applies.
      shownGroup() {
        const group = this.taskFilter();
        return this.onlyTaskBookmarks() && group !== 'review' ? 'all' : group;
      },
      tasksShown() {
        const group = this.shownGroup();
        return this.tasksMatching().filter(function (t) { return inTaskGroup(t, group); });
      },
      taskCounts() {
        const rows = this.tasksMatching(), counts = {};
        TASK_GROUPS.concat([{ id: 'review' }]).forEach(function (g) { counts[g.id] = rows.filter(function (t) { return inTaskGroup(t, g.id); }).length; });
        return counts;
      },
      // The line shown in place of the open tasks. With "Bookmarks only" it tells no bookmark from bookmarks that the filters hide.
      tasksEmptyText() {
        const d = this.d('tasks');
        if (!d) return '';
        if (this.onlyTaskBookmarks()) {
          const hidden = d.open.some(t => t.bookmarked);
          if (this.recentShown().length) return hidden ? 'No matching open tasks.' : 'No bookmarked open tasks.';
          return hidden || d.recent_done.some(t => t.bookmarked) ? 'No matching tasks.' : 'No bookmarked tasks.';
        }
        return !d.open.length ? 'No open tasks.' : this.taskQuery ? 'No matching tasks.' : 'No tasks in this view.';
      },
      // "41 of 48 tasks hidden: 3 waiting, 30 paused, 8 pre-release" ("" when the list shows every open task).
      tasksHiddenText() {
        if (this.onlyTaskBookmarks()) return '';
        const all = this.d('tasks') ? this.d('tasks').open.length : 0, counts = this.taskCounts(), group = this.taskFilter(), hidden = all - counts[group];
        const bits = group === 'all' || group === 'review' ? [] : TASK_GROUPS.filter(function (g) { return g.id !== 'all' && g.id !== group && counts[g.id]; }).map(function (g) { return counts[g.id] + ' ' + g.label.toLowerCase(); });
        if (all > counts.all) bits.push(all - counts.all + ' by the quick filter or the filters above');
        return hidden ? hidden + ' of ' + all + ' tasks hidden' + (bits.length ? ': ' + bits.join(', ') : '') : '';
      },
      showAllTasks() {
        this.taskQuery = '';
        if (!isViewObject(this.layout.opts)) this.layout.opts = {};
        const opts = this.layout.opts.tasks;
        this.layout.opts.tasks = { ...(isViewObject(opts) ? opts : {}), group: 'all', project: '', onlyProvider: '', onlyJoint: false };
        this.saveLayout();
      },
      recentShown() {
        const d = this.d('tasks');
        const marked = this.onlyTaskBookmarks();
        return d ? d.recent_done.filter((t) => this.inProject(t) && this.inSearch(t) && this.inJointFilter(t) && (marked ? t.bookmarked : !t.beyond_recent)) : [];
      },
      recentRows() { return this.onlyTaskBookmarks() ? this.recentShown() : this.limited(this.recentShown(), 'tasks', 'recentLimit', 5); },
      recentOpen() { return this.opt('tasks', 'recentOpen', true); },
      questionsShown() {
        if (this.inQuestionSearch()) return this.questionSearch.items.filter(q => this.inProject(q, 'questions') && this.inTopic(q));
        const d = this.d('questions');
        if (!d) return [];
        const other = d.other || [], onlyBookmarks = this.opt('questions', 'onlyBookmarks', false);
        const closed = this.showClosed || onlyBookmarks ? other.filter(q => q.turn === 'closed') : [];
        const rows = this.showClosed && !onlyBookmarks ? closed
          : other.filter(q => q.turn === 'answered' || (!onlyBookmarks && q.turn === 'closed' && this.questionWaits(q))).concat(d.open, other.filter(q => q.turn === 'master')).concat(
              onlyBookmarks ? [] : other.filter(q => q.turn === 'closed' && q.notice && q.read !== true && !this.questionWaits(q)));
        const visible = onlyBookmarks ? rows.concat(closed).filter(q => q.bookmarked) : rows;
        const at = q => Date.parse(q.status_at) || 0;
        return visible.filter(q => this.inProject(q, 'questions') && this.inTopic(q))
          .sort((a, b) => this.questionRank(a) - this.questionRank(b) || at(b) - at(a) || b.id - a.id);
      },
      // The server decides the class of a row (`rank`: while unread, once read).
      questionRank(q) { return q.rank?.[q.read === true ? 1 : 0] ?? 6; },
      // Match question_topics._key even when two stored project labels have the same display name.
      questionTopicKey(q) { return q?.topic ? JSON.stringify([this.meta.project_names ? this.projectOf(q) : q.project_id || q.project || this.meta.project, q.topic]) : ''; },
      countTitle(label, shown, all) { return label + ' (' + (shown < all ? shown + ' of ' + all : all) + ')'; },
      // Progress derived from the clock (time estimate or similar tasks) of a task that is in progress.
      timeDerived(t) { return ['time', 'similar'].indexOf(t.progress_source) >= 0 && t.state === 'in_progress' && Number(t.est_seconds) > 0; },
      // 'active' = a RUNNING or FINISHING worker; 'none' = live_workers is a list without one (absent, WAITING only, unverified); 'unknown' = no list.
      workerEvidence(t) {
        if (!Array.isArray(t.live_workers)) return 'unknown';
        return t.live_workers.some((w) => w.state === 'RUNNING' || w.state === 'FINISHING') ? 'active' : 'none';
      },
      // True when the percent would only come from the clock and no worker is verified to be working: no progress is shown then.
      progressUnverified(t) { return this.timeDerived(t) && this.workerEvidence(t) === 'none'; },
      taskProgressText(t) {
        const v = t.view.progress;
        if (this.progressUnverified(t)) return 'No verified progress · no verified worker';
        return this.taskPct(t) + '%' + (v.source ? ' · ' + sourceText(v.source) : '') + (v.over ? ' · over the estimate' : '');
      },
      taskPct(t) {
        const est = Number(t.est_seconds);
        if (this.progressUnverified(t)) return 0;	// the server's percent keeps growing with the clock too: never show it without a worker
        if (!this.timeDerived(t) || this.workerEvidence(t) !== 'active') return t.progress_pct || 0;	// unknown evidence: the server's value, not extrapolated
        const elapsed = Number(t.progress_elapsed_seconds ?? t.elapsed_seconds ?? 0) + (this.now - (this.receivedAt['tasks' + this.projectParam('tasks')] || this.now)) / 1000;
        return Math.max(0, Math.min(99, Math.round(elapsed * 100 / est)));
      },
      dbColor(status) { return { ok: 'green', warn: 'yellow' }[status] || 'red'; },
      stateColor(state) {
        return { in_progress: 'blue', review: 'purple', paused: 'yellow', done: 'green', blocked: 'red' }[state] || 'secondary';
      },
      taskStateLabel(t) {
        if (t.blocked_by?.length) return DEPENDENCY_BLOCK_LABEL + ':';
        return cap(t.state) + (t.state === 'in_progress' && Array.isArray(t.live_workers) && !t.live_workers.length ? ' (no verified worker)' : '');
      },
      taskStateColor(t) { return t.blocked_by?.length ? 'purple' : this.stateColor(t.state); },
      openDependencies(t) { return (t.dependencies || []).filter(dep => dep.state === 'open'); },
      dependencyId(ref) { return /^[QT][1-9]\d*$/.test(ref) ? Number(ref.slice(1)) : 0; },
      openDependency(ref) {
        const id = this.dependencyId(ref);
        if (id) return ref[0] === 'Q' ? this.openQuestion(id) : this.openTask(id);
      },
      // Task chips: quality ("Q: 4/5") or complexity of the work.
      chipHint(c) { return c.indexOf('Q: ') === 0 ? 'Quality of the result, 1 (poor) to 5 (very good)' : 'Complexity of the task'; },
      prioColor(p) { return { critical: 'red', high: 'orange', medium: 'blue', low: 'secondary' }[p] || 'secondary'; },
      async openTask(id) {
        const request = this.taskRequest = (this.taskRequest || 0) + 1, previous = this.modal;
        try {
          const task = await this.readTask(id, 'current');
          if (request === this.taskRequest && this.modal === previous) this.openModal('task', { task, loadingHistory: false });
        } catch (e) { if (request === this.taskRequest && this.modal === previous) this.toast(e.message, 'danger'); }
      },
      /** Read a task for its dialog. A bookmark saved on this page meanwhile is newer than the answer. */
      async readTask(id, view) {
        const before = savedStars.get(id), task = await api('GET', '/tasks/' + id + '?view=' + view), saved = savedStars.get(id);
        if (saved !== before) task.bookmarked = saved.bookmarked;
        return task;
      },
      async loadTaskHistory() {
        const m = this.modal;
        if (m.kind !== 'task' || m.loadingHistory || m.task.history) return;
        m.loadingHistory = true;
        m.error = '';
        try {
          const task = await this.readTask(m.task.id, 'history');
          if (this.modal === m) m.task = task;
        } catch (e) { if (this.modal === m) m.error = e.message; }
        finally { m.loadingHistory = false; }
      },
      // the server lists the actions a task allows in its state
      can(t, action) { return (t.actions || []).indexOf(action) >= 0 && !(action === 'prioritize' && t.importance === 'critical'); },
      isResumable(t) { return this.can(t, 'resume'); },
      taskAction(id, action) { return this.act('POST', '/tasks/' + id + '/' + action, {}).then((ok) => { if (ok && this.modal.kind === 'task') this.closeModal(); }); },
      async openTaskBlock(t) {
        try {
          const { open } = await api('GET', '/questions');
          this.openModal('taskBlock', { id: t.id, questions: open, choice: open.length ? '' : 'new', title: '', text: '' });
        } catch (e) { this.toast(e.message, 'danger'); }
      },
      submitTaskBlock() {
        const m = this.modal, body = m.choice === 'new' ? { title: m.title, text: m.text } : { question_id: m.choice };
        return this.submitModal('POST', '/tasks/' + m.id + '/block-on-question', body);
      },
      reopenTask(t) { this.askConfirm('Reopen T' + t.id, 'Reopen T' + t.id + ' ' + t.title + '?', 'Reopen', () => this.taskAction(t.id, 'reopen')); },
      async editTask(id) {
        try { this.openTaskForm(await api('GET', '/tasks/' + id + '?view=current')); } catch (e) { this.toast(e.message, 'danger'); }
      },
      // Ledger rows of the task dialog: label -> text (same facts as the classic dialog).
      taskRows(t) {
        const rows = [], state = t.state || 'idle', pct = this.taskPct(t);
        const src = sourceText(t.progress_source) || 'none';
        if (t.times) rows.push(['Project', t.times.project], ['Started', t.times.started], ['Completed', t.times.completed], ['Total time', t.times.total]);
        if (src !== 'none' || pct) rows.push(['Progress source', cap(src)]);
        for (const b of t.blockers || []) rows.push(['Waiting', b.reason + ' · Retry when ' + b.retry_when]);
        if (t.running_models?.length) rows.push(['Running models', t.running_models.join(', ')]);
        if (t.only_provider && !(t.blockers || []).some(b => b.kind === 'provider')) rows.push(['Only provider', this.providerLabel(t.only_provider) + (t.only_provider_blocked ? ' (BLOCKED: ' + t.only_provider_blocked + ')' : ' (no other provider runs this task)')]);
        if (t.override_provider || t.override_model) rows.push(['Model override', [t.override_provider, t.override_model].filter(Boolean).join(' / ') + ' (overrides Providers settings routing)']);
        if (t.completed_model) {
          const meta = [t.completed_provider, t.completed_session, t.completed_tier ? 'tier ' + t.completed_tier : '', t.completed_by === 'agent' ? 'sub-agent' : 'master'].filter(Boolean);
          rows.push(['Completed by', t.completed_model + ' (' + meta.join(' · ') + ')']);
        }
        if ((t.models || []).length && !t.completed_by) rows.push(['Contributing models', t.models.map(function (m) { return (m.provider ? m.provider + ':' : '') + m.model; }).join(', ')]);
        if (t.quality != null) rows.push(['Quality', 'Q: ' + t.quality + '/5']);
        if (t.complexity) rows.push(['Complexity', cap(t.complexity)]);
        if (t.confidence || t.confidence_note) rows.push(['Confidence', (t.confidence || '') + (t.confidence_note ? ' — ' + t.confidence_note : '')]);
        if (t.tokens_total > 0) {
          const pfx = t.tokens_source === 'session' || t.tokens_source === 'session-share' ? '~' : '', bits = [];
          if (t.tokens_fresh != null && t.tokens_source !== 'run') bits.push('fresh ' + fmtK(t.tokens_fresh));
          if (t.tokens_output != null) bits.push('out ' + fmtK(t.tokens_output));
          if (t.tokens_est_usd >= 0.005 || t.tokens_unpriced) bits.push('est. ' + fmtUsd(t.tokens_est_usd || 0, t.tokens_unpriced));
          const fresh = t.tokens_source === 'run';	// measured fresh usage of linked runs: no cache, not a ledger record
          if (fresh) bits.push('measured from linked runs, cache not included');
          else if (t.tokens_source === 'mixed') bits.push('ledger ' + fmtK(t.tokens_ledger || 0) + ' + measured fresh ' + fmtK(t.tokens_measured || 0));
          else if (t.tokens_source === 'ledger') bits.push('recorded in ledger');
          else if (t.tokens_source === 'session') bits.push('completing session');
          else if (t.tokens_source === 'session-share') bits.push('1/' + (t.tokens_session_tasks || 1) + ' session share');
          if ((t.tokens_agents || []).length) bits.push('agents: ' + t.tokens_agents.join(', '));
          rows.push([t.tokens_source === 'run' ? 'Fresh tokens (measured)' : 'Tokens used', pfx + fmtK(t.tokens_total) + ' (' + pfx + Number(t.tokens_total).toLocaleString() + (bits.length ? ' · ' + bits.join(' · ') : '') + ')']);
        }
        const used = Object.entries(t.tokens_models || {}).filter(function (kv) { return kv[0] && kv[0] !== '?'; }).sort(function (a, b) { return b[1] - a[1]; });
        if (used.length > 1) rows.push(['Models used', used.map(function (kv) { return kv[0] + ' ' + fmtK(kv[1]); }).join(' · ')]);
        rows.push(['Estimate', t.est_source === 'similar' ? '~' + fmtDur(t.est_seconds) + ' (est. from similar tasks)' : t.est_seconds != null ? fmtDur(t.est_seconds) + (t.initial_est_seconds != null && t.initial_est_seconds !== t.est_seconds ? ' (initial ' + fmtDur(t.initial_est_seconds) + ')' : '') : 'no estimate']);
        rows.push(['Elapsed', fmtDur(t.elapsed_seconds || 0)]);
        rows.push(['Remaining', t.overdue && t.remaining_seconds != null ? 'Overdue +' + fmtDur(Math.abs(t.remaining_seconds)) : fmtDur(t.remaining_seconds)]);
        rows.push(['Est. completion', t.eta_display || t.eta_iso || '—']);
        if (t.note && (t.excerpt || '').indexOf(t.note) < 0) rows.push(['Progress note', t.note]);
        return rows;
      },
      openTaskForm(task) {
        const t = task || {}, project = t.project || (task ? this.meta.project : this.defaultProjectChoice());
        this.openModal('taskForm', {
          editing: task ? t.id : null, version: t.edit_version, est_seconds: t.est_source === 'similar' ? null : t.est_seconds,
          projects: this.projectNames(project, !task), adding: !task,
          form: { title: t.title || '', description: t.task || '', after: t.after || '', importance: t.importance || 'medium', category: t.category || '',
            est: this.estText(t.est_source === 'similar' ? null : t.est_seconds), project: project, new_project: '', provider: t.override_provider || '', model: t.override_model || '', only_provider: t.only_provider || '' },
        });
      },
      // Estimate in the form the field accepts (2h30m), so Edit shows the current value.
      estText(sec) {
        if (sec == null || !(sec > 0)) return '';
        const h = Math.floor(sec / 3600), m = Math.floor(sec % 3600 / 60), r = Math.round(sec % 60);
        return (h ? h + 'h' : '') + (m ? m + 'm' : '') + (r || (!h && !m) ? r + 's' : '');
      },
      providerLabel(id) { const p = this.meta.providers.find(function (x) { return x.id === id; }); return p ? p.label : id; },
      providerModels(pid) {
        const pr = this.d('providers');
        const pc = pr && pr.providers.find(function (x) { return x.id === pid; });
        return pc ? (pc.models_detail || []).filter(function (m) { return m.available !== false; }).map(function (m) { return m.name; }) : [];
      },
      submitTaskForm() {
        const f = Object.assign({}, this.modal.form);
        if (!f.est || (this.modal.editing && f.est === this.estText(this.modal.est_seconds))) delete f.est;
        if (f.project === '+') f.project = f.new_project.trim();
        delete f.new_project;
        if (this.modal.editing) this.submitModal('PATCH', '/tasks/' + this.modal.editing, Object.assign(f, { version: this.modal.version }));
        else {
          if (f.project === '' && this.meta.default_project) delete f.project;
          this.submitModal('POST', '/tasks', f);
        }
      },
      openClose(kind, id, title) { this.openModal('close', { revision: this.modal.question?.revision, target: kind, id: id, title: title || '', outcome: 'done', text: '' }); },
      submitClose() {
        if (this.busy || this.hiding) return;
        const m = this.modal;
        if (m.target === 'task') this.submitModal('POST', '/tasks/' + m.id + '/close', { outcome: m.outcome, result: m.text });
        else this.submitModal('POST', '/questions/' + m.id + '/close', { reason: m.text, revision: m.revision });
      },

      // ---- questions ----
      hasQuestionSearch() {
        return this.questionSearch !== null && this.questionSearch.project === this.projectChoice('questions');
      },
      inQuestionSearch() { return this.showSearchResults && this.hasQuestionSearch(); },
      /** With LOGS: the window which searches what was said in questions and tasks. */
      openQuestionSearch(logs = false) {
        const previous = !logs && this.hasQuestionSearch() ? this.questionSearch : null;
        this.openModal('questionSearch', { logs, query: previous?.query || '', result: previous?.items.filter(q => this.inProject(q, 'questions')) ?? null, loading: false });
      },
      cancelQuestionSearch() {
        const m = this.modal;
        clearTimeout(m.searchTimer);
        m.searchControl?.abort();
        m.searchControl = null;
        m.loading = false;
      },
      editQuestionSearch(value) {
        this.cancelQuestionSearch();
        const m = this.modal;
        m.query = value;
        m.error = '';
        m.result = null;
        m.loading = !!value.trim();
        if (m.loading) m.searchTimer = setTimeout(() => {
          if (this.modal === m && !document.hidden) this.searchQuestions();
          else m.loading = false;
        }, 350);
      },
      async searchQuestions() {
        const m = this.modal, query = m.query.trim(), project = this.projectChoice('questions');
        this.cancelQuestionSearch();
        if (!query) return;
        const control = new AbortController();
        m.searchControl = control;
        m.loading = true;
        m.error = '';
        m.result = null;
        const current = () => this.modal === m && m.searchControl === control && project === this.projectChoice('questions');
        try {
          const params = encodeURIComponent(query) + this.projectParam('questions', false, true);
          if (m.logs) {
            const data = await api('GET', '/logs/search?q=' + params, undefined, false, READ_TIMEOUT_MS, control);
            if (current()) Object.assign(m, { result: data.notice ? null : data.items, more: data.more, error: data.notice || '' });
            return;
          }
          for (const suffix of ['&keywords=1', '']) {
            let data = await api('GET', '/questions/search?q=' + params + suffix, undefined, false, READ_TIMEOUT_MS, control);
            // The server runs one model search at a time and may still finish an abandoned one: ask again.
            for (let tries = 0; data.busy && tries < 6 && current() && !document.hidden; tries++) {
              await new Promise(resolve => setTimeout(resolve, 1000));
              if (current() && !document.hidden) data = await api('GET', '/questions/search?q=' + params + suffix, undefined, false, READ_TIMEOUT_MS, control);
            }
            if (!current()) return;
            this.questionSearch = { query, project, items: data.items };
            m.result = data.items.filter(q => this.inProject(q, 'questions'));
            this.showSearchResults = true;
            m.error = data.notice || '';
            if (!suffix || !data.semantic || document.hidden) break;
          }
        } catch (e) {
          if (current()) m.error = e.message + '. Try searching again.';
        } finally {
          if (m.searchControl === control) {
            m.searchControl = null;
            m.loading = false;
          }
        }
      },
      questionProject(q) {
        const project = this.projectOf(q);
        return project === this.UNDECIDED ? this.meta.project + ' (Master decides)' : this.displayProject(project);
      },
      /** Find the current panel summary for a conversation. */
      questionRow(n) {
        const rows = this.loaded('questions');
        return rows?.open.find(q => q.id === n) || rows?.other?.find(q => q.id === n);
      },
      questionRef(n) {
        const archived = this.modal.task?.archived_question_projects?.[n];
        const q = this.questionRow(n) || (archived && { project: archived });
        return 'Q' + n + (q ? ' · ' + this.questionProject(q) : '');
      },
      /** Omit questions already displayed as blockers or in the dialog's waiting list. */
      taskQuestionLinks(task, dialog = false) {
        const shown = new Set(task.blocked_by || []);
        if (dialog && !shown.size) {
          for (const n of task.waiting_questions || []) shown.add('Q' + n);
        }
        return (task.linked_questions || []).filter(q => !shown.has('Q' + q.id));
      },
      taskQuestionRef(q) {
        return this.questionRef(q.id) + (q.state === 'open' ? ' (Open)' : ' (Answered or closed)');
      },
      // Task rows: the number only (the project is on the row already); the full reference is the link's tooltip.
      taskQuestionShort(q) { return 'Q' + q.id + (q.state === 'open' ? ' (open)' : ''); },
      // The dialog and the list can refresh in either order. Keep the old snapshot intact for a refused write.
      sendingQuestion(q) {
        this.sendingQuestions[q.id] = { ...q, turn: 'master', author_wrote: true, answer_handled: false, master_replied: false,
          status_at: new Date().toISOString(), rank: [4, 4] };
      },
      withSentQuestions(data) {
        const sent = Object.values(this.sendingQuestions);
        if (!sent.length) return data;
        const keep = q => !this.sendingQuestions[q.id];
        return { ...data, open: data.open.filter(keep), other: (data.other || []).filter(keep).concat(sent) };
      },
      // Search stores only the original turn. The open dialog may still be fetching the latest message.
      questionStatus(q) {
        if (!q.messages && q.snippet == null) return q;
        const row = this.sendingQuestions[q.id] || this.questionRow(q.id);
        return row && (q.snippet != null || row.revision >= q.revision) ? row : q;
      },
      // The user wrote and the master has not replied to it or handled it.
      questionWaits(q) {
        q = this.questionStatus(q);
        if ((q.turn === 'answered' || q.turn === 'closed') && q.master_replied) return false;
        return q.turn === 'master' ? q.answer_handled !== true : q.answer_handled === false;
      },
      questionHasReply(q) {
        return !this.questionWaits(q) && (q.turn === 'answered' || (q.turn === 'author' && q.master_replied && !q.approval) || (!!q.notice && !q.read));
      },
      questionState(q) {
        q = this.questionStatus(q);
        if (this.questionWaits(q)) return 'Waiting for master';
        if (q.merged_into) return 'Closed (merged)';
        if (q.turn === 'master') return 'Handled';
        if (q.turn === 'author' && this.questionHasReply(q)) return 'Needs your choice';
        if (q.info && q.turn === 'answered') return 'For information';
        return { answered: 'Answered', author: 'Your turn', closed: 'Closed' }[q.turn];
      },
      earlierMessages() { return this.modal.showEarlier ? 0 : this.modal.from; },
      // Unfolding keeps the reader at the same message: the first one shown before stays where it was.
      showEarlierMessages() {
        const body = document.querySelector('#dlg .question-body'), first = body.querySelector('.question-message');
        const top = first.getBoundingClientRect().top, from = this.modal.from;
        this.modal.stopFollowing?.();
        this.modal.showEarlier = true;
        this.$nextTick(() => requestAnimationFrame(() => { body.scrollTop += body.querySelectorAll('.question-message')[from].getBoundingClientRect().top - top; }));	// x-show hides the button in the next frame
      },
      // The dialog stays at its end while texts and pictures are drawn, until the user does something in it.
      followEnd(m) {
        this.$nextTick(() => {
          const body = document.querySelector('#dlg .question-body');
          if (this.modal !== m || !body) return;
          const events = ['wheel', 'touchstart', 'pointerdown', 'keydown'];
          const sizes = new ResizeObserver(() => { if (this.modal === m) body.scrollTop = body.scrollHeight; });
          m.stopFollowing = () => { sizes.disconnect(); events.forEach((e) => body.removeEventListener(e, m.stopFollowing)); };
          events.forEach((e) => body.addEventListener(e, m.stopFollowing, { passive: true }));
          for (const part of body.children) sizes.observe(part);
        });
      },
      // The user's own message is in view after sending.
      showLastMessage(m) {
        this.$nextTick(() => {
          if (this.modal !== m) return;
          m.stopFollowing?.();
          const messages = document.querySelectorAll('#dlg .question-message');
          messages[messages.length - 1]?.scrollIntoView({ block: 'nearest' });
        });
      },
      showQuestionPrompt(m) {
        const q = m.question, messages = q.messages;
        const own = msg => msg.side === 'master' && !msg.copied && !msg.notice && !msg.informs;
        const ask = q.open ? messages.findLastIndex(msg => own(msg) && msg.asks) : -1;
        const index = ask >= 0 ? ask : messages.findLastIndex(msg => own(msg) && (!q.open || msg.text === q.question));
        if (index < 0) return;
        m.stopFollowing?.();
        m.tab = 0;
        if (index < this.earlierMessages()) m.showEarlier = true;
        this.$nextTick(() => {
          if (this.modal !== m) return;
          const log = document.querySelector('#dlg [role="log"][aria-label="Conversation"]');
          log?.querySelectorAll('.question-message')[index - this.earlierMessages()]?.scrollIntoView({ block: 'nearest' });
        });
      },
      // Script buttons of the question dialog: their state is asked again every few seconds while the dialog is open.
      scriptHint(s) { return 'Runs ' + s.script + '. When it ends, the master gets a message with the result.'; },
      scriptStopNote: 'Stops the script. A program it opened in its own session, such as a game window, stays open.',
      scriptState(s) {
        if (s.status === 'running') return 'Running since ' + fmtWhen(s.since);
        if (s.status === 'done') return 'Done ' + fmtWhen(s.ended);
        if (s.status === 'failed' && s.note === 'stopped') return 'Stopped ' + fmtWhen(s.ended) + '. ' + this.scriptStopNote;
        if (s.status === 'failed') return 'Failed ' + fmtWhen(s.ended) + (s.note ? ' · ' + s.note : s.exit == null ? '' : ' · exit ' + s.exit);
        return 'Start';
      },
      // A follow-up of the author reopens an answered or closed question, so its script buttons work again.
      async openAgain() {
        const m = this.modal, q = m.question;
        if (this.busy || this.hiding || !this.canWrite(q)) return;
        m.error = '';
        const saved = await this.act('POST', '/questions/' + q.id + '/followup', { text: 'Open again.', revision: q.revision });
        if (!saved || this.modal !== m) return;
        this.busy = true;
        try { await this.refreshQuestion(true); }
        finally { this.busy = false; }
        this.showLastMessage(m);
      },
      async runScript(s, verb) {
        const m = this.modal, q = m.question;
        if (this.busy || this.hiding) return;
        m.error = '';
        const body = { server_id: this.meta.server_id };
        if (verb === 'stop') await this.act('POST', '/questions/' + q.id + '/scripts/' + s.id + '/stop', body);
        else await this.act('POST', '/questions/' + q.id + '/scripts/' + s.id + '/start', body);
        await this.pollScripts(true);
      },
      async pollScripts(now = false) {
        const m = this.modal;
        if (m.kind !== 'question' || !(m.question.scripts || []).length || m.scriptsPolling || this.hiding || document.hidden) return;
        if (!now && Date.now() - (m.scriptsAsked || 0) < 3000) return;
        m.scriptsPolling = true;
        m.scriptsAsked = Date.now();
        try {
          const next = await api('GET', '/questions/' + m.question.id + '/scripts');
          if (this.modal !== m) return;
          const ran = m.question.scripts.some((s) => s.status === 'running' && !next.scripts.some((n) => n.id === s.id && n.status === 'running'));
          Object.assign(m.question, next);
          if (ran) await this.refreshQuestion(true);	// the line of the run in the chat
        } catch (e) { /* the next round asks again */ } finally { m.scriptsPolling = false; }
      },

      // The row button: a decision of the author comes before a reply that only waits to be read.
      questionUnreadReply(q) { return this.questionHasReply(q) && !q.read; },
      questionWantsAnswer(q) { return q.turn === 'author' && !(q.author_wrote && this.questionUnreadReply(q)); },	// the one rule of the blue "Answer" button
      questionAction(q) { return this.questionInforms(q) ? 'For information' : this.questionWantsAnswer(q) ? 'Answer' : this.questionHasReply(q) ? 'Answered' : this.questionState(q); },
      questionActionClass(q) { return this.questionWaits(q) ? 'btn-yellow' : this.questionInforms(q) ? (q.read ? 'btn-outline-secondary' : 'btn-success') : this.questionWantsAnswer(q) ? 'btn-primary' : !this.questionHasReply(q) ? 'btn-outline-secondary' : q.read ? 'btn-primary' : 'btn-success'; },
      questionInforms(q) { return !!q.info && q.turn === 'answered' && !this.questionWaits(q); },
      questionReadLabel(q) { return q.read ? 'Mark as Unread' : 'Mark as Read'; },
      async toggleQuestionRead(q, button) {
        if (this.busy || q.read == null) return;
        const revision = q.revision, read = !q.read, focused = button === document.activeElement;
        const saved = await this.act('PATCH', '/questions/' + q.id + '/read', { read, revision },
                                     read ? 'Marked as read' : 'Marked as unread');
        if (!saved) {
          this.refresh();
          if (this.modal.question?.id === q.id) this.refreshQuestion(true);
          return;
        }
        for (const item of [q, this.questionRow(q.id), this.modal.question]) {
          if (item?.id === q.id && item.revision === revision) item.read = saved.read;
        }
        if (focused) this.$nextTick(() => {
          if (document.activeElement === document.body) button.focus({ preventScroll: true });
        });
      },
      // An open approval takes its review buttons only; an archived question takes nothing.
      canWrite(q) { return !q.archived && !q.merged_into && !(q.open && q.approval); },
      /** Share a saved bookmark between the list and any open dialog without touching its draft. */
      async toggleQuestionBookmark(q) {
        if (this.busy || !q.can_bookmark) return;
        const saved = await this.act('PATCH', '/questions/' + q.id + '/bookmark', { bookmarked: !q.bookmarked },
                                     q.bookmarked ? 'Bookmark removed' : 'Bookmark added');
        if (!saved) return;
        for (const item of [q, this.questionRow(q.id), this.modal.question]) {
          if (item?.id === q.id) item.bookmarked = saved.bookmarked;
        }
      },
      taskRow(n) {
        const d = this.loaded('tasks');
        return d?.open.find(t => t.id === n) || d?.recent_done.find(t => t.id === n);
      },
      /** The star of the open dialog follows the lists. They hold every open and every bookmarked task. */
      refreshTaskStar() {
        const task = this.modal.task, row = task && this.taskRow(task.id);
        if (task) task.bookmarked = !!row?.bookmarked;
      },
      /** Share a saved task bookmark between the lists and the open dialog. */
      async toggleTaskBookmark(t) {
        if (this.busy || !t.can_bookmark) return;
        const saved = await this.act('PATCH', '/tasks/' + t.id + '/bookmark', { bookmarked: !t.bookmarked },
                                     t.bookmarked ? 'Bookmark removed' : 'Bookmark added');
        if (!saved) return;
        savedStars.set(t.id, saved);
        for (const item of [t, this.taskRow(t.id), this.modal.task]) {
          if (item?.id === t.id) item.bookmarked = saved.bookmarked;
        }
      },
      questionTurns(q) { return q.messages.filter(msg => msg.side !== 'script' && !msg.copied && !msg.notice); },
      questionDraft(q) {
        // A ledger token can belong to an ordinary reply. An open ask can also be identified on older ledgers without a new token.
        const ask = q.open ? JSON.stringify([q.prompt, q.question, this.questionTurns(q).findLastIndex(msg => msg.asks && !msg.informs)]) : null;
        const options = q.options || [];
        const choices = options.length === 1 && options[0] === 'OK' ? [] : options;
        return { revision: q.revision, prompt: q.prompt, ask, choices: JSON.stringify(choices) };
      },
      reviewQuestionDraft(m, acknowledge = false) {
        const draft = m.draft;
        if (!draft) return false;
        const next = this.questionDraft(m.question), open = next.ask !== null;
        const choicesChanged = (open || m.fromChoice || next.choices !== '[]') && draft.choices !== next.choices;
        if (!draft.unseen && !(open && draft.ask !== next.ask) && !choicesChanged) return false;
        if (m.fromChoice) {
          this.resetQuestionDraft(m);
          m.error = CHOICES_CHANGED;
        } else {
          m.error = QUESTION_CHANGED;
          if (acknowledge) m.draft = next;
          else draft.unseen = true;
        }
        if (acknowledge) this.showQuestionPrompt(m);
        return true;
      },
      resetQuestionDraft(m) {
        m.answer = '';
        m.chosen = null;
        m.fromChoice = false;
        m.draft = null;
      },
      clearSentAnswer(m, sent) {
        if (m.answer === sent.text && m.chosen === sent.chosen && m.fromChoice === sent.fromChoice) this.resetQuestionDraft(m);
      },
      seeSentAnswer(m, next) {
        const sent = m.pendingAnswer;
        if (!sent || next.revision <= sent.revision) return;
        const message = this.questionTurns(next)[sent.turns];
        if (message?.side !== 'author' || message.closure || message.text !== sent.text) return;
        sent.seen = true;
        m.pendingAnswer = null;
        this.clearSentAnswer(m, sent);
        if (m.error === sent.error) m.error = '';
        if (!sent.acknowledged) this.toast('Q' + next.id + ' saved');
        saveUi?.cancel('POST ' + sent.path + ' ');
        this.showLastMessage(m);
      },
      async refreshQuestion(force = false) {
        const m = this.modal;
        if (m.kind !== 'question' || this.hiding) return;
        const q = m.question, row = this.questionRow(q.id);
        if (!force && row?.revision === q.revision && row.attachment_count === q.attachment_count && row.link_count === q.link_count) {
          q.answer_handled = row.answer_handled;
          q.bookmarked = row.bookmarked;
          q.read = row.read;
          q.decision_export = row.decision_export;
          return;
        }
        if (!force && !row && !q.bookmarked && !m.pendingAnswer) return;
        try {
          const next = await api('GET', '/questions/' + q.id);
          if (this.modal !== m || next.revision < m.question.revision) return;
          const body = document.querySelector('#dlg .question-body'), top = body?.scrollTop;
          if (next.revision !== m.question.revision) m.stopFollowing?.();	// new messages: keep the place
          if (m.topic.trim() === m.question.topic) m.topic = next.topic;
          this.$nextTick(() => { if (body) body.scrollTop = top; });
          if (next.revision !== m.question.revision || next.prompt !== m.question.prompt) {
            m.option = '';
            this.seeSentAnswer(m, next);
          }
          m.question = next;
          if (!m.pendingAnswer?.active) this.reviewQuestionDraft(m);
        } catch (e) {
          if (this.modal === m && m.question === q && !m.pendingAnswer) m.error = e.message;
        }
      },
      startTitleEdit() {
        const m = this.modal;
        if (!m.question.can_edit_title || this.busy || m.titleEdit) return;
        m.titleDraft = m.question.title;
        m.titleEdit = true;
        m.error = '';
        this.$nextTick(() => { const input = document.getElementById('question-title'); if (input) { input.focus(); input.select(); } });
      },
      cancelTitleEdit() { this.modal.titleEdit = false; this.modal.error = ''; },
      async saveTitle() {
        const m = this.modal, q = m.question, title = m.titleDraft.trim(), revision = q.revision;
        if (this.busy || !m.titleEdit) return;
        if (!title) { m.error = 'A title cannot be empty.'; return; }
        if (title === q.title) { this.cancelTitleEdit(); return; }
        m.error = '';
        const saved = await this.act('PATCH', '/questions/' + q.id + '/title', { title, revision, server_id: this.meta.server_id }, 'Title saved');
        if (this.modal === m && saved) {
          m.titleEdit = false;
          await this.refreshQuestion(true);
        }
      },
      async changeQuestionTopic() {
        const m = this.modal, q = m.question, topic = m.topic.trim(), revision = q.revision;
        if (this.busy || topic === q.topic) return;
        m.error = '';
        const saved = await this.act('POST', '/questions/' + q.id + '/topic', { topic, revision }, 'Topic saved');
        if (this.modal === m && saved && m.question.revision === revision) {
          await this.refreshQuestion(true);
        }
      },
      decisionExportTitle(q) {
        const info = q.decision_export;
        return info ? ['Writes ' + info.path, info.warning].filter(Boolean).join(' · ') : 'Export topic decisions';
      },
      async toggleDecisionExport(q, box) {
        if (this.busy) { box.checked = !!q.decision_export?.enabled; return; }
        const key = this.questionTopicKey(q), auto = box.checked ? 'on' : 'off';
        const saved = await this.act('POST', '/questions/' + q.id + '/export', { revision: q.revision, auto });
        if (!saved) { box.checked = !!q.decision_export?.enabled; return; }
        const panel = this.d('questions');
        for (const item of [q, this.modal.question, ...(panel?.open || []), ...(panel?.other || [])]) {
          if (this.questionTopicKey(item) === key) item.decision_export = saved.decision_export;
        }
      },
      submitQuestionReview(action) {
        const m = this.modal, q = m.question, note = m.answer.trim();
        if (this.busy || this.hiding || !q.open || (action === 'approve' ? !q.all_pictures && !m.option : !note)) return;
        return this.submitModal('POST', '/questions/' + q.id + '/review', {
          action, note, revision: q.revision, option: action === 'approve' && !q.all_pictures ? m.option : undefined
        });
      },
      async changeQuestionProject(select) {
        const m = this.modal, q = m.question, project = select.value, revision = q.revision;
        if (this.busy || project === q.project) return;
        m.error = '';
        const saved = await this.act('POST', '/questions/' + q.id + '/project', { project, revision }, 'Project saved');
        if (this.modal !== m) return;
        if (saved && m.question.revision === revision) {
          q.project = project;
          if (q.project_id) q.project_id = this.meta.project_names ? this.folderKey(project) : Object.hasOwn(this.meta.projects, project) ? project : 'home';
          q.revision++;
          await this.refreshQuestion(true);
        } else if (!saved) {
          select.value = m.question.project;
          this.refresh();
        }
      },
      editAnswer(text) {
        const m = this.modal;
        m.chosen = null;
        m.fromChoice = false;
        if (text.trim()) m.draft ??= this.questionDraft(m.question);
        else m.draft = null;
        if (!this.reviewQuestionDraft(m)) m.error = '';
      },
      chooseAnswer(index) {
        const m = this.modal, q = m.question;
        const item = q.proposed_answers?.[index < 0 ? q.options.indexOf(q.default) : index];
        const answer = q.proposed_answers?.length ? item?.text : index < 0 ? 'OK' : q.options[index];
        if (!answer) return;
        Object.assign(m, { answer, chosen: q.open ? item?.id ?? null : null, fromChoice: true, draft: this.questionDraft(q), error: '' });
      },
      // "Ask for progress?": the message "Progress?" of the author, sent as a follow-up. Never where a question waits for the
      // answer of the author: there a message is the answer. A list row has no messages: the question is read for them.
      canAskProgress(q) { return !q.archived && !q.merged_into && q.turn !== 'author'; },
      progressAsked(full) {
        const last = full.messages?.findLast(m => m.side !== 'script');	// the result of a script is no reply
        return last?.side === 'author' && last.text.trim() === 'Progress?' && this.questionWaits(full);
      },
      progressPending(q) {
        if (q.messages) return this.progressAsked(q);
        const known = this.progressRows[q.id];
        return this.questionWaits(q) && known?.revision === q.revision && known.asked;
      },
      async checkProgress(q) {
        const id = q.id, revision = q.revision;
        if (this.isHidden('questions') || !this.shownPanels.includes('questions')) return;	// asked for once the panel is on the screen
        if (!this.canAskProgress(q) || !this.questionWaits(q) || this.progressRows[id]?.revision === revision) return;
        this.progressRows[id] = { revision, asked: false };
        try {
          const full = await api('GET', '/questions/' + id);
          this.progressRows[id] = { revision, asked: this.progressAsked(full) };
        } catch {}	// the click reads the question again
      },
      async askProgress(q) {
        if (this.busy || this.hiding || !this.canAskProgress(q)) return;
        const dialog = this.modal.question?.id === q.id ? this.modal : null;
        this.busy = true;
        let full;
        try { full = await api('GET', '/questions/' + q.id); }
        catch (e) { this.toast(e.message, 'danger'); return; }
        finally { this.busy = false; }
        if (!this.canAskProgress(full) || this.progressAsked(full)) return this.refresh();
        const saved = await this.act('POST', '/questions/' + q.id + '/followup', { text: 'Progress?', revision: full.revision });
        if (!saved || !dialog || this.modal !== dialog) return;
        this.busy = true;
        try { await this.refreshQuestion(true); }
        finally { this.busy = false; }
        this.showLastMessage(dialog);
      },
      async sendQuestion(close = false, allowRetry = true) {
        const m = this.modal, q = m.question, text = m.answer;
        if (this.busy || this.hiding || m.pendingAnswer?.active || (!close && !text.trim())) return;
        if (m.kind === 'addQuestion') {
          m.sending = true;
          const added = await this.act('POST', '/questions', { text, project: m.project || undefined, topic: m.topic || undefined, bookmarked: m.bookmarked || undefined });
          m.sending = false;
          if (added && this.modal === m) {
            this.showClosed = false;
            this.showSearchResults = false;
            if ((m.project || this.meta.default_project) && !this.inProject(m, 'questions')) this.setOpt('questions', 'project', '');
            if (this.topicChoice() && (m.topic || '').trim() !== this.topicChoice()) this.setOpt('questions', 'topic', '');
            this.closeModal();
          }
          return;
        }
        if (!this.canWrite(q)) return;
        if (!close && this.reviewQuestionDraft(m, true)) return;
        if (!close && text.length > 4000) { m.error = 'Message exceeds 4000 characters.'; return; }
        const revision = q.revision;
        if (close && q.open) return this.openClose('question', q.id, q.title);
        if (close) return this.submitModal('POST', '/questions/' + q.id + '/close', { revision });
        m.error = '';
        const path = '/questions/' + q.id + (q.open ? '/answer' : '/followup');
        const body = q.open ? { answer: text, revision, prompt: q.prompt, chosen: q.prompt ? m.chosen ?? null : undefined } : { text, revision };
        m.pendingAnswer = { path, revision, text, chosen: m.chosen, fromChoice: m.fromChoice, turns: this.questionTurns(q).length, active: true };
        const sent = m.pendingAnswer;
        const saved = q.open
          ? await this.act('POST', '/questions/' + q.id + '/answer', body, undefined, sent)
          : await this.act('POST', '/questions/' + q.id + '/followup', body, undefined, sent);
        sent.active = false;
        if (this.modal !== m) return;
        if (!saved) {
          const sameDraft = m.answer === text && m.chosen === sent.chosen && m.fromChoice === sent.fromChoice;
          if (this.reviewQuestionDraft(m, sameDraft)) return;
          if (allowRetry && sent.status === 409 && !sent.seen && sameDraft && !sent.fromChoice && m.question.revision > revision) {
            return this.sendQuestion(false, false);
          }
          return;
        }
        if (!sent.seen) this.clearSentAnswer(m, sent);
        if (!q.chat && q.open && !m.answer.trim()) return this.closeModal();	// the first answer to a question of the master ends the dialog
        if (sent.seen) return;
        this.busy = true;
        try { await this.refreshQuestion(true); }
        finally { this.busy = false; }
        if (!sent.seen) this.showLastMessage(m);
      },
      // ID: the question the picture or file belongs to, when it is not the one of the dialog (a merged question).
      questionPictureUrl(picture, id = this.modal.question.id) {
        return API + '/questions/' + id + '/pictures/' + picture.index;
      },
      questionFileUrl(reference, id = this.modal.question.id) {
        return API + '/questions/' + id + '/file?reference=' + encodeURIComponent(reference);
      },
      // Without the library the question texts show as plain text.
      markdownReady() { return !!window.marked?.Marked; },
      showMarkdown(element, text, parts, id) {
        const html = mdRender(text, parts, (reference) => this.questionFileUrl(reference, id));
        if (element._markdown === html) return;	// an unchanged text keeps its selection and table scroll
        element.innerHTML = element._markdown = html;
      },
      markdownClick(event, id) {
        const link = event.target.closest('a[data-ref]');
        if (link) this.openQuestionPath(event, link.dataset.ref, id);
      },
      /** A Markdown file keeps the link's own action: its text in a new browser tab.
       *  Open a saved path on the dashboard host without changing the question or its draft. */
      async openQuestionPath(event, reference, id = this.modal.question.id) {
        if (/\.md$/i.test(reference) || event.button !== 0 || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey ||
            !['localhost', '127.0.0.1', '::1', '[::1]'].includes(window.location.hostname)) return;
        event.preventDefault();
        try {
          await api('POST', '/questions/' + id + '/open-path', { reference, server_id: this.meta.server_id });
        } catch (e) { this.toast(e.message, 'danger'); }
      },
      // ---- merge and split ----
      openMerge(id = 0) {
        const m = this.modal;
        m.split = null;
        m.merge = { query: '', items: null, chosen: null, loading: false, error: '' };
        if (id) return this.chooseMerge(id);
        this.$nextTick(() => document.getElementById('merge-query')?.focus());
      },
      chooseSimilar(select) {
        const id = Number(select.value);
        select.value = '';
        if (id) return this.openMerge(id);
      },
      cancelMerge() {
        this.modal.merge = null;
        this.$nextTick(() => requestAnimationFrame(() => document.getElementById('merge-open')?.focus()));	// x-show shows it in the next frame
      },
      async searchMerge() {
        const m = this.modal, merge = m.merge, query = merge.query.trim();
        if (!query || merge.loading) return;
        merge.loading = true;
        merge.error = '';
        merge.chosen = null;
        try {
          const data = await api('GET', '/questions/search?q=' + encodeURIComponent(query) + '&for=' + m.question.id, undefined, false, READ_TIMEOUT_MS);
          if (this.modal !== m || m.merge !== merge) return;
          merge.items = data.items.slice(0, 20);
          merge.refused = data.refused || [];
          merge.error = data.busy ? 'The search is busy: try again.' : '';
        } catch (e) { merge.error = e.message; } finally { merge.loading = false; }
      },
      async chooseMerge(id) {
        const m = this.modal, merge = m.merge;
        merge.error = '';
        try {
          const other = await api('GET', '/questions/' + id);
          if (this.modal !== m || m.merge !== merge) return;
          merge.chosen = other;
          this.$nextTick(() => {
            const button = document.getElementById('merge-confirm');
            button?.scrollIntoView({ block: 'nearest' });
            button?.focus({ preventScroll: true });
          });
        } catch (e) { merge.error = e.message; }
      },
      async confirmMerge() {
        const m = this.modal, q = m.question, merge = m.merge, other = merge?.chosen;
        if (!other || this.busy) return;
        const body = { other: other.id, revision: q.revision, other_revision: other.revision };
        const saved = await this.act('POST', '/questions/' + q.id + '/merge', body);
        if (this.modal !== m) return;
        if (!saved) { merge.error = m.error; return; }	// a cancelled search has no line of its own: the dialog shows the error
        if (m.merge === merge) m.merge = null;
        await this.refreshQuestion(true);
      },
      startSplit() {
        const m = this.modal;
        if (!m.answer.trim()) return;
        m.merge = null;
        m.split = { title: m.answer.trim().split('\n')[0].slice(0, 90) };
        this.$nextTick(() => document.getElementById('split-title')?.select());
      },
      cancelSplit() { this.modal.split = null; },
      async confirmSplit() {
        const m = this.modal, q = m.question, text = m.answer;
        if (!m.split || this.busy || !text.trim()) return;
        const saved = await this.act('POST', '/questions/' + q.id + '/split', { text, title: m.split.title, revision: q.revision });
        if (!saved || this.modal !== m) return;
        m.split = null;
        this.resetQuestionDraft(m);
        await this.refreshQuestion(true);
        if (this.modal === m) await this.openQuestion(saved.question_id);
      },
      mergedTabs() { return this.modal.question.merged || []; },
      mergedDraft(other, text, chosen = null) {
        const m = this.modal, root = m.question;
        m.replies[other.id] = { root: root.id, owner: other.id, revision: root.revision, other_revision: other.revision,
          prompt: other.prompt, answer: text, chosen };
        this.saveDialog();
      },
      async sendMerged(other, action = null, option = null) {
        const m = this.modal;
        if (this.busy || m.question.archived || m.question.merged_into) return;
        if (action && !m.replies[other.id]) this.mergedDraft(other, '');
        const draft = m.replies[other.id];
        if (action !== 'approve' && !draft?.answer.trim()) return;
        if (draft.revision !== m.question.revision || draft.other_revision !== other.revision || draft.prompt !== other.prompt) {
          m.error = 'Question changed. Review your draft and edit it or choose again.';
          return;
        }
        const { answer, chosen, ...link } = draft;
        const saved = action
          ? await this.act('POST', '/questions/' + m.question.id + '/review', { ...link, action, option, note: answer })
          : await this.act('POST', '/questions/' + m.question.id + '/answer', draft);
        if (saved && m === this.modal) {
          if (draft === m.replies[other.id]) delete m.replies[other.id];
          m.tabs = {};
          m.tab = 0;
          this.saveDialog();
          await this.refreshQuestion(true);
        }
      },
      async showMerged(id) {
        const m = this.modal;
        m.tab = m.tab === id ? 0 : id;
        if (!m.tab || m.tabs?.[id]) return;
        try {
          const question = await api('GET', '/questions/' + id);
          if (this.modal === m) m.tabs = { ...m.tabs, [id]: question };
        } catch (e) { m.error = e.message; }
      },
      // Arrow keys, Home and End move between the tabs of the merged questions.
      tabKey(event) {
        const tabs = [...event.currentTarget.querySelectorAll('[role="tab"]')], at = tabs.indexOf(event.target);
        const to = { ArrowLeft: at - 1, ArrowRight: at + 1, Home: 0, End: tabs.length - 1 }[event.key];
        if (at < 0 || to === undefined) return;
        event.preventDefault();
        const next = tabs[(to + tabs.length) % tabs.length];
        next.focus();
        if (next.getAttribute('aria-selected') !== 'true') next.click();
      },
      // Splits a text at its question numbers ("waits for Q15"), so the page can show each number as a link to the question dialog.
      questionParts(text) {
        return String(text || '').split(/\b(Q\d+)\b/).filter(Boolean)
          .map((part) => ({ text: part, question: /^Q\d+$/.test(part) ? Number(part.slice(1)) : 0 }));
      },
      // The window opens at once; `loading: false` (the dialog restored after a reload) opens it with its content only.
      async openQuestion(id, answer = '', loading = true) {
        if (loading) this.openModal('questionLoading', { id, answer, title: this.questionRow(id)?.title || '' });
        await this.loadQuestion(loading ? this.modal : { id, answer });
      },
      async loadQuestion(m) {
        const waiting = !!m.kind;
        if (waiting) m.error = '';
        try {
          const question = await api('GET', '/questions/' + m.id);
          if (waiting && (this.modal !== m || this.hiding)) return;	// closed, or another dialog is open now
          // Handling leaves the revision as it is: the list row learns it from the fresh conversation.
          const row = this.questionRow(question.id);
          if (row && row.revision === question.revision && question.answer_handled === true) row.answer_handled = true;
          this.openModal('question', { question, answer: '', chosen: null, fromChoice: false, topic: question.topic, option: '', titleEdit: false, titleDraft: '', merge: null, split: null, tab: 0, tabs: {}, replies: {}, showEarlier: false, from: firstShownMessage(question.messages) });
          if (m.answer && typeof m.answer === 'object') {
            if (m.answer.prompt === question.prompt) this.chooseAnswer(m.answer.index);
            else this.modal.error = CHOICES_CHANGED;
          } else if (m.answer && !question.prompt && question.options.includes(m.answer)) {
            this.chooseAnswer(question.options.indexOf(m.answer));
          }
          if (waiting) this.followEnd(this.modal);
          this.markOpenedRead(question);
        } catch (e) { if (!waiting) this.toast(e.message, 'danger'); else if (this.modal === m) m.error = e.message; }
      },
      // Opening marks a question as read, without a message. A refusal (the conversation moved on) leaves it unread.
      async markOpenedRead(q) {
        if (q.read !== false) return;
        const revision = q.revision;
        try {
          await api('PATCH', '/questions/' + q.id + '/read', { read: true, revision });
        } catch (e) { return; }
        for (const item of [this.questionRow(q.id), this.modal.question]) {
          if (item?.id === q.id && item.revision === revision) item.read = true;
        }
        this.refresh();
      },

      // ---- providers ----
      inUse(pc) { return pc.enabled || pc.is_master; },
      showsBar(pc) { return this.inUse(pc) && pc.quota_view.known; },	// the quota tag stands beside the bar, or in the first line without one
      // Quota facts of a provider; the reset is shown as the time left, its date and time stay in the tooltip.
      quotaDetails(pc) {
        const at = (pc.quota || {}).resets_at, left = fmtIn(at, this.now);
        return pc.quota_view.details.map(function (x) { return left && x === 'Resets: ' + at ? left : x; });
      },
      resetTitle(pc) { const at = (pc.quota || {}).resets_at; return at ? 'Resets: ' + at : ''; },
      quotaTitle(pc) {
        const text = (pc.quota || {}).detail || 'No quota signal';
        return this.inUse(pc) ? text : [text].concat(pc.quota_view.details).join(' · ');
      },
      catalog() { const pr = this.d('providers'); return pr ? pr.providers : []; },
      providerRows() {
        // API order = provider registry order; enabled state as the API returns it
        return this.catalog().filter((pc) => this.opt('providers', 'showAll', false) || pc.enabled || pc.detected || pc.is_master || pc.quota_view.show_details);
      },
      toggleProvider(pc, on, box) {
        const enabled = this.catalog().filter(function (x) { return x.id === pc.id ? on : x.enabled; }).map(function (x) { return x.id; });
        if (!enabled.length) { this.toast('Select at least one provider.', 'danger'); if (box) box.checked = !on; this.refresh(); return; }
        const body = { enabled_providers: enabled, follow_master_only: false };
        if (on && !pc.is_master) body.apply_default_rules = [pc.id];	// the server fills only what is not saved
        this.act('PATCH', '/settings', body);
      },
      settings(body, okText) { return this.act('PATCH', '/settings', body, okText); },
      // A threshold field that was refused shows the saved value again; only the changed one is sent.
      async saveThreshold(key, box) {
        const settings = this.d('providers').settings, label = key === 'warn_below_pct' ? 'Warn below %' : 'Skip below %';
        const { min, max, step } = settings.value_limits.threshold, text = box.value.trim(), value = Number(text);
        try {
          if (text === '' || !(value >= min && value <= max) || +value.toFixed(1) !== value) {
            throw new Error(`enter a number from ${min} to ${max} in steps of ${step}.`);
          }
          const saved = await api('PATCH', '/settings', { quota_thresholds: { [key]: value } });
          settings.quota_thresholds = saved.quota_thresholds;
          this.toast('Saved');
          this.refresh();
        } catch (e) { this.toast(`${label} was not saved: ${e.message}`, 'danger'); }
        delete box.dataset.typed;
        box.value = this.d('providers').settings.quota_thresholds[key];
      },
      // Why a percentage field cannot be saved, in plain words; '' when it can. An optional field may stay empty.
      percentError(id, label, name, optional) {
        const box = document.getElementById(id), { min, max } = this.d('providers').settings.value_limits[name];
        const text = box.value.trim();
        if (!box.validity.badInput && (text === '' ? optional : Number(text) >= min && Number(text) <= max)) return '';
        return `${label} must be a number from ${min} to ${max}.`;
      },
      submitQuota() {
        const m = this.modal, at = document.getElementById('quota-resets');
        m.error = this.percentError('quota-remaining', 'Remaining %', 'remaining', false)
          || (at.validity.badInput ? 'Resets at: enter a full date and time, or leave it empty.' : '');
        if (m.error) return;
        return this.submitModal('PUT', '/providers/' + m.pc.id + '/quota', Object.assign({}, m.quota, { resets_at: this.isoWithOffset(m.quota.resets_at) }));
      },
      async setAgentLaunchMode(id, length, select) {
        this.modal.error = '';
        const saved = await this.settings({ agent_launch_modes: { [id]: { [length]: select.value } } });
        const settings = this.d('providers').settings;
        if (saved) settings.agent_launch_modes = saved.agent_launch_modes;
        else select.value = settings.agent_launch_modes[id][length];
      },
      async setSelfCompaction(box) {
        const on = box.checked;
        const saved = await this.settings({ self_compaction: on });
        if (!saved) { box.checked = !on; return; }
        const panel = this.d('context');
        if (panel && panel.context.self_compaction) panel.context.self_compaction.enabled = saved.self_compaction;
      },
      async setSafetyNet(key, input) {
        const on = key === 'enabled';
        const value = on ? input.checked : Number(input.value);
        const name = on ? 'safety_net_compaction' : 'safety_net_compaction_' + key;
        const before = this.d('context')?.context?.self_compaction?.safety_net?.[key];
        const saved = await this.settings({ [name]: value });
        if (!saved) { if (on) input.checked = !value; else input.value = before; return; }
        const panel = this.d('context')?.context?.self_compaction?.safety_net;
        if (panel) panel[key] = saved[name];
      },
      async setSemanticSearch(key, box) {
        const on = box.checked;
        const saved = await this.settings({ [key]: on });
        if (!saved) { box.checked = !on; return; }
        for (const panel of [this.d('sqlite'), this.d('providers')?.settings]) {
          if (panel) panel[key] = saved[key];
        }
      },
      confirmEmbeddingModel(pc, draft, reset) {
        if (draft === null || this.busy || this.modal.kind || this.hiding) return;
        const key = pc.embed_model_setting, before = this.d('providers').settings[key] || '', model = draft.trim();
        if (model === before) { reset(); return; }
        const change = model ? 'Change the embedding model from ' + (before || 'keyword search only') + ' to ' + model + '?'
                             : 'Clear ' + before + ' and switch Questions and docs to keyword search only?';
        const search = this.d('sqlite') || this.d('providers').settings;
        const targets = [search.semantic_questions !== false && 'Questions', search.semantic_docs === true && 'docs'].filter(Boolean).join(' and ');
        const detail = !model ? '' : targets
          ? ' With ' + pc.label + ' enabled and the model available locally, the dashboard will re-embed ' + targets + ' in the background. It reuses matching cached embeddings.'
          : ' Both semantic searches are off. No re-embedding will start.';
        this.askConfirm('Change embedding model', change + detail, model ? 'Change model' : 'Use keywords only', async () => {
          const saved = await this.settings({ [key]: model }, model ? 'Embedding model saved.' : 'Keyword search only.');
          if (saved) { this.d('providers').settings[key] = saved[key]; reset(); }
        });
      },
      openTiers(pc) {
        const settings = this.d('providers').settings;
        this.openModal('tiers', { pc: pc, tiers: { ...pc.model_tiers }, efforts: { ...pc.model_tier_efforts },
          defaults: (settings.default_model_tiers || {})[pc.id] || {}, defaultEfforts: (settings.default_model_tier_efforts || {})[pc.id] || {} });
      },
      // A model-specific empty list disables the control for that model.
      tierEffortLevels(tier) {
        const pc = this.modal.pc, model = (this.modal.tiers[tier] || '').trim();
        const byModel = pc.effort_levels_by_model || {};
        return Object.prototype.hasOwnProperty.call(byModel, model) ? byModel[model] : (pc.effort_levels || []);
      },
      // Keep the selection only when the new model supports it.
      changeTierModel(tier, model) {
        this.modal.tiers[tier] = model;
        if (!this.tierEffortLevels(tier).includes(this.modal.efforts[tier])) this.modal.efforts[tier] = '';
      },
      // A warning requires an offline list from this provider.
      tierModelMissing(tier) {
        const pc = this.modal.pc, offered = pc.offered_models || [], model = (this.modal.tiers[tier] || '').trim();
        const key = m => pc.offered_model_case_sensitive === false ? m.toLowerCase() : m;
        return model && offered.length && !offered.some(m => key(m) === key(model));
      },
      // Restore both fields from the project settings.
      resetTiers() {
        this.modal.tiers = { ...this.modal.defaults };
        this.modal.efforts = { ...this.modal.defaultEfforts };
      },
      // Auto is serialized as a bare model ID.
      submitTiers() {
        const m = this.modal;
        const tiers = Object.fromEntries(Object.entries(m.tiers).map(([tier, model]) =>
          [tier, m.efforts[tier] ? model + ', ' + m.efforts[tier] : model]));
        return this.submitModal('PATCH', '/settings', { model_tiers: { [m.pc.id]: tiers } });
      },
      openRules(pc) {
        const dflt = (this.d('providers').settings.default_provider_rules || {})[pc.id] || {};
        const rule = { instructions: pc.instructions || '', complexity: pc.complexity || '',
          low_below_pct: pc.low_below_pct ?? pc.low_below_saved ?? '', low_instructions: pc.low_instructions || '',
          use_for_reviews: pc.use_for_reviews !== false };
        const limits = (pc.limits || []).map(function (r) { return Object.assign({}, r, { value: String(r.value), orig: String(r.value) }, cacheChoice(r)); });
        this.openModal('rules', { pc: pc, dflt: dflt, rule: rule, orig: Object.assign({}, rule), limits: limits, note: '' });
        // Opening the dialog counts as seeing the recommendations: the badge on the provider row goes away.
        if (this.newCount(pc)) api('POST', '/providers/' + pc.id + '/context-limits-seen', {}).then(() => this.refresh()).catch(function () {});
      },
      newCount(pc) {
        return (pc.new_limits || []).length + (pc.new_lifetimes || []).length;
      },
      reviewsHint(pc, ticked) {
        if (!pc.enabled) return 'This provider is off in Providers: the tick has no effect.';
        if (pc.reviews_last) return 'At least one enabled provider stays ticked for reviews.';
        return ticked ? 'Reviews run only on ticked providers.' : 'No reviews run on this provider; its limit is kept.';
      },
      reviewAllowanceText(a) {
        if (!a.waiting) return 'New reviews wait in the queue.';
        return (a.waiting === 1 ? '1 review waits' : a.waiting + ' reviews wait') + ' in the queue.';
      },
      newLimitsTitle(pc) {
        const limits = (pc.new_limits || []).map(function (x) { return x.label + ' ' + fmtK(x.recommended); });
        const lifetimes = (pc.new_lifetimes || []).map(function (x) { return x.label.charAt(0).toUpperCase() + x.label.slice(1) + ' cache lifetime ' + x.recommended; });
        return 'New recommendations (open Limits to see them): ' + limits.concat(lifetimes).join('; ');
      },
      // When and how the recommendations of the Limits dialog were computed (settings.tuning of the providers panel).
      tuningText(t) {
        if (!t) return '';
        const span = t.window_days ? 'from the last ' + t.window_days + ' days' : 'from all sessions';
        const often = t.max_age_hours === 24 ? 'daily' : 'every ' + t.max_age_hours + ' hours';
        let when = '';
        if (t.computed) {
          const d = new Date(t.computed * 1000), days = Math.round((new Date().setHours(0, 0, 0, 0) - new Date(d).setHours(0, 0, 0, 0)) / 86400000);
          when = (days === 0 ? 'today' : days === 1 ? 'yesterday' : d.toLocaleDateString('en-GB', { day: 'numeric', month: 'short' })) +
            ' ' + d.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' });
        }
        const off = 'Automatic computing is switched off (context_tuning.enabled); master.py context-tune computes them.';
        if (t.enabled) return 'Recommendations: ' + (when ? 'computed ' + when + ', ' + often + ', ' + span : 'none computed yet; computed ' + often + ', ' + span) + '.';
        return 'Recommendations: ' + (when ? 'computed ' + when + ', ' + span : 'none computed yet') + '. ' + off;
      },
      // A saved value goes into the loaded provider row at once: a dialog reopened before the refresh ended shows it.
      keepSaved(id, values) {
        const pc = (this.catalog() || []).find(function (x) { return x.id === id; });
        if (pc) Object.assign(pc, values);
      },
      // Saves only what the user changed: typed context limits (POST .../context-limits, checked first) and the other fields (PATCH /settings).
      async submitRules(clear) {
        const m = this.modal, r = {}, typed = {};
        m.error = clear ? '' : this.percentError('rule-low', 'Low below (%)', 'low_below', true);
        if (m.error) return;
        Object.keys(m.rule).forEach(function (k) {
          let v = m.rule[k];
          if (k === 'low_below_pct') v = (v === '' || v == null) ? null : Number(v);
          if (v !== (k === 'low_below_pct' && m.orig[k] === '' ? null : m.orig[k])) r[k] = v;
        });
        if (clear) { r.instructions = ''; r.complexity = ''; r.low_below_pct = null; r.low_instructions = ''; }
        m.limits.forEach(function (x) {
          const v = x.value.trim().toLowerCase().replace(/[, ]/g, '');
          if (v !== x.orig) typed[x.role] = v === '' ? null : /^\d+$/.test(v) ? Number(v) : v;
          if (x.cacheValue !== x.cacheOrig) typed[x.role + '_cache'] = x.cacheValue || null;
        });
        if (!Object.keys(r).length && !Object.keys(typed).length) { this.closeModal(); return; }
        this.busy = true;
        try {
          let text = 'Saved';
          if (Object.keys(typed).length) {
            const res = await api('POST', '/providers/' + m.pc.id + '/context-limits', { limits: typed });
            text = res.message || text;
            if ((res.limits || []).length) this.keepSaved(m.pc.id, { limits: res.limits });
          }
          if (Object.keys(r).length) {
            await api('PATCH', '/settings', { provider_rules: { [m.pc.id]: r } });
            this.keepSaved(m.pc.id, 'low_below_pct' in r ? Object.assign({ low_below_saved: r.low_below_pct }, r) : r);
          }
          this.toast(text); this.refresh(); this.closeModal();
        } catch (e) { m.error = e.message; } finally { this.busy = false; }
      },
      // The Apply button of one role: saves its recommended limit at once; the dialog stays open with the new values.
      async applyLimits(r) {
        const m = this.modal, clean = !this.isDirty();
        this.busy = true;
        try {
          const res = await api('POST', '/providers/' + m.pc.id + '/context-limits', { limits: { [r.role]: 'recommended' } });
          const row = (res.limits || []).find(function (x) { return x.role === r.role; });
          if (row) Object.assign(r, row, { value: String(row.value), orig: String(row.value) });	// an unsaved cache choice stays
          m.note = res.message; m.error = '';
          if ((res.limits || []).length) this.keepSaved(m.pc.id, { limits: res.limits });
          this.refresh();
          if (clean) this.$nextTick(() => { this.pristine = this.inputsState(); });
        } catch (e) { m.error = e.message; } finally { this.busy = false; }
      },
      cacheText(c) {
        if (!c.offered) return c.note + (c.recommended ? ' (recommended ' + c.recommended + ')' : '');
        return 'In use: ' + (c.in_use || 'host default') + (c.chosen ? '' : '. No choice: 1 hour is written where none is set') + '. Recommended: ' + (c.recommended || 'none yet') + '.' + (c.why ? '' : ' ' + c.reason);
      },
      // The Apply button of one cache lifetime: saves and writes the recommended value at once.
      async applyCache(r) {
        const m = this.modal, clean = !this.isDirty();
        this.busy = true;
        try {
          const res = await api('POST', '/providers/' + m.pc.id + '/context-limits', { limits: { [r.role + '_cache']: r.cache.recommended } });
          const row = (res.limits || []).find(function (x) { return x.role === r.role; });
          if (row) Object.assign(r, { cache: row.cache }, cacheChoice(row));
          m.note = res.message; m.error = '';
          if ((res.limits || []).length) this.keepSaved(m.pc.id, { limits: res.limits });
          this.refresh();
          if (clean) this.$nextTick(() => { this.pristine = this.inputsState(); });
        } catch (e) { m.error = e.message; } finally { this.busy = false; }
      },
      // datetime-local value (YYYY-MM-DDTHH:MM, browser time zone) of a stored ISO text or epoch; '' when unreadable.
      localDateTime(v) {
        if (v == null || v === '') return '';
        const d = new Date(/^\d+(\.\d+)?$/.test(String(v)) ? Number(v) * 1000 : v);
        if (isNaN(d.getTime())) return '';
        const p = function (n) { return String(n).padStart(2, '0'); };
        return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate()) + 'T' + p(d.getHours()) + ':' + p(d.getMinutes());
      },
      // ISO text with the browser's UTC offset for a datetime-local value, so the server reads the same moment in any time zone.
      isoWithOffset(v) {
        if (!v) return '';
        const d = new Date(v);
        if (isNaN(d.getTime())) return v;
        const o = -d.getTimezoneOffset(), a = Math.abs(o), p = function (n) { return String(n).padStart(2, '0'); };
        return v + ':00' + (o < 0 ? '-' : '+') + p(Math.floor(a / 60)) + ':' + p(a % 60);
      },
      openQuota(pc) {
        const q = pc.quota || {};
        this.openModal('quota', { pc: pc, quota: { remaining_pct: q.remaining_pct == null ? '' : q.remaining_pct, window: q.window || 'weekly', resets_at: new Date(this.localDateTime(q.resets_at)) > new Date() ? this.localDateTime(q.resets_at) : '' } });
      },

      // ---- agents, notes, sqlite ----
      nativeMeta(a) {
        return [this.providerLabel(a.provider), 'native', a.native_path !== a.name && a.native_path, a.native_id !== a.name && a.native_id].filter(Boolean).join(' · ');
      },
      agentMeta(a) {
        if (a.native_id) return this.nativeMeta(a);
        const bits = [a.provider, a.model || ('model unrecorded' + (a.requested_model ? ' (requested ' + a.requested_model + ')' : ''))];
        if (a.effort) bits.push('effort ' + a.effort);
        if (a.inbox_unread) bits.push('Inbox: ' + a.inbox_unread + ' unread');
        return bits.filter(Boolean).join(' · ');
      },
      activeText(a) { return fmtDur(a.active_s) + ({ partial: ' (so far)', estimate: ' (est.)' }[a.active_basis] || ''); },
      // Current context size of the agent's session (last request) against its limit; tokens used in total (left out when unknown).
      contextText(a) { return 'Context ' + fmtK(a.last_tokens) + ' / ' + fmtK(a.cap) + (a.cap_note ? ' (' + a.cap_note + ')' : '') + (a.peak_tokens > a.last_tokens ? ' (peak ' + fmtK(a.peak_tokens) + ')' : ''); },
      // Fast copies label of the Context window panel: copy-on-write clones for agent copies.
      fastCopiesText(f) { return 'Fast copies: ' + ((f && f.state) || 'unknown'); },
      fastCopiesTitle(f) {
        const what = 'Agent copies of the project share disk blocks with the original until a file changes (copy-on-write). They take almost no time or space, and editing a copy never changes the original.';
        const need = 'Needs APFS (macOS), or Btrfs / XFS (Linux), on one volume.';
        const state = f && f.state;
        if (state === 'on') return what + '\n' + need + '\nOn: agent copies are clones.';
        if (state === 'off') return what + '\n' + need + '\nOff: ' + ((f.reason || 'agents get full copies.')) ;
        return what + '\n' + need + '\nUnknown: ' + ((f && f.reason) || 'the check has not run.');
      },
      compactionText(n) { return n == null ? '' : n + (n === 1 ? ' compaction' : ' compactions'); },
      compactionTitle,
      compactionRow,
      compactionHeadline,
      // Opens the compaction history of the master ("master") or of a sub-agent ("agent:NAME"); the list is fetched only now.
      async openCompactions(key, label) {
        this.openModal('compactions', { label: label, data: null, loading: true });
        const m = this.modal;
        try { m.data = await api('GET', '/compactions?session=' + encodeURIComponent(key)); }
        catch (e) { m.error = e.message; }
        m.loading = false;
        if (m.data) this.drawCompactionChart(m, 0);
      },
      // The dialog content is rendered by a template after the data arrives: wait until the chart box is there and has a width.
      drawCompactionChart(m, tries) {
        if (this.modal !== m) return;
        const box = document.getElementById('chart-compactions');
        if (!box || !box.clientWidth) { if (tries < 40) setTimeout(() => this.drawCompactionChart(m, tries + 1), 50); return; }
        const data = m.data;
        const entries = data.entries.slice().reverse();
        const old = charts.get('chart-compactions');
        if (old) { old.dispose(); charts.delete('chart-compactions'); }
        this.chart('chart-compactions', {
          tooltip: { trigger: 'axis', valueFormatter: function (v) { return v == null ? 'unknown' : fmtK(v); } }, legend: { top: 0, itemWidth: 14, itemGap: 8 },
          grid: { left: 50, right: 10, top: 30, bottom: 30 },
          xAxis: { type: 'category', data: entries.map(function (e, i) { return e.timestamp ? fmtStart(e.timestamp).slice(5) : '#' + (i + 1); }), axisLabel: { hideOverlap: true } },
          yAxis: { type: 'value', axisLabel: { formatter: fmtAxisK } },
          series: [{ name: 'Before', type: 'bar', itemStyle: { color: '#4299e1' }, data: entries.map(function (e) { return e.pre_tokens; }) },
                   { name: 'After', type: 'bar', itemStyle: { color: '#0ca678' }, data: entries.map(function (e) { return e.post_tokens; }) }],
        });
      },
      tokensText(a) { return 'Tokens used ' + fmtK(a.tokens_total) + (a.tokens_fresh ? ' (fresh ' + fmtK(a.tokens_fresh) + ')' : ''); },
      timesText(x) { return x ? [x.project, (/^Added/.test(x.started) ? '' : 'Started ') + x.started, 'Completed ' + x.completed, 'Total ' + x.total].join(' · ') : ''; },
      // The Context window's row of a task's worker, when its output can be opened: a registered run that is live now.
      workerAgent(t, w) {
        if (this.machineKey) return null;
        return (this.loaded('context')?.context.subagents || []).find(a => !a.native_id && a.name === w.agent
          && (a.project_id || 'home') === (t.project_id || 'home') && (!w.run_id || a.run_id === w.run_id)) || null;
      },
      async openAgent(agent) {
        const name = agent.name;
        this.openModal('agent', { name, agent, output: null, chat: null, text: '', sending: false, revision: 0, pollError: '', outputError: '' });
        const m = this.modal;
        const poll = async () => {
          if (this.modal !== m) return;
          const revision = m.revision;
          try {
            const data = await api('GET', '/agents/' + encodeURIComponent(name) + '/messages?run_id=' + encodeURIComponent(agent.run_id));
            if (!m.sending && revision === m.revision) { m.chat = data; m.pollError = ''; }
          } catch (e) { m.pollError = e.message; }
          if (m.chat?.running) {
            try { m.output = await api('GET', '/agents/' + encodeURIComponent(name) + '/output'); m.outputError = ''; }
            catch (e) { m.outputError = e.message; }
          }
          setTimeout(poll, 3000);
        };
        poll();
      },
      async sendAgentMessage() {
        const m = this.modal;
        if (!(m.chat?.can_send ?? m.chat?.running) || m.pollError || m.sending || !m.text.trim()) return;
        m.sending = true;
        m.revision++;
        try {
          m.chat = await api('POST', '/agents/' + encodeURIComponent(m.name) + '/messages',
            { run_id: m.chat.run_id, mode: m.chat.mode, text: m.text });
          m.text = '';
          m.error = m.chat.warning || '';
        } catch (e) { m.error = e.message; } finally { m.sending = false; }
      },
      async loadInbox() {
        const m = this.modal;
        try {
          const data = await api('GET', '/inbox?filter=' + m.filter + '&limit=' + m.limit + this.projectParam('context'));
          if (this.modal === m && data.filter === m.filter && data.limit === m.limit) { m.data = data; m.error = ''; }
        } catch (e) { if (this.modal === m) m.error = e.message; }
      },
      inboxLimit() { return this.opt('context', 'inboxLimit', 50); },
      setInboxLimit(n) { this.setOpt('context', 'inboxLimit', n); this.setInboxFilter(this.modal.filter); },
      openInbox() { this.openModal('inbox', { filter: 'all', limit: this.inboxLimit(), data: null }); this.loadInbox(); },
      setInboxFilter(f) { this.modal.filter = f; this.modal.limit = this.inboxLimit(); this.modal.data = null; this.loadInbox(); },
      inboxMore() { this.modal.limit = Math.min(500, this.modal.limit * 4); this.loadInbox(); },
      openComment(note) { this.openModal('comment', { note: note, text: '' }); },
      submitComment() {
        const n = this.d('notes');
        this.submitModal('POST', '/notes/' + this.modal.note.note_id + '/comments', { text: this.modal.text, fence: n.fence, server_id: this.meta.server_id }, 'Comment saved');
      },
      // ---- Task Loop panel ----
      // The rows with a number and a unit beside the stored seconds.
      nudgeRows(rows) {
        return rows.map(row => {
          if (row.seconds === null) return row;
          const unit = row.seconds % 3600 === 0 ? 3600 : row.seconds % 60 === 0 || row.min_seconds ? 60 : 1;
          return { ...row, unit, amount: this.nudgeAmount(row.seconds, unit) };
        });
      },
      nudgeBody(rows) {
        return rows.map(r => {
          const { amount, unit, ...row } = r;
          return row.seconds === null ? row : { ...row, seconds: this.nudgeSeconds(r) };
        });
      },
      loopRowsDirty() { return !!this.loop.rows && JSON.stringify(this.loop.rows) !== this.loop.saved; },
      loopDirty() { return this.loopRowsDirty() || Object.keys(this.loop.edits).length > 0; },
      showLoopRows(rows) {
        const next = this.nudgeRows(rows), text = JSON.stringify(next);
        if (text === this.loop.saved && !this.loopRowsDirty()) return;
        this.loop.saved = text;
        this.loop.rows = next;
      },
      // Read with each refresh; unsaved rows are never replaced, and only the latest read counts.
      async loadLoop() {
        if (this.isHidden('task-loop') || this.loopRowsDirty()) return;
        const request = ++this.loop.request;
        try {
          const data = await api('GET', '/task-loop/nudges');
          if (request !== this.loop.request || this.loopRowsDirty()) return;
          this.loop.config = data.config || null;
          this.loop.maxSeconds = data.max_seconds;
          this.showLoopRows(data.rows);
          for (const r of data.rows) if (r.cron) this.previewCron(r.cron);
          this.loadToday();
          delete this.loop.errors.rows;
        } catch (e) { if (request === this.loop.request) this.loop.errors.rows = e.message; }
      },
      async loadToday() {
        try {
          const data = await api('GET', '/task-loop/today');
          this.loop.today = data.today || [];
          this.loop.todayError = data.error || '';
        } catch (e) { this.loop.todayError = e.message; }
      },
      // The meaning of a cron line and its next runs, or why it is refused.
      async previewCron(line) {
        if (!line) return;
        try {
          const data = await api('GET', '/task-loop/cron?line=' + encodeURIComponent(line));
          this.loop.cronSeen[line] = data;
        } catch (e) { this.loop.cronSeen[line] = { error: e.message }; }
      },
      setLoopProvider(pc, on) {
        if (on === !!pc.task_loop_enabled) delete this.loop.edits[pc.id];
        else this.loop.edits[pc.id] = on;
        if (!Object.keys(this.loop.edits).length) delete this.loop.errors.providers;
      },
      addNudge() {
        const id = 'custom_' + Array.from(crypto.getRandomValues(new Uint8Array(6)), n => n.toString(16).padStart(2, '0')).join('');
        this.loop.rows.push({ id, kind: 'reminder', source: 'user', enabled: true, text: '', seconds: 3600, unit: 3600, amount: 1 });
        this.$nextTick(() => document.getElementById('nudge-' + id)?.focus());
      },
      // The number shown for S seconds. Four decimals are enough to get whole seconds back from minutes and hours.
      nudgeAmount(s, unit) { return +(s / unit).toFixed(4); },
      // The seconds of a row: as loaded while its number still stands for them, else what was entered.
      nudgeSeconds(r) {
        if (r.amount === this.nudgeAmount(r.seconds, r.unit)) return r.seconds;
        return r.unit === 1 ? r.amount : Math.round(r.amount * r.unit);
      },
      // Another unit shows the same interval, converted.
      setNudgeUnit(r, unit) {
        if (typeof r.amount === 'number') r.amount = this.nudgeAmount(this.nudgeSeconds(r), unit);
        r.unit = unit;
      },
      // Why the interval of a row cannot be saved, in plain words; '' when it can.
      nudgeError(r) {
        if (r.seconds === null) return '';
        if (typeof r.amount !== 'number') return 'Enter a number.';
        const s = this.nudgeSeconds(r);
        if (s === r.seconds) return '';
        if (r.min_seconds && s < r.min_seconds) return 'Too short: a scheduled task needs ' + r.min_seconds / 60 + ' minutes or more between runs.';
        if (s < 1) return 'Too short: use 1 second or more.';
        if (s > this.loop.maxSeconds) return 'Too long: use at most ' + this.loop.maxSeconds + ' seconds.';
        return Number.isInteger(s) ? '' : 'Use whole seconds.';
      },
      intervalRange(r) { return 'From ' + (r.min_seconds || 1) + ' to ' + this.loop.maxSeconds + ' seconds'; },
      // Only what this page changed: the changed fields of a row, the whole row when it is new or gone on the server, and the deleted ids.
      nudgeChanges(server) {
        const byId = rows => new Map(this.nudgeBody(rows).map(r => [r.id, r]));
        const old = byId(JSON.parse(this.loop.saved)), mine = byId(this.loop.rows);
        const changes = [];
        for (const [id, row] of mine) {
          const was = old.get(id), fields = was ? ['text', 'enabled', 'seconds', 'cron'].filter(k => row[k] !== was[k]) : [];
          if (was && !fields.length) continue;
          const whole = !was || !server.some(r => r.id === id);
          changes.push(whole ? row : { id, ...Object.fromEntries(fields.map(k => [k, row[k]])) });
        }
        return { changes, deleted: [...old.keys()].filter(id => !mine.has(id)) };
      },
      cancelLoop() {
        if (this.loop.saved !== null) this.loop.rows = JSON.parse(this.loop.saved);
        this.loop.edits = {};
        this.loop.errors = {};
        this.loadLoop();
      },
      // Each part is saved on its own, so one refusal leaves the other saved and says which one failed.
      async saveLoop() {
        this.busy = true;
        this.loop.errors = {};
        ++this.loop.request;	// a read still on its way is older than this save
        const bad = this.loopRowsDirty() && this.loop.rows.find(r => this.nudgeError(r) || (r.kind !== 'special' && !r.text.trim()));
        if (bad) this.loop.errors.rows = 'Reminders and notices not saved: ' + (bad.title || bad.text.trim() || 'New reminder') + ': ' + (this.nudgeError(bad) || 'Enter the text.');
        else if (this.loopRowsDirty()) {
          try {
            const server = (await api('GET', '/task-loop/nudges')).rows;
            const data = await api('PATCH', '/task-loop/nudges', this.nudgeChanges(server));
            this.showLoopRows(data.rows);
          } catch (e) { this.loop.errors.rows = 'Reminders and notices not saved: ' + e.message; }
        }
        const edits = Object.entries(this.loop.edits);
        if (edits.length) {
          try {
            await api('PATCH', '/settings', { provider_rules: Object.fromEntries(edits.map(([id, on]) => [id, { task_loop_enabled: on }])) });
            for (const pc of this.catalog()) if (pc.id in this.loop.edits) pc.task_loop_enabled = this.loop.edits[pc.id];
            this.loop.edits = {};
          } catch (e) { this.loop.errors.providers = 'Provider switches not saved: ' + e.message; }
        }
        this.busy = false;
        if (!Object.keys(this.loop.errors).length) this.toast('Task loop settings saved');
        this.refresh();
      },
      async openConsolidations() {
        this.openModal('consolidations', { entries: null });
        const m = this.modal;
        try {
          const data = await api('GET', '/sqlite/consolidations' + this.projectParam('sqlite', true));
          if (this.modal === m) m.entries = data.entries;
        } catch (e) { if (this.modal === m) m.error = e.message; }
      },
      async openDb(name) {
        try { this.openModal('db', { db: await api('GET', '/sqlite/databases/' + encodeURIComponent(name) + this.projectParam('sqlite', true)) }); } catch (e) { this.toast(e.message, 'danger'); }
      },

      // ---- server ----
      restart() { this.askConfirm('Restart dashboard', 'Restart the dashboard server? The page reloads when it is back.', 'Restart', () => this.doRestart()); },
      async doRestart() {
        if (!(await this.act('POST', '/server/restart', { server_id: this.meta.server_id }, 'Restarting…'))) return;
        this.planned = true;
        const old = this.meta.server_id;
        const wait = async () => {
          try { const m = await api('GET', '/meta'); if (m.server_id !== old) { location.reload(); return; } } catch (e) { /* still down */ }
          setTimeout(wait, 1000);
        };
        setTimeout(wait, 1000);
      },
      shutdown() {
        this.askConfirm('Shut down dashboard', 'Stop the dashboard server?', 'Shutdown', () => this.act('POST', '/server/shutdown', { server_id: this.meta.server_id }, 'Dashboard stopped'));
      },
      loadDefaultRules() { this.askConfirm('Load default rules', 'Replace the provider rules with the defaults?', 'Load default rules', () => this.settings({ apply_default_rules: true }, 'Default rules loaded')); },
      upgrade() {
        this.act('POST', '/kit/upgrade', { server_id: this.meta.server_id }).then((d) => { if (d) this.kitUpdate = Object.assign({}, this.kitUpdate, d); });
      },
      rowLimit(id, key = 'limit', dflt = key === 'limit' && id === 'tasks' ? 0 : 25) { return this.opt(id, key, dflt); },
      limited(rows, id, key, dflt) {
        const n = this.rowLimit(id, key, dflt);
        if (id === 'questions' && rows && n && !this.inQuestionSearch()) {	// the answered and the to-answer rows are never cut
          const first = rows.filter(q => this.questionRank(q) <= 2);
          const shown = first.concat(rows.filter(q => this.questionRank(q) > 2).slice(0, n));
          return shown.concat(rows.slice(shown.length).filter(q => q.author_wrote && this.questionWaits(q)));
        }
        return n ? (rows || []).slice(0, n) : rows || [];
      },
      // The rows the Questions list renders. The quick filter searches every loaded question and limits the matches; the rows of
      // the unfiltered list stay rendered (hidden by x-show), so a half-written answer or open details survive the filter.
      questionRows() {
        const all = this.questionsShown(), shown = this.limited(all, 'questions');
        if (!this.questionQuery) return shown;
        const keep = new Set(shown.concat(this.limited(all.filter(q => this.questionMatch(q)), 'questions')));
        return all.filter(q => keep.has(q));
      },
      // "Showing N of M noun" when the row limit hides rows ("" otherwise).
      // "Viewing B · Saving to A" beside Submit when the project filter of PANEL hides where the new item goes; empty when they agree.
      saveNote(panel, target) {
        const view = this.projectChoice(panel);
        if (!view || target === '+' || target === this.UNDECIDED) return '';
        const known = this.projectOptions().map(p => p.id).concat(this.meta.projects?.home ? ['home'] : [this.meta.project_folder, this.meta.project]);
        const wanted = target === '' ? this.meta.default_project : target;
        const to = this.listedProject(wanted)?.name || (known.find(id => id === wanted || this.displayProject(id) === wanted || this.projectLabel(id) === wanted) ?? wanted);
        return !wanted || to === view ? '' : 'Viewing ' + this.projectLabel(view) + ' · Saving to ' + this.projectLabel(to);
      },
      limitText(rows, id, noun, key, dflt) {
        const n = this.limited(rows, id, key, dflt).length, total = (rows || []).length;
        return n && total > n ? 'Showing ' + n + ' of ' + total + ' ' + noun : '';
      },
      sorted(rows, id, extra) {
        const header = this.tableSort[id], columns = TABLE_COLUMNS[id.split(':')[0]];
        if (header && columns?.[header[0]]) {
          const [column, sign] = header, value = columns[column];
          return (rows || []).slice().sort((a, b) => compareCells(value(a, this, extra), value(b, this, extra), sign));
        }
        const s = SORTS[id];
        if (!s) return rows || [];
        const by = s.by[this.opt(id, 'sortBy', s.def)] || s.by[s.def], sign = by[1] === 'asc' ? 1 : -1;
        return (rows || []).slice().sort(function (a, b) {
          const x = a[by[0]], y = b[by[0]];
          return sign * (typeof x === 'string' || typeof y === 'string' ? String(x || '').localeCompare(String(y || '')) : Number(x || 0) - Number(y || 0));
        });
      },
      // [column, 1 ascending | -1 descending] shown in the headers of table ID; null until a header or a panel option was chosen.
      sortState(id) {
        const header = this.tableSort[id], s = SORTS[id];
        if (header) return header;
        const choice = s && this.opt(id, 'sortBy'), by = choice && s.by[choice];
        return by ? [s.cols[choice], by[1] === 'asc' ? 1 : -1] : null;
      },
      headerSort(id, column) {
        const now = this.sortState(id);
        this.storeSorting({ ...this.tableSort, [id]: [column, now && now[0] === column ? -now[1] : 1] });
      },
      // Header choices are kept per table in this browser; nothing is sent to the server.
      sortingKey() { return 'smk-v2-sort-' + this.meta.project_key; },
      loadSorting() {
        try {
          const saved = JSON.parse(localStorage.getItem(this.sortingKey()));
          if (isViewObject(saved)) this.tableSort = saved;
        } catch (e) { /* storage unavailable or not ours: the default order */ }
      },
      storeSorting(sorting) {
        this.tableSort = sorting;
        try { localStorage.setItem(this.sortingKey(), JSON.stringify(sorting)); } catch (e) { /* storage unavailable */ }
      },
      dropSorting(id) {
        const rest = { ...this.tableSort };
        delete rest[id];
        this.storeSorting(rest);
      },
      // The sort choice of the panel options: the option that matches what the headers show, '' when none does.
      sortOption(id) {
        const s = SORTS[id];
        if (!s) return '';
        const header = this.tableSort[id];
        if (!header) return this.opt(id, 'sortBy', s.def);
        return Object.keys(s.by).find(k => s.cols[k] === header[0] && (s.by[k][1] === 'asc' ? 1 : -1) === header[1]) || '';
      },
      setSortOption(id, choice) {
        this.dropSorting(id);
        this.setOpt(id, 'sortBy', choice);
      },
      // Said in the header titles of a table for which the page does not have all rows.
      partialNote(id) {
        const short = id === 'db-queries' ? !!this.modal.db?.recent_queries?.length : false;
        return short ? 'Sorting covers only the rows listed here' : '';
      },
      rowKey(row) {
        const raw = Alpine.raw(row);
        if (!rowKeys.has(raw)) rowKeys.set(raw, ++this.rowCount);
        return rowKeys.get(raw);
      },
      dbProject(db) { return db.shared ? 'Shared' : db.project_id ? this.projectOf(db) : this.meta.project_name || this.meta.project; },
      usageRows() {
        const pr = this.d('providers');
        if (!pr) return [];
        return pr.providers.filter(function (p) { return pr.by_provider[p.id]; }).map(function (p) { return Object.assign({ id: p.id, label: p.label }, pr.by_provider[p.id]); });
      },
      // Why a database is not 'ok'; the server sends one sentence per reason.
      dbReasons(db) { return (db && db.status_reasons) || []; },
      dbRows(db) {
        const rows = [];
        rows.push(['Total size', fmtBytes(db.total_bytes) + ' (DB ' + fmtBytes(db.size_bytes) + ' · WAL ' + fmtBytes(db.wal_bytes) + ' · SHM ' + fmtBytes(db.shm_bytes) + ')']);
        rows.push(['Pages / freelist', (db.page_count || 0) + ' × ' + (db.page_size || 0) + ' B · freelist ' + (db.freelist_count || 0) + ' (' + fmtBytes(db.wasted_bytes) + ', ' + (db.wasted_pct || 0) + '%)']);
        rows.push(['Journal / pragma', (db.journal_mode || 'unknown') + ' · user_version ' + (db.user_version || 0) + ' · auto_vacuum ' + (db.auto_vacuum || 0)]);
        rows.push(['Schema', (db.total_rows || 0) + ' rows · ' + (db.table_count || 0) + ' tables · ' + (db.index_count || 0) + ' indexes' + ((db.fts_tables || []).length ? ' · FTS: ' + db.fts_tables.join(', ') : '')]);
        if (db.query_count > 0) {
          rows.push(['Recorded queries', db.query_count + ' queries (errors: ' + (db.error_count || 0) + ') · avg ' + fmtMs(db.avg_query_ms) + ' · p95 ' + fmtMs(db.p95_query_ms) + ' · min ' + fmtMs(db.min_query_ms) + ' · max ' + fmtMs(db.max_query_ms)]);
          rows.push(['Last query', (db.last_op || '—') + ' · ' + fmtMs(db.last_query_ms) + (db.last_query_at ? ' at ' + db.last_query_at : '')]);
        } else rows.push(['Recorded queries', '0 recorded CLI queries yet (run doc-search.py / code-search.py to record timings)']);
        rows.push(['Live read probe', 'last ' + fmtMs(db.probe_ms) + ' · avg ' + fmtMs(db.probe_avg_ms) + ' · p95 ' + fmtMs(db.probe_p95_ms) + ' (' + (db.probe_samples || 0) + ' samples)']);
        if (db.error) rows.push(['Error', db.error]);
        return rows;
      },
    };
  });
});
