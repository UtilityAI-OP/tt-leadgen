"""Login and user-management page markup.

Neither page ever renders a password, a password hash, or a session
token. The login form posts and redirects; nothing echoes the submitted
value back into the HTML, so a failed login cannot leave a password in a
browser's back-forward cache or in a screenshot.
"""

_STYLE = """
* { margin:0; padding:0; box-sizing:border-box; }
body { font-family:'Public Sans',system-ui,sans-serif; background:#ede7da; color:#1c1a16; }
.header-plate { background:#211f1b; border-bottom:4px solid #2f5d34; padding:20px 28px; }
.header-inner { max-width:1000px; margin:0 auto; display:flex; justify-content:space-between; align-items:center; gap:14px; flex-wrap:wrap; }
.title { font-family:'Bebas Neue',sans-serif; font-size:26px; color:#f5f2e8; letter-spacing:.04em; }
.sub { font-family:'IBM Plex Mono',monospace; font-size:11px; color:#9a937f; text-transform:uppercase; letter-spacing:.08em; }
.container { max-width:1000px; margin:0 auto; padding:24px 28px 60px; }
.card { background:#fbf9f1; border:1px solid #c9c0a6; border-radius:4px; margin-bottom:18px; }
.card h2 { font-family:'Bebas Neue',sans-serif; font-size:18px; letter-spacing:.05em; padding:12px 18px; border-bottom:1px solid #ded5bd; background:#f3eee0; }
.card .body { padding:16px 18px; }
label { display:block; font-family:'IBM Plex Mono',monospace; font-size:11px; text-transform:uppercase; letter-spacing:.06em; color:#5d5647; margin-bottom:5px; }
.hint { font-size:12px; color:#6b6455; margin-top:5px; line-height:1.5; }
.tt-input, .tt-select { font-family:'Public Sans',sans-serif; border:1px solid #c9c0a6; background:#fff; border-radius:3px; padding:9px 11px; font-size:14px; color:#1c1a16; width:100%; }
.tt-input:focus, .tt-select:focus { outline:none; border-color:#2f5d34; }
.tt-btn { font-family:'IBM Plex Mono',monospace; font-size:12px; font-weight:600; letter-spacing:.03em; text-transform:uppercase; border-radius:3px; cursor:pointer; padding:10px 18px; border:1px solid #2f5d34; background:#2f5d34; color:#f5f2e8; text-decoration:none; display:inline-block; }
.tt-btn.secondary { background:transparent; color:#2f5d34; }
.tt-btn.danger { border-color:#8c3a2b; background:transparent; color:#8c3a2b; }
.tt-btn.small { padding:5px 10px; font-size:11px; }
.banner { padding:11px 14px; border-radius:3px; font-size:13px; margin-bottom:16px; line-height:1.5; }
.banner.err { background:#f7e2dd; border:1px solid #d8a99e; color:#7d2f20; }
.banner.ok { background:#e2eddf; border:1px solid #a8c4a2; color:#28502c; }
.banner.warn { background:#f7f0d8; border:1px solid #d9c98a; color:#6b5a1e; }
table { width:100%; border-collapse:collapse; font-size:13px; }
th, td { text-align:left; padding:8px 9px; border-bottom:1px solid #e6ddc8; vertical-align:middle; }
th { font-family:'IBM Plex Mono',monospace; font-size:10px; text-transform:uppercase; letter-spacing:.06em; color:#5d5647; }
.mono { font-family:'IBM Plex Mono',monospace; }
.muted { color:#6b6455; }
.pill { font-family:'IBM Plex Mono',monospace; font-size:10px; text-transform:uppercase; letter-spacing:.06em; padding:3px 8px; border-radius:2px; }
.pill.admin { background:#e6ddc8; color:#5d5647; }
.pill.on { background:#dfeadc; color:#28502c; border:1px solid #a8c4a2; }
.pill.off { background:#f0ece0; color:#8a8271; }
a { color:#2f5d34; }
.grid { display:grid; grid-template-columns:repeat(auto-fit,minmax(190px,1fr)); gap:14px; }
"""

LOGIN_HTML = """
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>Tractor Tuesday · Sign in</title>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Bebas+Neue&family=Public+Sans:wght@400;500;600;700&family=IBM+Plex+Mono:wght@400;500;600;700&display=swap" />
<style>
__STYLE__
.wrap { max-width:380px; margin:9vh auto 0; padding:0 20px; }
.brand { text-align:center; margin-bottom:22px; }
.brand .title { color:#211f1b; font-size:30px; }
.brand .sub { color:#6b6455; }
</style>
</head>
<body>
<div class="wrap">
  <div class="brand">
    <div class="title">Tractor Tuesday</div>
    <div class="sub">Marketplace Scanner</div>
  </div>
  <div class="card"><h2>Sign in</h2><div class="body">
    __BANNER__
    <form method="post" action="/login">
      <input type="hidden" name="next" value="__NEXT__" />
      <label for="username">Username</label>
      <input class="tt-input" id="username" name="username" autocomplete="username"
             autofocus required />
      <div style="margin-top:14px"></div>
      <label for="password">Password</label>
      <input class="tt-input" id="password" name="password" type="password"
             autocomplete="current-password" required />
      <div style="margin-top:18px"></div>
      <button class="tt-btn" type="submit" style="width:100%">Sign in</button>
    </form>
    <div class="hint" style="margin-top:14px">
      Accounts are created by an administrator. There is no public sign-up and no
      self-service password reset &mdash; ask an admin.
    </div>
  </div></div>
</div>
</body>
</html>
""".replace("__STYLE__", _STYLE)


USERS_HTML = """
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>Tractor Tuesday · Users</title>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Bebas+Neue&family=Public+Sans:wght@400;500;600;700&family=IBM+Plex+Mono:wght@400;500;600;700&display=swap" />
<style>
__STYLE__
__IDENTITY_CSS__
.pill.manager { background:#dbe6ee; color:#2f4a5d; }
.pill.rep { background:#e4e9df; color:#46523d; }
.pill.pending { background:#f7f0d8; color:#6b5a1e; border:1px solid #d9c98a; }
.pill.denied { background:#f7e2dd; color:#7d2f20; border:1px solid #d8a99e; }
.token-box { font-family:'IBM Plex Mono',monospace; font-size:12px; word-break:break-all;
  background:#211f1b; color:#dfeadc; padding:12px 14px; border-radius:3px; margin-top:8px; }
</style>
</head>
<body>
<div class="header-plate"><div class="header-inner">
  <div><div class="title">Users</div><div class="sub">Accounts &amp; attribution</div></div>
  <div style="display:flex;align-items:center;gap:14px;flex-wrap:wrap">
    __IDENTITY__
    <a class="tt-btn secondary" href="/setup">Setup</a>
    <a class="tt-btn secondary" href="/settings">Search settings</a>
    <a class="tt-btn secondary" href="/">&larr; Dashboard</a>
  </div>
</div></div>

<div class="container">
  <div id="banner"></div>

  <div class="card"><h2>Account requests</h2><div class="body">
    <div id="requests_empty" class="hint" style="margin-top:0">Loading&hellip;</div>
    <table id="requests_table" style="display:none"><thead><tr>
      <th>Requested</th><th>Name</th><th>Email</th><th>Reason</th>
      <th>State</th><th>Approve as</th>
    </tr></thead><tbody id="request_rows"></tbody></table>
    <div id="token_panel"></div>
    <div class="hint" style="margin-top:12px">
      <strong>A pending request grants nothing</strong> &mdash; no session, no data, not
      even a partial view. Approving assigns the role; the requester never chooses it.
      <br><br>
      Approval produces a <strong>single-use setup link, shown once</strong>. Pass it to
      the person yourself. You will never know their password, and that is deliberate:
      every action is recorded against their name, so the credential has to be theirs
      alone. A lost link can be reissued, which invalidates the old one.
    </div>
  </div></div>

  <div class="card"><h2>Accounts</h2><div class="body">
    <table><thead><tr>
      <th>User</th><th>Role</th><th>Status</th><th>Telegram id</th>
      <th>Last login</th><th></th>
    </tr></thead><tbody id="rows"></tbody></table>
    <div class="hint" style="margin-top:12px">
      <strong>Removing a user deactivates the account; it is never deleted.</strong>
      Every contact record references a user id, and deleting the account would turn
      a year-old attribution trail into unresolvable identifiers. A deactivated user
      cannot sign in, and any session they hold is revoked immediately.
      <br><br>
      The last active admin cannot be deactivated or demoted &mdash; that would lock
      everyone out of this page.
    </div>
  </div></div>

  <div class="card"><h2>Add a user</h2><div class="body">
    <div class="grid">
      <div><label>Username</label><input id="new_username" class="tt-input" placeholder="dana" /></div>
      <div><label>Display name</label><input id="new_display" class="tt-input" placeholder="Dana H" /></div>
      <div><label>Password</label><input id="new_password" class="tt-input" type="password" /></div>
      <div><label>Role</label>
        <select id="new_role" class="tt-select">
          <option value="rep">Rep</option>
          <option value="manager">Manager</option>
          <option value="admin">Admin</option>
        </select></div>
    </div>
    <div class="hint">Minimum 12 characters. The password is hashed with scrypt on
      arrival and is never stored, logged or displayed &mdash; if it is forgotten, an
      admin sets a new one.</div>
    <div style="margin-top:14px">
      <button class="tt-btn" onclick="addUser()">Add user</button>
    </div>
  </div></div>

  <div class="card"><h2>Telegram linking</h2><div class="body">
    <div class="hint" style="margin-top:0">
      A Telegram button press identifies the presser via
      <span class="mono">callback_query.from.id</span>. Linking that numeric id to an
      account is what lets a press be attributed to a person; without it the press is
      <strong>refused and nothing is recorded</strong>, because an anonymous state
      change looks like accountability without providing any.
      <br><br>
      <strong>To find someone's id:</strong> have them send the bot any message, then
      open <span class="mono">https://api.telegram.org/bot&lt;TOKEN&gt;/getUpdates</span>
      and read <span class="mono">message.from.id</span>. One Telegram id maps to one
      account.
      <br><br>
      <strong>No inline button is sent yet</strong> &mdash; receiving presses needs
      either a public HTTPS webhook or a long-polling process, which is a deployment
      decision. Until then, mark leads in the dashboard, where the actor is the
      signed-in user.
    </div>
  </div></div>
</div>

<script>
function esc(s){return String(s==null?'':s).replace(/&/g,'&amp;').replace(/</g,'&lt;')
  .replace(/>/g,'&gt;').replace(/"/g,'&quot;');}
function banner(msg, kind){
  document.getElementById('banner').innerHTML =
    '<div class="banner '+kind+'">'+esc(msg)+'</div>';
}
function load(){
  fetch('/api/users').then(r=>r.json()).then(d=>{
    if(d.error){banner(d.error,'err');return;}
    document.getElementById('rows').innerHTML = d.users.map(u =>
      '<tr>'+
      '<td><strong>'+esc(u.display_name)+'</strong><br>'+
        '<span class="mono muted">'+esc(u.username)+'</span></td>'+
      '<td><span class="pill '+esc(u.role)+'">'+esc(u.role)+'</span></td>'+
      '<td>'+(u.active?'<span class="pill on">Active</span>':'<span class="pill off">Deactivated</span>')+'</td>'+
      '<td><input class="tt-input mono" style="width:150px" value="'+
        esc(u.telegram_user_id==null?'':u.telegram_user_id)+
        '" onchange="setTelegram(\\''+u.id+'\\', this.value)" placeholder="not linked" /></td>'+
      '<td class="mono muted">'+esc(u.last_login_at||'never')+'</td>'+
      '<td style="white-space:nowrap">'+
        '<button class="tt-btn secondary small" onclick="setRole(\\''+u.id+'\\',\\''+
          (u.role==='admin'?'user':'admin')+'\\')">'+
          (u.role==='admin'?'Demote':'Make admin')+'</button> '+
        '<button class="tt-btn '+(u.active?'danger':'secondary')+' small" onclick="setActive(\\''+
          u.id+'\\','+(u.active?'false':'true')+')">'+
          (u.active?'Deactivate':'Reactivate')+'</button>'+
      '</td></tr>').join('');
  });
}
function post(url, body, okMsg){
  return fetch(url, {method:'POST', headers:{'Content-Type':'application/json'},
                     body: JSON.stringify(body)})
    .then(r=>r.json().then(d=>({status:r.status,d})))
    .then(({status,d})=>{
      if(status>=400 || d.error){ banner(d.error||d.detail||'Request failed','err'); }
      else { banner(okMsg,'ok'); }
      load();
    });
}
function loadRequests(){
  fetch('/api/requests').then(r=>r.json()).then(d=>{
    var rows = (d.requests||[]).filter(function(r){return r.state!=='redeemed';});
    if(!rows.length){
      document.getElementById('requests_empty').textContent = 'No requests waiting.';
      document.getElementById('requests_empty').style.display='';
      document.getElementById('requests_table').style.display='none';
      return;
    }
    document.getElementById('requests_empty').style.display='none';
    document.getElementById('requests_table').style.display='';
    document.getElementById('request_rows').innerHTML = rows.map(function(r){
      var actions;
      if(r.state==='pending'){
        actions = '<select id="role_'+r.id+'" class="tt-select" style="width:auto;'+
          'display:inline-block;padding:4px 8px;font-size:11px">'+
          '<option value="rep">rep</option><option value="manager">manager</option>'+
          '<option value="admin">admin</option></select> '+
          '<button class="tt-btn small" onclick="approve(\\''+r.id+'\\')">Approve</button> '+
          '<button class="tt-btn danger small" onclick="deny(\\''+r.id+'\\')">Deny</button>';
      } else if(r.state==='approved'){
        actions = '<span class="muted">approved as '+esc(r.assigned_role)+'</span> '+
          '<button class="tt-btn secondary small" onclick="reissue(\\''+r.id+'\\')">Reissue link</button>';
      } else {
        actions = '<span class="muted">by '+esc(r.decided_by_username||'')+'</span>';
      }
      var pillClass = r.state==='pending' ? 'pending' : (r.state==='denied' ? 'denied' : 'on');
      return '<tr>'+
        '<td class="mono muted">'+esc((r.submitted_at||'').slice(0,16))+'</td>'+
        '<td>'+esc(r.name)+'</td>'+
        '<td class="mono">'+esc(r.email)+'</td>'+
        '<td style="max-width:260px">'+esc(r.reason)+'</td>'+
        '<td><span class="pill '+pillClass+'">'+esc(r.state)+'</span></td>'+
        '<td style="white-space:nowrap">'+actions+'</td></tr>';
    }).join('');
  }).catch(function(e){ banner('Could not load requests: '+e, 'err'); });
}
function showToken(d){
  document.getElementById('token_panel').innerHTML =
    '<div class="banner warn" style="margin-top:14px">'+
    '<strong>Setup link &mdash; shown once. Copy it now.</strong><br>'+
    'Send it to the person yourself. It expires '+esc(d.expires_at||'')+
    ' and can only be used once.'+
    '<div class="token-box">'+esc(location.origin)+'/setup-password?token='+esc(d.setup_token)+'</div>'+
    '</div>';
}
function approve(id){
  var role = document.getElementById('role_'+id).value;
  fetch('/api/requests/'+id+'/approve', {method:'POST',
        headers:{'Content-Type':'application/json'}, body: JSON.stringify({role:role})})
    .then(r=>r.json().then(d=>({status:r.status,d})))
    .then(function(o){
      if(o.status>=400){ banner(o.d.error||'Approval failed','err'); }
      else { banner('Approved.','ok'); showToken(o.d); }
      loadRequests(); load();
    });
}
function deny(id){
  var reason = prompt('Reason for denial (optional, recorded):') || '';
  post('/api/requests/'+id+'/deny', {reason:reason}, 'Denied and recorded.')
    .then(loadRequests);
}
function reissue(id){
  fetch('/api/requests/'+id+'/reissue', {method:'POST'})
    .then(r=>r.json().then(d=>({status:r.status,d})))
    .then(function(o){
      if(o.status>=400){ banner(o.d.error||'Reissue failed','err'); }
      else { banner('New link issued. The old one no longer works.','ok'); showToken(o.d); }
      loadRequests();
    });
}
function addUser(){
  post('/api/users', {
    username: document.getElementById('new_username').value,
    display_name: document.getElementById('new_display').value,
    password: document.getElementById('new_password').value,
    role: document.getElementById('new_role').value,
  }, 'User added.').then(()=>{ document.getElementById('new_password').value=''; });
}
function setActive(id, active){ post('/api/users/'+id+'/active', {active}, 'Updated.'); }
function setRole(id, role){ post('/api/users/'+id+'/role', {role}, 'Role updated.'); }
function setTelegram(id, value){
  post('/api/users/'+id+'/telegram', {telegram_user_id: value===''?null:value},
       'Telegram link updated.');
}
load();
loadRequests();
</script>
</body>
</html>
""".replace("__STYLE__", _STYLE)


def login_page(error: str = None, next_path: str = "/") -> str:
    """Render the login form.

    `error` is one of a fixed set of our own strings — never anything the
    user submitted — so there is nothing to inject. The submitted
    username is deliberately NOT echoed back: convenient, but it puts
    user-controlled text into the page and into the browser's cache for
    no real benefit on a form with two fields.
    """
    banner = (f'<div class="banner err">{error}</div>') if error else ""
    safe_next = next_path if next_path.startswith("/") and "//" not in next_path else "/"
    return (LOGIN_HTML
            .replace("__BANNER__", banner)
            .replace("__NEXT__", safe_next))


# =====================================================================
# HEADER IDENTITY
#
# "It should be impossible to be unsure who you are logged in as — that
# ambiguity is how one person's actions get attributed to another."
#
# Rendered server-side into every page rather than fetched by JS, so it
# is present in the first paint and cannot be missing because a request
# failed. A page that renders while the identity strip is still loading
# is a page where someone can act before knowing who they are.
# =====================================================================

IDENTITY_CSS = """
.tt-identity { display:flex; align-items:center; gap:10px; flex-wrap:wrap;
  font-family:'IBM Plex Mono',monospace; font-size:11px; }
.tt-identity .who { color:#f5f2e8; font-size:12px; font-weight:600;
  letter-spacing:.02em; }
.tt-identity .role { text-transform:uppercase; letter-spacing:.07em;
  padding:3px 8px; border-radius:2px; background:#3c5a3f; color:#dfeadc;
  border:1px solid #4d7051; }
.tt-identity .role.admin { background:#6b4a1e; color:#f4e3c4; border-color:#8a6428; }
.tt-identity .role.manager { background:#2f4a5d; color:#d6e6f2; border-color:#3f6480; }
.tt-identity a.signout { color:#9a937f; text-decoration:none;
  border:1px solid #4a463c; padding:5px 10px; border-radius:3px; }
.tt-identity a.signout:hover { color:#f5f2e8; border-color:#9a937f; }
"""


def identity_strip(user) -> str:
    """The 'who am I' block for a page header.

    Always shows name AND role. Showing only the name would leave someone
    unsure whether they can change settings; showing only the role would
    not tell them whose actions they are about to record.
    """
    if user is None:
        return ""
    role = _esc(user.role)
    return (
        '<div class="tt-identity">'
        f'<span class="who">{_esc(user.display_name)}</span>'
        f'<span class="role {role}">{role}</span>'
        '<a class="signout" href="/logout">Sign out</a>'
        '</div>'
    )


def _esc(value) -> str:
    return (str("" if value is None else value)
            .replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


REQUEST_ACCOUNT_HTML = """
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>Tractor Tuesday · Request an account</title>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Bebas+Neue&family=Public+Sans:wght@400;500;600;700&family=IBM+Plex+Mono:wght@400;500;600;700&display=swap" />
<style>
__STYLE__
.wrap { max-width:460px; margin:7vh auto 0; padding:0 20px 60px; }
.brand { text-align:center; margin-bottom:22px; }
.brand .title { color:#211f1b; font-size:30px; }
.brand .sub { color:#6b6455; }
textarea.tt-input { min-height:90px; resize:vertical; font-family:'Public Sans',sans-serif; }
</style>
</head>
<body>
<div class="wrap">
  <div class="brand">
    <div class="title">Tractor Tuesday</div>
    <div class="sub">Request an account</div>
  </div>
  <div class="card"><h2>Request access</h2><div class="body">
    __BANNER__
    <form method="post" action="/request-account">
      <label for="name">Your name</label>
      <input class="tt-input" id="name" name="name" maxlength="100" autofocus required />
      <div style="margin-top:14px"></div>
      <label for="email">Work email</label>
      <input class="tt-input" id="email" name="email" type="email" maxlength="254" required />
      <div style="margin-top:14px"></div>
      <label for="reason">Why do you need access?</label>
      <textarea class="tt-input" id="reason" name="reason" maxlength="500" required></textarea>
      <div class="hint">An administrator reads this and decides. Be specific &mdash;
        &ldquo;I am the new sales rep starting Monday&rdquo; is enough.</div>
      <div style="margin-top:18px"></div>
      <button class="tt-btn" type="submit" style="width:100%">Send request</button>
    </form>
    <div class="hint" style="margin-top:16px">
      A request gives you <strong>no access</strong> until an administrator approves it.
      They choose your role &mdash; you cannot pick it. If approved, they will send you a
      one-time setup link so you can choose your own password.
      <br><br>
      <a href="/login">&larr; Back to sign in</a>
    </div>
  </div></div>
</div>
</body>
</html>
""".replace("__STYLE__", _STYLE)


SET_PASSWORD_HTML = """
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>Tractor Tuesday · Set your password</title>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Bebas+Neue&family=Public+Sans:wght@400;500;600;700&family=IBM+Plex+Mono:wght@400;500;600;700&display=swap" />
<style>
__STYLE__
.wrap { max-width:420px; margin:8vh auto 0; padding:0 20px 60px; }
.brand { text-align:center; margin-bottom:22px; }
.brand .title { color:#211f1b; font-size:30px; }
.brand .sub { color:#6b6455; }
</style>
</head>
<body>
<div class="wrap">
  <div class="brand">
    <div class="title">Tractor Tuesday</div>
    <div class="sub">Set your password</div>
  </div>
  <div class="card"><h2>__HEADING__</h2><div class="body">
    __BANNER__
    __FORM__
  </div></div>
</div>
</body>
</html>
""".replace("__STYLE__", _STYLE)


SET_PASSWORD_FORM = """
    <div class="hint" style="margin-top:0;margin-bottom:14px">
      Approved for <strong>__NAME__</strong> as <strong>__ROLE__</strong>.
      Choose a username and a password. <strong>Nobody else will know it</strong> &mdash;
      not even the administrator who approved you. That is deliberate: every action you
      take is recorded against your name, so the credential has to be yours alone.
    </div>
    <form method="post" action="/setup-password">
      <input type="hidden" name="token" value="__TOKEN__" />
      <label for="username">Username</label>
      <input class="tt-input" id="username" name="username" autocomplete="username"
             maxlength="31" autofocus required />
      <div class="hint">Lowercase letters, digits, dot, underscore or hyphen.</div>
      <div style="margin-top:14px"></div>
      <label for="password">Password</label>
      <input class="tt-input" id="password" name="password" type="password"
             autocomplete="new-password" minlength="12" required />
      <div class="hint">At least 12 characters.</div>
      <div style="margin-top:14px"></div>
      <label for="confirm">Confirm password</label>
      <input class="tt-input" id="confirm" name="confirm" type="password"
             autocomplete="new-password" minlength="12" required />
      <div style="margin-top:18px"></div>
      <button class="tt-btn" type="submit" style="width:100%">Create my account</button>
    </form>
"""


def request_account_page(error: str = None, sent: bool = False) -> str:
    if sent:
        banner = ('<div class="banner ok">Request sent. An administrator will '
                  'review it. You will not be able to sign in until they '
                  'approve it and send you a setup link.</div>')
    elif error:
        banner = f'<div class="banner err">{_esc(error)}</div>'
    else:
        banner = ""
    return REQUEST_ACCOUNT_HTML.replace("__BANNER__", banner)


def set_password_page(token: str = "", name: str = "", role: str = "",
                      error: str = None, done: bool = False) -> str:
    """Render the set-password form, or an error, or the success state.

    The token is echoed into a hidden field so the POST carries it. That
    is the only place it appears, it is never logged, and the page is
    served with no-store (see the route) so it does not sit in a shared
    browser cache.
    """
    if done:
        return (SET_PASSWORD_HTML
                .replace("__HEADING__", "Account created")
                .replace("__BANNER__",
                         '<div class="banner ok">Your account is ready. '
                         '<a href="/login">Sign in</a>.</div>')
                .replace("__FORM__", ""))
    if error:
        return (SET_PASSWORD_HTML
                .replace("__HEADING__", "Setup link problem")
                .replace("__BANNER__", f'<div class="banner err">{_esc(error)}</div>')
                .replace("__FORM__",
                         '<div class="hint"><a href="/login">Back to sign in</a></div>'))
    form = (SET_PASSWORD_FORM
            .replace("__TOKEN__", _esc(token))
            .replace("__NAME__", _esc(name))
            .replace("__ROLE__", _esc(role)))
    return (SET_PASSWORD_HTML
            .replace("__HEADING__", "Choose your credentials")
            .replace("__BANNER__", "")
            .replace("__FORM__", form))
