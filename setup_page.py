"""Setup page markup — credential status, configured or missing.

THIS PAGE NEVER RENDERS A CREDENTIAL VALUE. Not in full, not truncated,
not masked, not "first four characters". Everything it draws comes from
/api/setup, which returns booleans and guidance text and has no access to
a value in the first place — the constraint is enforced at the data
source, not by being careful in JavaScript.

If you extend this page: do not add a field that echoes back what was
entered, and do not add a "test my key" box that posts a value to the
server. A masked secret is a secret with a hint attached, and a page that
can display one can leak one.
"""

SETUP_HTML = """
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>Tractor Tuesday · Setup</title>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Bebas+Neue&family=Public+Sans:wght@400;500;600;700&family=IBM+Plex+Mono:wght@400;500;600;700&display=swap" />
<style>
* { margin:0; padding:0; box-sizing:border-box; }
body { font-family:'Public Sans',system-ui,sans-serif; background:#ede7da; color:#1c1a16; padding:0 0 60px; }
.header-plate { background:#211f1b; border-bottom:4px solid #2f5d34; padding:20px 28px; }
.header-inner { max-width:1000px; margin:0 auto; display:flex; justify-content:space-between; align-items:center; gap:14px; flex-wrap:wrap; }
.title { font-family:'Bebas Neue',sans-serif; font-size:26px; color:#f5f2e8; letter-spacing:.04em; }
.sub { font-family:'IBM Plex Mono',monospace; font-size:11px; color:#9a937f; text-transform:uppercase; letter-spacing:.08em; }
.container { max-width:1000px; margin:0 auto; padding:24px 28px; }
.card { background:#fbf9f1; border:1px solid #c9c0a6; border-radius:4px; margin-bottom:18px; }
.card h2 { font-family:'Bebas Neue',sans-serif; font-size:18px; letter-spacing:.05em; padding:12px 18px; border-bottom:1px solid #ded5bd; background:#f3eee0; display:flex; justify-content:space-between; align-items:center; gap:12px; }
.card .body { padding:16px 18px; }
.hint { font-size:12px; color:#6b6455; margin-top:5px; line-height:1.5; }
.banner { padding:12px 15px; border-radius:3px; font-size:13px; margin-bottom:18px; line-height:1.55; }
.banner.err { background:#f7e2dd; border:1px solid #d8a99e; color:#7d2f20; }
.banner.ok { background:#e2eddf; border:1px solid #a8c4a2; color:#28502c; }
.banner.warn { background:#f7f0d8; border:1px solid #d9c98a; color:#6b5a1e; }
.banner ul { margin:8px 0 0 18px; }
.banner li { margin-bottom:6px; }
.tt-btn { font-family:'IBM Plex Mono',monospace; font-size:12px; font-weight:600; letter-spacing:.03em; text-transform:uppercase; border-radius:3px; cursor:pointer; padding:9px 16px; border:1px solid #2f5d34; background:#2f5d34; color:#f5f2e8; text-decoration:none; display:inline-block; }
.tt-btn.secondary { background:transparent; color:#2f5d34; }
.tt-btn.small { padding:5px 10px; font-size:11px; }
.mono { font-family:'IBM Plex Mono',monospace; }
.muted { color:#6b6455; }
a { color:#2f5d34; }
.pill { font-family:'IBM Plex Mono',monospace; font-size:10px; text-transform:uppercase; letter-spacing:.06em; padding:3px 8px; border-radius:2px; white-space:nowrap; }
.pill.req { background:#e6ddc8; color:#5d5647; }
.pill.opt { background:#f0ece0; color:#8a8271; }
.pill.ok { background:#dfeadc; color:#28502c; border:1px solid #a8c4a2; }
.pill.missing { background:#f7e2dd; color:#7d2f20; border:1px solid #d8a99e; }
.cred { border-bottom:1px solid #e6ddc8; padding:14px 0; }
.cred:last-child { border-bottom:none; padding-bottom:0; }
.cred:first-child { padding-top:0; }
.cred-head { display:flex; align-items:center; gap:10px; flex-wrap:wrap; }
.cred-key { font-family:'IBM Plex Mono',monospace; font-size:13px; font-weight:600; }
.cred-label { font-size:13px; color:#5d5647; }
.detail { margin-top:9px; font-size:12.5px; line-height:1.55; }
.detail div { margin-bottom:5px; }
.detail b { font-family:'IBM Plex Mono',monospace; font-size:10px; text-transform:uppercase; letter-spacing:.06em; color:#5d5647; display:inline-block; min-width:112px; vertical-align:top; }
.detail span { display:inline-block; max-width:calc(100% - 120px); vertical-align:top; }
table { width:100%; border-collapse:collapse; font-size:13px; }
th, td { text-align:left; padding:7px 9px; border-bottom:1px solid #e6ddc8; vertical-align:top; }
th { font-family:'IBM Plex Mono',monospace; font-size:10px; text-transform:uppercase; letter-spacing:.06em; color:#5d5647; }
__IDENTITY_CSS__
.privacy { font-size:12px; color:#6b6455; line-height:1.55; background:#f3eee0; border:1px solid #ded5bd; border-radius:3px; padding:11px 14px; margin-bottom:18px; }
</style>
</head>
<body>
<div class="header-plate"><div class="header-inner">
  <div><div class="title">Setup</div><div class="sub">Credential status</div></div>
  <div style="display:flex;align-items:center;gap:14px;flex-wrap:wrap">
    __IDENTITY__
    <a class="tt-btn secondary" href="/settings">Search settings</a>
    <a class="tt-btn secondary" href="/users">Users</a>
    <a class="tt-btn secondary" href="/">&larr; Dashboard</a>
  </div>
</div></div>

<div class="container">

  <div class="privacy">
    This page shows only whether each key is <strong>set or not set</strong>. It never
    displays a value, in whole or in part, and neither does the API behind it.
    Values live in <span class="mono">.env</span> on this machine and nowhere else.
  </div>

  <div class="privacy" style="background:#f7f0d8; border-color:#d9c98a">
    <strong>Whose accounts these are.</strong> Every credential below is
    <strong>yours</strong>. You create each account, you hold each key, and you pay all
    API costs &mdash; Bright Data per record fetched, OpenAI per draft generated, Odoo and
    Telegram per your own plans. Nothing in this software bills to anyone else, no key
    ships with it, and there is no shared or vendor-supplied account to fall back to.
    That is deliberate: a system that can silently spend someone else&rsquo;s money is a
    system nobody can audit.
  </div>

  <div id="banner"></div>
  <div id="groups"></div>

  <div class="card"><h2>Odoo entry stage</h2><div class="body">
    <div class="hint" style="margin-top:0">
      A sourced opportunity has to land in a stage that means &ldquo;new, not yet worked&rdquo;.
      If <span class="mono">ODOO_STAGE_ID</span> is blank, Odoo picks its own default &mdash;
      the lowest-sequence stage &mdash; which on a stock pipeline is named
      <strong>Contacted</strong>. Every sourced lead would then assert an outreach event
      that never happened.
      <br><br>
      This reads the stages on your instance so you can copy the right id into
      <span class="mono">.env</span>. It is read-only and creates nothing.
    </div>
    <div style="margin-top:12px">
      <button class="tt-btn small" onclick="loadStages()">Read stages from Odoo</button>
    </div>
    <div id="stages" style="margin-top:12px"></div>
  </div></div>

  <div class="card"><h2>Tuning &mdash; not credentials</h2><div class="body">
    <div class="hint" style="margin-top:0; margin-bottom:12px">
      These have documented defaults in code and are safe to leave blank. They are listed
      so you know they exist; the buyer&rsquo;s premium figures in particular are
      <strong>commercial terms</strong> and feed the expected-revenue number written to Odoo.
    </div>
    <table><thead><tr>
      <th>Key</th><th>Default</th><th>Status</th><th>What it does</th>
    </tr></thead><tbody id="tunables"></tbody></table>
  </div></div>

  <div class="card"><h2>Where the values go</h2><div class="body">
    <div class="hint" style="margin-top:0">
      Copy <span class="mono">.env.example</span> to <span class="mono">.env</span> beside
      the application, fill in the keys, and restart. Each key in that file carries a comment
      saying what it is, where to obtain it, and what stops working without it.
      <span class="mono">.env</span> is gitignored &mdash; keep it that way, and rotate any
      value that is ever exposed.
      <br><br>
      From a terminal, <span class="mono">python main.py --check</span> prints this same
      status without starting the server.
    </div>
  </div></div>

</div>

<script>
function esc(s) {
  return String(s === null || s === undefined ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

function renderBanner(data) {
  var el = document.getElementById('banner');
  if (data.ok) {
    el.innerHTML = '<div class="banner ok"><strong>Ready to run.</strong> ' +
      'Every required credential is present. Next: save a search configuration on the ' +
      '<a href="/settings">Search settings</a> page, then start a scan from the dashboard.</div>';
    return;
  }
  var items = data.problems.map(function (p) {
    return '<li><span class="mono">' + esc(p.key) + '</span> &mdash; ' + esc(p.message) + '</li>';
  }).join('');
  el.innerHTML = '<div class="banner err"><strong>Not ready &mdash; scanning is disabled.</strong>' +
    ' The background scan does not start and &ldquo;Run now&rdquo; is refused until these are ' +
    'set in <span class="mono">.env</span>. Nothing runs partially.' +
    '<ul>' + items + '</ul></div>';
}

function renderGroup(g) {
  var status;
  if (g.complete) status = '<span class="pill ok">Configured</span>';
  else if (g.partial) status = '<span class="pill missing">Partially configured</span>';
  else if (g.configured_count > 0) status = '<span class="pill req">' + g.configured_count + ' of ' + g.total + '</span>';
  else status = '<span class="pill missing">Missing</span>';

  var reqPill = g.required
    ? '<span class="pill req">Required</span>'
    : '<span class="pill opt">Optional</span>';

  var rows = g.entries.map(function (c) {
    var state = c.configured
      ? '<span class="pill ok">Configured</span>'
      : '<span class="pill missing">Missing</span>';
    var kind = c.required ? '' : ' <span class="pill opt">Optional</span>';
    var notes = c.notes
      ? '<div><b>Note</b><span>' + esc(c.notes) + '</span></div>' : '';
    return '<div class="cred">' +
      '<div class="cred-head">' +
        '<span class="cred-key">' + esc(c.key) + '</span>' +
        state + kind +
        '<span class="cred-label">' + esc(c.label) + '</span>' +
      '</div>' +
      '<div class="detail">' +
        '<div><b>What it is</b><span>' + esc(c.purpose) + '</span></div>' +
        '<div><b>Where to get it</b><span>' + esc(c.where) + '</span></div>' +
        '<div><b>Without it</b><span>' + esc(c.breaks_without) + '</span></div>' +
        notes +
      '</div>' +
    '</div>';
  }).join('');

  var partialNote = g.partial
    ? '<div class="banner warn" style="margin:0 0 14px">Half-filled. This group is optional ' +
      'as a whole &mdash; leave every key in it blank to switch the feature off &mdash; but ' +
      'setting some and not others fails later, inside a scan, instead of here.</div>'
    : '';

  return '<div class="card"><h2><span>' + esc(g.label) + '</span>' +
    '<span>' + reqPill + ' ' + status + '</span></h2>' +
    '<div class="body">' + partialNote +
    '<div class="hint" style="margin:0 0 12px">' + esc(g.summary) + '</div>' +
    rows + '</div></div>';
}

function renderTunables(list) {
  document.getElementById('tunables').innerHTML = list.map(function (t) {
    return '<tr>' +
      '<td class="mono">' + esc(t.key) + '</td>' +
      '<td class="mono muted">' + esc(t.default) + '</td>' +
      '<td>' + (t.configured
        ? '<span class="pill ok">Set</span>'
        : '<span class="pill opt">Using default</span>') + '</td>' +
      '<td>' + esc(t.purpose) + '</td>' +
    '</tr>';
  }).join('');
}

function load() {
  fetch('/api/setup').then(function (r) { return r.json(); }).then(function (data) {
    renderBanner(data);
    document.getElementById('groups').innerHTML = data.groups.map(renderGroup).join('');
    renderTunables(data.tunables);
  }).catch(function (e) {
    document.getElementById('banner').innerHTML =
      '<div class="banner err">Could not read setup status: ' + esc(e) + '</div>';
  });
}

function loadStages() {
  var el = document.getElementById('stages');
  el.innerHTML = '<div class="hint">Asking Odoo&hellip;</div>';
  fetch('/api/setup/odoo_stages').then(function (r) { return r.json(); }).then(function (d) {
    var msg = '<div class="banner ' + (d.ok ? 'ok' : 'warn') + '" style="margin:0 0 12px">' +
      esc(d.message) + '</div>';
    if (!d.stages || !d.stages.length) { el.innerHTML = msg; return; }
    var rows = d.stages.map(function (s) {
      var mark = (d.stage_id === s.id) ? ' <span class="pill ok">Configured</span>' : '';
      return '<tr><td class="mono">' + esc(s.id) + '</td><td>' + esc(s.name) + mark +
        '</td><td class="mono muted">' + esc(s.sequence) + '</td></tr>';
    }).join('');
    el.innerHTML = msg + '<table><thead><tr><th>Id</th><th>Stage</th><th>Sequence</th>' +
      '</tr></thead><tbody>' + rows + '</tbody></table>' +
      '<div class="hint">Put the id of a &ldquo;new / not yet worked&rdquo; stage into ' +
      '<span class="mono">ODOO_STAGE_ID</span> and restart.</div>';
  }).catch(function (e) {
    el.innerHTML = '<div class="banner err">Could not read stages: ' + esc(e) + '</div>';
  });
}

load();
setInterval(load, 30000);
</script>
</body>
</html>
"""
