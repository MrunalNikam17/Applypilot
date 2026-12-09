"""Normalized job schemas, HTML cleaning, deduplication hashing, and role classification."""

from __future__ import annotations

import hashlib
import html
import re
from datetime import datetime
from html.parser import HTMLParser

from pydantic import BaseModel, Field

_WHITESPACE_RE = re.compile(r"[ \t\r\f\v]+")
_MULTI_NEWLINE_RE = re.compile(r"\n{3,}")
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")

_TECH_TITLE_KEYWORDS = (
    "engineer",
    "developer",
    "software",
    "sde",
    "swe",
    "machine learning",
    "ml ",
    " ml",
    "ai ",
    " ai",
    "artificial intelligence",
    "deep learning",
    "data scientist",
    "data science",
    "data engineer",
    "data analyst",
    "analytics engineer",
    "research",
    "scientist",
    "backend",
    "back-end",
    "frontend",
    "front-end",
    "full stack",
    "fullstack",
    "full-stack",
    "platform",
    "infrastructure",
    "devops",
    "sre",
    "site reliability",
    "cloud",
    "security",
    "systems",
    "distributed",
    "nlp",
    "computer vision",
    "llm",
    "genai",
    "applied scientist",
    "intern",
    "internship",
    "new grad",
    "graduate",
    "architect",
    "python",
    "golang",
    "java",
    "rust",
    "c++",
    "kubernetes",
    "qa ",
    "sdet",
    "test automation",
)

_NON_TECH_TITLE_EXCLUSIONS = (
    "account executive",
    "sales development",
    "business development",
    "recruiter",
    "recruiting",
    "talent acquisition",
    "people partner",
    "human resources",
    "legal counsel",
    "paralegal",
    "general counsel",
    "customer success",
    "customer support",
    "office manager",
    "executive assistant",
    "payroll",
    "bookkeeper",
    "social media",
    "brand marketing",
    "field marketing",
    "event marketing",
    "copywriter",
    "facilities",
    "workplace",
)


class _HTMLTextExtractor(HTMLParser):
    """Lightweight HTML-to-text converter preserving block-level line breaks."""

    _BLOCK_TAGS = {"p", "div", "br", "li", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "tr"}

    def __init__(self) -> None:
        super().__init__()
        self._parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() in self._BLOCK_TAGS:
            self._parts.append("\n")
        if tag.lower() == "li":
            self._parts.append("- ")

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() in self._BLOCK_TAGS:
            self._parts.append("\n")

    def handle_data(self, data: str) -> None:
        self._parts.append(data)

    def get_text(self) -> str:
        raw = html.unescape("".join(self._parts))
        lines = [_WHITESPACE_RE.sub(" ", line).strip() for line in raw.splitlines()]
        joined = "\n".join(lines)
        return _MULTI_NEWLINE_RE.sub("\n\n", joined).strip()


def clean_html_to_text(raw_html: str | None) -> str:
    """Convert HTML job descriptions to clean plain text."""
    if not raw_html:
        return ""
    unescaped = html.unescape(raw_html)
    parser = _HTMLTextExtractor()
    parser.feed(unescaped)
    parser.close()
    return parser.get_text()


def _norm_token(value: str | None) -> str:
    if not value:
        return ""
    return _NON_ALNUM_RE.sub(" ", value.lower()).strip()


def compute_dedupe_hash(company: str, title: str, location: str | None) -> str:
    """Compute deterministic SHA-256 hash for cross-source job deduplication."""
    loc = _norm_token(location) or "unspecified"
    key = f"{_norm_token(company)}|{_norm_token(title)}|{loc}"
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def is_target_tech_role(title: str, department: str | None = None) -> bool:
    """Return True if title/department appears to be an engineering, AI/ML, or data role."""
    combined = f"{title} {department or ''}".lower()
    if any(excl in combined for excl in _NON_TECH_TITLE_EXCLUSIONS) and not any(
        kw in title.lower() for kw in ("software", "ml ", "ai ", "data engineer")
    ):
        return False
    return any(kw in combined for kw in _TECH_TITLE_KEYWORDS)


def infer_remote_type(title: str, location: str | None, description: str = "") -> str:
    """Infer remote_type ('remote', 'hybrid', 'onsite', 'unknown') from job fields."""
    header = f"{title} {location or ''}".lower()
    desc_head = description[:1200].lower()
    if "hybrid" in header or "hybrid" in desc_head:
        return "hybrid"
    if "remote" in header or "work from home" in header or "anywhere" in header:
        return "remote"
    if "remote" in desc_head and "not remote" not in desc_head and "no remote" not in desc_head:
        return "remote"
    if any(tok in header for tok in ("on-site", "onsite", "in-office", "in office")):
        return "onsite"
    if location and location.strip():
        return "onsite"
    return "unknown"


def infer_role_type(title: str, description: str = "") -> str:
    """Classify role_type into 'intern', 'research', 'sde', or 'other'."""
    t = title.lower()
    if any(kw in t for kw in ("intern", "internship", "co-op", "coop", "trainee", "apprentice")):
        return "intern"
    if any(
        kw in t
        for kw in (
            "research scientist",
            "research engineer",
            "applied scientist",
            "ai researcher",
            "ml researcher",
            "researcher",
        )
    ):
        return "research"
    if any(
        kw in t
        for kw in (
            "software",
            "engineer",
            "developer",
            "sde",
            "swe",
            "ml ",
            "ai ",
            "data scientist",
            "backend",
            "frontend",
            "full stack",
            "fullstack",
            "devops",
            "sre",
            "platform",
            "architect",
        )
    ):
        return "sde"
    if "research" in description[:600].lower():
        return "research"
    return "other"


def infer_seniority(title: str) -> str:
    """Tag seniority level so matchers can prioritize intern/new-grad and down-rank senior."""
    t = title.lower()
    if any(kw in t for kw in ("intern", "internship", "co-op", "coop", "trainee")):
        return "intern"
    if any(
        kw in t
        for kw in (
            "new grad",
            "university grad",
            "campus",
            "fresher",
            "entry level",
            "entry-level",
            "junior",
            "associate ",
            "sde i",
            "sde-1",
            "sde 1",
            "swe i",
            "level 1",
            "l3",
        )
    ):
        return "new_grad"
    if any(
        kw in t
        for kw in (
            "staff",
            "principal",
            "distinguished",
            "fellow",
            "vp ",
            "vice president",
            "head of",
            "director",
            "architect",
        )
    ):
        return "staff"
    if any(
        kw in t
        for kw in (
            "senior",
            "sr.",
            "sr ",
            "lead",
            "manager",
            "iii",
            "sde 3",
            "sde-3",
            "l5",
            "l6",
        )
    ):
        return "senior"
    if any(kw in t for kw in ("ii", "sde 2", "sde-2", "mid-level", "mid level", "engineer")):
        return "mid"
    return "unknown"


def infer_domain(title: str, description: str = "") -> str:
    """Tag domain into 'ai_ml', 'data', 'backend', 'fullstack', or 'other'."""
    t = title.lower()
    if any(
        kw in t
        for kw in (
            "machine learning",
            "ml ",
            " ml",
            "ai ",
            " ai",
            "artificial intelligence",
            "deep learning",
            "nlp",
            "computer vision",
            "llm",
            "genai",
            "applied scientist",
            "research scientist",
        )
    ):
        return "ai_ml"
    if any(
        kw in t for kw in ("data scientist", "data engineer", "data analyst", "analytics", "bi ")
    ):
        return "data"
    if any(kw in t for kw in ("full stack", "fullstack", "full-stack")):
        return "fullstack"
    if any(
        kw in t
        for kw in ("backend", "back-end", "back end", "platform", "distributed", "systems")
    ) or re.search(r"\bapi\b", t):
        return "backend"
    if any(kw in t for kw in ("frontend", "front-end")):
        return "fullstack"
    desc_head = description[:1000].lower()
    if any(kw in desc_head for kw in ("pytorch", "tensorflow", "large language model", "rag")):
        return "ai_ml"
    return "other"


class NormalizedJob(BaseModel):
    """Canonical job schema produced by all ingestion connectors."""

    source: str
    external_id: str
    company: str
    title: str
    description_raw: str = Field(min_length=1)
    location: str | None = None
    remote_type: str = "unknown"
    role_type: str = "other"
    seniority: str = "unknown"
    domain: str = "other"
    min_exp: float | None = None
    max_exp: float | None = None
    posted_at: datetime | None = None
    url: str
    dedupe_hash: str
