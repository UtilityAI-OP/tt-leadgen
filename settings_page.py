"""Settings page markup, kept out of dashboard.py to stay readable."""

SETTINGS_HTML = """
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>Tractor Tuesday · Search Settings</title>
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
.card h2 { font-family:'Bebas Neue',sans-serif; font-size:18px; letter-spacing:.05em; padding:12px 18px; border-bottom:1px solid #ded5bd; background:#f3eee0; }
.card .body { padding:16px 18px; }
label { display:block; font-family:'IBM Plex Mono',monospace; font-size:11px; text-transform:uppercase; letter-spacing:.06em; color:#5d5647; margin-bottom:5px; }
.hint { font-size:12px; color:#6b6455; margin-top:5px; line-height:1.45; }
.tt-input, .tt-select { font-family:'Public Sans',sans-serif; border:1px solid #c9c0a6; background:#fff; border-radius:3px; padding:8px 10px; font-size:13px; color:#1c1a16; width:100%; }
.tt-input:focus, .tt-select:focus { outline:none; border-color:#2f5d34; }
.grid { display:grid; grid-template-columns:repeat(auto-fit,minmax(180px,1fr)); gap:14px; }
.row { display:flex; gap:10px; align-items:center; margin-bottom:8px; }
.row .tt-input { flex:1; }
.tt-btn { font-family:'IBM Plex Mono',monospace; font-size:12px; font-weight:600; letter-spacing:.03em; text-transform:uppercase; border-radius:3px; cursor:pointer; padding:9px 16px; border:1px solid #2f5d34; background:#2f5d34; color:#f5f2e8; }
.tt-btn.secondary { background:transparent; color:#2f5d34; }
.tt-btn.danger { border-color:#8c3a2b; background:transparent; color:#8c3a2b; }
.tt-btn:disabled { opacity:.5; cursor:not-allowed; }
.tt-btn.small { padding:5px 10px; font-size:11px; }
.banner { padding:11px 14px; border-radius:3px; font-size:13px; margin-bottom:16px; display:none; line-height:1.5; }
.banner.err { background:#f7e2dd; border:1px solid #d8a99e; color:#7d2f20; display:block; }
.banner.ok { background:#e2eddf; border:1px solid #a8c4a2; color:#28502c; display:block; }
.banner.warn { background:#f7f0d8; border:1px solid #d9c98a; color:#6b5a1e; display:block; }
table { width:100%; border-collapse:collapse; font-size:13px; }
th, td { text-align:left; padding:7px 9px; border-bottom:1px solid #e6ddc8; }
th { font-family:'IBM Plex Mono',monospace; font-size:10px; text-transform:uppercase; letter-spacing:.06em; color:#5d5647; }
.mono { font-family:'IBM Plex Mono',monospace; }
.big { font-family:'Bebas Neue',sans-serif; font-size:26px; line-height:1; }
.stat { background:#f3eee0; border:1px solid #ded5bd; border-radius:3px; padding:11px 13px; }
.stat .k { font-family:'IBM Plex Mono',monospace; font-size:10px; text-transform:uppercase; color:#5d5647; letter-spacing:.06em; }
.muted { color:#6b6455; }
a { color:#2f5d34; }
__IDENTITY_CSS__
</style>
</head>
<body>
<div class="header-plate"><div class="header-inner">
  <div><div class="title">Search Settings</div><div class="sub">Tractor Tuesday</div></div>
  <div style="display:flex;align-items:center;gap:14px;flex-wrap:wrap">
    __IDENTITY__
    <a class="tt-btn secondary" href="/setup" style="text-decoration:none">Setup</a>
    <a class="tt-btn secondary" href="/" style="text-decoration:none">&larr; Dashboard</a>
  </div>
</div></div>

<div class="container">
  <div id="banner" class="banner"></div>

  <div class="card"><h2>Where to search</h2><div class="body">
    <label>Seed cities</label>
    <div id="cities"></div>
    <button class="tt-btn secondary small" onclick="addCity()">+ Add city</button>
    <div class="hint">
      <strong>These are a hint to Facebook, not a filter.</strong> Measured 2026-07-28:
      seeding <span class="mono">Grand Island</span> returned 10 of 18 listings in Nebraska —
      the rest were Iowa, Kansas, South Dakota, Oklahoma, North Carolina, New York and California.
      Out-of-state results are removed by the in-market filter below, not by this field.
      Never put a state name here.
    </div>

    <div style="margin-top:18px"></div>
    <label>In-market states &mdash; the actual filter</label>
    <input id="allowed_states" class="tt-input" placeholder="e.g. NE, IA, KS — or a wider list" />
    <div class="hint">
      Comma-separated 2-letter codes &mdash; as many as you like. A listing is kept only if
      its own location ends in one of these; anything else is discarded after fetch, and a
      listing whose location cannot be read is discarded too and counted separately.
      <br><br>
      There is no distance limit and no single-state assumption: outreach is a message, so a
      seller two states away is as reachable as a local one. Widening this list is the lever
      for more supply.
    </div>
  </div></div>

  <div class="card"><h2>What to search for</h2><div class="body">
    <label>Keywords</label>
    <input id="keywords" class="tt-input" placeholder="tractor, combine" />
    <div class="hint">
      Comma-separated. Each keyword is a separate provider request per city
      (the API takes one keyword per record), so <strong>cost scales with keywords &times; cities</strong>.
      These are used for <strong>searching only</strong> — results are not re-checked for the
      word afterwards, because real listings are titled by make and model
      (&ldquo;2012 John Deere 4940&rdquo;) and filtering on the word &ldquo;tractor&rdquo;
      would throw those away.
    </div>
    <div style="margin-top:14px"></div>
    <label>Excluded keywords</label>
    <input id="excluded_keywords" class="tt-input" placeholder="toy, part, manual" />
    <div class="hint">
      Applied locally to title and description &mdash; anything matching is discarded.
      The provider has no exclusion feature, so this is the only place it can happen.
    </div>
  </div></div>

  <div class="card"><h2>Filters</h2><div class="body">
    <div class="grid">
      <div><label>Price min</label><input id="price_min" class="tt-input" type="number" placeholder="none" /></div>
      <div><label>Price max</label><input id="price_max" class="tt-input" type="number" placeholder="none" /></div>
      <div><label>Year min</label><input id="year_min" class="tt-input" type="number" placeholder="none" /></div>
      <div><label>Year max</label><input id="year_max" class="tt-input" type="number" placeholder="none" /></div>
    </div>
    <div class="hint">Leave blank for no limit. A listing with no readable year is kept; a listing with no readable location is not.</div>
  </div></div>

  <div class="card"><h2>Equipment categories</h2><div class="body">
    <div class="hint" style="margin-bottom:12px">
      Every listing is tagged with a detected category. This is a
      <strong>heuristic over the seller's own wording</strong>, not a reliable fact about the
      machine &mdash; &ldquo;unknown&rdquo; is a real result, not a failure.
      Tagging always happens; filtering on it is off by default so you can see what the
      system finds before deciding what to drop.
    </div>
    <label>Filter on category?</label>
    <select id="require_known_category" class="tt-select" style="max-width:320px">
      <option value="false">No &mdash; tag only, keep everything (recommended)</option>
      <option value="true">Yes &mdash; discard listings outside the ticked categories</option>
    </select>
    <div style="margin-top:14px"></div>
    <label>Categories to keep (only applies when filtering is on)</label>
    <div id="categories" style="display:flex; flex-wrap:wrap; gap:14px; margin-top:6px"></div>
  </div></div>

  <div class="card"><h2>Run</h2><div class="body">
    <div class="grid">
      <div><label>Analysis threshold</label><input id="score_threshold" class="tt-input" type="number" min="0" max="100" /></div>
      <div><label>Records per request</label><input id="limit_per_input" class="tt-input" type="number" min="1" /></div>
      <div><label>Frequency</label><select id="run_frequency" class="tt-select"></select></div>
      <div><label>Enabled</label><select id="enabled" class="tt-select"><option value="true">Yes</option><option value="false">No</option></select></div>
    </div>
    <div class="hint">
      Records per request is <strong>approximate</strong> — requesting 25 returned 18 in one
      snapshot and 23 in another (measured 2026-07-28). Treat the estimate below as an upper bound.
      <br><br>
      <strong>&ldquo;Analysis threshold&rdquo; is not the live one.</strong> It is used by the
      yield measurement harness, so a funnel can be re-cut at different cut-offs without
      touching what the scan does. The threshold that actually gates alerts, drafts and CRM
      pushes is in <strong>Operational settings</strong> below.
    </div>
  </div></div>

  <div class="card"><h2>Operational settings</h2><div class="body">
    <div id="admin_banner" class="banner"></div>

    <label>Live qualification threshold</label>
    <div class="row">
      <input id="ac_threshold" class="tt-input" type="number" min="0" max="100"
             style="max-width:140px" />
      <span class="muted mono" id="ac_threshold_source"></span>
    </div>
    <div class="banner warn" id="ac_threshold_warning"></div>
    <label style="margin-top:10px">Reason for the change (required, recorded)</label>
    <input id="ac_threshold_reason" class="tt-input"
           placeholder="What did you observe that justifies this value?" />
    <div class="hint">
      This one number gates the Telegram alert, the drafted message and the Odoo push.
      Changing it is recorded with your name, the old and new values, and this reason.
    </div>
    <div style="margin-top:10px">
      <button class="tt-btn" onclick="saveThreshold()">Save threshold</button>
    </div>

    <div style="margin-top:22px; border-top:1px solid #e6ddc8; padding-top:16px"></div>
    <label>Buyer&rsquo;s premium &mdash; commercial terms</label>
    <div class="grid">
      <div><label>Rate (fraction)</label>
        <input id="ac_rate" class="tt-input" type="number" step="0.001" min="0" max="1" /></div>
      <div><label>Cap (USD, blank = uncapped)</label>
        <input id="ac_cap" class="tt-input" type="number" step="1" min="0" /></div>
    </div>
    <div class="hint">
      The rate is a <strong>fraction</strong>: 5% is <span class="mono">0.05</span>, not 5.
      These feed the score&rsquo;s value component <em>and</em> the
      <span class="mono">expected_revenue</span> written to every Odoo opportunity, so an
      error here propagates into money. Current terms:
      <span class="mono" id="ac_premium_desc"></span>
      <br><br>
      Editing these here <strong>overrides</strong> <span class="mono">BUYERS_PREMIUM_RATE</span>
      and <span class="mono">BUYERS_PREMIUM_CAP</span> in <span class="mono">.env</span> &mdash;
      after you save, the file is no longer consulted.
    </div>
    <div style="margin-top:10px">
      <button class="tt-btn" onclick="savePremium()">Save premium terms</button>
    </div>

    <div style="margin-top:22px; border-top:1px solid #e6ddc8; padding-top:16px"></div>
    <label>Exclude sellers by name</label>
    <textarea id="ac_excluded_sellers" class="tt-input" 
              style="font-family:'IBM Plex Mono',monospace; min-height:80px; resize:vertical"
              placeholder="Enter seller names to exclude, one per line or comma-separated&#10;Examples:&#10;- John Smith&#10;- Farm Equipment Co."></textarea>
    <div class="hint">
      Listings from sellers whose names match these entries will be hidden from the workable list.
      Matching is case-insensitive and partial (so &quot;Smith&quot; matches &quot;John Smith&quot;).
      This does not delete listings — they remain in the system and can be searched or filtered manually.
    </div>
    <div style="margin-top:10px">
      <button class="tt-btn" onclick="saveExcludedSellers()">Save excluded sellers</button>
    </div>

    <div style="margin-top:22px; border-top:1px solid #e6ddc8; padding-top:16px"></div>
    <label>Change history</label>
    <table><thead><tr><th>When</th><th>Setting</th><th>From</th><th>To</th>
      <th>By</th><th>Reason</th></tr></thead>
      <tbody id="ac_history"></tbody></table>
    <div class="hint" id="ac_history_empty">Nothing has been changed yet.</div>
  </div></div>

  <div class="card"><h2>Cost estimate</h2><div class="body">
    <div class="grid">
      <div><label>Rate (USD per record)</label><input id="cost_per_record" class="tt-input" type="number" step="0.0001" /></div>
      <div><label>Rate confirmed against your plan?</label>
        <select id="cost_rate_confirmed" class="tt-select"><option value="false">No &mdash; unverified</option><option value="true">Yes</option></select></div>
    </div>
    <div id="rate_warning" class="banner warn" style="margin-top:12px">
      This rate is an <strong>unverified default</strong> taken from Bright Data's public
      pay-as-you-go list price (0.0015/record, July 2026). It could not be read from the API —
      the token in use gets HTTP 403 from the billing endpoint. Confirm it against your own
      Bright Data plan before relying on these figures. It replaces a previously hardcoded
      0.0025/record that had no source at all.
    </div>
    <div id="seed_warning" class="banner warn" style="display:none; margin-top:12px"></div>
    <div class="grid" style="margin-top:14px">
      <div class="stat"><div class="k">Requests per scan</div><div class="big" id="e_inputs">&mdash;</div></div>
      <div class="stat"><div class="k">Records per scan (max)</div><div class="big" id="e_records">&mdash;</div></div>
      <div class="stat"><div class="k">Cost per scan</div><div class="big" id="e_scan">&mdash;</div></div>
      <div class="stat"><div class="k">Projected per month</div><div class="big" id="e_month">&mdash;</div></div>
    </div>
    <div class="hint">
      Whether records that error still bill is <strong>unknown</strong> — the snapshot metadata
      reports an error count but exposes no cost field. One measured scan returned 18 records
      alongside 7 errors.
    </div>
  </div></div>

  <div style="display:flex; gap:10px; margin-bottom:22px; flex-wrap:wrap">
    <button class="tt-btn" id="save" onclick="saveConfig()">Save settings</button>
    <button class="tt-btn secondary" id="runnow" onclick="runNow()">Run now</button>
    <button class="tt-btn secondary" onclick="loadConfig()">Reload</button>
  </div>

  <div class="card"><h2>Last run</h2><div class="body">
    <div id="lastrun"><span class="muted">Loading&hellip;</span></div>
  </div></div>
</div>

<script>
let STATES = [], FREQS = [], CATEGORIES = [];

function banner(msg, kind) {
  const b = document.getElementById('banner');
  b.className = 'banner ' + kind;
  b.innerHTML = msg;
  if (!msg) b.style.display = 'none';
}
function csv(v){ return (v||'').split(',').map(s=>s.trim()).filter(Boolean); }
function numOrNull(id){ const v=document.getElementById(id).value.trim(); return v===''?null:Number(v); }

function cityRow(city, state) {
  const d = document.createElement('div');
  d.className = 'row';
  d.innerHTML = '<input class="tt-input c-city" placeholder="City name" value="'+(city||'')+'">' +
                '<select class="tt-select c-state" style="max-width:110px"></select>' +
                '<button class="tt-btn danger small" type="button">Remove</button>';
  const sel = d.querySelector('.c-state');
  // Blank first option, deliberately. A pre-selected state would be an
  // assumption about where this install operates; the client is a
  // national marketplace, not a single-state dealer. An unset state
  // fails validation loudly rather than silently seeding somewhere.
  const blank = document.createElement('option');
  blank.value = ''; blank.textContent = '--';
  sel.appendChild(blank);
  STATES.forEach(s => { const o=document.createElement('option'); o.value=s; o.textContent=s; if(s===state) o.selected=true; sel.appendChild(o); });
  d.querySelector('button').onclick = () => { d.remove(); estimate(); };
  d.querySelectorAll('input,select').forEach(el => el.addEventListener('input', estimate));
  return d;
}
function addCity(city, state) {
  // Inherit the state of the previous row when adding a city, so entering
  // several cities in one state stays quick without hardcoding which
  // state that is.
  if (!state) {
    const rows = document.querySelectorAll('#cities .row .c-state');
    state = rows.length ? rows[rows.length - 1].value : '';
  }
  document.getElementById('cities').appendChild(cityRow(city, state));
  estimate();
  loadAdminConfig();
}
function readCities() {
  return Array.from(document.querySelectorAll('#cities .row')).map(r => ({
    city: r.querySelector('.c-city').value.trim(),
    state: r.querySelector('.c-state').value
  })).filter(c => c.city);
}
function renderCategories(all, enabled) {
  const box = document.getElementById('categories');
  box.innerHTML = '';
  all.forEach(c => {
    const id = 'cat_' + c.key;
    const w = document.createElement('label');
    w.style.cssText = 'display:flex;align-items:center;gap:6px;text-transform:none;letter-spacing:0;font-family:Public Sans,sans-serif;font-size:13px;color:#1c1a16;margin:0';
    w.innerHTML = '<input type="checkbox" id="' + id + '" value="' + c.key + '"' +
                  (enabled.includes(c.key) ? ' checked' : '') + '> ' + c.label;
    w.querySelector('input').addEventListener('input', estimate);
    box.appendChild(w);
  });
}
function readCategories() {
  return Array.from(document.querySelectorAll('#categories input:checked')).map(i => i.value);
}

function formConfig() {
  return {
    equipment_categories: readCategories(),
    require_known_category: document.getElementById('require_known_category').value === 'true',
    search_cities: readCities(),
    allowed_states: csv(document.getElementById('allowed_states').value),
    keywords: csv(document.getElementById('keywords').value),
    excluded_keywords: csv(document.getElementById('excluded_keywords').value),
    price_min: numOrNull('price_min'), price_max: numOrNull('price_max'),
    year_min: numOrNull('year_min'), year_max: numOrNull('year_max'),
    score_threshold: numOrNull('score_threshold'),
    limit_per_input: numOrNull('limit_per_input'),
    run_frequency: document.getElementById('run_frequency').value,
    enabled: document.getElementById('enabled').value === 'true',
    cost_per_record: numOrNull('cost_per_record'),
    cost_rate_confirmed: document.getElementById('cost_rate_confirmed').value === 'true'
  };
}

async function loadConfig() {
  const r = await fetch('/api/config'); const d = await r.json();
  STATES = d.states; FREQS = d.run_frequencies; CATEGORIES = d.categories || [];
  const fs = document.getElementById('run_frequency');
  fs.innerHTML = ''; FREQS.forEach(f => { const o=document.createElement('option'); o.value=f; o.textContent=f; fs.appendChild(o); });

  if (!d.configured) {
    banner('<strong>No search configuration saved yet.</strong> The scan will not run until you save one. ' +
           'Nothing is pre-filled — an invented default would look like real targeting.<br><span class="mono">' + (d.error||'') + '</span>', 'warn');
    document.getElementById('cities').innerHTML = '';
    addCity('', '');
    document.getElementById('cost_per_record').value = d.default_cost_per_record;
    renderCategories(CATEGORIES, CATEGORIES.map(c => c.key));
    estimate();
    return;
  }
  banner('', '');
  const c = d.config;
  document.getElementById('cities').innerHTML = '';
  c.search_cities.forEach(x => addCity(x.city, x.state));
  document.getElementById('allowed_states').value = c.allowed_states.join(', ');
  document.getElementById('keywords').value = c.keywords.join(', ');
  document.getElementById('excluded_keywords').value = (c.excluded_keywords||[]).join(', ');
  ['price_min','price_max','year_min','year_max','score_threshold','limit_per_input','cost_per_record']
    .forEach(k => document.getElementById(k).value = (c[k] === null || c[k] === undefined) ? '' : c[k]);
  document.getElementById('run_frequency').value = c.run_frequency;
  document.getElementById('enabled').value = String(c.enabled);
  document.getElementById('cost_rate_confirmed').value = String(c.cost_rate_confirmed);
  document.getElementById('require_known_category').value = String(c.require_known_category);
  renderCategories(CATEGORIES, c.equipment_categories || []);
  showEstimate(d.estimate);
  syncRateWarning();
}

function syncRateWarning() {
  const confirmed = document.getElementById('cost_rate_confirmed').value === 'true';
  document.getElementById('rate_warning').style.display = confirmed ? 'none' : 'block';
}

function showEstimate(e) {
  if (!e) return;
  const warn = document.getElementById('seed_warning');
  const outside = e.seed_states_outside_market || [];
  if (outside.length) {
    warn.style.display = 'block';
    warn.innerHTML = '<strong>Heads up:</strong> you are seeding from ' +
      outside.join(', ') + ', but ' + outside.join(', ') +
      (outside.length > 1 ? ' are' : ' is') + ' not in your in-market states. ' +
      'Listings found there will be fetched (and billed) and then discarded. ' +
      'Add them to the in-market list, or remove those seed cities.';
  } else {
    warn.style.display = 'none';
  }
  document.getElementById('e_inputs').textContent = e.input_records;
  document.getElementById('e_records').textContent = e.records_per_scan;
  document.getElementById('e_scan').textContent = '$' + e.cost_per_scan.toFixed(2);
  document.getElementById('e_month').textContent = '$' + e.cost_per_month.toFixed(2);
}

let estTimer = null;
function acEsc(s){
  return String(s === null || s === undefined ? '' : s)
    .replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;')
    .replace(/"/g,'&quot;');
}
function acBanner(msg, kind){
  var el = document.getElementById('admin_banner');
  el.className = 'banner ' + kind;
  el.textContent = msg;
}
function loadAdminConfig(){
  fetch('/api/admin-config').then(function(r){
    if(r.status === 403) return null;   // not an admin; the card stays empty
    return r.json();
  }).then(function(d){
    if(!d) return;
    var s = d.settings;
    document.getElementById('ac_threshold').value = s.score_threshold.value;
    document.getElementById('ac_threshold_source').textContent =
      s.score_threshold.stored ? 'set by an admin' : 'default — nobody has changed it';
    document.getElementById('ac_threshold_warning').textContent = d.threshold_warning;
    document.getElementById('ac_rate').value = s.buyers_premium_rate.value;
    document.getElementById('ac_cap').value =
      s.buyers_premium_cap.value === null ? '' : s.buyers_premium_cap.value;
    document.getElementById('ac_premium_desc').textContent = d.premium_description;
    
    // Load excluded sellers list
    if(s.excluded_seller_names && Array.isArray(s.excluded_seller_names.value)){
      document.getElementById('ac_excluded_sellers').value = s.excluded_seller_names.value.join(String.fromCharCode(10));
    }

    var rows = d.history || [];
    document.getElementById('ac_history_empty').style.display = rows.length ? 'none' : '';
    document.getElementById('ac_history').innerHTML = rows.map(function(h){
      return '<tr><td class="mono muted">' + acEsc((h.at||'').slice(0,16)) + '</td>' +
        '<td class="mono">' + acEsc(h.field) + '</td>' +
        '<td class="mono">' + acEsc(h.old_value) + '</td>' +
        '<td class="mono">' + acEsc(h.new_value) + '</td>' +
        '<td>' + acEsc(h.display_name || h.username) + '</td>' +
        '<td>' + acEsc(h.reason || '') + '</td></tr>';
    }).join('');
  }).catch(function(){ /* admin-only card; silence is correct here */ });
}
function saveSetting(field, value, reason){
  return fetch('/api/admin-config', {method:'POST',
      headers:{'Content-Type':'application/json'},
      body: JSON.stringify({field: field, value: value, reason: reason})})
    .then(function(r){ return r.json().then(function(d){ return {status:r.status, d:d}; }); })
    .then(function(o){
      if(o.status >= 400){ acBanner(o.d.error || 'Refused.', 'err'); return false; }
      acBanner('Saved. Recorded against your name.', 'ok');
      loadAdminConfig();
      return true;
    });
}
function saveThreshold(){
  var raw = document.getElementById('ac_threshold').value;
  var reason = document.getElementById('ac_threshold_reason').value;
  saveSetting('score_threshold', raw === '' ? null : Number(raw), reason)
    .then(function(ok){ if(ok) document.getElementById('ac_threshold_reason').value = ''; });
}
function savePremium(){
  var rate = document.getElementById('ac_rate').value;
  saveSetting('buyers_premium_rate', rate === '' ? null : Number(rate), '')
    .then(function(ok){
      if(!ok) return;
      var cap = document.getElementById('ac_cap').value;
      saveSetting('buyers_premium_cap', cap === '' ? null : Number(cap), '');
    });
}
function saveExcludedSellers(){
  var text = document.getElementById('ac_excluded_sellers').value;
  // Parse sellers from textarea - split by newlines and commas, trim whitespace
  var lines = text.split(String.fromCharCode(10)); // newline
  var sellers = [];
  for(var i=0; i<lines.length; i++){
    var items = lines[i].split(',');
    for(var j=0; j<items.length; j++){
      var trimmed = items[j].trim();
      if(trimmed.length > 0) sellers.push(trimmed);
    }
  }
  saveSetting('excluded_seller_names', sellers, 'Excluded sellers updated');
}
function estimate() {
  clearTimeout(estTimer);
  estTimer = setTimeout(async () => {
    syncRateWarning();
    const r = await fetch('/api/config/estimate', {
      method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify(formConfig())
    });
    const d = await r.json();
    if (d.ok) { showEstimate(d.estimate); }
    else {
      ['e_inputs','e_records','e_scan','e_month'].forEach(i => document.getElementById(i).textContent = '—');
    }
  }, 250);
}

async function saveConfig() {
  const btn = document.getElementById('save'); btn.disabled = true;
  try {
    const r = await fetch('/api/config', {
      method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify(formConfig())
    });
    const d = await r.json();
    if (!d.ok) { banner('<strong>Not saved.</strong> ' + d.error, 'err'); return; }
    banner('Settings saved.', 'ok');
    showEstimate(d.estimate);
  } finally { btn.disabled = false; }
}

async function runNow() {
  const btn = document.getElementById('runnow'); btn.disabled = true;
  try {
    const r = await fetch('/data/refresh', {method:'POST'});
    const d = await r.json();
    banner('Run now: ' + (d.message || d.status), r.ok && d.status === 'started' ? 'ok' : 'warn');
    setTimeout(loadRuns, 1500);
  } finally { btn.disabled = false; }
}

async function loadRuns() {
  const r = await fetch('/api/runs'); const d = await r.json();
  const el = document.getElementById('lastrun');
  const lr = d.last_run;
  if (!lr) { el.innerHTML = '<span class="muted">No runs recorded yet.</span>'; return; }
  let html = '<div class="mono" style="font-size:12px;margin-bottom:10px">' + lr.timestamp + '</div>';
  if (lr.error) {
    html += '<div class="banner err" style="display:block">Run failed: <span class="mono">' + lr.error + '</span></div>';
  }
  html += '<div class="grid">' +
    stat('Fetched (billed)', lr.fetched) +
    stat('In-market (usable)', lr.in_market) +
    stat('Out-of-state', lr.out_of_state) +
    stat('Unreadable location', lr.unparseable_location) + '</div>';
  if (d.last_run_cost) {
    const c = d.last_run_cost;
    html += '<div class="grid" style="margin-top:12px">' +
      stat('Spend', '$' + c.spend.toFixed(2)) +
      stat('Cost per usable listing', c.cost_per_usable_listing === null ? 'n/a' : '$' + c.cost_per_usable_listing.toFixed(3)) + '</div>';
  }
  const rs = lr.rejected_states || {};
  const keys = Object.keys(rs);
  if (keys.length) {
    html += '<div class="hint" style="margin-top:12px">Rejected by state: ' +
      keys.map(k => '<span class="mono">' + k + ':' + rs[k] + '</span>').join(', ') + '</div>';
  }
  if (d.recent && d.recent.length > 1) {
    html += '<table style="margin-top:16px"><tr><th>When</th><th>Fetched</th><th>In-market</th><th>Out-of-state</th><th>Unreadable</th></tr>';
    d.recent.forEach(x => {
      html += '<tr><td class="mono" style="font-size:11px">' + x.timestamp + '</td><td>' + x.fetched +
              '</td><td>' + x.in_market + '</td><td>' + x.out_of_state + '</td><td>' + x.unparseable_location + '</td></tr>';
    });
    html += '</table>';
  }
  el.innerHTML = html;
}
function stat(k, v) { return '<div class="stat"><div class="k">' + k + '</div><div class="big">' + v + '</div></div>'; }

document.querySelectorAll('.tt-input, .tt-select').forEach(el => el.addEventListener('input', estimate));
loadConfig();
loadRuns();
setInterval(loadRuns, 10000);
</script>
</body>
</html>
"""
