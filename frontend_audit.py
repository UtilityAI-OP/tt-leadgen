"""
Static audit of the dashboard's HTML and JavaScript.

WHY THIS EXISTS
---------------
The dashboard is the only part of this system the client's non-technical
staff ever touch, and until now **no automated check rendered a single
page**. Routes and JSON APIs were tested; the HTML and the inline
JavaScript were not. A missing brace in a `<script>` block, a `fetch()`
to a route that was renamed, or a `getElementById` for an element that
no longer exists would all have shipped green.

This is not a substitute for opening a browser. It cannot see layout, it
cannot click, and it cannot run the JS. What it can do is catch the
entire class of failures that are mechanically detectable from the
source — which is most of what actually breaks when a template and its
script drift apart.

WHAT IT CHECKS
    1. Every <script> block parses as JavaScript.
    2. Every HTML tag is balanced and properly nested.
    3. No element id is defined twice on a page.
    4. Every id the JS references by getElementById exists in the HTML.
    5. Every fetch() URL corresponds to a registered route.
    6. Every <form action> corresponds to a registered route.
    7. Every internal href corresponds to a registered route.

Run it standalone:

    python frontend_audit.py

Exits non-zero on any finding, so it works in CI as well as in pytest.
See tests/test_frontend.py.
"""
import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from html.parser import HTMLParser
from typing import Dict, List, Optional, Tuple

# Tags that never have a closing tag. An HTML balance check that does not
# know these reports a false error on every page with an <input>.
VOID_TAGS = frozenset({
    "area", "base", "br", "col", "embed", "hr", "img", "input", "link",
    "meta", "param", "source", "track", "wbr",
})

# Routes a page may reference that are not FastAPI routes.
EXTERNAL_PREFIXES = ("http://", "https://", "//", "mailto:", "tel:", "#",
                     "data:", "javascript:")


class Finding:
    def __init__(self, page: str, kind: str, detail: str):
        self.page = page
        self.kind = kind
        self.detail = detail

    def __str__(self) -> str:
        return f"[{self.kind}] {self.page}: {self.detail}"

    def to_dict(self) -> Dict:
        return {"page": self.page, "kind": self.kind, "detail": self.detail}


# --- collecting the pages ---------------------------------------------

def collect_pages() -> Dict[str, str]:
    """Every HTML page this app can serve, by name.

    Imports the real modules rather than reading files, so a page built
    by a function (the dashboard's is) is audited as it is actually
    served — including any interpolation.
    """
    from auth_pages import (USERS_HTML, login_page, request_account_page,
                            set_password_page)
    from settings_page import SETTINGS_HTML
    from setup_page import SETUP_HTML
    from users import User

    import dashboard

    admin = User(username="auditadmin", display_name="Audit Admin", role="admin")
    rep = User(username="auditrep", display_name="Audit Rep", role="rep")

    pages = {
        "settings (/settings)": dashboard._page(SETTINGS_HTML, admin),
        "setup (/setup)": dashboard._page(SETUP_HTML, admin),
        "users (/users)": dashboard._page(USERS_HTML, admin),
        "login (/login)": login_page(),
        # The error variant renders a different branch of the template.
        "login with error (/login?error=bad)": login_page("Incorrect username or password."),
        "request account (/request-account)": request_account_page(),
        "request account sent": request_account_page(sent=True),
        "request account error": request_account_page(error="That address is already known."),
        "set password (/setup-password)": set_password_page(
            token="AUDIT-TOKEN", name="Audit Person", role="rep"),
        "set password error": set_password_page(error="This setup link has expired."),
        "set password done": set_password_page(done=True),
    }

    # The dashboard's HTML is built inside an async handler. Rendered at
    # BOTH roles: the admin nav is a conditional branch, and a page whose
    # nav is only ever audited in one state is a page half audited.
    for label, user in (("dashboard (/) as admin", admin),
                        ("dashboard (/) as rep", rep)):
        response = asyncio.run(dashboard.dashboard(user=user))
        pages[label] = response.body.decode("utf-8")
    return pages


def registered_routes() -> Dict[str, set]:
    """Every path the FastAPI app serves, mapped to its methods."""
    import dashboard

    routes: Dict[str, set] = {}
    for route in dashboard.app.routes:
        path = getattr(route, "path", None)
        if not path:
            continue
        routes.setdefault(path, set()).update(getattr(route, "methods", None) or set())
    return routes


def route_matches(url: str, routes: Dict[str, set]) -> bool:
    """True if `url` corresponds to a registered route.

    Handles path parameters: `/api/users/abc123/role` matches the
    registered `/api/users/{user_id}/role`.
    """
    path = url.split("?")[0].split("#")[0]
    if path in routes:
        return True
    target = [p for p in path.strip("/").split("/") if p != ""]
    for registered in routes:
        parts = [p for p in registered.strip("/").split("/") if p != ""]
        if len(parts) != len(target):
            continue
        if all(p.startswith("{") or p == t for p, t in zip(parts, target)):
            return True
    return False


# --- 1. JavaScript syntax ---------------------------------------------

SCRIPT_RE = re.compile(r"<script\b[^>]*>(.*?)</script>", re.S | re.I)


def extract_scripts(html: str) -> List[str]:
    """Inline script bodies. Skips <script src=...> — there are none in
    this project, and a remote script is not ours to parse."""
    blocks = []
    for match in re.finditer(r"<script\b([^>]*)>(.*?)</script>", html, re.S | re.I):
        attrs, body = match.group(1), match.group(2)
        if "src=" in attrs.lower():
            continue
        if body.strip():
            blocks.append(body)
    return blocks


def _node_available() -> Optional[str]:
    return shutil.which("node")


def check_js_syntax(page: str, scripts: List[str]) -> Tuple[List[Finding], bool]:
    """Parse each script. Returns (findings, used_a_real_parser).

    Prefers `node --check`, which is a real JavaScript parser. Falls back
    to a structural scan when node is absent — weaker, but it must not
    silently skip: a check that quietly does nothing on the maintainer's
    machine is worse than no check, because it reports success.
    """
    node = _node_available()
    findings: List[Finding] = []

    for index, body in enumerate(scripts):
        label = f"<script> block {index + 1}"
        if node:
            with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False,
                                             encoding="utf-8") as handle:
                handle.write(body)
                path = handle.name
            try:
                result = subprocess.run([node, "--check", path],
                                        capture_output=True, text=True, timeout=30)
                if result.returncode != 0:
                    message = (result.stderr or "").strip().splitlines()
                    detail = " / ".join(message[:4]) or "syntax error"
                    findings.append(Finding(page, "js-syntax", f"{label}: {detail}"))
            finally:
                os.unlink(path)
        else:
            findings.extend(_structural_js_scan(page, label, body))

    return findings, bool(node)


def _structural_js_scan(page: str, label: str, body: str) -> List[Finding]:
    """Delimiter and string-termination scan, for when node is absent.

    Catches the common breakages — an unclosed brace, an unterminated
    string or template literal — without being a parser. It will not
    catch a genuine grammar error in balanced code.
    """
    findings: List[Finding] = []
    stack: List[Tuple[str, int]] = []
    pairs = {")": "(", "]": "[", "}": "{"}
    line = 1
    index = 0
    in_string: Optional[str] = None
    string_line = 0

    while index < len(body):
        char = body[index]
        nxt = body[index + 1] if index + 1 < len(body) else ""

        if char == "\n":
            line += 1
            if in_string in ("'", '"'):
                findings.append(Finding(
                    page, "js-syntax",
                    f"{label}: unterminated string starting on line {string_line}"))
                in_string = None
            index += 1
            continue

        if in_string:
            if char == "\\":
                index += 2
                continue
            if char == in_string:
                in_string = None
            index += 1
            continue

        if char in "\"'`":
            in_string, string_line = char, line
            index += 1
            continue

        if char == "/" and nxt == "/":
            while index < len(body) and body[index] != "\n":
                index += 1
            continue
        if char == "/" and nxt == "*":
            end = body.find("*/", index + 2)
            if end == -1:
                findings.append(Finding(page, "js-syntax",
                                        f"{label}: unterminated block comment"))
                break
            line += body.count("\n", index, end)
            index = end + 2
            continue

        if char in "([{":
            stack.append((char, line))
        elif char in ")]}":
            if not stack:
                findings.append(Finding(
                    page, "js-syntax",
                    f"{label}: unexpected {char!r} on line {line}"))
            elif stack[-1][0] != pairs[char]:
                opener, opened_at = stack[-1]
                findings.append(Finding(
                    page, "js-syntax",
                    f"{label}: {char!r} on line {line} closes {opener!r} "
                    f"opened on line {opened_at}"))
                stack.pop()
            else:
                stack.pop()
        index += 1

    if in_string:
        findings.append(Finding(page, "js-syntax",
                                f"{label}: unterminated string/template literal "
                                f"starting on line {string_line}"))
    for opener, opened_at in stack:
        findings.append(Finding(page, "js-syntax",
                                f"{label}: {opener!r} opened on line {opened_at} "
                                "is never closed"))
    return findings


# --- 2-3. HTML structure ----------------------------------------------

class _StructureParser(HTMLParser):
    """Tracks tag nesting and collects element ids."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack: List[Tuple[str, int]] = []
        self.ids: List[Tuple[str, int]] = []
        self.problems: List[str] = []
        self.form_actions: List[str] = []
        self.hrefs: List[str] = []

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        element_id = attributes.get("id")
        if element_id:
            self.ids.append((element_id, self.getpos()[0]))
        if tag == "form" and attributes.get("action"):
            self.form_actions.append(attributes["action"])
        if tag == "a" and attributes.get("href"):
            self.hrefs.append(attributes["href"])
        if tag not in VOID_TAGS:
            self.stack.append((tag, self.getpos()[0]))

    def handle_endtag(self, tag):
        if tag in VOID_TAGS:
            return
        if not self.stack:
            self.problems.append(
                f"</{tag}> on line {self.getpos()[0]} closes nothing")
            return
        if self.stack[-1][0] == tag:
            self.stack.pop()
            return
        # Find it further down the stack: that means something between is
        # unclosed, which is the actual defect worth reporting.
        for depth in range(len(self.stack) - 1, -1, -1):
            if self.stack[depth][0] == tag:
                unclosed = [f"<{t}> (line {ln})"
                            for t, ln in self.stack[depth + 1:]]
                self.problems.append(
                    f"</{tag}> on line {self.getpos()[0]} left unclosed: "
                    + ", ".join(unclosed))
                del self.stack[depth:]
                return
        self.problems.append(
            f"</{tag}> on line {self.getpos()[0]} closes nothing")


def check_html_structure(page: str, html: str) -> Tuple[List[Finding], _StructureParser]:
    parser = _StructureParser()
    try:
        parser.feed(html)
    except Exception as exc:                      # pragma: no cover
        return [Finding(page, "html-parse", str(exc))], parser

    findings = [Finding(page, "html-structure", problem)
                for problem in parser.problems]

    for tag, line in parser.stack:
        if tag in ("html", "body", "head"):
            continue
        findings.append(Finding(page, "html-structure",
                                f"<{tag}> opened on line {line} is never closed"))

    seen: Dict[str, int] = {}
    for element_id, line in parser.ids:
        if element_id in seen:
            findings.append(Finding(
                page, "duplicate-id",
                f"id={element_id!r} appears on lines {seen[element_id]} and "
                f"{line}. getElementById returns only the first, so the "
                "second element is unreachable from JS."))
        else:
            seen[element_id] = line

    return findings, parser


# --- 4. JS id references ----------------------------------------------

GET_BY_ID_RE = re.compile(r"getElementById\(\s*['\"]([^'\"]+)['\"]\s*\)")
QUERY_ID_RE = re.compile(r"querySelector(?:All)?\(\s*['\"]#([A-Za-z0-9_\-]+)")


# Ids created at RUNTIME, inside JS template literals that build markup:
#   drawer.innerHTML = `... <div id="draftText">${draft}</div> ...`
# These are real elements; they simply do not exist in the static HTML.
# The first version of this audit missed them and reported `draftText` as
# a dangling reference, which it is not. A checker that cries wolf is a
# checker people switch off, so it counts them as defined.
JS_DEFINED_ID_RE = re.compile(r"""id\s*=\s*["']([A-Za-z0-9_\-]+)["']""")


def ids_created_by_js(scripts: List[str]) -> set:
    return {match for body in scripts for match in JS_DEFINED_ID_RE.findall(body)}


def check_id_references(page: str, scripts: List[str],
                        defined_ids: set) -> List[Finding]:
    """Every id the JS looks up must exist somewhere.

    This is the single commonest way a dashboard silently half-works: an
    element is renamed in the template, the script still asks for the old
    id, `getElementById` returns null, and the failure is a console error
    nobody sees.

    "Somewhere" means the static markup OR a template literal in the
    script itself — see JS_DEFINED_ID_RE.

    KNOWN LIMIT: an id assembled from a variable (`id="row-" + i`) is
    invisible to this check, and a lookup for such an id would be
    reported. There are none in this codebase today.
    """
    findings = []
    known = set(defined_ids) | ids_created_by_js(scripts)
    for body in scripts:
        referenced = set(GET_BY_ID_RE.findall(body)) | set(QUERY_ID_RE.findall(body))
        for element_id in sorted(referenced - known):
            findings.append(Finding(
                page, "missing-id",
                f"JS reads id={element_id!r}, which nothing defines — not in "
                "the markup and not in any template literal. getElementById "
                "will return null."))
    return findings


# --- 5-7. endpoint references -----------------------------------------

FETCH_RE = re.compile(r"fetch\(\s*['\"]([^'\"]+)['\"]")
# fetch('/api/users/' + id + '/role') — take the literal prefix and treat
# the concatenation as a wildcard segment.
FETCH_CONCAT_RE = re.compile(r"fetch\(\s*['\"](/[^'\"]*?)['\"]\s*\+")


def check_endpoints(page: str, scripts: List[str], html: str,
                    routes: Dict[str, set],
                    parser: _StructureParser) -> List[Finding]:
    findings = []

    for body in scripts:
        for url in set(FETCH_RE.findall(body)):
            if url.startswith(EXTERNAL_PREFIXES):
                continue
            if not route_matches(url, routes):
                findings.append(Finding(
                    page, "dead-fetch",
                    f"fetch({url!r}) — no route serves that path."))
        for prefix in set(FETCH_CONCAT_RE.findall(body)):
            # A concatenated URL: verify the literal prefix could begin a
            # real route, which catches a renamed API root.
            if not any(r.startswith(prefix.rstrip("/")) or prefix.startswith(
                    r.split("{")[0]) for r in routes):
                findings.append(Finding(
                    page, "dead-fetch",
                    f"fetch({prefix!r} + ...) — no route begins with that."))

    for action in set(parser.form_actions):
        if action.startswith(EXTERNAL_PREFIXES):
            continue
        if not route_matches(action, routes):
            findings.append(Finding(
                page, "dead-form",
                f"<form action={action!r}> posts to a path no route serves."))
        elif "POST" not in routes.get(action, set()):
            findings.append(Finding(
                page, "dead-form",
                f"<form action={action!r}> posts, but that route accepts "
                f"{sorted(routes.get(action, set()))}."))

    for href in set(parser.hrefs):
        if href.startswith(EXTERNAL_PREFIXES) or not href.startswith("/"):
            continue
        if not route_matches(href, routes):
            findings.append(Finding(
                page, "dead-link",
                f'<a href="{href}"> points at a path no route serves.'))

    return findings


# --- the audit --------------------------------------------------------

def audit() -> Dict:
    """Run every check over every page. Returns a structured report."""
    pages = collect_pages()
    routes = registered_routes()
    findings: List[Finding] = []
    used_real_parser = True
    stats = {}

    for name, html in pages.items():
        scripts = extract_scripts(html)
        js_findings, real = check_js_syntax(name, scripts)
        used_real_parser = used_real_parser and (real or not scripts)
        findings.extend(js_findings)

        html_findings, parser = check_html_structure(name, html)
        findings.extend(html_findings)

        defined_ids = {element_id for element_id, _ in parser.ids}
        findings.extend(check_id_references(name, scripts, defined_ids))
        findings.extend(check_endpoints(name, scripts, html, routes, parser))

        stats[name] = {
            "bytes": len(html),
            "script_blocks": len(scripts),
            "element_ids": len(defined_ids),
            "forms": len(parser.form_actions),
        }

    return {
        "pages": stats,
        "routes": len(routes),
        "findings": [f.to_dict() for f in findings],
        "ok": not findings,
        "js_parser": "node --check" if used_real_parser else "structural fallback",
    }


def main() -> int:
    report = audit()
    print(f"Pages audited: {len(report['pages'])}   "
          f"Routes registered: {report['routes']}   "
          f"JS parser: {report['js_parser']}")
    for name, info in report["pages"].items():
        print(f"  {name:<38} {info['bytes']:>7,} bytes  "
              f"{info['script_blocks']} script  {info['element_ids']} ids")
    print()
    if report["ok"]:
        print("✅ No findings.")
        return 0
    print(f"❌ {len(report['findings'])} finding(s):")
    for finding in report["findings"]:
        print(f"   [{finding['kind']}] {finding['page']}: {finding['detail']}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
