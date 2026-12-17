#!/usr/bin/env python3
"""Price-Error & Hidden Clearance Sniper.

Monitors public RSS/Atom deal feeds, filters out used/refurbished items,
detects price errors, deep discounts (70%+), and watchlist matches,
deduplicates via a rolling state file, and pushes instant alerts via ntfy.sh.

Uses only the Python standard library for zero-dependency, fast execution.
"""

from __future__ import annotations

import argparse
import gzip
import html
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence

DEFAULT_USER_AGENT = "python:price-error-sniper:v1.0 (RSS deal monitor)"
DEFAULT_TIMEOUT_SECONDS = 15
DEFAULT_MAX_SEEN_DEALS = 500
DEFAULT_MIN_DISCOUNT_PERCENT = 70
DEFAULT_NTFY_SERVER = "https://ntfy.sh"
DEFAULT_MAX_TITLE_LENGTH = 140

TRACKING_QUERY_PARAMS = frozenset(
    {
        "fbclid",
        "gclid",
        "mc_cid",
        "mc_eid",
        "ref",
        "ref_",
        "source",
        "src",
    }
)

# XML 1.0 forbids most C0 control characters.
_INVALID_XML_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_HTML_BLOCK_BREAK_RE = re.compile(r"</?(?:br|p|div|li|tr|h[1-6])\b[^>]*>", re.IGNORECASE)
_HTML_SCRIPT_STYLE_RE = re.compile(r"<(?:script|style)\b[^>]*>.*?</(?:script|style)>", re.IGNORECASE | re.DOTALL)
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_REDDIT_FOOTER_RE = re.compile(r"\bsubmitted\s+by\s+/u/\S+.*$", re.IGNORECASE | re.DOTALL)
_RAW_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
_WHITESPACE_RE = re.compile(r"\s+")

# Discount percentage patterns:
# 1) Percentage before a discount indicator, including ranges like "50-75% off", "80% OFF", "75 percent discount".
_DISCOUNT_BEFORE_RE = re.compile(
    r"(?<!\d)(\d{1,3}(?:\.\d+)?)\s*%?\s*"
    r"(?:(?:-|to)\s*(\d{1,3}(?:\.\d+)?)\s*)?"
    r"(?:%|percent)\+?\s*(?:off|discount(?:ed)?|savings?|price\s*drop|markdown)\b",
    re.IGNORECASE,
)

# 2) Explicit savings verb before a percentage, like "Save 75%", "Save up to 80%", "Discounted 75%".
_DISCOUNT_AFTER_RE = re.compile(
    r"\b(?:save|saving|saves|discount(?:ed)?(?:\s+of)?)\s+"
    r"(?:up\s+to\s+|an?\s+extra\s+|extra\s+)?"
    r"(\d{1,3}(?:\.\d+)?)\s*(?:%|percent\b)",
    re.IGNORECASE,
)

# Phrases containing the word "free" that describe shipping, pickup, accounts,
# trials, or product attributes rather than an actual freebie/free item.
_SHIPPING_MODIFIER = (
    r"(?:standard|economy|basic|regular|ground|home|in\s*-?\s*home|local|select|"
    r"store|in\s*-?\s*store|curbside|contactless|fast|priority|express|expedited|"
    r"overnight|rush|prime|warehouse|online|same\s*-?\s*day|next\s*-?\s*day|"
    r"one\s*-?\s*day|1\s*-?\s*day|2\s*-?\s*day|two\s*-?\s*day|3\s*-?\s*day|"
    r"three\s*-?\s*day|super\s+saver|value|flat\s*-?\s*rate|white\s*-?\s*glove|"
    r"threshold|scheduled|doorstep|direct|retail|no\s*-?\s*rush|us|u\.s\.|"
    r"domestic|international|worldwide|nationwide)"
)

_FULFILLMENT_TERM = (
    r"(?:shipping|ship(?:ping|ment|s)?|s\s*[&/]\s*h|delivery|deliver(?:y|ies|ed)?|"
    r"pick\s*-?\s*up|pickup|p/u|curbside|returns?|exchanges?|"
    r"ship\s*-?\s*to\s*-?\s*store|to\s+store|postage|freight|handling)"
)

_NON_FREEBIE_PATTERNS = (
    # Forward fulfillment: "Free Shipping", "Free store pick up", "Free same day pickup", "Free 2-day home delivery"
    re.compile(
        rf"\bfree\s+(?:{_SHIPPING_MODIFIER}\s+){{0,3}}{_FULFILLMENT_TERM}\b"
        r"(?:\s+(?:w/|with|on|for|over)\s+(?:orders?\s+(?:of\s+|over\s+)?)?"
        r"(?:amazon\s+prime|prime|walmart\+?|target\s+circle|\$\d+(?:\.\d+)?\+?|\d+\+))?",
        re.IGNORECASE,
    ),
    # Reverse fulfillment: "Shipping is free", "Shipping adds $8 or is free", "Store pick up is free"
    re.compile(
        rf"\b(?:{_SHIPPING_MODIFIER}\s+)?{_FULFILLMENT_TERM}"
        r"[^.!?;,\n]{0,45}\b(?:is|are|be|becomes?|qualif(?:y|ies)\s+for)\s+free\b",
        re.IGNORECASE,
    ),
    # Verb fulfillment: "ships free", "ship free", "delivers free", "ships for free"
    re.compile(r"\b(?:ships?|delivers?)\s+(?:for\s+)?free\b", re.IGNORECASE),
    # Truncated RSS shipping snippets: "or free ship...", "Free store p...", or bare trailing "Free..."
    re.compile(
        r"\bfree\s+(?:ship\w*|deliv\w*|pick\s*-?\s*u\w*|curbs\w*|ret\w*|exch\w*|"
        r"s\s*[&/]\s*h?|store\b[^.!?;\n]{0,20}|in\s*-?\s*store\b[^.!?;\n]{0,20}|"
        r"same\s*-?\s*day\b[^.!?;\n]{0,20}|next\s*-?\s*day\b[^.!?;\n]{0,20}|"
        r"2\s*-?\s*day\b[^.!?;\n]{0,20}|two\s*-?\s*day\b[^.!?;\n]{0,20}|"
        r"standard\b[^.!?;\n]{0,20}|express\b[^.!?;\n]{0,20}|expedited\b[^.!?;\n]{0,20}|"
        r"ground\b[^.!?;\n]{0,20})\s*(?:\.{2,}|…|$)",
        re.IGNORECASE,
    ),
    re.compile(r"\bfree\s*(?:\.{2,}|…)\s*$", re.IGNORECASE),
    # Conditional threshold/membership shipping or account/trial boilerplate:
    # "Free w/ Prime", "Free on $35+", "free to join", "free 6-Month...", "free 30-day trial", "Free for 3 months"
    re.compile(
        r"\bfree\s+(?:\d+\s*-?\s*(?:day|week|month|year)s?(?:\s+trial|\s*(?:\.{2,}|…|$))|"
        r"for\s+\d+\s+(?:days?|weeks?|months?|years?)|"
        r"trial|to\s+(?:join|sign\s*-?\s*up|register|enroll|apply)|"
        r"account|membership|rewards?\s+(?:account|membership|program)|"
        r"quote|estimate|consultation|wi-?fi(?:\s+calling)?|checked\s+bags?|cancellation|"
        r"(?:w/|with\s+|for\s+|on\s+|over\s+)(?:orders?\s+(?:of\s+|over\s+)?)?"
        r"(?:amazon\s+prime|prime(?:\s+members?)?|walmart\+?(?:\s+members?)?|"
        r"target\s+circle|club(?:\s+members?)?|members(?:hip)?|rewards?\s+members?|"
        r"\$\d+(?:\.\d+)?\+?|\d+\+))\b",
        re.IGNORECASE,
    ),
    re.compile(r"\b(?:apply|sign\s*-?\s*up|join|register|enroll|cancel)\s+(?:for\s+)?free\b", re.IGNORECASE),
    # Hyphenated and common space-separated product attributes: "BPA-free", "Hands Free", "Free-Standing"
    re.compile(r"\b\w+-free\b|\bfree-\w+\b", re.IGNORECASE),
    re.compile(
        r"\b(?:hands|bpa|gluten|sugar|dairy|nut|soy|grain|fat|oil|caffeine|lactose|alcohol|"
        r"fragrance|scent|odor|smoke|dust|frost|tool|wire|cord|tangle|lead|latex|paraben|"
        r"sulfate|silicone|phthalate|chemical|dye|allergen|preservative|gmo|cruelty|cage|"
        r"hormone|antibiotic|tax|duty|interest|fee|toll|ad|hassle|worry|risk|stress|pain|"
        r"mess|leak|drip|spill|stain|wrinkle|crease|streak|smudge|glare|flicker|fog|rust|"
        r"jam|clog|snag|static|lint|tear|sting|slip|skid|noise|lag|region|drm|sim|contract|"
        r"commitment|obligation|maintenance|trouble|error|bug|debt|guilt|care)\s+free\b",
        re.IGNORECASE,
    ),
)

_FREE_KEYWORD_RE = re.compile(r"(?<!-)(?<!\w)free(?:bies?)?(?!\w)(?!-)", re.IGNORECASE)
_NONZERO_PRICE_RE = re.compile(r"\$(?!0+(?:\.0+)?\b)\d[\d,]*(?:\.\d{1,2})?")

# In description/summary prose, ignore common non-condition verb uses of "used"
# such as "can be used with", "used for camping", "must be used by".
_DESCRIPTION_USED_VERB_RE = re.compile(
    r"\b(?:(?:can|could|may|might|must|should|will|to)\s+be\s+used|"
    r"used\s+(?:to|for|with|as|in|on|by|at|once|toward|towards))\b",
    re.IGNORECASE,
)

_UNICODE_HEADER_TRANSLATIONS = str.maketrans(
    {
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u2013": "-",
        "\u2014": "-",
        "\u2026": "...",
        "\u00a0": " ",
    }
)


@dataclass(frozen=True)
class Deal:
    """Normalized deal item parsed from an RSS or Atom feed."""

    deal_id: str
    title: str
    url: str
    source: str
    summary: str = ""


@dataclass(frozen=True)
class MatchResult:
    """Evaluation result from the filtering engine."""

    matched: bool
    excluded_by: str | None = None
    priority: str = "default"
    reasons: tuple[str, ...] = ()


def scrub_non_freebie_phrases(text: str) -> str:
    """Remove shipping/pickup/membership/hyphenated 'free' phrases before matching 'free'."""
    scrubbed = text
    for pattern in _NON_FREEBIE_PATTERNS:
        scrubbed = pattern.sub(" ", scrubbed)
    return scrubbed


def clean_text(raw: str, strip_reddit_footer: bool = False, strip_urls: bool = False) -> str:
    """Strip HTML tags, unescape entities, and normalize whitespace."""
    if not raw:
        return ""
    text = raw
    for _ in range(2):
        unescaped = html.unescape(text)
        if unescaped == text:
            break
        text = unescaped
    text = _HTML_SCRIPT_STYLE_RE.sub(" ", text)
    text = _HTML_BLOCK_BREAK_RE.sub(" ", text)
    text = _HTML_TAG_RE.sub(" ", text)
    if strip_reddit_footer:
        text = _REDDIT_FOOTER_RE.sub("", text)
    if strip_urls:
        text = _RAW_URL_RE.sub(" ", text)
    return _WHITESPACE_RE.sub(" ", text).strip()


def canonicalize_url(url: str) -> str:
    """Normalize a URL for reliable deduplication across runs."""
    raw = (url or "").strip()
    if not raw:
        return ""
    parsed = urllib.parse.urlsplit(raw)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        return raw

    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower()
    port = parsed.port
    if (scheme == "http" and port == 80) or (scheme == "https" and port == 443):
        port = None
    netloc = f"{host}:{port}" if port else host

    path = parsed.path or "/"
    if path != "/" and path.endswith("/"):
        path = path.rstrip("/")

    query_pairs = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
    filtered_pairs = [
        (k, v)
        for k, v in query_pairs
        if not k.lower().startswith("utm_") and k.lower() not in TRACKING_QUERY_PARAMS
    ]
    filtered_pairs.sort()
    query = urllib.parse.urlencode(filtered_pairs, doseq=True)

    return urllib.parse.urlunsplit((scheme, netloc, path, query, ""))


def compute_deal_id(link: str, guid: str, title: str) -> str:
    """Return a stable deduplication key for a feed entry."""
    if link and link.strip():
        return canonicalize_url(link)
    if guid and guid.strip():
        return canonicalize_url(guid)
    return _WHITESPACE_RE.sub(" ", (title or "").strip()).lower()


def compile_keyword_pattern(term: str) -> re.Pattern[str]:
    """Compile a case-insensitive boundary-aware regex for a keyword or phrase."""
    cleaned = _WHITESPACE_RE.sub(" ", term.strip())
    if not cleaned:
        raise ValueError("Keyword term cannot be empty.")

    if cleaned.lower() == "free":
        return _FREE_KEYWORD_RE

    escaped = re.escape(cleaned).replace(r"\ ", r"\s+")

    if cleaned[0].isalnum() or cleaned[0] == "_":
        prefix = r"(?<!\w)"
    elif cleaned[0] == "$":
        prefix = r"(?<!\d)"
    else:
        prefix = r"(?<!\w)"

    if cleaned[-1].isalnum() or cleaned[-1] == "_":
        suffix = r"(?!\w)"
    else:
        suffix = r"(?!\d)"

    return re.compile(f"{prefix}{escaped}{suffix}", re.IGNORECASE)


def extract_discount_percentages(text: str) -> list[float]:
    """Extract all valid discount percentages (0 < pct <= 100) from text."""
    if not text:
        return []

    found: list[float] = []
    for match in _DISCOUNT_BEFORE_RE.finditer(text):
        for group_idx in (1, 2):
            raw_val = match.group(group_idx)
            if raw_val is not None:
                val = float(raw_val)
                if 0 < val <= 100:
                    found.append(val)

    for match in _DISCOUNT_AFTER_RE.finditer(text):
        val = float(match.group(1))
        if 0 < val <= 100:
            found.append(val)

    return found


def get_max_discount_percent(text: str) -> float | None:
    """Return the highest parsed discount percentage in text, or None."""
    percentages = extract_discount_percentages(text)
    return max(percentages) if percentages else None


class DealFilter:
    """Brand-new exclusion and high-value deal trigger engine."""

    def __init__(
        self,
        excluded_terms: Sequence[str],
        urgent_keywords: Sequence[str],
        watchlist_keywords: Sequence[str],
        min_discount_percent: float = DEFAULT_MIN_DISCOUNT_PERCENT,
        urgent_priority: str = "urgent",
        default_priority: str = "default",
    ) -> None:
        self.min_discount_percent = float(min_discount_percent)
        self.urgent_priority = urgent_priority
        self.default_priority = default_priority

        self.excluded_patterns: list[tuple[str, re.Pattern[str]]] = [
            (term, compile_keyword_pattern(term)) for term in excluded_terms if term.strip()
        ]
        self.urgent_patterns: list[tuple[str, re.Pattern[str]]] = [
            (term, compile_keyword_pattern(term)) for term in urgent_keywords if term.strip()
        ]
        self.watchlist_patterns: list[tuple[str, re.Pattern[str]]] = [
            (term, compile_keyword_pattern(term)) for term in watchlist_keywords if term.strip()
        ]

    @classmethod
    def from_config(cls, config: dict[str, Any]) -> "DealFilter":
        """Build a DealFilter from loaded config.json data."""
        ntfy_cfg = config.get("ntfy", {})
        return cls(
            excluded_terms=config.get("excluded_terms", []),
            urgent_keywords=config.get("urgent_keywords", []),
            watchlist_keywords=config.get("watchlist_keywords", []),
            min_discount_percent=config.get("min_discount_percent", DEFAULT_MIN_DISCOUNT_PERCENT),
            urgent_priority=str(ntfy_cfg.get("urgent_priority", "urgent")),
            default_priority=str(ntfy_cfg.get("default_priority", "default")),
        )

    def find_excluded_term(self, title: str, summary: str = "") -> str | None:
        """Return the first excluded condition term found, or None if brand-new."""
        # Always enforce excluded terms strictly on the title.
        for term, pattern in self.excluded_patterns:
            if pattern.search(title):
                return term

        # Also check summary, scrubbing non-condition verb phrases for "used"
        # (e.g., "coupon can be used online") to avoid dropping valid new deals.
        if summary:
            sanitized_summary_for_used = _DESCRIPTION_USED_VERB_RE.sub(" ", summary)
            for term, pattern in self.excluded_patterns:
                target_text = sanitized_summary_for_used if term.strip().lower() == "used" else summary
                if pattern.search(target_text):
                    return term

        return None

    def evaluate(self, deal: Deal) -> MatchResult:
        """Evaluate whether a deal should trigger an alert and at what priority."""
        excluded_by = self.find_excluded_term(deal.title, deal.summary)
        if excluded_by is not None:
            return MatchResult(matched=False, excluded_by=excluded_by)

        searchable = f"{deal.title}\n{deal.summary}" if deal.summary else deal.title
        scrubbed_title = scrub_non_freebie_phrases(deal.title)
        # If the title already states a non-zero price (e.g., "$20 + Free S&H"),
        # only trigger "free" from the scrubbed title so shipping/trial boilerplate
        # or truncated "Free..." snippets in RSS summaries never cause false alerts.
        if deal.summary and not _NONZERO_PRICE_RE.search(scrubbed_title):
            searchable_for_free = f"{scrubbed_title}\n{scrub_non_freebie_phrases(deal.summary)}"
        else:
            searchable_for_free = scrubbed_title
        reasons: list[str] = []
        is_urgent = False

        for term, pattern in self.urgent_patterns:
            target = searchable_for_free if term.strip().lower() == "free" else searchable
            if pattern.search(target):
                reasons.append(f"Urgent keyword: {term}")
                is_urgent = True

        max_discount = get_max_discount_percent(searchable)
        if max_discount is not None and max_discount >= self.min_discount_percent:
            reasons.append(f"Discount: {max_discount:g}% off")
            if max_discount >= 100:
                is_urgent = True

        for term, pattern in self.watchlist_patterns:
            if pattern.search(searchable):
                reasons.append(f"Watchlist: {term}")

        if not reasons:
            return MatchResult(matched=False)

        priority = self.urgent_priority if is_urgent else self.default_priority
        return MatchResult(matched=True, priority=priority, reasons=tuple(reasons))


def _local_name(tag: str) -> str:
    """Extract local XML element name without namespace URI."""
    if "}" in tag:
        return tag.rsplit("}", 1)[1].lower()
    return tag.lower()


def _child_text(element: ET.Element, *names: str) -> str:
    """Return text of the first matching direct child element by local name."""
    wanted = {name.lower() for name in names}
    for child in element:
        if _local_name(child.tag) in wanted and child.text:
            return child.text.strip()
    return ""


def _atom_link(entry: ET.Element) -> str:
    """Extract the best link href from an Atom <entry> element."""
    fallback = ""
    for child in entry:
        if _local_name(child.tag) != "link":
            continue
        href = (child.attrib.get("href") or "").strip()
        if not href:
            continue
        rel = (child.attrib.get("rel") or "alternate").lower()
        if rel == "alternate":
            return href
        if not fallback:
            fallback = href
    return fallback


def parse_feed(xml_text: str, source_name: str, is_reddit: bool = False) -> list[Deal]:
    """Parse an RSS 2.0 or Atom XML document into Deal objects."""
    sanitized = _INVALID_XML_CHARS_RE.sub("", xml_text).lstrip()
    if not sanitized:
        return []

    root = ET.fromstring(sanitized)
    root_name = _local_name(root.tag)
    deals: list[Deal] = []

    if root_name == "feed":
        # Atom feed (used by Reddit .rss endpoints)
        for child in root:
            if _local_name(child.tag) != "entry":
                continue
            raw_title = _child_text(child, "title")
            link = _atom_link(child)
            entry_id = _child_text(child, "id")
            raw_summary = _child_text(child, "content", "summary")

            title = clean_text(raw_title)
            summary = clean_text(raw_summary, strip_reddit_footer=is_reddit, strip_urls=True)
            if not title and not link:
                continue

            deal_id = compute_deal_id(link=link, guid=entry_id, title=title)
            deals.append(
                Deal(
                    deal_id=deal_id,
                    title=title or "(Untitled Deal)",
                    url=link or entry_id,
                    source=source_name,
                    summary=summary,
                )
            )
    else:
        # RSS 2.0 / RDF feed (used by Slickdeals and standard RSS feeds)
        items = [elem for elem in root.iter() if _local_name(elem.tag) == "item"]
        for item in items:
            raw_title = _child_text(item, "title")
            link = _child_text(item, "link")
            guid = _child_text(item, "guid")
            raw_desc = _child_text(item, "description", "encoded", "summary")

            title = clean_text(raw_title)
            summary = clean_text(raw_desc, strip_reddit_footer=is_reddit, strip_urls=True)
            if not title and not link:
                continue

            deal_id = compute_deal_id(link=link, guid=guid, title=title)
            deals.append(
                Deal(
                    deal_id=deal_id,
                    title=title or "(Untitled Deal)",
                    url=link or guid,
                    source=source_name,
                    summary=summary,
                )
            )

    return deals


def fetch_feed_xml(url: str, user_agent: str, timeout: int = DEFAULT_TIMEOUT_SECONDS) -> str:
    """Fetch an RSS/Atom feed over HTTP(S) with a custom User-Agent header."""
    headers = {
        "User-Agent": user_agent,
        "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml;q=0.9, */*;q=0.8",
        "Accept-Encoding": "gzip, deflate",
    }
    request = urllib.request.Request(url, headers=headers, method="GET")
    with urllib.request.urlopen(request, timeout=timeout) as response:
        raw_bytes = response.read()
        encoding = (response.headers.get("Content-Encoding") or "").lower()
        if "gzip" in encoding:
            raw_bytes = gzip.decompress(raw_bytes)
        elif "deflate" in encoding:
            try:
                raw_bytes = zlib.decompress(raw_bytes)
            except zlib.error:
                raw_bytes = zlib.decompress(raw_bytes, -zlib.MAX_WBITS)

        charset = response.headers.get_content_charset() or "utf-8"
        return raw_bytes.decode(charset, errors="replace")


def load_config(config_path: Path) -> dict[str, Any]:
    """Load JSON configuration from disk."""
    with config_path.open("r", encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, dict):
        raise ValueError(f"Expected JSON object in {config_path}")
    return data


def load_seen_deals(state_path: Path) -> list[str]:
    """Load the rolling list of previously alerted deal IDs."""
    if not state_path.exists():
        return []
    raw_content = state_path.read_text(encoding="utf-8").strip()
    if not raw_content:
        return []
    data = json.loads(raw_content)
    if not isinstance(data, list):
        raise ValueError(f"Expected JSON list in {state_path}")
    seen: list[str] = []
    seen_set: set[str] = set()
    for item in data:
        if isinstance(item, str) and item and item not in seen_set:
            seen.append(item)
            seen_set.add(item)
    return seen


def update_seen_deals(
    existing: Sequence[str],
    new_ids: Sequence[str],
    max_items: int = DEFAULT_MAX_SEEN_DEALS,
) -> list[str]:
    """Append new deal IDs while preserving order and capping to the last max_items."""
    result: list[str] = []
    seen_set: set[str] = set()

    for deal_id in existing:
        if deal_id and deal_id not in seen_set:
            result.append(deal_id)
            seen_set.add(deal_id)

    for deal_id in new_ids:
        if deal_id and deal_id not in seen_set:
            result.append(deal_id)
            seen_set.add(deal_id)

    if max_items > 0 and len(result) > max_items:
        return result[-max_items:]
    return result


def save_seen_deals(state_path: Path, seen_ids: Sequence[str]) -> None:
    """Persist the rolling list of seen deal IDs to disk."""
    state_path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(list(seen_ids), indent=2) + "\n"
    state_path.write_text(payload, encoding="utf-8")


def sanitize_header_title(title: str, max_length: int = DEFAULT_MAX_TITLE_LENGTH) -> str:
    """Clean and safely truncate a deal title for use in an HTTP Title header."""
    cleaned = _WHITESPACE_RE.sub(" ", title.translate(_UNICODE_HEADER_TRANSLATIONS)).strip()
    # Keep latin-1 printable characters so Python's HTTP client never fails on header encoding.
    cleaned = cleaned.encode("latin-1", errors="ignore").decode("latin-1").strip()
    if not cleaned:
        cleaned = "New Deal Alert"
    if max_length > 3 and len(cleaned) > max_length:
        return cleaned[: max_length - 3].rstrip() + "..."
    return cleaned[:max_length]


def format_notification_body(deal: Deal, match: MatchResult) -> str:
    """Format the plain-text notification body."""
    reasons_text = "; ".join(match.reasons)
    return f"Source: {deal.source}\nTrigger: {reasons_text}\nLink: {deal.url}"


def send_ntfy_alert(
    deal: Deal,
    match: MatchResult,
    topic: str,
    ntfy_config: dict[str, Any] | None = None,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
) -> None:
    """Send an instant push notification to ntfy.sh."""
    cfg = ntfy_config or {}
    server = str(cfg.get("server", DEFAULT_NTFY_SERVER)).rstrip("/")
    max_title_length = int(cfg.get("max_title_length", DEFAULT_MAX_TITLE_LENGTH))
    urgent_priority = str(cfg.get("urgent_priority", "urgent"))
    urgent_tags = str(cfg.get("urgent_tags", "rotating_light,moneybag"))
    default_tags = str(cfg.get("default_tags", "label,shopping_cart"))

    clean_topic = topic.strip().strip("/")
    if not clean_topic:
        raise ValueError("NTFY_TOPIC cannot be empty.")

    endpoint = f"{server}/{urllib.parse.quote(clean_topic, safe='')}"
    is_urgent = match.priority == urgent_priority or match.priority == "5"
    tags = urgent_tags if is_urgent else default_tags

    headers = {
        "Title": sanitize_header_title(deal.title, max_title_length),
        "Priority": match.priority,
        "Click": deal.url,
        "Tags": tags,
        "Content-Type": "text/plain; charset=utf-8",
    }

    body_bytes = format_notification_body(deal, match).encode("utf-8")
    request = urllib.request.Request(endpoint, data=body_bytes, headers=headers, method="POST")
    with urllib.request.urlopen(request, timeout=timeout) as response:
        if not (200 <= response.status < 300):
            raise RuntimeError(f"ntfy.sh returned unexpected HTTP status {response.status}")


def format_dry_run_alert(deal: Deal, match: MatchResult, max_title_length: int) -> str:
    """Render a readable terminal preview of an alert for --dry-run mode."""
    priority_label = "URGENT (5)" if match.priority in {"urgent", "5"} else "DEFAULT (3)"
    title = sanitize_header_title(deal.title, max_title_length)
    body = format_notification_body(deal, match)
    return (
        f"============================================================\n"
        f"[{priority_label}] {title}\n"
        f"------------------------------------------------------------\n"
        f"{body}\n"
        f"============================================================"
    )


def run_sniper(
    config_path: Path,
    state_path: Path,
    dry_run: bool = False,
    verbose: bool = False,
    ntfy_topic: str | None = None,
) -> int:
    """Execute one full scan pass across all configured feeds."""
    config = load_config(config_path)
    feeds = [feed for feed in config.get("feeds", []) if feed.get("enabled", True)]
    if not feeds:
        print("No enabled feeds found in config.json.", file=sys.stderr)
        return 1

    topic = ntfy_topic if ntfy_topic is not None else os.environ.get("NTFY_TOPIC", "")
    if not dry_run and not topic.strip():
        print(
            "Error: NTFY_TOPIC environment variable is required unless --dry-run is set.",
            file=sys.stderr,
        )
        return 1

    user_agent = str(config.get("user_agent", DEFAULT_USER_AGENT))
    timeout = int(config.get("request_timeout_seconds", DEFAULT_TIMEOUT_SECONDS))
    max_seen = int(config.get("max_seen_deals", DEFAULT_MAX_SEEN_DEALS))
    ntfy_cfg = config.get("ntfy", {})
    max_title_length = int(ntfy_cfg.get("max_title_length", DEFAULT_MAX_TITLE_LENGTH))

    deal_filter = DealFilter.from_config(config)
    seen_list = load_seen_deals(state_path)
    seen_set = set(seen_list)

    newly_alerted_ids: list[str] = []
    feeds_ok = 0
    feeds_failed = 0
    total_scanned = 0
    total_excluded = 0
    total_matched = 0
    total_sent = 0

    for feed in feeds:
        name = str(feed.get("name") or feed.get("url") or "Unnamed Feed")
        url = str(feed.get("url") or "").strip()
        feed_ua = str(feed.get("user_agent") or user_agent)
        if not url:
            continue

        is_reddit = "reddit.com" in urllib.parse.urlsplit(url).netloc.lower()
        try:
            xml_text = fetch_feed_xml(url=url, user_agent=feed_ua, timeout=timeout)
            deals = parse_feed(xml_text=xml_text, source_name=name, is_reddit=is_reddit)
            feeds_ok += 1
            if verbose:
                print(f"[INFO] {name}: parsed {len(deals)} item(s)")
        except (urllib.error.URLError, TimeoutError, ET.ParseError, OSError, ValueError) as exc:
            feeds_failed += 1
            print(f"[WARN] Failed to fetch/parse '{name}' ({url}): {exc}", file=sys.stderr)
            continue

        for deal in deals:
            total_scanned += 1
            if deal.deal_id in seen_set:
                continue

            match = deal_filter.evaluate(deal)
            if match.excluded_by is not None:
                total_excluded += 1
                if verbose:
                    print(f"[SKIP:{match.excluded_by}] {deal.source} | {deal.title}")
                continue

            if not match.matched:
                continue

            total_matched += 1
            if dry_run:
                print(format_dry_run_alert(deal, match, max_title_length))
                seen_set.add(deal.deal_id)
            else:
                try:
                    send_ntfy_alert(
                        deal=deal,
                        match=match,
                        topic=topic,
                        ntfy_config=ntfy_cfg,
                        timeout=timeout,
                    )
                    total_sent += 1
                    newly_alerted_ids.append(deal.deal_id)
                    seen_set.add(deal.deal_id)
                    print(f"[SENT:{match.priority}] {deal.source} | {deal.title}")
                except (urllib.error.URLError, TimeoutError, RuntimeError, OSError, ValueError) as exc:
                    print(f"[ERROR] Failed to send ntfy alert for '{deal.title}': {exc}", file=sys.stderr)

    if not dry_run and newly_alerted_ids:
        updated_seen = update_seen_deals(seen_list, newly_alerted_ids, max_items=max_seen)
        save_seen_deals(state_path, updated_seen)

    mode = "DRY-RUN" if dry_run else "LIVE"
    print(
        f"[{mode}] Feeds OK: {feeds_ok}/{feeds_ok + feeds_failed} | "
        f"Scanned: {total_scanned} | Excluded (non-new): {total_excluded} | "
        f"Matched: {total_matched} | Sent: {total_sent}"
    )

    if feeds_ok == 0 and feeds_failed > 0:
        return 1
    return 0


def build_arg_parser() -> argparse.ArgumentParser:
    """Create the CLI argument parser."""
    base_dir = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(
        description="Lightweight Price-Error & Hidden Clearance Sniper using RSS feeds and ntfy.sh."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print matching deals to the terminal without sending notifications or modifying seen_deals.json.",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=base_dir / "config.json",
        help="Path to config.json (default: config.json alongside sniper.py).",
    )
    parser.add_argument(
        "--state",
        type=Path,
        default=base_dir / "seen_deals.json",
        help="Path to seen_deals.json (default: seen_deals.json alongside sniper.py).",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Print feed parsing counts and excluded listings for debugging.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint."""
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    return run_sniper(
        config_path=args.config,
        state_path=args.state,
        dry_run=args.dry_run,
        verbose=args.verbose,
    )


if __name__ == "__main__":
    raise SystemExit(main())
