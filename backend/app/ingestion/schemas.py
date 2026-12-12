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
    "software engineer",
    "software developer",
    "sde",
    "swe",
    "machine learning",
    "ml engineer",
    "ml systems",
    "ai engineer",
    "applied ai",
    "deep learning",
    "data scientist",
    "data science",
    "data engineer",
    "data infra",
    "data analyst",
    "analytics engineer",
    "research scientist",
    "research engineer",
    "applied scientist",
    "ai researcher",
    "ml researcher",
    "backend",
    "back-end",
    "frontend",
    "front-end",
    "full stack",
    "fullstack",
    "full-stack",
    "platform engineer",
    "infrastructure engineer",
    "cloud engineer",
    "devops",
    "sre",
    "site reliability",
    "security engineer",
    "security researcher",
    "appsec",
    "infosec",
    "mobile engineer",
    "ios",
    "android",
    "react native",
    "flutter",
    "systems engineer",
    "distributed systems",
    "nlp",
    "computer vision",
    "llm",
    "genai",
    "intern",
    "internship",
    "new grad",
    "university grad",
    "qa engineer",
    "sdet",
    "test automation",
    "verification engineer",
    "solution architect",
    "solutions architect",
    "forward deployed",
)

_NON_TECH_TITLE_EXCLUSIONS = (
    "account executive",
    "outcomes manager",
    "sales",
    "business development",
    "recruiter",
    "recruiting",
    "talent acquisition",
    "people partner",
    "human resources",
    "counsel",
    "legal",
    "paralegal",
    "accounting",
    "sox",
    "lease",
    "audit",
    "tax ",
    "grc",
    "compliance",
    "policy",
    "economics",
    "customer success",
    "customer support",
    "office manager",
    "executive assistant",
    "payroll",
    "bookkeeper",
    "marketing",
    "copywriter",
    "facilities",
    "workplace",
    "manufacturing",
    "electrical",
    "mechanical",
    "security operations",
    "area lead",
    "production specialist",
    "operations specialist",
    "demand planning",
    "data operations",
    "enforcement analyst",
    "finance systems",
    "developer education",
    "developer relations",
    "docs lead",
)

_IS_TECH_TITLE_KEYWORDS = (
    "software engineer",
    "software developer",
    "software development engineer",
    "sde",
    "swe",
    "machine learning",
    "ml",
    "ai",
    "deep learning",
    "data scientist",
    "data science",
    "data engineer",
    "data analyst",
    "analytics engineer",
    "backend",
    "back end",
    "frontend",
    "front end",
    "full stack",
    "fullstack",
    "devops",
    "sre",
    "site reliability",
    "qa engineer",
    "sdet",
    "test automation",
    "research scientist",
    "research engineer",
    "applied scientist",
    "ai researcher",
    "ml researcher",
    "platform engineer",
    "infrastructure engineer",
    "cloud engineer",
    "security engineer",
    "security researcher",
    "appsec",
    "infosec",
    "systems engineer",
    "database engineer",
    "network engineer",
    "technical staff",
    "mobile engineer",
    "ios",
    "android",
    "react native",
    "flutter",
)

_NON_TECH_ROLE_KEYWORDS = (
    "sales",
    "business development",
    "account executive",
    "recruiter",
    "recruiting",
    "talent acquisition",
    "human resources",
    "hr",
    "people partner",
    "finance",
    "financial",
    "accounting",
    "accountant",
    "marketing",
    "legal",
    "counsel",
    "paralegal",
    "customer success",
    "customer support",
    "customer service",
    "support",
    "support specialist",
    "technical support",
    "help desk",
    "payroll",
    "bookkeeper",
    "data operations",
    "security operations",
    "operations specialist",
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
    t = title.lower()
    if any(excl in t for excl in _NON_TECH_TITLE_EXCLUSIONS):
        return False
    combined = f"{title} {department or ''}".lower()
    if any(kw in t for kw in _TECH_TITLE_KEYWORDS):
        return True
    # Fallback for generic titles like "Member of Technical Staff" in an Engineering department
    return bool(
        "technical staff" in t
        or (
            ("engineer" in t or "developer" in t)
            and any(
                d in combined for d in ("engineering", "research", "ml", "ai", "data", "platform")
            )
        )
    )


def is_tech_role(title: str) -> bool:
    """Classify whether the job function is technical, independent of department."""
    normalized = _norm_token(title)
    padded_title = f" {normalized} "
    if any(f" {keyword} " in padded_title for keyword in _NON_TECH_ROLE_KEYWORDS):
        return False

    if " solutions architect " in padded_title:
        return any(
            f" {context} " in padded_title
            for context in ("cloud", "software", "data", "platform", "systems", "security")
        )

    return any(f" {keyword} " in padded_title for keyword in _IS_TECH_TITLE_KEYWORDS)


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
    if not is_tech_role(title):
        return "other"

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
            "fellows",
            "fellow",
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
            "technical staff",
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
    return "other"


def infer_seniority(title: str, min_exp: float | None = None) -> str:
    """Tag seniority so matchers can distinguish new graduates from junior roles."""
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
        )
    ):
        return "new_grad"
    if any(
        kw in t
        for kw in (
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
        return "junior"

    mts_title = re.search(r"\bmember of technical staff\b|\btechnical staff\b", t)
    if mts_title:
        level_text = re.sub(r"\bmember of technical staff\b|\btechnical staff\b", " ", t)
        explicit_staff_level = re.search(
            r"\b(?:staff|principal|distinguished|fellow)\s+"
            r"(?:\w+\s+){0,2}(?:engineer|scientist|developer|architect)\b",
            level_text,
        )
        if explicit_staff_level:
            return "staff"
        if any(kw in level_text for kw in ("senior", "sr.", "sr ", "lead", "manager", "iii")):
            return "senior"
        if min_exp is not None and min_exp >= 8:
            return "staff"
        if min_exp is not None and min_exp >= 5:
            return "senior"
        return "mid"

    if re.search(
        r"(?:^|[/,( -])staff\+?\s+(?:\w+\s+){0,2}(?:engineer|scientist|developer|architect)\b",
        t,
    ):
        return "staff"
    if any(
        kw in t
        for kw in (
            "principal",
            "distinguished",
            "fellow",
            "vp ",
            "vice president",
            "head of",
            "director",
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
            "architect",
        )
    ):
        return "senior"
    if any(kw in t for kw in ("ii", "sde 2", "sde-2", "mid-level", "mid level", "engineer")):
        return "mid"
    return "unknown"


def infer_domain(title: str, description: str = "") -> str:
    """Tag a technical role into its primary engineering domain."""
    t = title.lower()
    if any(kw in t for kw in ("security", "cybersecurity", "appsec", "infosec")):
        return "security"
    if any(
        kw in t
        for kw in (
            "hardware",
            "firmware",
            "silicon",
            "fpga",
            "asic",
            "semiconductor",
            "signal integrity",
            "board design",
        )
    ):
        return "hardware"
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
    if any(kw in t for kw in ("mobile", "ios", "android", "react native", "flutter")):
        return "mobile"
    if any(kw in t for kw in ("frontend", "front-end", "front end", "ui engineer")):
        return "frontend"
    if any(
        kw in t
        for kw in ("devops", "site reliability", "sre", "infrastructure", "cloud engineer")
    ):
        return "devops"
    if any(
        kw in t
        for kw in (
            "backend",
            "back-end",
            "back end",
            "platform",
            "distributed",
            "systems",
            "api engineer",
        )
    ) or re.search(r"\bapi\b", t):
        return "backend"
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
