#!/usr/bin/env python3
"""Submit changed or full sitemap URLs for self-as-an-end.net via the IndexNow API."""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HOST = "self-as-an-end.net"
SITE_ORIGIN = f"https://{HOST}"
INDEXNOW_KEY = "4e8b19c0d6a24f71b83e5d92a047c61f"
KEY_FILE = ROOT / f"{INDEXNOW_KEY}.txt"
KEY_LOCATION = f"{SITE_ORIGIN}/{INDEXNOW_KEY}.txt"
INDEXNOW_ENDPOINT = "https://api.indexnow.org/indexnow"
BATCH_SIZE = 10000
ZERO_SHA = "0" * 40
CANONICAL_RE = re.compile(
    r'<link\b[^>]*\brel=["\']canonical["\'][^>]*\bhref=["\']([^"\']+)["\']',
    re.IGNORECASE,
)


def parse_sitemap_xml(xml_text: str) -> list[str]:
    ns = {"s": "http://www.sitemaps.org/schemas/sitemap/0.9"}
    root = ET.fromstring(xml_text)
    return [
        node.text.strip()
        for node in root.findall("s:url/s:loc", ns)
        if node.text and node.text.strip()
    ]


def load_allowed_urls(root: Path = ROOT) -> list[str]:
    path = root / "sitemap.xml"
    if not path.is_file():
        return []
    seen: set[str] = set()
    ordered: list[str] = []
    for url in parse_sitemap_xml(path.read_text(encoding="utf-8")):
        if url not in seen:
            seen.add(url)
            ordered.append(url)
    return ordered


def relpath_to_canonical_url(relpath: str, root: Path = ROOT) -> str | None:
    rel = relpath.strip().lstrip("/")
    if not rel.endswith(".html"):
        return None
    full_path = root / rel
    if full_path.is_file():
        head = full_path.read_text(encoding="utf-8", errors="replace")[:8192]
        match = CANONICAL_RE.search(head)
        if match:
            href = match.group(1).strip()
            if href.startswith(SITE_ORIGIN + "/") or href == SITE_ORIGIN:
                return href if href != SITE_ORIGIN else SITE_ORIGIN + "/"
    if rel == "index.html":
        return f"{SITE_ORIGIN}/"
    if rel.endswith("/index.html"):
        return f"{SITE_ORIGIN}/{rel[:-len('index.html')]}"
    return f"{SITE_ORIGIN}/{rel}"


def git_output(args: list[str], root: Path = ROOT) -> str | None:
    proc = subprocess.run(
        ["git", "-c", "core.quotePath=false", *args],
        cwd=root,
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        return None
    return proc.stdout


def resolve_git_endpoints(git_range: str | None, root: Path = ROOT) -> tuple[str, str]:
    if git_range and ".." in git_range:
        before, after = git_range.split("..", 1)
        before = before.strip()
        after = after.strip() or "HEAD"
        if not before or before == ZERO_SHA or git_output(["cat-file", "-e", f"{before}^{{commit}}"], root) is None:
            return ("HEAD~1", after)
        return (before, after)
    return ("HEAD~1", "HEAD")


def collect_changed_urls(git_range: str | None = None, root: Path = ROOT) -> list[str]:
    allowed_list = load_allowed_urls(root=root)
    allowed_set = set(allowed_list)
    before, after = resolve_git_endpoints(git_range, root=root)

    diff_out = git_output(["diff", "--name-only", before, after, "--"], root=root)
    if diff_out is None:
        diff_out = git_output(["show", "--pretty=format:", "--name-only", after], root=root) or ""

    collected: list[str] = []
    seen: set[str] = set()

    for line in diff_out.splitlines():
        rel = line.strip()
        if not rel.endswith(".html"):
            continue
        url = relpath_to_canonical_url(rel, root=root)
        if url and url in allowed_set and url not in seen:
            seen.add(url)
            collected.append(url)

    cur_sitemap = root / "sitemap.xml"
    if cur_sitemap.is_file():
        old_xml = git_output(["show", f"{before}:sitemap.xml"], root=root)
        if old_xml:
            try:
                old_urls = set(parse_sitemap_xml(old_xml))
                cur_urls = parse_sitemap_xml(cur_sitemap.read_text(encoding="utf-8"))
                for url in cur_urls:
                    if url not in old_urls and url in allowed_set and url not in seen:
                        seen.add(url)
                        collected.append(url)
            except ET.ParseError:
                pass

    return collected


def build_payload(urls: list[str]) -> dict[str, object]:
    return {
        "host": HOST,
        "key": INDEXNOW_KEY,
        "keyLocation": KEY_LOCATION,
        "urlList": urls,
    }


def wait_for_live_key(timeout_seconds: int) -> bool:
    if timeout_seconds <= 0:
        return True
    deadline = time.monotonic() + timeout_seconds
    while True:
        try:
            req = urllib.request.Request(
                KEY_LOCATION,
                headers={"User-Agent": "self-as-an-end-indexnow/1.0", "Cache-Control": "no-cache"},
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                body = resp.read().decode("utf-8", errors="replace").strip()
                if resp.status == 200 and body == INDEXNOW_KEY:
                    return True
        except Exception:
            pass
        if time.monotonic() >= deadline:
            return False
        time.sleep(5)


def submit_batches(urls: list[str], dry_run: bool = False) -> int:
    if not urls:
        print("IndexNow: 0 indexable URLs to submit.")
        return 0

    for idx in range(0, len(urls), BATCH_SIZE):
        batch = urls[idx : idx + BATCH_SIZE]
        payload = build_payload(batch)
        batch_label = f"batch {idx // BATCH_SIZE + 1} ({len(batch)} URLs)"
        if dry_run:
            print(f"[DRY-RUN] Would POST {batch_label} to {INDEXNOW_ENDPOINT}:")
            preview = dict(payload, urlList=batch[:5] + ([f"... (+{len(batch) - 5} more)"] if len(batch) > 5 else []))
            print(json.dumps(preview, ensure_ascii=False, indent=2))
            continue

        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            INDEXNOW_ENDPOINT,
            data=data,
            method="POST",
            headers={
                "Content-Type": "application/json; charset=utf-8",
                "User-Agent": "self-as-an-end-indexnow/1.0",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                print(f"IndexNow POST {batch_label} -> HTTP {resp.status}")
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace")[:300]
            print(f"IndexNow HTTP error on {batch_label}: HTTP {exc.code} {err_body}")
            return 1
        except urllib.error.URLError as exc:
            print(f"IndexNow network error on {batch_label}: {exc}")
            return 1
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--all", action="store_true", help="Submit all indexable URLs from sitemap.xml")
    parser.add_argument("--range", dest="git_range", default=None, help="Git revision range, e.g. HEAD~1..HEAD")
    parser.add_argument("--wait-for-key", type=int, default=0, help="Seconds to wait until live key file returns HTTP 200")
    parser.add_argument("--dry-run", action="store_true", help="Preview payload without network submission")
    args = parser.parse_args()

    if not KEY_FILE.is_file() or KEY_FILE.read_text(encoding="utf-8").strip() != INDEXNOW_KEY:
        raise SystemExit(f"Missing or invalid IndexNow key file: {KEY_FILE}")

    if args.all:
        urls = load_allowed_urls()
    else:
        urls = collect_changed_urls(git_range=args.git_range)

    if urls and not args.dry_run and args.wait_for_key > 0:
        if not wait_for_live_key(args.wait_for_key):
            print(f"IndexNow warning: {KEY_LOCATION} not yet live after {args.wait_for_key}s; skipping push.")
            return 0

    return submit_batches(urls, dry_run=args.dry_run)


if __name__ == "__main__":
    raise SystemExit(main())
