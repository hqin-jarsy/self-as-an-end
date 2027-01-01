#!/usr/bin/env python3
"""Generate and validate machine-readable metadata and standalone Chinese pages for self-as-an-end.net.

The site intentionally keeps its complete publication catalogue on one page (/ and /zh/).
This script treats papers.json as the catalogue source of truth and keeps each
paper's head metadata, standalone Chinese pages (/zh/papers/*.html and /zh/index.html),
and sitemap.xml synchronized with that catalogue.
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import re
import subprocess
import sys
from datetime import date
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET


ROOT = Path(__file__).resolve().parents[1]
BASE_URL = "https://self-as-an-end.net"
AUTHOR_NAME = "Han Qin"
AUTHOR_ALTERNATE_NAME = "秦汉"
AUTHOR_ORCID = "https://orcid.org/0009-0009-9583-0018"
AUTHOR_URL = f"{BASE_URL}/about.html"
AUTHOR_SAME_AS = [
    AUTHOR_ORCID,
    "https://philpeople.org/profiles/han-qin",
    "https://www.linkedin.com/in/han-qin-jarsy/",
]
LICENSE_URL = "https://creativecommons.org/licenses/by/4.0/"
CF_BEACON_TOKEN = "2406946f2663488dbd27f5fde7cd25ac"
METADATA_VERSION = "4"
START_MARKER = "<!-- SAE:machine-metadata:start -->"
END_MARKER = "<!-- SAE:machine-metadata:end -->"
NAV_START_MARKER = "<!-- SAE:paper-navigation:start -->"
NAV_END_MARKER = "<!-- SAE:paper-navigation:end -->"
STATIC_URLS = ["/", "/zh/", "/guide.html", "/framework.html", "/about.html", "/endacc.html"]
EXTRA_PAPERS = [
    {
        "num": "FS",
        "href": "papers/fixed-selected.html",
        "title": "Fixed and Selected: Four Essays on Higher-Order Structural Constraints",
        "doi": "",
        "subtitle": "固与选：高阶结构对低阶自由度的封闭",
        "lang": "EN / ZH",
    }
]

META_NAMES = {
    "description",
    "author",
    "sae:content_hash",
    "sae:metadata_version",
    "citation_title",
    "citation_author",
    "citation_publication_date",
    "citation_doi",
    "citation_abstract_html_url",
    "citation_pdf_url",
    "citation_keywords",
    "citation_language",
}
OG_PROPERTIES = {"og:type", "og:locale", "og:locale:alternate", "og:title", "og:description", "og:url"}
GENERIC_KEYWORDS = {"self-as-an-end", "sae", "han qin", "秦汉"}

CJK_RE = re.compile(r"[\u4e00-\u9fff]")
ABBREV_RE = re.compile(
    r"(?i:\b(?:e\.g|i\.e|cf|vs|fig|eq|prop|thm|cor|lem|def|dr|mr|mrs|ms|st|no|vol|pp|ch|sec|al|et al))\.$"
)

FALLBACK_ZH_SERIES: dict[str, str] = {
    "Foundational Papers": "基础论文系列",
    "Metaphysics Series": "形而上学系列",
    "Mathematical Foundations": "数学基础（ZFCρ 系列）",
    "Applied Series — Cosmological Physics": "应用系列：宇宙学与物理",
    "Life Cycle Table Series": "生命周期表系列",
    "The Human: A Relationship of Self with Self": "人：自我与自我的关系",
    "SAE Psychoanalysis Series": "SAE 精神分析系列",
    "Language Series": "语言系列",
    "AI Series (Tetralogy)": "人工智能系列",
    "AI Architecture Series": "AI 架构系列",
    "D Series — Chisel Sequence": "发展系列（D 系列：凿序列）",
    "Terrible T Series — Child Development & Subject Maturation": "Terrible T 系列：儿童发展与主体成熟",
    "HC Series — Vulnerability Taxonomy": "HC 系列：脆弱性分类学",
    "Temporal Arts Series — Chisel and Construct": "时间艺术系列：凿与构",
    "Applied Series — Mythology": "应用系列：神话学",
    "Civilization History Series": "文明史系列",
    "Other papers": "其他论文",
    "Supplemental works": "增补与合集",
}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--write", action="store_true", help="update paper metadata, Chinese pages, and sitemap.xml")
    mode.add_argument("--check", action="store_true", help="validate generated files without editing")
    return parser.parse_args()


def has_cjk(value: str) -> bool:
    return bool(CJK_RE.search(value or ""))


def load_catalogue() -> list[dict[str, Any]]:
    data = json.loads((ROOT / "papers.json").read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise ValueError("papers.json must contain a JSON array")

    # Some works intentionally appear in more than one section of the homepage.
    # The first entry contains the fuller bibliographic title in those cases.
    unique: dict[str, dict[str, Any]] = {}
    for item in data:
        href = str(item.get("href", ""))
        if href.startswith("papers/") and href.endswith(".html"):
            unique.setdefault(href, item)
    for item in EXTRA_PAPERS:
        unique.setdefault(item["href"], item)
    return list(unique.values())


def load_zenodo_metadata() -> dict[str, dict[str, Any]]:
    """Load the latest cached public metadata without making builds network-dependent."""
    path = ROOT / "data" / "zenodo-current.json"
    if not path.is_file():
        return {}
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}
    records = value.get("records", []) if isinstance(value, dict) else []
    return {
        str(record.get("href") or ""): record
        for record in records
        if isinstance(record, dict) and str(record.get("href") or "")
    }


ZENODO_METADATA = load_zenodo_metadata()


def attribute(tag: str, name: str) -> str | None:
    match = re.search(rf"\b{re.escape(name)}\s*=\s*([\"'])(.*?)\1", tag, re.I | re.S)
    return html.unescape(match.group(2)).strip() if match else None


def existing_meta(source: str, name: str) -> str | None:
    for tag in re.findall(r"<meta\b[^>]*>", source, re.I | re.S):
        if (attribute(tag, "name") or "").lower() == name.lower():
            return attribute(tag, "content")
    return None


def existing_json_ld(source: str) -> list[dict[str, Any]]:
    objects: list[dict[str, Any]] = []
    pattern = r"<script\b[^>]*type\s*=\s*([\"'])application/ld\+json\1[^>]*>(.*?)</script>"
    for match in re.finditer(pattern, source, re.I | re.S):
        try:
            value = json.loads(match.group(2))
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            objects.append(value)
        elif isinstance(value, list):
            objects.extend(item for item in value if isinstance(item, dict))
    return objects


def first_json_value(objects: list[dict[str, Any]], key: str) -> Any:
    for item in objects:
        value = item.get(key)
        if value:
            return value
    return None


def plain_text(fragment: str) -> str:
    fragment = re.sub(r"<(script|style)\b.*?</\1>", " ", fragment, flags=re.I | re.S)
    fragment = re.sub(r"<br\s*/?>", " ", fragment, flags=re.I)
    fragment = re.sub(r"<[^>]+>", " ", fragment)
    fragment = html.unescape(fragment)
    fragment = fragment.replace("**", "").replace("__", "")
    return re.sub(r"\s+", " ", fragment).strip()


def version_tokens(value: str) -> set[str]:
    """Return normalized explicit version labels such as V2 or V2.4."""
    return {token.upper() for token in re.findall(r"\bV\d+(?:\.\d+)?\b", value, re.I)}


def split_bilingual_heading(heading_html: str) -> tuple[str, str]:
    """Split an index.html tier/section heading into clean (English, Chinese) names."""
    spans = re.findall(r"<span\b[^>]*>(.*?)</span>", heading_html, re.I | re.S)
    without_spans = re.sub(r"<span\b[^>]*>.*?</span>", " ", heading_html, flags=re.I | re.S)
    en_part = plain_text(without_spans).strip(" ·—–-:")
    zh_candidates = [plain_text(s).strip(" ·—–-:") for s in spans if has_cjk(s)]
    zh_part = " · ".join(z for z in zh_candidates if z)
    if not zh_part and has_cjk(en_part):
        match = re.search(r"([\u4e00-\u9fff].*)$", en_part)
        if match:
            zh_part = match.group(1).strip()
            en_part = en_part[: match.start()].strip(" ·—–-:")
    if not zh_part:
        zh_part = FALLBACK_ZH_SERIES.get(en_part, en_part)
    return en_part, zh_part


def format_zh_domain(en_domain: str, zh_domain: str) -> str:
    num_match = re.match(r"^(\d+\.)\s*", en_domain)
    if num_match and not re.match(r"^\d+\.", zh_domain):
        return f"{num_match.group(1)} {zh_domain}"
    return zh_domain


def index_structure() -> tuple[dict[str, dict[str, Any]], dict[tuple[str, str, str], list[str]], list[dict[str, Any]]]:
    """Read the human catalogue hierarchy and series order from index.html."""
    source = (ROOT / "index.html").read_text(encoding="utf-8")
    block_pattern = re.compile(
        r"<div\b[^>]*class\s*=\s*([\"'])[^\"']*\btier-header\b[^\"']*\1[^>]*>.*?</div>"
        r"|<section\b[^>]*class\s*=\s*([\"'])[^\"']*\bpapers-section\b[^\"']*\2[^>]*>.*?</section>",
        re.I | re.S,
    )
    title_pattern = re.compile(
        r"<div\b[^>]*class\s*=\s*([\"'])[^\"']*\bpaper-title\b[^\"']*\1[^>]*>\s*"
        r"<a\b[^>]*href\s*=\s*([\"'])(papers/[^\"'#?]+\.html)\2[^>]*>(.*?)</a>",
        re.I | re.S,
    )

    current_domain = "Self-as-an-End Corpus"
    current_en_domain = "Self-as-an-End Corpus"
    current_zh_domain = "Self-as-an-End 论文库"
    current_anchor = "all-papers"
    current_zh_anchor = "tier-1"
    tier_index = 0
    section_index = 0

    locations: dict[str, dict[str, Any]] = {}
    groups: dict[tuple[str, str, str], list[str]] = {}
    tiers: list[dict[str, Any]] = []

    for match in block_pattern.finditer(source):
        block = match.group(0)
        opening = re.match(r"<[^>]+>", block, re.S)
        opening_tag = opening.group(0) if opening else ""
        classes = (attribute(opening_tag, "class") or "").split()

        if "tier-header" in classes:
            tier_index += 1
            heading = re.search(r"<h2\b[^>]*>(.*?)</h2>", block, re.I | re.S)
            if heading:
                current_domain = plain_text(heading.group(1))
                en_dom, zh_dom = split_bilingual_heading(heading.group(1))
                current_en_domain = en_dom or current_domain
                current_zh_domain = format_zh_domain(current_en_domain, zh_dom)
            current_anchor = attribute(opening_tag, "id") or current_anchor
            current_zh_anchor = f"tier-{tier_index}"
            # The Chinese half of an optional positioning note under the tier heading.
            note = re.search(r'<p class="tier-note">.*?<span lang="zh">(.*?)</span></p>', block, re.S)
            tiers.append(
                {
                    "id": current_zh_anchor,
                    "enDomain": current_en_domain,
                    "zhDomain": current_zh_domain,
                    "zhNote": plain_text(note.group(1)) if note else "",
                    "sections": [],
                }
            )
            continue

        section_index += 1
        sec_id = attribute(opening_tag, "id") or f"sec-{section_index}"
        section_heading = re.search(
            r"<div\b[^>]*class\s*=\s*([\"'])[^\"']*\bsection-header\b[^\"']*\1[^>]*>"
            r".*?<h2\b[^>]*>(.*?)</h2>",
            block,
            re.I | re.S,
        )
        if section_heading:
            series = plain_text(section_heading.group(2))
            en_series, zh_series = split_bilingual_heading(section_heading.group(2))
        else:
            series = "Other papers"
            en_series = "Other papers"
            zh_series = FALLBACK_ZH_SERIES["Other papers"]

        group_key = (current_domain, current_anchor, series)
        members = groups.setdefault(group_key, [])
        section_hrefs: list[str] = []

        for title_match in title_pattern.finditer(block):
            href = html.unescape(title_match.group(3)).strip()
            if href not in members:
                members.append(href)
            if href not in section_hrefs:
                section_hrefs.append(href)
            locations.setdefault(
                href,
                {
                    "domain": current_domain,
                    "enDomain": current_en_domain,
                    "zhDomain": current_zh_domain,
                    "anchor": current_anchor,
                    "zhAnchor": sec_id,
                    "tierId": current_zh_anchor,
                    "series": series,
                    "enSeries": en_series,
                    "zhSeries": zh_series,
                    "group": group_key,
                    "indexTitle": plain_text(title_match.group(4)),
                },
            )

        if section_hrefs:
            if not tiers:
                tiers.append(
                    {
                        "id": current_zh_anchor,
                        "enDomain": current_en_domain,
                        "zhDomain": current_zh_domain,
                        "sections": [],
                    }
                )
            tiers[-1]["sections"].append(
                {
                    "id": sec_id,
                    "enSeries": en_series,
                    "zhSeries": zh_series,
                    "hrefs": section_hrefs,
                }
            )

    return locations, groups, tiers


def extract_abstract(source: str) -> str | None:
    candidates: list[str] = []
    patterns = [
        r"<(?:div|section)\b[^>]*class\s*=\s*([\"'])[^\"']*\babstract(?:-box)?\b[^\"']*\1[^>]*>(.*?)</(?:div|section)>",
        r"<(?:div|section)\b[^>]*class\s*=\s*([\"'])[^\"']*\babstract(?:-box)?\b[^\"']*\1[^>]*>.*?<p\b[^>]*>(.*?)</p>",
        r"<h[1-4]\b[^>]*>\s*Abstract\s*</h[1-4]>(.*?)(?=<h[1-4]\b|</article>|</main>)",
    ]
    for pattern in patterns:
        match = re.search(pattern, source, re.I | re.S)
        if match:
            candidates.append(match.group(match.lastindex or 1))

    for candidate in candidates:
        paragraphs = re.findall(r"<p\b[^>]*>(.*?)</p>", candidate, re.I | re.S)
        pieces: list[str] = []
        for paragraph in paragraphs:
            text = plain_text(paragraph)
            if re.match(r"^(keywords?|关键词)\s*[:：]", text, re.I):
                break
            if text and text != "---":
                pieces.append(text)
        value = " ".join(pieces) if pieces else plain_text(candidate)
        value = re.split(r"\s+(?:Keywords?|关键词)\s*[:：]", value, maxsplit=1, flags=re.I)[0].strip()
        if len(value) >= 40:
            return value[:6000]
    return None


def extract_body_keywords(source: str) -> list[str]:
    """Read an explicit English Keywords line from the scholarly body."""
    body_match = re.search(r"<body\b.*?</body>", source, re.I | re.S)
    body = body_match.group(0) if body_match else source
    patterns = [
        r"<p\b[^>]*>(.*?)</p>",
        r"<div\b[^>]*class\s*=\s*([\"'])[^\"']*\bkeywords?\b[^\"']*\1[^>]*>(.*?)</div>",
    ]
    for pattern in patterns:
        for match in re.finditer(pattern, body, re.I | re.S):
            text = plain_text(match.group(match.lastindex or 1))
            label = re.match(r"^keywords?\s*[:：]?\s*(.+)$", text, re.I)
            if not label:
                continue
            value = label.group(1).strip()
            pieces = re.split(r"[;；]", value) if re.search(r"[;；]", value) else re.split(r"[,，]", value)
            keywords = keyword_list(pieces)
            if keywords:
                return keywords
    return []


def smart_description(value: str, limit: int = 230, min_sentence: int = 80) -> str:
    """Prefer complete sentence boundaries over mid-clause truncation."""
    value = re.sub(r"\s+", " ", value).strip()
    if len(value) <= limit:
        return value
    window = value[: limit + 1]

    best_end = -1
    for match in re.finditer(r"[。！？]|[.!?](?=\s|$)", window):
        end_idx = match.end()
        if end_idx < min_sentence:
            continue
        if window[match.start()] == "." and ABBREV_RE.search(window[:end_idx]):
            continue
        best_end = end_idx
    if best_end >= min_sentence:
        return window[:best_end].strip()

    clause_pos = -1
    for tok in ("；", "; ", " — ", "——", "：", ": ", "，", ", "):
        pos = window.rfind(tok)
        if pos >= int(limit * 0.62) and pos > clause_pos:
            clause_pos = pos
    if clause_pos >= int(limit * 0.62):
        return window[:clause_pos].rstrip(" ,;，。；：:—-") + "…"

    space_pos = window.rfind(" ")
    if space_pos >= int(limit * 0.62):
        return window[:space_pos].rstrip(" ,;，。；：:—-") + "…"
    return window[:limit].rstrip(" ,;，。；：:—-") + "…"


def english_display_title(title: str, location: dict[str, Any] | None) -> str:
    """Enrich short or single-concept titles with their series name for search clarity."""
    en_series = str((location or {}).get("enSeries") or "").strip()
    if (
        en_series
        and en_series not in ("Other papers", "Foundational Papers")
        and (len(title) < 32 or len(title.split()) <= 4)
        and en_series.casefold() not in title.casefold()
        and "zfcρ" not in title.casefold()
    ):
        return f"{title} — {en_series}"
    return title


def english_head_title(display_title: str) -> str:
    if "han qin" in display_title.casefold():
        return display_title
    return f"{display_title} — {AUTHOR_NAME} ({AUTHOR_ALTERNATE_NAME})"


def chinese_display_title(zh_title: str, location: dict[str, Any] | None) -> str:
    zh_series = str((location or {}).get("zhSeries") or "").strip()
    if (
        zh_series
        and zh_series not in ("其他论文", "增补与合集")
        and len(zh_title) <= 10
        and zh_series not in zh_title
    ):
        return f"{zh_title} — {zh_series}"
    return zh_title


def chinese_head_title(zh_display: str) -> str:
    if "秦汉" in zh_display:
        return zh_display
    return f"{zh_display} — {AUTHOR_ALTERNATE_NAME} ({AUTHOR_NAME})"


class _ZhContainerExtractor(HTMLParser):
    """Extract inner HTML of the Chinese container div (#lang-zh, #content-zh, or .lang-zh)."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.capturing = False
        self.depth = 0
        self.chunks: list[str] = []

    def _is_target(self, tag: str, attrs_dict: dict[str, str | None]) -> bool:
        if tag.lower() != "div":
            return False
        el_id = (attrs_dict.get("id") or "").strip()
        classes = (attrs_dict.get("class") or "").split()
        return el_id in ("lang-zh", "content-zh") or "lang-zh" in classes

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attrs_dict = {k.lower(): v for k, v in attrs}
        if not self.capturing:
            if self._is_target(tag, attrs_dict):
                self.capturing = True
                self.depth = 1
                return
        else:
            if tag.lower() == "div":
                self.depth += 1
            self.chunks.append(self.get_starttag_text())

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self.capturing:
            self.chunks.append(self.get_starttag_text())

    def handle_endtag(self, tag: str) -> None:
        if self.capturing:
            if tag.lower() == "div":
                self.depth -= 1
                if self.depth == 0:
                    self.capturing = False
                    return
            self.chunks.append(f"</{tag}>")

    def handle_data(self, data: str) -> None:
        if self.capturing:
            self.chunks.append(data)

    def handle_entityref(self, name: str) -> None:
        if self.capturing:
            self.chunks.append(f"&{name};")

    def handle_charref(self, name: str) -> None:
        if self.capturing:
            self.chunks.append(f"&#{name};")

    def handle_comment(self, data: str) -> None:
        if self.capturing:
            self.chunks.append(f"<!--{data}-->")


class _InnerHeaderStripper(HTMLParser):
    """Remove an inner <div class="paper-header">...</div> block using balanced div counting."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.skipping_depth = 0
        self.chunks: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self.skipping_depth > 0:
            if tag.lower() == "div":
                self.skipping_depth += 1
            return
        if tag.lower() == "div":
            attrs_dict = {k.lower(): (v or "") for k, v in attrs}
            classes = set(attrs_dict.get("class", "").split())
            if "paper-header" in classes or "paper-page-header" in classes:
                self.skipping_depth = 1
                return
        self.chunks.append(self.get_starttag_text())

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self.skipping_depth == 0:
            self.chunks.append(self.get_starttag_text())

    def handle_endtag(self, tag: str) -> None:
        if self.skipping_depth > 0:
            if tag.lower() == "div":
                self.skipping_depth -= 1
            return
        self.chunks.append(f"</{tag}>")

    def handle_data(self, data: str) -> None:
        if self.skipping_depth == 0:
            self.chunks.append(data)

    def handle_entityref(self, name: str) -> None:
        if self.skipping_depth == 0:
            self.chunks.append(f"&{name};")

    def handle_charref(self, name: str) -> None:
        if self.skipping_depth == 0:
            self.chunks.append(f"&#{name};")

    def handle_comment(self, data: str) -> None:
        if self.skipping_depth == 0:
            self.chunks.append(f"<!--{data}-->")


def extract_zh_inner(source: str) -> str:
    parser = _ZhContainerExtractor()
    parser.feed(source)
    return "".join(parser.chunks).strip()


def strip_inner_paper_header(zh_inner: str) -> str:
    stripper = _InnerHeaderStripper()
    stripper.feed(zh_inner)
    candidate = "".join(stripper.chunks).strip()
    if len(plain_text(candidate)) >= 80:
        return candidate
    return zh_inner


def extract_zh_title(item: dict[str, Any], source: str, zh_inner: str) -> str:
    subtitle = str(item.get("subtitle") or "").strip()
    if subtitle:
        if " — " in subtitle:
            left, right = subtitle.split(" — ", 1)
            left = left.strip()
            right = right.strip()
            if has_cjk(left):
                if (
                    has_cjk(right)
                    and len(subtitle) <= 110
                    and not re.search(
                        r"\b(This paper|Opens the|Continues the|Reads |Examines |Establishes |Proposes |Argues |Applies |Develops |Introduces |Volume )\b",
                        right,
                    )
                ):
                    return subtitle
                if len(left) <= 160:
                    return left
        elif has_cjk(subtitle) and len(subtitle) <= 160:
            return subtitle

    ph_match = re.search(
        r"<div\b[^>]*class\s*=\s*([\"'])[^\"']*\bpaper-(?:page-)?header\b[^\"']*\1[^>]*>(.*?)</div>",
        zh_inner,
        re.I | re.S,
    )
    if ph_match:
        h1_match = re.search(r"<h1\b[^>]*>(.*?)</h1>", ph_match.group(2), re.I | re.S)
        if h1_match:
            candidate = plain_text(h1_match.group(1))
            if has_cjk(candidate):
                return candidate

    header_match = re.search(
        r"<div\b[^>]*class\s*=\s*([\"'])[^\"']*\bpaper-(?:page-)?header\b[^\"']*\1[^>]*>(.*?)(?:<div\b[^>]*class\s*=\s*([\"'])[^\"']*\blang-tabs\b|<div\b[^>]*id\s*=\s*([\"'])(?:lang|content)-)",
        source,
        re.I | re.S,
    )
    header_html = header_match.group(2) if header_match else source[:4500]
    h1_outer = re.search(r"<h1\b[^>]*>(.*?)</h1>", header_html, re.I | re.S)
    if h1_outer:
        for span_match in re.finditer(r"<span\b[^>]*>(.*?)</span>", h1_outer.group(1), re.I | re.S):
            span_text = plain_text(span_match.group(1))
            if has_cjk(span_text) and "秦汉" not in span_text:
                return span_text
    for tag_match in re.finditer(r"<(?:div|p|h2)\b([^>]*)>(.*?)</(?:div|p|h2)>", header_html, re.I | re.S):
        attrs_str = tag_match.group(1)
        if re.search(r"paper-author|paper-doi|series-label|paper-badge|paper-series", attrs_str, re.I):
            continue
        txt = plain_text(tag_match.group(2))
        if has_cjk(txt) and "秦汉" not in txt and "DOI" not in txt and len(txt) <= 160:
            return txt
    return str(item.get("title") or "").strip()


def extract_zh_abstract(item: dict[str, Any], zh_inner: str) -> str:
    candidates: list[str] = []
    patterns = [
        r"<(?:div|section)\b[^>]*class\s*=\s*([\"'])[^\"']*\b(?:abstract(?:-box)?|note-box)\b[^\"']*\1[^>]*>(.*?)</(?:div|section)>",
        r"<h[1-4]\b[^>]*>\s*摘\s*要\s*</h[1-4]>(.*?)(?=<h[1-4]\b|<hr\b|$)",
    ]
    for pat in patterns:
        match = re.search(pat, zh_inner, re.I | re.S)
        if match:
            candidates.append(match.group(match.lastindex or 1))

    for cand in candidates:
        paras = re.findall(r"<p\b[^>]*>(.*?)</p>", cand, re.I | re.S)
        pieces: list[str] = []
        for p in paras:
            text = plain_text(p)
            if re.match(r"^(keywords?|关键词)\s*[:：]", text, re.I):
                break
            if text and text != "---":
                pieces.append(text)
        value = " ".join(pieces) if pieces else plain_text(cand)
        value = re.sub(r"^摘\s*要\s*[。.:：]?\s*", "", value).strip()
        value = re.split(r"\s*(?:Keywords?|关键词)\s*[:：]", value, maxsplit=1, flags=re.I)[0].strip()
        if len(value) >= 25 and has_cjk(value):
            return value[:6000]

    for p_match in re.finditer(r"<p\b[^>]*>(.*?)</p>", zh_inner, re.I | re.S):
        text = plain_text(p_match.group(1))
        abs_match = re.match(r"^摘\s*要\s*[。.:：]\s*(.+)$", text)
        if abs_match and len(abs_match.group(1)) >= 25:
            value = re.split(r"\s*(?:Keywords?|关键词)\s*[:：]", abs_match.group(1), maxsplit=1, flags=re.I)[0].strip()
            return value[:6000]

    pieces = []
    for p_match in re.finditer(r"<p\b[^>]*>(.*?)</p>", zh_inner, re.I | re.S):
        text = plain_text(p_match.group(1))
        if not text or len(text) < 20 or not has_cjk(text):
            continue
        if re.match(r"^(写作声明|作者|秦汉|Han Qin|ORCID|关键词|Keywords|Self-as-an-End 理论系列)", text, re.I):
            continue
        pieces.append(text)
        if len(" ".join(pieces)) >= 140:
            break
    if pieces:
        return " ".join(pieces)[:2000]

    subtitle = str(item.get("subtitle") or "").strip()
    return subtitle if has_cjk(subtitle) else str(item.get("title") or "").strip()


def clean_zh_body_html(zh_inner: str, known_paper_hrefs: set[str]) -> str:
    body = strip_inner_paper_header(zh_inner)
    # Normalize any body-level <h1> chapter headings to <h2> so each Chinese page has strictly one <h1>.
    body = re.sub(r"<h1(\b[^>]*)>(.*?)</h1>", r"<h2\1>\2</h2>", body, flags=re.I | re.S)

    def rewrite_href(match: re.Match[str]) -> str:
        quote = match.group(1)
        raw_url = match.group(2).strip()
        if raw_url.startswith(("http://", "https://", "mailto:", "#")):
            return match.group(0)
        m_paper = re.match(r"^(?:/|\.\./)?papers/([^\"'#?]+\.html)([#?].*)?$", raw_url)
        if m_paper:
            fname = m_paper.group(1)
            suffix = m_paper.group(2) or ""
            if f"papers/{fname}" in known_paper_hrefs:
                return f"href={quote}{fname}{suffix}{quote}"
            return f"href={quote}/papers/{fname}{suffix}{quote}"
        m_root = re.match(r"^\.\./(guide|framework|about|endacc)\.html([#?].*)?$", raw_url)
        if m_root:
            return f"href={quote}/{m_root.group(1)}.html{m_root.group(2) or ''}{quote}"
        if raw_url in ("../index.html", "/index.html"):
            return f"href={quote}/zh/{quote}"
        return match.group(0)

    body = re.sub(r"\bhref\s*=\s*([\"'])(.*?)\1", rewrite_href, body, flags=re.I | re.S)
    return body


def extract_head_extras(source: str) -> tuple[list[str], list[str], bool]:
    """Extract custom inline <style> blocks, MathJax <script> tags, and .long-paper flag."""
    head_match = re.search(r"<head\b[^>]*>(.*?)</head\s*>", source, re.I | re.S)
    head_html = head_match.group(1) if head_match else ""
    head_without_meta = re.sub(
        rf"{re.escape(START_MARKER)}.*?{re.escape(END_MARKER)}",
        "",
        head_html,
        flags=re.S,
    )
    styles = [m.group(0).strip() for m in re.finditer(r"<style\b[^>]*>.*?</style>", head_without_meta, re.I | re.S)]
    mathjax_scripts: list[str] = []
    for m in re.finditer(r"<script\b[^>]*>.*?</script>", head_without_meta, re.I | re.S):
        block = m.group(0).strip()
        if "mathjax" in block.lower():
            mathjax_scripts.append(block)
    is_long = bool(re.search(r'class\s*=\s*["\'][^"\']*\blong-paper\b', source, re.I))
    return styles, mathjax_scripts, is_long


def remove_managed_metadata(source: str) -> str:
    source = re.sub(
        rf"\s*{re.escape(START_MARKER)}.*?{re.escape(END_MARKER)}\s*",
        "\n",
        source,
        flags=re.S,
    )

    def keep_meta(match: re.Match[str]) -> str:
        tag = match.group(0)
        name = (attribute(tag, "name") or "").lower()
        prop = (attribute(tag, "property") or "").lower()
        return "" if name in META_NAMES or prop in OG_PROPERTIES else tag

    source = re.sub(r"<meta\b[^>]*>\s*", keep_meta, source, flags=re.I | re.S)
    source = re.sub(
        r"<link\b(?=[^>]*\brel\s*=\s*([\"'])canonical\1)[^>]*>\s*",
        "",
        source,
        flags=re.I | re.S,
    )
    source = re.sub(
        r"<link\b(?=[^>]*\brel\s*=\s*([\"'])alternate\1)(?=[^>]*\bhreflang\s*=)[^>]*>\s*",
        "",
        source,
        flags=re.I | re.S,
    )
    source = re.sub(
        r"<script\b[^>]*type\s*=\s*([\"'])application/ld\+json\1[^>]*>.*?</script>\s*",
        "",
        source,
        flags=re.I | re.S,
    )
    return source


def git_date(path: Path, oldest: bool = False) -> str | None:
    if not path.exists():
        return None
    relative = path.relative_to(ROOT).as_posix()
    if oldest:
        command = ["git", "log", "--follow", "--format=%cs", "--", relative]
    else:
        command = ["git", "log", "-1", "--format=%cs", "--", relative]
    try:
        result = subprocess.run(command, cwd=ROOT, text=True, capture_output=True, check=False, timeout=3)
    except subprocess.TimeoutExpired:
        return None
    dates = [line.strip() for line in result.stdout.splitlines() if line.strip()]
    if not dates:
        return None
    return dates[-1] if oldest else dates[0]


def normalize_date(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip().replace("/", "-")
    match = re.match(r"^(\d{4})(?:-(\d{1,2})(?:-(\d{1,2}))?)?", value)
    if not match:
        return None
    year, month, day = match.groups()
    if not month:
        return year
    if not day:
        return f"{year}-{int(month):02d}"
    return f"{year}-{int(month):02d}-{int(day):02d}"


def normalize_doi(value: Any) -> str:
    text = str(value or "").strip().lower()
    text = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", text)
    return text.rstrip("/.,; ")


def keyword_list(value: Any) -> list[str]:
    if isinstance(value, list):
        raw = value
    elif value:
        raw = re.split(r"[,;]", str(value))
    else:
        raw = []
    result: list[str] = []
    seen: set[str] = set()
    for item in raw:
        keyword = re.sub(r"\s+", " ", str(item or "")).strip()
        key = keyword.casefold()
        if keyword and key not in seen:
            result.append(keyword)
            seen.add(key)
    return result


def merged_keywords(zenodo_value: Any, previous_value: Any) -> list[str]:
    """Prefer author-curated Zenodo terms and retain two corpus identifiers."""
    keywords = keyword_list(zenodo_value) or keyword_list(previous_value)
    seen = {value.casefold() for value in keywords}
    for value in ("Self-as-an-End", "SAE"):
        if value.casefold() not in seen:
            keywords.append(value)
            seen.add(value.casefold())
    return keywords or ["Self-as-an-End", "SAE"]


def topic_keywords(keywords: list[str]) -> list[str]:
    """Return descriptive English/transliterated terms for Schema.org about."""
    return [
        value
        for value in keywords
        if value.casefold() not in GENERIC_KEYWORDS and re.search(r"[A-Za-z]", value)
    ][:16]


def language_codes(value: Any) -> list[str]:
    text = str(value or "").upper()
    codes: list[str] = []
    if "EN" in text:
        codes.append("en")
    if "ZH" in text:
        codes.append("zh-Hans")
    return codes or ["en", "zh-Hans"]


def previous_metadata(source: str) -> dict[str, Any]:
    objects = existing_json_ld(source)
    return {
        "title": existing_meta(source, "citation_title") or first_json_value(objects, "headline"),
        "description": existing_meta(source, "description"),
        "abstract": first_json_value(objects, "abstract"),
        "datePublished": existing_meta(source, "citation_publication_date")
        or first_json_value(objects, "datePublished"),
        "dateModified": first_json_value(objects, "dateModified"),
        "doi": existing_meta(source, "citation_doi"),
        "keywords": existing_meta(source, "keywords") or first_json_value(objects, "keywords"),
        "contentHash": existing_meta(source, "sae:content_hash"),
        "metadataVersion": existing_meta(source, "sae:metadata_version"),
        "license": first_json_value(objects, "license"),
    }


def content_fingerprint(source: str) -> str:
    """Hash substantive body markup while ignoring formatting-only whitespace."""
    body_match = re.search(r"<body\b.*", source, re.I | re.S)
    hash_source = body_match.group(0) if body_match else source
    hash_source = hash_source.replace("\r\n", "\n").replace("\r", "\n")
    hash_source = re.sub(r"[ \t]+\n", "\n", hash_source)
    hash_source = re.sub(r"\n[ \t]*\n+", "\n", hash_source)
    hash_source = re.sub(r"10\.5281/zenodo\.\d+", "10.5281/zenodo.<record>", hash_source, flags=re.I)
    return hashlib.sha256(hash_source.encode("utf-8")).hexdigest()


def metadata_for(
    item: dict[str, Any],
    source: str,
    path: Path,
    location: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], str]:
    previous = previous_metadata(source)
    stripped = remove_managed_metadata(source)
    content_hash = content_fingerprint(stripped)

    title = str(previous["title"] or item.get("title") or path.stem).strip()
    display_title = english_display_title(title, location)
    head_title = english_head_title(display_title)

    zh_inner = extract_zh_inner(stripped)
    has_zh = bool(zh_inner and len(plain_text(zh_inner)) >= 40)
    zh_title = extract_zh_title(item, stripped, zh_inner) if has_zh else ""
    zh_display = chinese_display_title(zh_title, location) if has_zh else ""
    zh_head = chinese_head_title(zh_display) if has_zh else ""
    zh_abstract = extract_zh_abstract(item, zh_inner) if has_zh else ""
    status_note = str(item.get("statusNote") or "").strip()
    if status_note and zh_abstract:
        zh_abstract_full = f"框架状态说明：{status_note} 原始摘要：{zh_abstract}"
    else:
        zh_abstract_full = zh_abstract
    zh_description = smart_description(zh_abstract, limit=165, min_sentence=45) if has_zh else ""

    subtitle = str(item.get("subtitle") or "").strip()
    alternative_title = zh_title or (subtitle.split(" — ", 1)[0].strip() if subtitle else "")
    if len(alternative_title) > 240 or alternative_title == title:
        alternative_title = ""

    abstract = (
        extract_abstract(source)
        or str(previous["abstract"] or "")
        or str(previous["description"] or "")
        or subtitle
        or title
    )
    if status_note:
        abstract = f"Framework status note: {status_note} Original abstract: {abstract}"
    description = smart_description(abstract, limit=230, min_sentence=80)

    doi = str(item.get("doi") or previous["doi"] or "").strip()
    zenodo = ZENODO_METADATA.get(str(item.get("href") or ""), {})
    if zenodo and normalize_doi(zenodo.get("concept_doi")) != normalize_doi(doi):
        zenodo = {}

    published = (
        normalize_date(zenodo.get("first_publication_date"))
        or normalize_date(previous["datePublished"])
        or git_date(path, oldest=True)
        or str(date.today().year)
    )
    modified_candidates = [
        value
        for value in (
            normalize_date(zenodo.get("latest_publication_date")),
            normalize_date(previous["dateModified"]),
        )
        if value
    ]
    if modified_candidates:
        modified = max(modified_candidates)
    else:
        modified = git_date(path) or date.today().isoformat()
    if previous["metadataVersion"] == METADATA_VERSION and previous["contentHash"] != content_hash:
        modified = date.today().isoformat()

    keywords = merged_keywords(
        item.get("keywords") or zenodo.get("keywords") or extract_body_keywords(source),
        previous["keywords"],
    )

    canonical = f"{BASE_URL}/{item['href']}"
    zh_href = f"zh/{item['href']}" if has_zh else ""
    zh_canonical = f"{BASE_URL}/{zh_href}" if has_zh else ""
    license_url = previous["license"] or LICENSE_URL

    data: dict[str, Any] = {
        "title": title,
        "displayTitle": display_title,
        "headTitle": head_title,
        "alternativeTitle": alternative_title,
        "abstract": abstract,
        "description": description,
        "doi": doi,
        "published": published,
        "modified": modified,
        "keywords": keywords,
        "topics": topic_keywords(keywords),
        "canonical": canonical,
        "hasZh": has_zh,
        "zhHref": zh_href,
        "zhCanonical": zh_canonical,
        "zhTitle": zh_title,
        "zhDisplayTitle": zh_display,
        "zhHeadTitle": zh_head,
        "zhAbstract": zh_abstract_full,
        "zhSnippet": smart_description(zh_abstract, limit=115, min_sentence=35) if has_zh else "",
        "zhDescription": zh_description,
        "zhInner": zh_inner,
        "languages": language_codes(item.get("lang")),
        "contentHash": content_hash,
        "license": license_url,
        "status": str(item.get("status") or "").strip(),
        "statusNote": status_note,
        "latestVersionDoi": str(zenodo.get("latest_version_doi") or "").strip(),
        "version": str(zenodo.get("version") or zenodo.get("version_count") or "").strip(),
        "citationPdfUrl": str(zenodo.get("citation_pdf_url") or "").strip(),
    }
    return data, stripped


def json_ld(data: dict[str, Any], location: dict[str, Any] | None = None, *, chinese: bool = False) -> dict[str, Any]:
    if chinese:
        series_name = location["zhSeries"] if location else "Self-as-an-End 中文论文库"
        series_url = f"{BASE_URL}/zh/#{location['zhAnchor']}" if location else f"{BASE_URL}/zh/"
        corpus_name = "Self-as-an-End 中文论文库"
        corpus_url = f"{BASE_URL}/zh/"
        headline = data["zhTitle"]
        alt_headline = data["title"] if data["title"] != data["zhTitle"] else ""
        desc = data["zhDescription"]
        abstract = data["zhAbstract"]
        url = data["zhCanonical"]
        in_lang: Any = "zh-Hans"
        article_section = location["zhSeries"] if location else ""
    else:
        series_name = location["series"] if location else "Self-as-an-End Corpus"
        series_url = f"{BASE_URL}/#{location['anchor']}" if location else BASE_URL
        corpus_name = "Self-as-an-End Corpus"
        corpus_url = BASE_URL
        headline = data["title"]
        alt_headline = data["alternativeTitle"]
        desc = data["description"]
        abstract = data["abstract"]
        url = data["canonical"]
        in_lang = data["languages"]
        article_section = location["series"] if location else ""

    series: dict[str, Any] = {
        "@type": "CreativeWorkSeries",
        "name": series_name,
        "url": series_url,
    }
    if location:
        series["isPartOf"] = {
            "@type": "CreativeWorkSeries",
            "name": corpus_name,
            "url": corpus_url,
        }

    result: dict[str, Any] = {
        "@context": "https://schema.org",
        "@type": "ScholarlyArticle",
        "headline": headline,
        "description": desc,
        "abstract": abstract,
        "author": {
            "@type": "Person",
            "name": AUTHOR_NAME,
            "alternateName": AUTHOR_ALTERNATE_NAME,
            "url": AUTHOR_URL,
            "sameAs": AUTHOR_SAME_AS,
        },
        "datePublished": data["published"],
        "dateModified": data["modified"],
        "url": url,
        "mainEntityOfPage": url,
        "isPartOf": series,
        "keywords": data["keywords"],
        "inLanguage": in_lang,
    }
    if article_section:
        result["articleSection"] = article_section
    if data["topics"]:
        result["about"] = [{"@type": "Thing", "name": value} for value in data["topics"]]
    if alt_headline:
        result["alternativeHeadline"] = alt_headline
    if data["doi"]:
        identifiers: list[dict[str, str]] = [
            {
                "@type": "PropertyValue",
                "propertyID": "DOI",
                "value": data["doi"],
            }
        ]
        if data["latestVersionDoi"] and normalize_doi(data["latestVersionDoi"]) != normalize_doi(data["doi"]):
            identifiers.append(
                {
                    "@type": "PropertyValue",
                    "propertyID": "Zenodo version DOI",
                    "value": data["latestVersionDoi"],
                }
            )
        result["identifier"] = identifiers
        result["sameAs"] = f"https://doi.org/{data['doi']}"
        result["publisher"] = {"@type": "Organization", "name": "Zenodo", "url": "https://zenodo.org"}
    if data["version"]:
        result["version"] = data["version"]
    if data["citationPdfUrl"]:
        result["encoding"] = {
            "@type": "MediaObject",
            "contentUrl": data["citationPdfUrl"],
            "encodingFormat": "application/pdf",
        }
    if data["license"]:
        result["license"] = data["license"]
    if data["status"]:
        result["creativeWorkStatus"] = data["status"]
    if data["statusNote"]:
        result["comment"] = {
            "@type": "Comment",
            "text": data["statusNote"],
            "url": f"{BASE_URL}/framework.html",
        }
    return result


def breadcrumb_json(data: dict[str, Any], location: dict[str, Any] | None, *, chinese: bool = False) -> dict[str, Any]:
    if chinese:
        elements: list[dict[str, Any]] = [
            {
                "@type": "ListItem",
                "position": 1,
                "name": "Self-as-an-End 中文论文库",
                "item": f"{BASE_URL}/zh/",
            }
        ]
        if location:
            elements.append(
                {
                    "@type": "ListItem",
                    "position": 2,
                    "name": location["zhDomain"],
                    "item": f"{BASE_URL}/zh/#{location['tierId']}",
                }
            )
        elements.append(
            {
                "@type": "ListItem",
                "position": len(elements) + 1,
                "name": data["zhTitle"],
                "item": data["zhCanonical"],
            }
        )
    else:
        elements = [
            {
                "@type": "ListItem",
                "position": 1,
                "name": "Self-as-an-End Paper Library",
                "item": f"{BASE_URL}/",
            }
        ]
        if location:
            elements.append(
                {
                    "@type": "ListItem",
                    "position": 2,
                    "name": location["domain"],
                    "item": f"{BASE_URL}/#{location['anchor']}",
                }
            )
        elements.append(
            {
                "@type": "ListItem",
                "position": len(elements) + 1,
                "name": data["title"],
                "item": data["canonical"],
            }
        )
    return {
        "@context": "https://schema.org",
        "@type": "BreadcrumbList",
        "itemListElement": elements,
    }


def escape_attr(value: Any) -> str:
    return html.escape(str(value), quote=True)


def metadata_block(data: dict[str, Any], location: dict[str, Any] | None = None, *, chinese: bool = False) -> str:
    if chinese:
        lines = [
            f"  {START_MARKER}",
            f'  <meta name="sae:metadata_version" content="{METADATA_VERSION}">',
            f'  <meta name="description" content="{escape_attr(data["zhDescription"])}">',
            f'  <meta name="author" content="{AUTHOR_ALTERNATE_NAME} ({AUTHOR_NAME})">',
            '  <meta property="og:type" content="article">',
            '  <meta property="og:locale" content="zh_CN">',
            '  <meta property="og:locale:alternate" content="en_US">',
            f'  <meta property="og:title" content="{escape_attr(data["zhDisplayTitle"])}">',
            f'  <meta property="og:description" content="{escape_attr(data["zhDescription"])}">',
            f'  <meta property="og:url" content="{data["zhCanonical"]}">',
            f'  <link rel="canonical" href="{data["zhCanonical"]}">',
            f'  <link rel="alternate" hreflang="zh-Hans" href="{data["zhCanonical"]}">',
            f'  <link rel="alternate" hreflang="en" href="{data["canonical"]}">',
            f'  <link rel="alternate" hreflang="x-default" href="{data["canonical"]}">',
            f'  <meta name="citation_title" content="{escape_attr(data["zhTitle"])}">',
            '  <meta name="citation_author" content="Qin, Han">',
            f'  <meta name="citation_publication_date" content="{data["published"]}">',
            '  <meta name="citation_language" content="zh">',
        ]
        if data["doi"]:
            lines.append(f'  <meta name="citation_doi" content="{escape_attr(data["doi"])}">')
        if data["citationPdfUrl"]:
            lines.append(f'  <meta name="citation_pdf_url" content="{escape_attr(data["citationPdfUrl"])}">')
        lines.extend(
            [
                f'  <meta name="citation_abstract_html_url" content="{data["zhCanonical"]}">',
                f'  <meta name="citation_keywords" content="{escape_attr("; ".join(data["keywords"]))}">',
                '  <script type="application/ld+json">',
                "  " + json.dumps(json_ld(data, location, chinese=True), ensure_ascii=False, indent=2).replace("\n", "\n  "),
                "  </script>",
                '  <script type="application/ld+json">',
                "  "
                + json.dumps(breadcrumb_json(data, location, chinese=True), ensure_ascii=False, indent=2).replace("\n", "\n  "),
                "  </script>",
                f"  {END_MARKER}",
            ]
        )
        return "\n".join(lines)

    lines = [
        f"  {START_MARKER}",
        f'  <meta name="sae:metadata_version" content="{METADATA_VERSION}">',
        f'  <meta name="sae:content_hash" content="{data["contentHash"]}">',
        f'  <meta name="description" content="{escape_attr(data["description"])}">',
        f'  <meta name="author" content="{AUTHOR_NAME} ({AUTHOR_ALTERNATE_NAME})">',
        '  <meta property="og:type" content="article">',
        '  <meta property="og:locale" content="en_US">',
    ]
    if data["hasZh"]:
        lines.append('  <meta property="og:locale:alternate" content="zh_CN">')
    lines.extend(
        [
            f'  <meta property="og:title" content="{escape_attr(data["displayTitle"])}">',
            f'  <meta property="og:description" content="{escape_attr(data["description"])}">',
            f'  <meta property="og:url" content="{data["canonical"]}">',
            f'  <link rel="canonical" href="{data["canonical"]}">',
        ]
    )
    if data["hasZh"]:
        lines.extend(
            [
                f'  <link rel="alternate" hreflang="en" href="{data["canonical"]}">',
                f'  <link rel="alternate" hreflang="zh-Hans" href="{data["zhCanonical"]}">',
                f'  <link rel="alternate" hreflang="x-default" href="{data["canonical"]}">',
            ]
        )
    lines.extend(
        [
            f'  <meta name="citation_title" content="{escape_attr(data["title"])}">',
            '  <meta name="citation_author" content="Qin, Han">',
            f'  <meta name="citation_publication_date" content="{data["published"]}">',
        ]
    )
    if data["doi"]:
        lines.append(f'  <meta name="citation_doi" content="{escape_attr(data["doi"])}">')
    if data["citationPdfUrl"]:
        lines.append(f'  <meta name="citation_pdf_url" content="{escape_attr(data["citationPdfUrl"])}">')
    lines.extend(
        [
            f'  <meta name="citation_abstract_html_url" content="{data["canonical"]}">',
            f'  <meta name="citation_keywords" content="{escape_attr("; ".join(data["keywords"]))}">',
            '  <script type="application/ld+json">',
            "  " + json.dumps(json_ld(data, location), ensure_ascii=False, indent=2).replace("\n", "\n  "),
            "  </script>",
            '  <script type="application/ld+json">',
            "  " + json.dumps(breadcrumb_json(data, location), ensure_ascii=False, indent=2).replace("\n", "\n  "),
            "  </script>",
            f"  {END_MARKER}",
        ]
    )
    return "\n".join(lines)


def remove_managed_navigation(source: str) -> str:
    source = re.sub(
        rf"\s*{re.escape(NAV_START_MARKER)}.*?{re.escape(NAV_END_MARKER)}\s*",
        "\n",
        source,
        flags=re.S,
    )
    source = re.sub(
        r"\s*<div\b[^>]*class\s*=\s*([\"'])[^\"']*\bseries-nav\b[^\"']*\1[^>]*>.*?</div>\s*",
        "\n",
        source,
        flags=re.I | re.S,
    )
    return source


def navigation_block(
    item: dict[str, Any],
    data: dict[str, Any],
    location: dict[str, Any] | None,
    groups: dict[tuple[str, str, str], list[str]],
    titles: dict[str, str],
    *,
    chinese: bool = False,
) -> str:
    previous_href = ""
    next_href = ""

    if location:
        members = groups.get(location["group"], [])
        if item["href"] in members:
            position = members.index(item["href"])
            if position > 0:
                previous_href = members[position - 1]
            if position + 1 < len(members):
                next_href = members[position + 1]

    slug_name = Path(item["href"]).name
    published_year = str(data["published"])[:4]
    doi = str(data["doi"] or "").strip()

    if chinese:
        zh_domain = location["zhDomain"] if location else "Self-as-an-End 中文论文库"
        zh_series = location["zhSeries"] if location else FALLBACK_ZH_SERIES["Supplemental works"]
        zh_anchor = location["zhAnchor"] if location else "all-papers"

        def zh_neighbor(href: str, relation: str, arrow: str) -> str:
            if not href:
                return ""
            n_title = html.unescape(titles.get(href, Path(href).stem))
            label = "系列上一篇" if relation == "previous" else "系列下一篇"
            rel_value = "prev" if relation == "previous" else "next"
            return (
                f'    <a class="paper-neighbor paper-neighbor-{relation}" href="{escape_attr(Path(href).name)}" rel="{rel_value}">\n'
                f'      <span>{arrow} {label}</span>\n'
                f'      <strong>{escape_attr(n_title)}</strong>\n'
                "    </a>"
            )

        neighbors = "\n".join(
            val
            for val in (
                zh_neighbor(previous_href, "previous", "←"),
                zh_neighbor(next_href, "next", "→"),
            )
            if val
        )
        neighbor_block = f'  <div class="paper-neighbors">\n{neighbors}\n  </div>\n' if neighbors else ""
        citation = f"秦汉 / Qin, Han ({published_year}). 《{data['zhTitle']}》 ({data['title']}). Self-as-an-End 理论系列."
        doi_line = ""
        if doi:
            citation += f" https://doi.org/{doi}"
            doi_line = f'<a href="https://doi.org/{escape_attr(doi)}" target="_blank" rel="noopener">DOI 记录</a><span aria-hidden="true"> · </span>'
        return "\n".join(
            [
                NAV_START_MARKER,
                '<aside class="paper-navigation" aria-label="论文导航与引用">',
                '  <nav class="paper-breadcrumbs" aria-label="面包屑导航">',
                '    <a href="/zh/">中文论文库</a><span aria-hidden="true">›</span>',
                f'    <a href="/zh/#{escape_attr(zh_anchor)}">{escape_attr(zh_domain)}</a><span aria-hidden="true">›</span>',
                f'    <span>{escape_attr(zh_series)}</span><span aria-hidden="true">·</span>',
                f'    <a href="/papers/{escape_attr(slug_name)}" hreflang="en" lang="en">English Edition</a>',
                "  </nav>",
                neighbor_block.rstrip(),
                '  <details class="paper-citation">',
                "    <summary>引用本文 / Cite this paper</summary>",
                f"    <p>{escape_attr(citation)}</p>",
                f'    <p class="paper-citation-links">{doi_line}<a href="{data["zhCanonical"]}">中文规范网址</a><span aria-hidden="true"> · </span><a href="{data["canonical"]}" hreflang="en">English URL</a></p>',
                "  </details>",
                '  <p class="paper-essay-link">更想读散文与文学批评？访问姊妹站 <a href="https://nondubito.net/" target="_blank" rel="noopener">Non Dubito (nondubito.net)</a>。</p>',
                "</aside>",
                NAV_END_MARKER,
            ]
        ).replace("\n\n", "\n")

    domain = location["domain"] if location else "Self-as-an-End Corpus"
    series = location["series"] if location else "Supplemental works"
    anchor = location["anchor"] if location else "all-papers"

    def neighbor(href: str, relation: str, arrow: str) -> str:
        if not href:
            return ""
        title = html.unescape(titles.get(href, Path(href).stem))
        label = "Previous in series / 上一篇" if relation == "previous" else "Next in series / 下一篇"
        rel_value = "prev" if relation == "previous" else "next"
        return (
            f'    <a class="paper-neighbor paper-neighbor-{relation}" href="{escape_attr(Path(href).name)}" rel="{rel_value}">\n'
            f'      <span>{arrow} {label}</span>\n'
            f'      <strong>{escape_attr(title)}</strong>\n'
            "    </a>"
        )

    neighbors = "\n".join(
        value
        for value in (
            neighbor(previous_href, "previous", "←"),
            neighbor(next_href, "next", "→"),
        )
        if value
    )
    neighbor_block = f'  <div class="paper-neighbors">\n{neighbors}\n  </div>\n' if neighbors else ""
    citation = f"Qin, Han ({published_year}). {data['title']}. Self-as-an-End Theory Series."
    doi_line = ""
    if doi:
        citation += f" https://doi.org/{doi}"
        doi_line = f'<a href="https://doi.org/{escape_attr(doi)}" target="_blank" rel="noopener">DOI record</a><span aria-hidden="true"> · </span>'
    canonical = data["canonical"]
    zh_breadcrumb_link = (
        f'<span aria-hidden="true">·</span>\n    <a href="../zh/papers/{escape_attr(slug_name)}" hreflang="zh-Hans" lang="zh-Hans">中文版</a>'
        if data["hasZh"]
        else ""
    )
    zh_cite_link = (
        f'<span aria-hidden="true"> · </span><a href="{data["zhCanonical"]}" hreflang="zh-Hans" lang="zh-Hans">中文独立页</a>'
        if data["hasZh"]
        else ""
    )

    return "\n".join(
        [
            NAV_START_MARKER,
            '<aside class="paper-navigation" aria-label="Paper navigation and citation">',
            '  <nav class="paper-breadcrumbs" aria-label="Breadcrumb">',
            '    <a href="../index.html">Paper library / 论文库</a><span aria-hidden="true">›</span>',
            f'    <a href="../index.html#{escape_attr(anchor)}">{escape_attr(domain)}</a><span aria-hidden="true">›</span>',
            f'    <span>{escape_attr(series)}</span>{zh_breadcrumb_link}',
            "  </nav>",
            neighbor_block.rstrip(),
            '  <details class="paper-citation">',
            "    <summary>Cite this paper / 引用本文</summary>",
            f"    <p>{escape_attr(citation)}</p>",
            f'    <p class="paper-citation-links">{doi_line}<a href="{canonical}">Canonical URL</a>{zh_cite_link}</p>',
            "  </details>",
            '  <p class="paper-essay-link">Prefer essays? / 更想读散文？ Visit <a href="https://nondubito.net/" target="_blank" rel="noopener">Non Dubito</a> for multilingual essays and literary writing.</p>',
            "</aside>",
            NAV_END_MARKER,
        ]
    ).replace("\n\n", "\n")


def insert_navigation(source: str, block: str) -> str:
    footer = re.search(r"<footer\b", source, re.I)
    if footer:
        position = footer.start()
    else:
        closings = list(re.finditer(r"</(?:main|article)\s*>", source, re.I))
        position = closings[-1].end() if closings else source.lower().rfind("</body>")
        if position < 0:
            raise ValueError("paper page has no navigation insertion point")
    return source[:position].rstrip() + "\n" + block + "\n" + source[position:].lstrip()


def update_head_title(stripped: str, head_title: str) -> str:
    """Update <title> strictly inside <head> without touching <body>."""
    head_end = re.search(r"</head\s*>", stripped, re.I)
    if not head_end:
        return stripped
    head_slice = stripped[: head_end.start()]
    rest_slice = stripped[head_end.start() :]
    escaped_title = html.escape(head_title)
    if re.search(r"<title\b[^>]*>.*?</title>", head_slice, re.I | re.S):
        head_slice = re.sub(
            r"<title\b[^>]*>.*?</title>",
            lambda _m: f"<title>{escaped_title}</title>",
            head_slice,
            count=1,
            flags=re.I | re.S,
        )
    else:
        head_slice = head_slice.rstrip() + f"\n  <title>{escaped_title}</title>\n"
    return head_slice + rest_slice


def render_paper(
    item: dict[str, Any],
    source: str,
    path: Path,
    location: dict[str, Any] | None = None,
    groups: dict[tuple[str, str, str], list[str]] | None = None,
    titles: dict[str, str] | None = None,
) -> tuple[str, dict[str, Any]]:
    source = remove_managed_navigation(source)
    data, stripped = metadata_for(item, source, path, location)
    if not re.search(r"</head\s*>", stripped, re.I):
        raise ValueError(f"{path.relative_to(ROOT)} has no closing </head>")
    stripped = update_head_title(stripped, data["headTitle"])
    replacement = "\n" + metadata_block(data, location) + "\n</head>"
    rendered = re.sub(r"\s*</head\s*>", lambda _match: replacement, stripped, count=1, flags=re.I)
    rendered = insert_navigation(
        rendered,
        navigation_block(item, data, location, groups or {}, titles or {}),
    )
    return rendered, data


def render_zh_paper(
    item: dict[str, Any],
    source: str,
    data: dict[str, Any],
    location: dict[str, Any] | None,
    groups: dict[tuple[str, str, str], list[str]],
    zh_titles: dict[str, str],
    known_paper_hrefs: set[str],
) -> str:
    styles, mathjax_scripts, is_long = extract_head_extras(source)
    cleaned_body = clean_zh_body_html(data["zhInner"], known_paper_hrefs)
    slug_name = Path(item["href"]).name
    zh_domain = location["zhDomain"] if location else "Self-as-an-End 中文论文库"
    zh_series = location["zhSeries"] if location else FALLBACK_ZH_SERIES["Supplemental works"]
    published_year = str(data["published"])[:4]
    doi = str(data["doi"] or "").strip()
    if doi:
        doi_html = f'DOI: <a href="https://doi.org/{escape_attr(doi)}" target="_blank" rel="noopener">{escape_attr(doi)}</a> &nbsp;·&nbsp; CC BY 4.0'
    else:
        doi_html = "CC BY 4.0"

    en_subtitle_line = ""
    if data["title"] and data["title"] != data["zhTitle"]:
        en_subtitle_line = (
            f'      <div class="paper-subtitle" style="font-size:0.94rem; color:var(--mid); margin:0.35rem 0 0.9rem;" lang="en">'
            f'{html.escape(data["title"])}</div>\n'
        )

    head_extras: list[str] = []
    for script_tag in mathjax_scripts:
        head_extras.append("  " + script_tag)
    for style_tag in styles:
        head_extras.append("  " + style_tag)
    extras_block = ("\n" + "\n".join(head_extras)) if head_extras else ""

    nav_html = navigation_block(item, data, location, groups, zh_titles, chinese=True)
    article_class = "paper-page long-paper" if is_long else "paper-page"

    return (
        "<!DOCTYPE html>\n"
        '<html lang="zh-Hans">\n'
        "<head>\n"
        '  <meta charset="UTF-8">\n'
        '  <link rel="icon" href="/favicon.svg" type="image/svg+xml">\n'
        '  <link rel="icon" href="/favicon.ico" sizes="any">\n'
        '  <link rel="apple-touch-icon" href="/favicon.svg">\n'
        '  <meta name="viewport" content="width=device-width, initial-scale=1.0">\n'
        f'  <title>{html.escape(data["zhHeadTitle"])}</title>\n'
        '  <link rel="stylesheet" href="/style.css">'
        f"{extras_block}\n"
        f"{metadata_block(data, location, chinese=True)}\n"
        "</head>\n"
        "<body>\n"
        '<a class="skip-link" href="#main-content">跳至正文</a>\n'
        "<header>\n"
        '  <div class="header-inner">\n'
        '    <a href="/zh/" class="site-title">Self-as-an-End</a>\n'
        '    <nav aria-label="主导航">\n'
        '      <a href="/zh/">中文论文库</a>\n'
        '      <a href="/guide.html">阅读导引</a>\n'
        '      <a href="/framework.html">框架参考</a>\n'
        '      <a href="/about.html">关于作者</a>\n'
        f'      <a href="/papers/{escape_attr(slug_name)}" hreflang="en" lang="en">English</a>\n'
        '      <a href="/llms.txt" class="nav-ai">For AI</a>\n'
        "    </nav>\n"
        "  </div>\n"
        "</header>\n"
        '<main id="main-content">\n'
        f'  <article class="{article_class}">\n'
        '    <div class="paper-page-header">\n'
        f'      <div class="series-label">{html.escape(zh_domain)} &nbsp;·&nbsp; {html.escape(zh_series)}</div>\n'
        f'      <h1>{html.escape(data["zhTitle"])}</h1>\n'
        f"{en_subtitle_line}"
        f'      <div class="paper-author">秦汉 (Han Qin) &nbsp;·&nbsp; ORCID: <a href="{AUTHOR_ORCID}" target="_blank" rel="noopener">0009-0009-9583-0018</a> &nbsp;·&nbsp; {html.escape(published_year)}</div>\n'
        f'      <div class="paper-doi">{doi_html}</div>\n'
        "    </div>\n"
        '    <div class="lang-tabs" role="navigation" aria-label="语言版本切换">\n'
        f'      <a class="lang-tab" href="/papers/{escape_attr(slug_name)}" hreflang="en" lang="en">EN</a>\n'
        '      <span class="lang-tab active" aria-current="page">中文</span>\n'
        "    </div>\n"
        '    <div id="lang-zh" class="lang-content active" lang="zh-Hans" style="display:block">\n'
        f"{cleaned_body}\n"
        "    </div>\n"
        "  </article>\n"
        "</main>\n"
        f"{nav_html}\n"
        "<footer>\n"
        '  <div class="footer-inner">\n'
        '    <span class="footer-copy">© 2026 秦汉 (Han Qin) · CC BY 4.0</span>\n'
        '    <div class="footer-links">\n'
        '      <a href="/zh/">中文论文库</a>\n'
        '      <a href="/" hreflang="en" lang="en">English Library</a>\n'
        '      <a href="/framework.html">框架参考</a>\n'
        '      <a href="/llms.txt">AI 索引</a>\n'
        '      <a href="https://nondubito.net/" target="_blank" rel="noopener">散文 — Non Dubito</a>\n'
        '      <a href="/about.html">关于作者</a>\n'
        "    </div>\n"
        "  </div>\n"
        "</footer>\n"
        f'<!-- Cloudflare Web Analytics --><script defer src="https://static.cloudflareinsights.com/beacon.min.js" data-cf-beacon=\'{{"token": "{CF_BEACON_TOKEN}"}}\'></script><!-- End Cloudflare Web Analytics -->\n'
        "</body>\n"
        "</html>\n"
    )


def render_zh_index(
    catalogue: list[dict[str, Any]],
    paper_data: dict[str, dict[str, Any]],
    tiers: list[dict[str, Any]],
) -> str:
    items_by_href = {item["href"]: item for item in catalogue}
    rendered_hrefs: set[str] = set()
    total_zh = sum(1 for item in catalogue if paper_data[item["href"]]["hasZh"])

    toc_links = "\n".join(
        f'    <div class="path"><a href="#{escape_attr(tier["id"])}"><strong>{html.escape(tier["zhDomain"])}</strong></a></div>'
        for tier in tiers
    )

    sections_out: list[str] = []
    for tier in tiers:
        sections_out.append(
            f'<div class="tier-header" id="{escape_attr(tier["id"])}">\n'
            f'  <h2>{html.escape(tier["zhDomain"])} <span style="font-size:0.75em; font-weight:400; color:#888;" lang="en">{html.escape(tier["enDomain"])}</span></h2>\n'
            + (f'  <p class="tier-note">{html.escape(tier["zhNote"])}</p>\n' if tier["zhNote"] else "")
            + "</div>"
        )
        for sec in tier["sections"]:
            paper_rows: list[str] = []
            for href in sec["hrefs"]:
                pdata = paper_data.get(href)
                item = items_by_href.get(href)
                if not pdata or not item or not pdata["hasZh"]:
                    continue
                rendered_hrefs.add(href)
                slug_name = Path(href).name
                num = str(item.get("num") or "").strip()
                doi = str(pdata.get("doi") or "").strip()
                doi_span = f'<span class="doi">DOI: {html.escape(doi)}</span>' if doi else ""
                snippet = pdata["zhSnippet"]
                sub_parts = []
                if pdata["title"] and pdata["title"] != pdata["zhTitle"]:
                    sub_parts.append(pdata["title"])
                if snippet and snippet != pdata["zhTitle"]:
                    sub_parts.append(snippet)
                sub_line = " — ".join(sub_parts)
                paper_rows.append(
                    '    <div class="paper-item">\n'
                    f'      <span class="paper-num">{html.escape(num)}</span>\n'
                    '      <div class="paper-info">\n'
                    f'        <div class="paper-title"><a href="papers/{escape_attr(slug_name)}">{html.escape(pdata["zhTitle"])}</a></div>\n'
                    f'        <div class="paper-subtitle">{html.escape(sub_line)}</div>\n'
                    '        <div class="paper-meta">\n'
                    f"          {doi_span}\n"
                    f'          <a class="lang" href="/papers/{escape_attr(slug_name)}" hreflang="en" lang="en" style="text-decoration:none;">EN / 双语页</a>\n'
                    "        </div>\n"
                    "      </div>\n"
                    "    </div>"
                )
            if paper_rows:
                en_sec_span = (
                    f' <span style="font-size:0.72em; font-weight:400; color:#777;" lang="en">{html.escape(sec["enSeries"])}</span>'
                    if sec["enSeries"] != sec["zhSeries"]
                    else ""
                )
                sections_out.append(
                    f'<section id="{escape_attr(sec["id"])}" class="papers-section">\n'
                    '  <div class="section-header">\n'
                    f'    <h3>{html.escape(sec["zhSeries"])}{en_sec_span}</h3>\n'
                    "  </div>\n"
                    '  <div class="paper-list">\n'
                    + "\n".join(paper_rows)
                    + "\n  </div>\n"
                    "</section>"
                )

    extras = [
        item
        for item in catalogue
        if item["href"] not in rendered_hrefs and paper_data[item["href"]]["hasZh"]
    ]
    if extras:
        extra_rows: list[str] = []
        for item in extras:
            href = item["href"]
            pdata = paper_data[href]
            slug_name = Path(href).name
            num = str(item.get("num") or "").strip()
            sub_line = " — ".join(x for x in (pdata["title"], pdata["zhSnippet"]) if x)
            extra_rows.append(
                '    <div class="paper-item">\n'
                f'      <span class="paper-num">{html.escape(num)}</span>\n'
                '      <div class="paper-info">\n'
                f'        <div class="paper-title"><a href="papers/{escape_attr(slug_name)}">{html.escape(pdata["zhTitle"])}</a></div>\n'
                f'        <div class="paper-subtitle">{html.escape(sub_line)}</div>\n'
                '        <div class="paper-meta">\n'
                f'          <a class="lang" href="/papers/{escape_attr(slug_name)}" hreflang="en" lang="en" style="text-decoration:none;">EN / 双语页</a>\n'
                "        </div>\n"
                "      </div>\n"
                "    </div>"
            )
        sections_out.append(
            '<section id="sec-supplemental" class="papers-section">\n'
            '  <div class="section-header">\n'
            '    <h3>增补与合集 <span style="font-size:0.72em; font-weight:400; color:#777;" lang="en">Supplemental Works</span></h3>\n'
            "  </div>\n"
            '  <div class="paper-list">\n'
            + "\n".join(extra_rows)
            + "\n  </div>\n"
            "</section>"
        )

    zh_site_ld = {
        "@context": "https://schema.org",
        "@type": "CollectionPage",
        "name": "Self-as-an-End 理论系列（中文论文库）",
        "url": f"{BASE_URL}/zh/",
        "inLanguage": "zh-Hans",
        "author": {
            "@type": "Person",
            "name": AUTHOR_NAME,
            "alternateName": AUTHOR_ALTERNATE_NAME,
            "url": AUTHOR_URL,
            "sameAs": AUTHOR_SAME_AS,
        },
        "description": f"秦汉（Han Qin）Self-as-an-End（SAE，自我目的）理论系列完整中文论文目录：承接康德批判哲学方法，展开“非”、凿构循环与 1DD–16DD 序列，收录十二个领域共 {total_zh} 篇独立中文学术论文与随笔。",
    }
    zh_desc = (
        f"秦汉（Han Qin）Self-as-an-End（SAE，自我目的）理论系列完整中文论文目录："
        f"承接康德批判哲学方法，展开“非”、凿构循环与 1DD–16DD 序列，涵盖哲学、主体侧、关系侧、制度侧、"
        f"数学哲学（ZFCρ）、物理、热力学、生物、AI 与人文社科共 {total_zh} 篇中文论文。"
    )

    return (
        "<!DOCTYPE html>\n"
        '<html lang="zh-Hans">\n'
        "<head>\n"
        '  <meta charset="UTF-8">\n'
        '  <link rel="icon" href="/favicon.svg" type="image/svg+xml">\n'
        '  <link rel="icon" href="/favicon.ico" sizes="any">\n'
        '  <link rel="apple-touch-icon" href="/favicon.svg">\n'
        '  <meta name="viewport" content="width=device-width, initial-scale=1.0">\n'
        "  <title>Self-as-an-End 理论系列（中文论文库）— 秦汉 (Han Qin)</title>\n"
        f'  <meta name="description" content="{escape_attr(zh_desc)}">\n'
        '  <meta name="author" content="秦汉 (Han Qin)">\n'
        '  <meta property="og:type" content="website">\n'
        '  <meta property="og:locale" content="zh_CN">\n'
        '  <meta property="og:locale:alternate" content="en_US">\n'
        '  <meta property="og:title" content="Self-as-an-End 理论系列（中文论文库）— 秦汉 (Han Qin)">\n'
        f'  <meta property="og:description" content="{escape_attr(zh_desc)}">\n'
        f'  <meta property="og:url" content="{BASE_URL}/zh/">\n'
        f'  <link rel="canonical" href="{BASE_URL}/zh/">\n'
        f'  <link rel="alternate" hreflang="zh-Hans" href="{BASE_URL}/zh/">\n'
        f'  <link rel="alternate" hreflang="en" href="{BASE_URL}/">\n'
        f'  <link rel="alternate" hreflang="x-default" href="{BASE_URL}/">\n'
        '  <link rel="stylesheet" href="/style.css">\n'
        '  <script type="application/ld+json">\n'
        "  " + json.dumps(zh_site_ld, ensure_ascii=False, indent=2).replace("\n", "\n  ") + "\n"
        "  </script>\n"
        "  <style>\n"
        "    .tier-header { margin: 3.5rem 0 0.5rem; padding: 0.5rem 1.5rem 0.6rem; background: #f0f0f8; border-left: 4px solid #2c2c8c; border-radius: 0 4px 4px 0; }\n"
        "    .tier-header h2 { margin: 0; font-size: 1.15rem; color: #1a1a4a; letter-spacing: 0.03em; }\n"
        "    .tier-note { margin: 0.6rem 0 0; font-size: 0.9rem; line-height: 1.7; color: #444; }\n"
        "    .section-header h3 { font-family: var(--sans); font-size: 0.85rem; font-weight: 700; letter-spacing: 0.06em; color: var(--mid); }\n"
        "    .reading-nav { max-width: 860px; margin: 2rem auto 0; padding: 1.4rem 2rem 1.5rem; background: #f7f7fb; border: 1px solid #dddde8; border-radius: 6px; }\n"
        "    .reading-nav h2 { margin: 0 0 0.85rem; font-size: 1rem; color: #1a1a4a; letter-spacing: 0.04em; font-weight: 700; font-family: var(--sans); }\n"
        "    .reading-nav-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(220px, 1fr)); gap: 0.5rem 1.5rem; margin-bottom: 0.8rem; }\n"
        "    .reading-nav-grid .path a { font-size: 0.9rem; color: #2c2c8c; text-decoration: none; }\n"
        "    .reading-nav-grid .path a:hover { text-decoration: underline; }\n"
        "    .sae-positioning { margin: 0 0 1.4rem; padding: 0.9rem 1.25rem; background: #f4f4fc; border-left: 3px solid #2c2c8c; border-radius: 0 4px 4px 0; font-size: 0.97rem; line-height: 1.75; color: #1a1a3a; }\n"
        "    .before-framework { margin: 0 0 1.8rem; padding-bottom: 1.8rem; border-bottom: 1px solid #ddd; }\n"
        "    .before-framework h2 { margin: 0 0 1rem; font-size: 1.25rem; font-weight: normal; line-height: 1.35; color: #1a1a1a; }\n"
        "  </style>\n"
        "</head>\n"
        "<body>\n"
        '<a class="skip-link" href="#main-content">跳至正文</a>\n'
        "<header>\n"
        '  <div class="header-inner">\n'
        '    <a href="/zh/" class="site-title">Self-as-an-End</a>\n'
        '    <nav aria-label="主导航">\n'
        '      <a href="#start-here">领域导航</a>\n'
        '      <a href="/guide.html">阅读导引</a>\n'
        '      <a href="/framework.html">框架参考</a>\n'
        '      <a href="/about.html">关于作者</a>\n'
        '      <a href="/" hreflang="en" lang="en">English</a>\n'
        '      <a href="/llms.txt" class="nav-ai">For AI</a>\n'
        "    </nav>\n"
        "  </div>\n"
        "</header>\n"
        '<main id="main-content">\n'
        '<section class="hero">\n'
        '  <div class="hero-inner">\n'
        "    <h1>Self-as-an-End 理论系列 · 中文论文库</h1>\n"
        '    <p class="author">秦汉 (Han Qin) &nbsp;·&nbsp; 独立研究者</p>\n'
        '    <div class="entry-points" role="navigation" aria-label="阅读起点">\n'
        '      <a class="entry-point" href="papers/paper1.html">\n'
        '        <span class="entry-label">体系起点</span>\n'
        "        <strong>基础论文 1《系统、涌现与人的条件》</strong>\n"
        "        <small>整个体系的思考从这里开始；接着读基础论文 2、3，再读方法论总论。</small>\n"
        "      </a>\n"
        '      <a class="entry-point" href="papers/sae-essays-1.html">\n'
        '        <span class="entry-label">无专业背景入口</span>\n'
        "        <strong>《有朋友问 · 卷一》随笔集</strong>\n"
        "        <small>从日常问题出发进入“人是目的”的核心关切。</small>\n"
        "      </a>\n"
        '      <a class="entry-point" href="/">\n'
        '        <span class="entry-label">English &amp; Search</span>\n'
        "        <strong>英文主目录与全文检索</strong>\n"
        "        <small>切换至英文主站或使用跨语种关键词检索工具。</small>\n"
        "      </a>\n"
        "    </div>\n"
        '    <p class="essay-access">\n'
        "      <span>更想读散文与文学批评？</span>\n"
        '      <a href="https://nondubito.net/" target="_blank" rel="noopener">访问姊妹站 Non Dubito</a>\n'
        '      <span class="essay-note">多语种散文、古典重读与思想随笔收录于 nondubito.net。</span>\n'
        "    </p>\n"
        '    <div class="intro">\n'
        '      <section class="before-framework" aria-labelledby="before-framework-title">\n'
        '        <h2 id="before-framework-title">写在框架之前</h2>\n'
        "        <p>这里收录的是我的哲学思考。它从若干公设出发，因此也可能在公设、推论和应用的任何一层出错。我仍然选择把它们写下来并公开，不是因为这个体系已经完成，而是因为写作对我而言是一种祈祷：向一个不欠我回应的对象认真说话。</p>\n"
        '        <p style="margin-top:0.85rem;">我能负责的，是把前提说清，把论证展开，把尚未解决的问题留下，并让写下来的东西接受反驳与修正。它是否被理解、拒绝、继承，或者被人和机器带往别处，不由我规定。我不能保证自己正确，但仍愿意认真思考；不能保证被听见，但仍愿意把话说得诚实。</p>\n'
        "      </section>\n"
        '      <div class="sae-positioning">\n'
        "        <p>SAE 在哲学史坐标里的自我定位是：SAE 不是新哲学，也不是康德的应用或继承者，而是康德批判哲学方法在 21 世纪条件下的继续展开。其核心追问是：主体在什么条件下能够作为目的本身存在，而不被还原为系统中的手段？</p>\n"
        "      </div>\n"
        "    </div>\n"
        "  </div>\n"
        "</section>\n"
        '<div class="reading-nav" id="start-here">\n'
        f"  <h2>十二领域总览（共 {total_zh} 篇独立中文页）</h2>\n"
        '  <div class="reading-nav-grid">\n'
        f"{toc_links}\n"
        "  </div>\n"
        "</div>\n"
        + "\n".join(sections_out)
        + "\n</main>\n"
        "<footer>\n"
        '  <div class="footer-inner">\n'
        '    <span class="footer-copy">© 2026 秦汉 (Han Qin) · CC BY 4.0</span>\n'
        '    <div class="footer-links">\n'
        '      <a href="/" hreflang="en" lang="en">English Library</a>\n'
        '      <a href="/guide.html">Reading Guide</a>\n'
        '      <a href="/framework.html">Framework</a>\n'
        '      <a href="/llms.txt">AI Index</a>\n'
        '      <a href="https://nondubito.net/" target="_blank" rel="noopener">Essays — Non Dubito</a>\n'
        '      <a href="/about.html">About</a>\n'
        "    </div>\n"
        "  </div>\n"
        "</footer>\n"
        f'<!-- Cloudflare Web Analytics --><script defer src="https://static.cloudflareinsights.com/beacon.min.js" data-cf-beacon=\'{{"token": "{CF_BEACON_TOKEN}"}}\'></script><!-- End Cloudflare Web Analytics -->\n'
        "</body>\n"
        "</html>\n"
    )


def existing_sitemap_lastmods() -> dict[str, str]:
    path = ROOT / "sitemap.xml"
    if not path.is_file():
        return {}
    try:
        tree = ET.parse(path)
    except (ET.ParseError, OSError):
        return {}
    result: dict[str, str] = {}
    for url_el in tree.getroot():
        loc = ""
        lastmod = ""
        for child in url_el:
            if child.tag.endswith("loc") and child.text:
                loc = child.text.strip()
            elif child.tag.endswith("lastmod") and child.text:
                lastmod = child.text.strip()
        if loc and lastmod:
            result[loc] = lastmod
    return result


def static_lastmod(relative_url: str, previous_lastmods: dict[str, str]) -> str:
    if relative_url == "/":
        target = ROOT / "index.html"
    elif relative_url == "/zh/":
        target = ROOT / "zh" / "index.html"
    else:
        target = ROOT / relative_url.lstrip("/")
    full_url = BASE_URL + relative_url
    return (
        git_date(target)
        or previous_lastmods.get(full_url)
        or git_date(ROOT / "index.html")
        or previous_lastmods.get(f"{BASE_URL}/")
        or date.today().isoformat()
    )


def render_sitemap(catalogue: list[dict[str, Any]], paper_data: dict[str, dict[str, Any]]) -> str:
    previous_lastmods = existing_sitemap_lastmods()
    ET.register_namespace("", "http://www.sitemaps.org/schemas/sitemap/0.9")
    namespace = "{http://www.sitemaps.org/schemas/sitemap/0.9}"
    root = ET.Element(namespace + "urlset")
    for relative_url in STATIC_URLS:
        url = ET.SubElement(root, namespace + "url")
        ET.SubElement(url, namespace + "loc").text = BASE_URL + relative_url
        ET.SubElement(url, namespace + "lastmod").text = static_lastmod(relative_url, previous_lastmods)
    for item in catalogue:
        href = item["href"]
        pdata = paper_data[href]
        url = ET.SubElement(root, namespace + "url")
        ET.SubElement(url, namespace + "loc").text = f"{BASE_URL}/{href}"
        ET.SubElement(url, namespace + "lastmod").text = pdata["modified"]
        if pdata["hasZh"]:
            zh_url = ET.SubElement(root, namespace + "url")
            ET.SubElement(zh_url, namespace + "loc").text = pdata["zhCanonical"]
            ET.SubElement(zh_url, namespace + "lastmod").text = pdata["modified"]
    ET.indent(root, space="  ")
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(root, encoding="unicode") + "\n"


def validate(catalogue: list[dict[str, Any]]) -> list[str]:
    errors: list[str] = []
    expected_files = {item["href"] for item in catalogue}
    actual_files = {path.relative_to(ROOT).as_posix() for path in (ROOT / "papers").glob("*.html")}
    locations, groups, tiers = index_structure()
    titles = {item["href"]: str(item.get("title") or "") for item in catalogue}
    extra_hrefs = {item["href"] for item in EXTRA_PAPERS}

    unlisted_files = sorted(actual_files - expected_files)
    if unlisted_files:
        errors.append(
            f"papers/ contains {len(unlisted_files)} HTML file(s) absent from papers.json and the explicit supplemental whitelist: "
            + ", ".join(unlisted_files)
        )

    paper_data: dict[str, dict[str, Any]] = {}
    sources_by_href: dict[str, str] = {}

    for item in catalogue:
        path = ROOT / item["href"]
        if not path.is_file():
            errors.append(f"missing paper file: {item['href']}")
            continue
        source = path.read_text(encoding="utf-8")
        sources_by_href[item["href"]] = source
        canonical = f"{BASE_URL}/{item['href']}"
        location = locations.get(item["href"])
        if not location and item["href"] not in extra_hrefs:
            errors.append(f"{item['href']}: missing from the human paper catalogue in index.html")
        if location and version_tokens(location["indexTitle"]) != version_tokens(str(item.get("title") or "")):
            errors.append(f"{item['href']}: version label differs between index.html and papers.json")
        try:
            rendered, generated_data = render_paper(item, source, path, location, groups, titles)
            paper_data[item["href"]] = generated_data
            if rendered != source:
                errors.append(f"{item['href']}: generated metadata is out of date; run with --write")
        except ValueError as exc:
            errors.append(str(exc))
            generated_data = {}
        for required in ("citation_title", "citation_author", "citation_publication_date"):
            if not existing_meta(source, required):
                errors.append(f"{item['href']}: missing {required}")
        if version_tokens(existing_meta(source, "citation_title") or "") != version_tokens(str(item.get("title") or "")):
            errors.append(f"{item['href']}: citation title version differs from papers.json")
        if existing_meta(source, "citation_abstract_html_url") != canonical:
            errors.append(f"{item['href']}: citation URL does not match canonical URL")
        zenodo = ZENODO_METADATA.get(item["href"], {})
        zenodo_keywords = keyword_list(zenodo.get("keywords"))
        page_keywords = keyword_list(existing_meta(source, "citation_keywords"))
        if zenodo_keywords and {value.casefold() for value in page_keywords}.issubset(GENERIC_KEYWORDS):
            errors.append(f"{item['href']}: Zenodo has paper-specific keywords but the page has only generic keywords")
        exact_published = normalize_date(zenodo.get("first_publication_date"))
        if exact_published and existing_meta(source, "citation_publication_date") != exact_published:
            errors.append(f"{item['href']}: citation publication date does not match the first Zenodo publication")
        if zenodo.get("citation_pdf_url") and existing_meta(source, "citation_pdf_url") != zenodo["citation_pdf_url"]:
            errors.append(f"{item['href']}: citation PDF URL does not match the current Zenodo version")
        if not re.search(rf"<link\b[^>]*rel=[\"']canonical[\"'][^>]*href=[\"']{re.escape(canonical)}[\"']", source, re.I):
            errors.append(f"{item['href']}: missing or incorrect canonical link")
        objects = existing_json_ld(source)
        scholarly = [value for value in objects if value.get("@type") == "ScholarlyArticle"]
        breadcrumbs = [value for value in objects if value.get("@type") == "BreadcrumbList"]
        if len(scholarly) != 1:
            errors.append(f"{item['href']}: expected exactly one valid ScholarlyArticle JSON-LD object")
        elif scholarly[0].get("url") != canonical:
            errors.append(f"{item['href']}: JSON-LD URL does not match canonical URL")
        elif scholarly[0].get("license") != LICENSE_URL:
            errors.append(f"{item['href']}: JSON-LD license does not match the corpus policy")
        else:
            author = scholarly[0].get("author") or {}
            author_same_as = author.get("sameAs") if isinstance(author, dict) else []
            if isinstance(author_same_as, str):
                author_same_as = [author_same_as]
            if not isinstance(author, dict) or author.get("url") != AUTHOR_URL:
                errors.append(f"{item['href']}: JSON-LD author URL does not identify the canonical author page")
            elif not set(AUTHOR_SAME_AS).issubset(set(author_same_as or [])):
                errors.append(f"{item['href']}: JSON-LD author identity links are incomplete")
            if location and scholarly[0].get("articleSection") != location["series"]:
                errors.append(f"{item['href']}: JSON-LD articleSection does not match the site catalogue")
            if generated_data.get("topics") and not scholarly[0].get("about"):
                errors.append(f"{item['href']}: JSON-LD is missing paper-specific about topics")
        if len(breadcrumbs) != 1:
            errors.append(f"{item['href']}: expected exactly one valid BreadcrumbList JSON-LD object")

    # Validate standalone Chinese paper pages and /zh/index.html
    zh_titles = {href: pdata["zhTitle"] for href, pdata in paper_data.items() if pdata.get("hasZh")}
    expected_zh_files = {pdata["zhHref"] for pdata in paper_data.values() if pdata.get("hasZh")}
    zh_papers_dir = ROOT / "zh" / "papers"
    actual_zh_files = (
        {path.relative_to(ROOT).as_posix() for path in zh_papers_dir.glob("*.html")}
        if zh_papers_dir.is_dir()
        else set()
    )
    unlisted_zh = sorted(actual_zh_files - expected_zh_files)
    if unlisted_zh:
        errors.append(f"zh/papers/ contains {len(unlisted_zh)} uncatalogued HTML file(s): " + ", ".join(unlisted_zh[:10]))

    for item in catalogue:
        pdata = paper_data.get(item["href"])
        if not pdata or not pdata.get("hasZh"):
            continue
        zh_path = ROOT / pdata["zhHref"]
        if not zh_path.is_file():
            errors.append(f"missing standalone Chinese paper file: {pdata['zhHref']}")
            continue
        zh_actual = zh_path.read_text(encoding="utf-8")
        expected_zh_html = render_zh_paper(
            item,
            sources_by_href[item["href"]],
            pdata,
            locations.get(item["href"]),
            groups,
            zh_titles,
            expected_files,
        )
        if zh_actual != expected_zh_html:
            errors.append(f"{pdata['zhHref']}: generated Chinese page is out of date; run with --write")
        h1_count = len(re.findall(r"<h1\b", zh_actual, re.I))
        if h1_count != 1:
            errors.append(f"{pdata['zhHref']}: expected exactly 1 <h1>, found {h1_count}")

    zh_index_path = ROOT / "zh" / "index.html"
    if not zh_index_path.is_file():
        errors.append("missing Chinese catalogue hub: zh/index.html")
    elif len(paper_data) == len(catalogue):
        expected_zh_index = render_zh_index(catalogue, paper_data, tiers)
        if zh_index_path.read_text(encoding="utf-8") != expected_zh_index:
            errors.append("zh/index.html: generated Chinese catalogue hub is out of date; run with --write")

    framework = (ROOT / "framework.html").read_text(encoding="utf-8")
    for match in re.finditer(
        r"<a\b[^>]*href\s*=\s*([\"'])(papers/[^\"'#?]+\.html)\1[^>]*>(.*?)</a>",
        framework,
        re.I | re.S,
    ):
        href = html.unescape(match.group(2))
        anchor_versions = version_tokens(plain_text(match.group(3)))
        catalogue_versions = version_tokens(titles.get(href, ""))
        if anchor_versions and anchor_versions != catalogue_versions:
            errors.append(f"{href}: version label in framework.html differs from papers.json")

    expected_urls = {BASE_URL + rel for rel in STATIC_URLS}
    expected_urls.update(f"{BASE_URL}/{item['href']}" for item in catalogue)
    expected_urls.update(pdata["zhCanonical"] for pdata in paper_data.values() if pdata.get("hasZh"))
    try:
        tree = ET.parse(ROOT / "sitemap.xml")
        actual_urls = {element.text or "" for element in tree.getroot().iter() if element.tag.endswith("loc")}
        missing = sorted(expected_urls - actual_urls)
        unexpected = sorted(actual_urls - expected_urls)
        if missing:
            errors.append(f"sitemap.xml is missing {len(missing)} expected URL(s)")
        if unexpected:
            errors.append(f"sitemap.xml contains {len(unexpected)} unexpected URL(s)")
    except (ET.ParseError, OSError) as exc:
        errors.append(f"invalid sitemap.xml: {exc}")

    robots = (ROOT / "robots.txt").read_text(encoding="utf-8")
    for user_agent in ("OAI-SearchBot", "GPTBot", "Claude-SearchBot", "ClaudeBot", "Google-Extended", "Applebot-Extended", "CCBot"):
        if not re.search(rf"^User-agent:\s*{re.escape(user_agent)}\s*$", robots, re.I | re.M):
            errors.append(f"robots.txt is missing the explicit {user_agent} policy")

    try:
        tdm_rules = json.loads((ROOT / ".well-known" / "tdmrep.json").read_text(encoding="utf-8"))
        if not isinstance(tdm_rules, list) or not any(
            isinstance(rule, dict)
            and rule.get("location") == "/"
            and rule.get("tdm-reservation") == 0
            for rule in tdm_rules
        ):
            errors.append("tdmrep.json does not permit site-wide text and data mining")
    except (json.JSONDecodeError, OSError) as exc:
        errors.append(f"invalid .well-known/tdmrep.json: {exc}")
    return errors


def main() -> int:
    args = parse_args()
    catalogue = load_catalogue()
    locations, groups, tiers = index_structure()
    titles = {item["href"]: str(item.get("title") or "") for item in catalogue}
    expected_files = {item["href"] for item in catalogue}

    if args.write:
        paper_data: dict[str, dict[str, Any]] = {}
        sources_by_href: dict[str, str] = {}
        changed_en = 0
        for item in catalogue:
            path = ROOT / item["href"]
            if not path.is_file():
                raise FileNotFoundError(item["href"])
            source = path.read_text(encoding="utf-8")
            rendered, data = render_paper(
                item,
                source,
                path,
                locations.get(item["href"]),
                groups,
                titles,
            )
            paper_data[item["href"]] = data
            sources_by_href[item["href"]] = rendered
            if rendered != source:
                path.write_text(rendered, encoding="utf-8")
                changed_en += 1

        zh_papers_dir = ROOT / "zh" / "papers"
        zh_papers_dir.mkdir(parents=True, exist_ok=True)
        zh_titles = {href: pdata["zhTitle"] for href, pdata in paper_data.items() if pdata.get("hasZh")}
        changed_zh = 0
        for item in catalogue:
            pdata = paper_data[item["href"]]
            if not pdata.get("hasZh"):
                continue
            zh_path = ROOT / pdata["zhHref"]
            zh_html = render_zh_paper(
                item,
                sources_by_href[item["href"]],
                pdata,
                locations.get(item["href"]),
                groups,
                zh_titles,
                expected_files,
            )
            if not zh_path.is_file() or zh_path.read_text(encoding="utf-8") != zh_html:
                zh_path.write_text(zh_html, encoding="utf-8")
                changed_zh += 1

        zh_index_path = ROOT / "zh" / "index.html"
        zh_index_html = render_zh_index(catalogue, paper_data, tiers)
        if not zh_index_path.is_file() or zh_index_path.read_text(encoding="utf-8") != zh_index_html:
            zh_index_path.write_text(zh_index_html, encoding="utf-8")

        sitemap = render_sitemap(catalogue, paper_data)
        sitemap_path = ROOT / "sitemap.xml"
        if sitemap_path.read_text(encoding="utf-8") != sitemap:
            sitemap_path.write_text(sitemap, encoding="utf-8")

        total_urls = len(STATIC_URLS) + len(catalogue) + len(zh_titles)
        print(
            f"Updated {changed_en} English paper(s), {changed_zh} Chinese paper(s), and zh/index.html; "
            f"sitemap has {total_urls} URLs."
        )

    errors = validate(catalogue)
    if errors:
        for error in errors:
            print(f"ERROR: {error}", file=sys.stderr)
        return 1
    print(f"Metadata validation passed for {len(catalogue)} English and standalone Chinese paper URLs.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
