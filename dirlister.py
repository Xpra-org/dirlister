#!/usr/bin/env python3
"""dirlister.py - Apache directory index that shows symlinks as symlinks.

Generates a directory listing for a filesystem subtree, rendering symbolic
links explicitly as `name -> target`, distinguishing dir / file / broken
targets, and flagging links whose target escapes the served root.

Pure stdlib, no third-party dependencies. Deploy as a CGI script under
mod_cgid / mod_cgi (the __main__ block bridges the WSGI app to CGI via
wsgiref), or import the `application` callable directly under mod_wsgi.
See the Apache config that accompanies this file.

Config via environment (set with Apache SetEnv, or just edit the constants):
  DIRLISTER_ROOT        filesystem root this lister may expose (default /srv/www)
  DIRLISTER_URL_PREFIX  URL prefix that maps to DIRLISTER_ROOT  (default /)
                        When neither is set, both are auto-detected from
                        Apache's CONTEXT_DOCUMENT_ROOT / CONTEXT_PREFIX, so a
                        directory reached through an Alias lists correctly
                        without per-prefix configuration.
  DIRLISTER_DEBUG       set to "1" to emit request/config diagnostics instead
                        of a listing (leaks paths + env; never enable in prod)
"""

import html
import os
import re
import stat
import time
from urllib.parse import quote, unquote, urlsplit

DEFAULT_ROOT = "/srv/www"                   # last-resort default


def _var(environ, name):
    """Read a request variable from the WSGI environ, then the process env.

    mod_wsgi exposes SetEnv values and Apache's CGI-style variables in the
    request environ; CGI exposes them as real env vars. None of these keys are
    HTTP_*-prefixed, so a client cannot inject them via request headers.
    """
    return environ.get(name) or os.environ.get(name)


def context_for(environ):
    """(filesystem root, URL prefix) that the requested directory is served from.

    Resolved per request, so this works under mod_wsgi too, where one worker
    serves many URLs -- computing it once at import time would pin every
    request to whichever configuration was live at import.

    Under DirectoryIndex we are reached through an internal redirect, which
    re-runs Apache's config against *this script's* URL: the unprefixed
    CONTEXT_* pair then describes the lister's own ScriptAlias rather than the
    directory the client asked for. Apache keeps the original request's
    variables under a REDIRECT_ prefix, so inside a redirect those are the
    authoritative ones.
    """
    pre = "REDIRECT_" if _var(environ, "REDIRECT_URL") else ""

    # Explicit configuration wins. SetEnv at vhost scope survives the internal
    # redirect unprefixed, while SetEnv scoped to the listed directory reaches
    # us only as REDIRECT_*, so accept either spelling.
    root = _var(environ, pre + "DIRLISTER_ROOT") or _var(environ, "DIRLISTER_ROOT")
    prefix = (_var(environ, pre + "DIRLISTER_URL_PREFIX")
              or _var(environ, "DIRLISTER_URL_PREFIX"))
    if not (root or prefix):
        # Auto-detect: CONTEXT_* describe whichever Alias the URL fell under.
        # For a path served straight out of the document root they degrade to
        # DOCUMENT_ROOT and "", i.e. exactly the un-aliased behaviour.
        root = _var(environ, pre + "CONTEXT_DOCUMENT_ROOT")
        prefix = _var(environ, pre + "CONTEXT_PREFIX")
        if not root:
            root, prefix = _var(environ, "DOCUMENT_ROOT"), None
    # Normalise to a leading slash and no trailing one ("/" for the root).
    return os.path.realpath(root or DEFAULT_ROOT), "/" + (prefix or "").strip("/")
# Treat links whose target lies outside BASE_DIR as followable links, or just
# label them? False = label as "outside" and do not turn the name into a link.
ALLOW_ESCAPING_LINKS = False

# URL prefix where the icon images live (Apache's standard /icons/ alias).
# Set to "" to disable the icon column entirely.
ICON_BASE = os.environ.get("DIRLISTER_ICON_BASE", "/icons/")

# Ported from the old mod_autoindex AddIcon config. Ordered: first suffix
# match wins, exactly like mod_autoindex, so .tar.gz hits "package" before
# the plain .gz "compressed" rule. Matching is case-insensitive suffix match,
# which also covers bare names like Dockerfile / Release / run-xpra.
ICON_MAP = (
    ("package-small.png",         (".tar.bz2", ".tar.gz", ".tar.xz", ".deb",
                                   ".rpm", ".tgz")),
    ("setup-installer-small.png", (".exe",)),
    ("hash-small.png",            (".md5", ".sha")),
    ("text-small.png",            (".diff", ".patch", ".txt", ".log", ".changes",
                                   ".conf", "dockerfile", ".log.new", ".log.bak",
                                   ".log.old", ".info", ".showconfig", ".crash",
                                   "release", "packages")),
    ("python-small.png",          (".egg", ".py")),
    ("apple-small.png",           (".dmg", ".pkg")),
    ("gpg-small.png",             (".gpg",)),
    ("gentoo-small.png",          (".ebuild",)),
    ("compressed-small.png",      (".gz", ".bz2", ".xz", ".lzma", ".zip", ".7z")),
    ("android-small.png",         (".apk",)),
    ("encoding-small.png",        (".png", ".jpg", ".jpeg", ".gif", ".svg")),
    ("video-small.png",           (".mp4", ".mkv", ".h264", ".vp8", ".vp9")),
    ("shell-small.png",           ("run-xpra", ".sh")),
    ("network-small.png",         (".pcapng", ".pcap")),
    ("pdf-small.png",             (".pdf",)),
)
DIR_ICON = "directory-small.png"
# mod_autoindex had `AddIcon star.png *` (catches everything) and a redundant
# `DefaultIcon question-small.png`. The wildcard wins, so star is the fallback.
DEFAULT_ICON = "star.png"

# Names to omit from the listing (fnmatch-style). Mirrors IndexIgnore; dotfiles
# are hidden by default, which also covers the old `IndexIgnore .htaccess`.
IGNORE = (".*", "sofastats_report_extras")

CSS = (
    "body{font:13px/1.5 ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;"
    "margin:2rem;color:#222}"
    "h1{font-size:1rem;font-weight:600;border-bottom:1px solid #ccc;padding-bottom:.4rem}"
    "table{border-collapse:collapse;width:100%}"
    "td,th{text-align:left;padding:.15rem .9rem .15rem 0;white-space:nowrap}"
    "th{border-bottom:1px solid #ddd;font-weight:600}"
    "td.n{white-space:normal}"
    "a{text-decoration:none;color:#0645ad}a:hover{text-decoration:underline}"
    ".arrow{color:#999}"
    ".tgt{color:#555}.tgt.dir{color:#1a7f37}.tgt.file{color:#555}"
    ".tgt.broken,.link.broken{color:#b00;text-decoration:line-through}"
    ".tgt.outside{color:#b8860b}"
    ".badge{font-size:.8em;padding:0 .35em;border-radius:.3em;color:#fff;margin-left:.4em}"
    ".badge.broken{background:#b00}.badge.outside{background:#b8860b}"
    ".t{color:#888}"
    "td.i{width:16px;padding-right:.4rem}"
    "tr:has(:target){background:#fff3b0}"
    "td.i img{width:16px;height:16px;vertical-align:middle;border:0}"
)

_ICON_TH = "<th></th>" if ICON_BASE else ""
HEADER_ROW = (
    f"<tr>{_ICON_TH}<th>Name</th><th>Size</th>"
    "<th>Last modified</th><th>Type</th></tr>"
)


def human_size(n):
    if n is None:
        return "\u2014"
    size = float(n)
    for unit in ("B", "K", "M", "G", "T"):
        if size < 1024 or unit == "T":
            return f"{int(size)}" if unit == "B" else f"{size:.1f}{unit}"
        size /= 1024


def natkey(name):
    """VersionSort + IgnoreCase: split digit runs so file-2 sorts before file-10."""
    return [int(t) if t.isdigit() else t.lower()
            for t in re.split(r"(\d+)", name)]


def is_ignored(name):
    from fnmatch import fnmatch
    return any(fnmatch(name, pat) for pat in IGNORE)


def icon_for(e):
    """Pick an icon filename for an entry, mirroring mod_autoindex AddIcon."""
    if e["is_dir"]:
        return DIR_ICON
    if e["is_symlink"] and e["target_kind"] in ("broken", "outside"):
        return DEFAULT_ICON
    low = e["name"].lower()
    for icon, suffixes in ICON_MAP:
        if any(low.endswith(s) for s in suffixes):
            return icon
    return DEFAULT_ICON


def icon_cell(e=None):
    """An <img> table cell, or empty string when icons are disabled."""
    if not ICON_BASE:
        return ""
    name = DIR_ICON if e is None else icon_for(e)
    return (f'<td class="i"><img src="{html.escape(ICON_BASE + name)}" '
            f'alt=""></td>')


def url_path_from_environ(environ):
    # Under mod_fcgid / DirectoryIndex / [PT] the request reaches us via an
    # internal redirect, which leaves REQUEST_URI pointing at this script;
    # the originally requested directory survives in REDIRECT_URL. Under
    # mod_proxy_fcgi ([P]) there is no internal redirect and REDIRECT_URL is
    # unset, so REQUEST_URI is correct. Prefer REDIRECT_URL, fall back.
    raw = (environ.get("REDIRECT_URL")
           or environ.get("REQUEST_URI")
           or environ.get("PATH_INFO", "/"))
    return unquote(urlsplit(raw).path)


def resolve_fs_dir(url_path, base_dir, prefix):
    """Map a decoded URL path to a filesystem dir, refusing to escape base_dir."""
    rel = url_path
    if prefix != "/":
        # Match on a path-segment boundary, so a /lts/dists prefix does not
        # also swallow the start of an unrelated /lts/distsfoo.
        if rel == prefix:
            rel = ""
        elif rel.startswith(prefix + "/"):
            rel = rel[len(prefix):]
    rel = rel.lstrip("/")
    target = os.path.realpath(os.path.join(base_dir, rel))
    if target != base_dir and not target.startswith(base_dir + os.sep):
        return None
    return target


def url_for_resolved(resolved, base_dir, is_dir, prefix):
    """Map an in-root absolute filesystem path back to its canonical URL.

    Inverse of resolve_fs_dir (base_dir -> prefix). Returns None when the
    path lies outside base_dir, so an escaping symlink target never gets a
    navigable href even if ALLOW_ESCAPING_LINKS is on.
    """
    if resolved == base_dir:
        rel = ""
    elif resolved.startswith(base_dir + os.sep):
        rel = resolved[len(base_dir) + 1:]
    else:
        return None
    href = prefix.rstrip("/") + "/" + "/".join(
        quote(p) for p in rel.split(os.sep) if p)
    if is_dir and not href.endswith("/"):
        href += "/"
    return href


def describe_entry(entry, base_dir):
    info = {
        "name": entry.name, "is_symlink": entry.is_symlink(),
        "target": None, "target_kind": None, "is_dir": False,
        "size": None, "mtime": None, "resolved": None,
    }
    try:
        st = entry.stat(follow_symlinks=True)        # stat the target
        info["is_dir"] = stat.S_ISDIR(st.st_mode)
        info["size"] = st.st_size
        info["mtime"] = st.st_mtime
    except OSError:
        st = None                                    # dangling / unreadable
    if info["is_symlink"]:
        try:
            info["target"] = os.readlink(entry.path)
        except OSError:
            info["target"] = "?"
        resolved = os.path.realpath(entry.path)
        info["resolved"] = resolved
        if st is None:
            info["target_kind"] = "broken"
        elif resolved != base_dir and not resolved.startswith(base_dir + os.sep):
            # Resolves outside the document root (via '..' or an absolute
            # path). Climbing with '..' is fine as long as it lands back inside.
            info["target_kind"] = "outside"
        else:
            info["target_kind"] = "dir" if info["is_dir"] else "file"
    return info


def anchor_prefixes(name):
    """Fragment ids a row offers for its name, broadest first.

    Every leading run of '-'-separated words, up to the first word that looks
    like a version or carries an extension (starts with a digit or contains a
    '.'), then the full name itself. So "Xpra-Light-x86_64_6.4-r0.msi" offers
    #xpra, #xpra-light and #xpra-light-x86_64_6.4-r0.msi, letting a page link
    to a whole family of files rather than one release.
    """
    ids = []
    words = name.split("-")
    for i, word in enumerate(words[:-1]):
        if not word or word[0].isdigit() or "." in word:
            break
        ids.append("-".join(words[:i + 1]))
    ids.append(name)
    # Lowercase so links need not match the file's capitalisation (and
    # Foo-* / foo-* share one anchor); HTML ids may not contain whitespace.
    return [re.sub(r"\s", "_", i.lower()) for i in ids]


def assign_anchors(entries):
    """Give each id to the first (topmost) row that offers it, so #go-xpra
    lands on the first go-xpra-* entry and ids stay unique on the page."""
    seen = set()
    for e in entries:
        e["anchors"] = [i for i in anchor_prefixes(e["name"]) if i not in seen]
        seen.update(e["anchors"])


def render_row(e, base_dir, prefix):
    name = html.escape(e["name"])
    is_dir = e["is_dir"]
    display = name + ("/" if is_dir else "")
    href = quote(e["name"]) + ("/" if is_dir else "")

    if e["is_symlink"]:
        kind = e["target_kind"]
        target = html.escape(e["target"] or "?")
        # Make the referent itself navigable, pointing at its canonical
        # location in the tree -- only for targets that resolve inside the root.
        tgt_url = (url_for_resolved(e["resolved"], base_dir, is_dir, prefix)
                   if kind in ("dir", "file") else None)
        if tgt_url:
            tgt_html = (f'<a class="tgt {kind}" '
                        f'href="{html.escape(tgt_url)}">{target}</a>')
        else:
            tgt_html = f'<span class="tgt {kind}">{target}</span>'
        arrow = f' <span class="arrow">&rarr;</span> {tgt_html}'
        linkable = kind in ("dir", "file") or (
            kind == "outside" and ALLOW_ESCAPING_LINKS)
        # do not disclose metadata of targets we refuse to follow
        if not linkable:
            e = {**e, "size": None, "mtime": None}
        if linkable:
            namecell = f'<a class="link" href="{html.escape(href)}">{display}</a>{arrow}'
        else:
            badge = f' <span class="badge {kind}">{kind}</span>'
            namecell = f'<span class="link {kind}">{display}</span>{arrow}{badge}'
        typ = "symlink"
    else:
        namecell = f'<a href="{html.escape(href)}">{display}</a>'
        typ = "dir" if is_dir else "file"

    size = "\u2014" if is_dir else human_size(e["size"])
    mtime = (time.strftime("%Y-%m-%d %H:%M", time.localtime(e["mtime"]))
             if e["mtime"] else "\u2014")
    anchors = "".join(f'<a id="{html.escape(i)}"></a>'
                      for i in e.get("anchors", ()))
    return (f'<tr>{icon_cell(e)}<td class="n">{anchors}{namecell}</td>'
            f'<td class="s">{size}</td>'
            f'<td class="m">{mtime}</td><td class="t">{typ}</td></tr>')


def render_listing(url_path, fs_dir, base_dir, prefix):
    with os.scandir(fs_dir) as it:
        entries = [describe_entry(e, base_dir) for e in it if not is_ignored(e.name)]
    entries.sort(key=lambda e: (not e["is_dir"], natkey(e["name"])))
    assign_anchors(entries)

    rows = [HEADER_ROW]
    # No ../ at the top of the served tree: it would point above the mount.
    if url_path.rstrip("/") != prefix.rstrip("/"):
        parent = url_path.rstrip("/").rsplit("/", 1)[0] + "/"
        rows.append(f'<tr>{icon_cell()}<td class="n"><a href='
                    f'"{html.escape(quote(parent))}">../</a></td>'
                    f'<td></td><td></td><td class="t">dir</td></tr>')
    rows.extend(render_row(e, base_dir, prefix) for e in entries)

    title = html.escape("Index of " + url_path)
    # One CSS rule and one table row per line, so view-source stays readable.
    css = "".join(f"  {rule}}}\n" for rule in CSS.split("}") if rule)
    body = "".join(f"  {row}\n" for row in rows)
    return ("<!DOCTYPE html>\n"
            "<html>\n<head>\n<meta charset='utf-8'>\n"
            f"<title>{title}</title>\n<style>\n{css}</style>\n</head>\n"
            f"<body>\n<h1>{title}</h1>\n<table>\n{body}</table>\n"
            "</body>\n</html>\n")


def debug_dump(environ, start_response):
    base_dir, prefix = context_for(environ)
    url_path = url_path_from_environ(environ)
    if not url_path.endswith("/"):
        url_path += "/"
    fs_dir = resolve_fs_dir(url_path, base_dir, prefix)
    lines = [
        "dirlister debug",
        f"base_dir (root)   = {base_dir!r}",
        f"prefix (url)      = {prefix!r}",
        f"resolved url_path = {url_path!r}",
        f"resolved fs_dir   = {fs_dir!r}",
        f"fs_dir is a dir   = {fs_dir is not None and os.path.isdir(fs_dir)}",
        "",
        # Dump everything rather than a curated list: which variable actually
        # carries an Alias target varies with how the lister is invoked
        # (DirectoryIndex/CGI, mod_actions, mod_wsgi), and a hand-picked list
        # hides the one you need. HTTP_* are client-controlled and just noise.
        "-- request variables --",
    ]
    merged = {**os.environ, **environ}
    lines += [f"{k}={merged[k]!r}"
              for k in sorted(merged) if not k.startswith(("HTTP_", "wsgi."))]
    body = "\n".join(lines).encode("utf-8")
    start_response("200 OK", [("Content-Type", "text/plain; charset=utf-8"),
                              ("Content-Length", str(len(body)))])
    return [body]


def application(environ, start_response):
    if environ.get("DIRLISTER_DEBUG") == "1":
        return debug_dump(environ, start_response)

    def reply(status, body):
        data = body.encode("utf-8")
        start_response(status, [("Content-Type", "text/html; charset=utf-8"),
                                ("Content-Length", str(len(data)))])
        return [data]

    try:
        base_dir, prefix = context_for(environ)
        url_path = url_path_from_environ(environ)
        if not url_path.endswith("/"):
            url_path += "/"
        fs_dir = resolve_fs_dir(url_path, base_dir, prefix)
        if fs_dir is None or not os.path.isdir(fs_dir):
            return reply("404 Not Found", "<h1>404 Not Found</h1>")
        return reply("200 OK", render_listing(url_path, fs_dir, base_dir, prefix))
    except PermissionError:
        return reply("403 Forbidden", "<h1>403 Forbidden</h1>")
    except OSError:
        # Races (entry vanished mid-scan), symlink loops (ELOOP), etc. --
        # filesystem failures, not server faults: return a clean 404.
        return reply("404 Not Found", "<h1>404 Not Found</h1>")
    except ValueError:
        # Malformed input that never reaches the filesystem, e.g. a NUL byte
        # injected via %00 in the URL (os.path raises ValueError).
        return reply("400 Bad Request", "<h1>400 Bad Request</h1>")


if __name__ == "__main__":
    # Run as a plain CGI script using only the stdlib - no flup, no FastCGI.
    # wsgiref bridges the WSGI app above to CGI. Works under mod_cgid/mod_cgi.
    # (For mod_wsgi, ignore this block: point WSGIScriptAlias at this file and
    # it will import the `application` callable directly.)
    from wsgiref.handlers import CGIHandler
    CGIHandler().run(application)
