# dirlister

An Apache directory index that renders symlinks as symlinks.

`dirlister.py` generates a directory listing for a filesystem subtree,
rendering symbolic links explicitly as `name -> target`, distinguishing
dir / file / broken / outside targets, and refusing to follow links whose
target escapes the served root.

Pure stdlib, no third-party dependencies.

## Features

- Shows each symlink as `name -> target`, with the target colour-coded by
  kind (directory, file, broken, or pointing outside the served root).
- Both the link name and its target are navigable when the target resolves
  inside the served root; escaping or broken targets are shown but not linked.
- Symlinks may climb with `..` as long as they resolve back inside the
  document root; anything that escapes is labelled `outside` and not followed.
- VersionSort + case-insensitive ordering (so `file-2` sorts before `file-10`).
- Per-type icons ported from `mod_autoindex` `AddIcon`, served from Apache's
  standard `/icons/` alias.
- Hides dotfiles and other ignored names (mirrors `IndexIgnore`).

## Configuration

Set via environment (Apache `SetEnv`) or by editing the constants at the top
of the script:

| Variable               | Default     | Purpose                                            |
| ---------------------- | ----------- | -------------------------------------------------- |
| `DIRLISTER_ROOT`       | `/srv/www`  | Filesystem root this lister may expose.            |
| `DIRLISTER_URL_PREFIX` | `/`         | URL prefix that maps to `DIRLISTER_ROOT`.          |
| `DIRLISTER_ICON_BASE`  | `/icons/`   | URL prefix for icon images (set `""` to disable).  |
| `DIRLISTER_DEBUG`      | unset       | Set to `"1"` to emit request/config diagnostics.   |

`ALLOW_ESCAPING_LINKS` (a constant in the script, default `False`) controls
whether links whose target lies outside `DIRLISTER_ROOT` are made followable
or merely labelled.

## Deployment

Deploy as a CGI script under `mod_cgid` / `mod_cgi` — the `__main__` block
bridges the WSGI app to CGI via `wsgiref`:

```apache
ScriptAlias /index.cgi /path/to/dirlister.py
```

Or import the `application` callable directly under `mod_wsgi`:

```apache
WSGIScriptAlias / /path/to/dirlister.py
```

The serving root is resolved per request, so it works correctly under both
CGI (which sets `DOCUMENT_ROOT` as a real env var) and `mod_wsgi` (which
exposes `SetEnv` values and `DOCUMENT_ROOT` in the WSGI environ instead).

## Security

- The serving root is resolved per request, so a single `mod_wsgi` worker
  never pins every request to a stale root.
- Every requested path and every symlink target is run through
  `os.path.realpath` and checked for containment within the served root, so
  `..` traversal and symlink escapes are refused.
- `DIRLISTER_DEBUG` is gated on the exact string `"1"`, so the natural
  "off" values (`"0"`, `"false"`) do not accidentally enable the diagnostics
  dump (which leaks paths and the environment — never enable it in production).
- Malformed or unreadable paths return `400` / `403` / `404` rather than
  surfacing a `500` / traceback.
- Symlink targets are only made navigable when they resolve inside the root.

## License

See [LICENSE](LICENSE).
