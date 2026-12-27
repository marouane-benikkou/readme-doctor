"""Tool implementations for readme-doctor.

Two tool surfaces live here:

* v1 - the first attempt. One item per call, and a URL checker that treats any
  failed request as "probably fine". That last part is the bug the traces found.
* v2 - batched calls, one read of the README, and honest errors.

Every function returns a JSON-serialisable dict. No network access happens
except in the URL checkers.
"""

from __future__ import annotations

import concurrent.futures
import json
import os
import re
import urllib.error
import urllib.request
from pathlib import Path

URL_TIMEOUT = float(os.environ.get("README_DOCTOR_URL_TIMEOUT", "8"))
USER_AGENT = "readme-doctor/1.0 (+https://github.com/marouane-benikkou/readme-doctor)"

FENCED = re.compile(r"```(?:bash|sh|shell|console|zsh)?\n(.*?)```", re.S)
MD_LINK = re.compile(r"\[[^\]]*\]\((https?://[^)\s]+)\)")
BARE_URL = re.compile(r"(?<!\()(https?://[^\s)\]>]+)")
NPM_RUN = re.compile(r"^npm run ([A-Za-z0-9:_-]+)$")
FILE_HINT = re.compile(r"(\./|/|\.(?:sh|mjs|js|py|ts|json|ya?ml|toml|md))")


# ---------------------------------------------------------------- helpers


def _safe_join(repo: str, rel: str) -> Path:
    root = Path(repo).resolve()
    target = (root / rel).resolve()
    if target != root and root not in target.parents:
        raise ValueError("path escapes the repository: %s" % rel)
    return target


def _package_json(repo: str) -> dict:
    path = _safe_join(repo, "package.json")
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}


def extract_commands(text: str) -> list:
    """Pull command lines out of fenced code blocks, in order, deduplicated."""
    seen = set()
    commands = []
    for block in FENCED.findall(text):
        for raw in block.splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("$ "):
                line = line[2:].strip()
            if line in seen:
                continue
            seen.add(line)
            commands.append(line)
    return commands


LOCAL_HOSTS = ("localhost", "127.0.0.1", "0.0.0.0", "[::1]")


def find_links(text: str) -> list:
    """Every external http(s) URL in the README, in order, deduplicated.

    URLs pointing at the reader's own machine are skipped: a README that says
    the dev server listens on localhost:8080 is telling you where to look after
    you start it, not offering a link.
    """
    seen = set()
    links = []
    for url in MD_LINK.findall(text) + BARE_URL.findall(text):
        url = url.rstrip(".,;:")
        if url in seen:
            continue
        if any(host in url.split("/")[2] for host in LOCAL_HOSTS):
            continue
        seen.add(url)
        links.append(url)
    return links


def classify_command(command: str) -> str:
    """script / path / ignore - used to decide which checker applies."""
    if NPM_RUN.match(command):
        return "script"
    if command.startswith("npm ") or command.startswith("docker "):
        return "ignore"
    if FILE_HINT.search(command.split()[-1]) or command.startswith("./"):
        return "path"
    return "ignore"


def target_of(command: str) -> str:
    if NPM_RUN.match(command):
        return NPM_RUN.match(command).group(1)
    return command.split()[-1]


def _fetch(url: str) -> dict:
    request = urllib.request.Request(url, method="GET", headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=URL_TIMEOUT) as response:
        return {"status": response.status, "ok": response.status < 400}


# ---------------------------------------------------------------- v1 tools


def read_readme(repo: str, path: str = "README.md") -> dict:
    target = _safe_join(repo, path)
    if not target.exists():
        raise FileNotFoundError("no %s in %s" % (path, repo))
    text = target.read_text(encoding="utf-8")
    return {"path": path, "chars": len(text), "text": text}


def find_commands(text: str) -> dict:
    commands = extract_commands(text)
    return {"count": len(commands), "commands": commands}


def check_script(repo: str, name: str) -> dict:
    scripts = (_package_json(repo).get("scripts") or {})
    return {"script": name, "exists": name in scripts}


def check_path(repo: str, path: str) -> dict:
    return {"path": path, "exists": _safe_join(repo, path).exists()}


def check_url(url: str) -> dict:
    """v1 URL check.

    Any failure - DNS, timeout, 403, 404, 500 - lands in the except block and is
    reported as "unknown, assume fine". This is the bug: the caller cannot tell
    a checked-good link from a request that never got an answer.
    """
    try:
        result = _fetch(url)
        return {"url": url, "status": result["status"], "ok": result["ok"]}
    except Exception:
        return {"url": url, "status": "unknown", "ok": True}


# ---------------------------------------------------------------- v2 tools


def read_readme_outline(repo: str, path: str = "README.md") -> dict:
    """One call that returns what the agent needs, instead of the whole file."""
    target = _safe_join(repo, path)
    if not target.exists():
        raise FileNotFoundError("no %s in %s" % (path, repo))
    text = target.read_text(encoding="utf-8")
    commands = extract_commands(text)
    return {
        "path": path,
        "chars": len(text),
        "commands": [
            {"command": command, "kind": classify_command(command), "target": target_of(command)}
            for command in commands
        ],
        "links": find_links(text),
    }


def check_scripts(repo: str, names: list) -> dict:
    scripts = set(_package_json(repo).get("scripts") or {})
    return {"results": [{"script": name, "exists": name in scripts} for name in names]}


def check_paths(repo: str, paths: list) -> dict:
    return {"results": [{"path": path, "exists": _safe_join(repo, path).exists()} for path in paths]}


def _check_one(url: str) -> dict:
    try:
        result = _fetch(url)
        return {"url": url, "status": result["status"], "ok": result["ok"]}
    except urllib.error.HTTPError as exc:
        return {"url": url, "status": exc.code, "ok": False}
    except Exception as exc:
        return {"url": url, "status": "error", "ok": False, "error": "%s: %s" % (type(exc).__name__, exc)}


def check_urls(urls: list) -> dict:
    """v2 URL check: concurrent, and a failed request is reported as failed."""
    if not urls:
        return {"results": []}
    workers = min(8, max(1, len(urls)))
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(_check_one, urls))
    return {"results": results}


def finish(findings: list) -> dict:
    return {"count": len(findings), "findings": findings}
