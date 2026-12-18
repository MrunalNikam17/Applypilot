"""Skills taxonomy loader, boundary-aware text extractor, and canonical normalizer."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.models import SkillsTaxonomy

# Short or ambiguous tokens that should only match when case matches or as standalone words
_SHORT_EXACT_TOKENS = {"C", "R", "Go", "ML", "CV", "PG", "AI", "DL", "JS", "TS"}
_SECURITY_EXPLICIT_CONTEXT_RE = re.compile(
    r"\b(?:appsec|infosec|cryptography|iam|identity and access management|"
    r"encryption|tls|penetration testing|threat modeling|vulnerability management|"
    r"secure coding)\b",
    re.IGNORECASE,
)
_SECURITY_NEAR_CONTEXT_RE = re.compile(
    r"\bsecurity\b.{0,80}\b(?:engineer(?:ing)?|appsec|infosec|cryptograph\w*|iam|"
    r"vulnerabilit\w*|threat model\w*|penetration test\w*|access control|"
    r"application|product|network|cloud|incident response)\b|"
    r"\b(?:engineer(?:ing)?|appsec|infosec|cryptograph\w*|iam|vulnerabilit\w*|"
    r"threat model\w*|penetration test\w*|access control|application|product|"
    r"network|cloud|incident response)\b.{0,80}\bsecurity\b",
    re.IGNORECASE,
)
_OS_DIRECT_CONTEXT_RE = re.compile(
    r"\b(?:operating systems?|os internals|(?:linux|unix) kernels?)\b", re.IGNORECASE
)
_OS_NEAR_CONTEXT_RE = re.compile(
    r"\b(?:memory management|processes)\b.{0,80}\b(?:operating systems?|os internals|"
    r"kernel|linux|unix|low.level systems?)\b|"
    r"\b(?:operating systems?|os internals|kernel|linux|unix|low.level systems?)\b"
    r".{0,80}\b(?:memory management|processes)\b",
    re.IGNORECASE,
)
_NETWORK_DIRECT_CONTEXT_RE = re.compile(
    r"\b(?:computer networks?|computer networking|tcp\s*/?\s*ip|network protocols?|"
    r"network engineering|network engineers?|routing protocols?)\b",
    re.IGNORECASE,
)
_NETWORK_NEAR_CONTEXT_RE = re.compile(
    r"\b(?:networking|dns|http|firewall|packet(?:s)?|routing)\b.{0,80}\b"
    r"(?:network|protocol|engineer(?:ing)?|web|tcp|ip|routing|firewall|packet)\b|"
    r"\b(?:network|protocol|engineer(?:ing)?|web|tcp|ip|routing|firewall|packet)\b"
    r".{0,80}\b(?:networking|dns|http|firewall|packet(?:s)?|routing)\b",
    re.IGNORECASE,
)
_DISTRIBUTED_DIRECT_CONTEXT_RE = re.compile(
    r"\b(?:distributed systems?|raft|paxos|sharding|cap theorem)\b", re.IGNORECASE
)
_DISTRIBUTED_NEAR_CONTEXT_RE = re.compile(
    r"\b(?:consensus|replication)\b.{0,80}\b(?:distributed|systems?|database|cluster|"
    r"replica|leader|follower)\b|"
    r"\b(?:distributed|systems?|database|cluster|replica|leader|follower)\b"
    r".{0,80}\b(?:consensus|replication)\b",
    re.IGNORECASE,
)
_DSA_DIRECT_CONTEXT_RE = re.compile(r"\bdata structures?\b", re.IGNORECASE)
_DSA_NEAR_CONTEXT_RE = re.compile(
    r"\b(?:algorithms?|problem solving)\b.{0,80}\b(?:data structures?|software|"
    r"engineer(?:ing)?|coding|programming|computer science|complexity|graph|"
    r"search|retrieval|algorithmic)\b|"
    r"\b(?:data structures?|software|engineer(?:ing)?|coding|programming|"
    r"computer science|complexity|graph|search|retrieval|algorithmic)\b"
    r".{0,80}\b(?:algorithms?|problem solving)\b",
    re.IGNORECASE,
)
_CONTEXTUAL_SKILL_RULES = {
    "Security": (_SECURITY_EXPLICIT_CONTEXT_RE, _SECURITY_NEAR_CONTEXT_RE),
    "Operating Systems": (_OS_DIRECT_CONTEXT_RE, _OS_NEAR_CONTEXT_RE),
    "Computer Networks": (_NETWORK_DIRECT_CONTEXT_RE, _NETWORK_NEAR_CONTEXT_RE),
    "Distributed Systems": (_DISTRIBUTED_DIRECT_CONTEXT_RE, _DISTRIBUTED_NEAR_CONTEXT_RE),
    "Data Structures & Algorithms": (_DSA_DIRECT_CONTEXT_RE, _DSA_NEAR_CONTEXT_RE),
}


def _has_context_for_skill(canonical: str, text: str) -> bool:
    """Reject ambiguous taxonomy aliases unless their surrounding text is technical."""
    rules = _CONTEXTUAL_SKILL_RULES.get(canonical)
    return rules is None or any(pattern.search(text) for pattern in rules)


@dataclass(frozen=True)
class TaxonomyEntry:
    """Single canonical skill entry in the taxonomy."""

    canonical: str
    category: str
    aliases: tuple[str, ...] = ()
    exact_case_aliases: tuple[str, ...] = ()


@dataclass
class _CompiledRule:
    canonical: str
    pattern: re.Pattern[str]


def _clean_key(value: str) -> str:
    """Normalize punctuation/whitespace for dictionary lookup."""
    lowered = value.strip().lower()
    lowered = re.sub(r"[\s_\-]+", " ", lowered)
    return lowered


def _build_boundary_pattern(term: str, case_sensitive: bool = False) -> re.Pattern[str]:
    """Compile a boundary-aware regex that handles symbols like C++, C#, .NET, Node.js."""
    stripped = term.strip()
    escaped = re.escape(stripped)
    # Allow flexible whitespace or hyphen between multi-word terms
    escaped = escaped.replace(r"\ ", r"[\s\-]+")
    flags = 0 if case_sensitive else re.IGNORECASE
    if stripped == "C":
        return re.compile(
            r"(?<!Series\s)(?<!Section\s)(?<!Schedule\s)(?<!Option\s)(?<!Track\s)"
            r"(?<!Class\s)(?<!Part\s)(?<!Plan\s)(?<!Type\s)(?<!Grade\s)"
            r"(?<![A-Za-z0-9_+#.\-/])C(?![A-Za-z0-9_+#.\-])",
            flags,
        )
    if len(stripped) == 1:
        # Strict boundaries for single-letter tokens (R) to avoid 'R&D'
        return re.compile(rf"(?<![A-Za-z0-9_+#.\-/]){escaped}(?![A-Za-z0-9_+#.\-&])", flags)
    # Use non-word/non-symbol boundaries so 'Go' != 'Google' and 'C' != 'C++'
    return re.compile(rf"(?<![A-Za-z0-9_+#.]){escaped}(?![A-Za-z0-9_+#])", flags)


@dataclass
class SkillNormalizer:
    """Normalizes raw skill names and extracts canonical skills from unstructured text."""

    entries: list[TaxonomyEntry]
    _lookup: dict[str, str] = field(init=False, default_factory=dict)
    _compact_lookup: dict[str, str] = field(init=False, default_factory=dict)
    _exact_lookup: dict[str, str] = field(init=False, default_factory=dict)
    _rules: list[_CompiledRule] = field(init=False, default_factory=list)
    _by_canonical: dict[str, TaxonomyEntry] = field(init=False, default_factory=dict)

    def __post_init__(self) -> None:
        rules: list[tuple[int, _CompiledRule]] = []
        for entry in self.entries:
            self._by_canonical[entry.canonical] = entry
            canon_key = _clean_key(entry.canonical)
            self._lookup.setdefault(canon_key, entry.canonical)
            self._compact_lookup.setdefault(re.sub(r"[^a-z0-9+#]", "", canon_key), entry.canonical)

            if entry.canonical in _SHORT_EXACT_TOKENS:
                self._exact_lookup.setdefault(entry.canonical, entry.canonical)
                rules.append(
                    (
                        len(entry.canonical),
                        _CompiledRule(
                            entry.canonical, _build_boundary_pattern(entry.canonical, True)
                        ),
                    )
                )
            else:
                rules.append(
                    (
                        len(entry.canonical),
                        _CompiledRule(
                            entry.canonical, _build_boundary_pattern(entry.canonical, False)
                        ),
                    )
                )

            for alias in entry.aliases:
                alias_clean = _clean_key(alias)
                self._lookup.setdefault(alias_clean, entry.canonical)
                self._compact_lookup.setdefault(
                    re.sub(r"[^a-z0-9+#]", "", alias_clean), entry.canonical
                )
                rules.append(
                    (
                        len(alias),
                        _CompiledRule(entry.canonical, _build_boundary_pattern(alias, False)),
                    )
                )

            for exact_alias in entry.exact_case_aliases:
                self._exact_lookup.setdefault(exact_alias.strip(), entry.canonical)
                self._lookup.setdefault(_clean_key(exact_alias), entry.canonical)
                rules.append(
                    (
                        len(exact_alias),
                        _CompiledRule(entry.canonical, _build_boundary_pattern(exact_alias, True)),
                    )
                )

        # Longer patterns first so specific matches precede shorter substrings
        rules.sort(key=lambda item: item[0], reverse=True)
        self._rules = [rule for _, rule in rules]

    @classmethod
    def from_yaml(cls, path: Path | str | None = None) -> SkillNormalizer:
        """Load skills taxonomy from YAML file."""
        resolved = Path(path) if path is not None else get_settings().taxonomy_config_path
        if not resolved.is_absolute() and not resolved.exists():
            # Support running from repo root or backend/
            candidate = Path(__file__).resolve().parents[3] / resolved
            if candidate.exists():
                resolved = candidate
        with resolved.open("r", encoding="utf-8") as f:
            payload: dict[str, Any] = yaml.safe_load(f) or {}

        entries: list[TaxonomyEntry] = []
        for item in payload.get("skills", []):
            entries.append(
                TaxonomyEntry(
                    canonical=str(item["canonical"]).strip(),
                    category=str(item["category"]).strip(),
                    aliases=tuple(
                        s for a in item.get("aliases", []) if (s := str(a).strip())
                    ),
                    exact_case_aliases=tuple(
                        s
                        for a in item.get("exact_case_aliases", [])
                        if (s := str(a).strip())
                    ),
                )
            )
        return cls(entries=entries)

    def normalize(self, raw_skill: str) -> str | None:
        """Map a raw skill string to its canonical taxonomy name, or None if unknown."""
        stripped = raw_skill.strip()
        if not stripped:
            return None
        if stripped in self._exact_lookup:
            return self._exact_lookup[stripped]

        cleaned = _clean_key(stripped)
        if cleaned in self._lookup:
            return self._lookup[cleaned]

        compact = re.sub(r"[^a-z0-9+#]", "", cleaned)
        if compact and compact in self._compact_lookup:
            return self._compact_lookup[compact]

        return None

    def normalize_many(self, raw_skills: list[str]) -> list[str]:
        """Normalize a list of raw skill strings, falling back to phrase extraction."""
        seen: set[str] = set()
        result: list[str] = []
        for raw in raw_skills:
            canonical = self.normalize(raw)
            if canonical:
                if canonical not in seen:
                    seen.add(canonical)
                    result.append(canonical)
                continue
            for extracted in self.extract_from_text(raw):
                if extracted not in seen:
                    seen.add(extracted)
                    result.append(extracted)
        return result

    def extract_from_text(self, text: str) -> list[str]:
        """Extract canonical skills found in free-form job title or description text."""
        if not text:
            return []
        found: set[str] = set()
        for rule in self._rules:
            if rule.canonical in found:
                continue
            if rule.pattern.search(text) and _has_context_for_skill(rule.canonical, text):
                found.add(rule.canonical)
        return sorted(found)

    def category_for(self, canonical: str) -> str | None:
        """Return category for a canonical skill."""
        entry = self._by_canonical.get(canonical)
        return entry.category if entry else None

    def canonical_names(self) -> list[str]:
        """Return sorted canonical skill names."""
        return sorted(self._by_canonical.keys())

    def alias_lookup(self) -> dict[str, str]:
        """Return cleaned lowercase/compact alias lookup mapping to canonical skill names."""
        return dict(self._lookup)


@lru_cache(maxsize=1)
def get_skill_normalizer() -> SkillNormalizer:
    """Return cached SkillNormalizer loaded from configured taxonomy YAML."""
    return SkillNormalizer.from_yaml()


def seed_taxonomy_db(db: Session, normalizer: SkillNormalizer | None = None) -> int:
    """Idempotently upsert all taxonomy entries into skills_taxonomy table."""
    norm = normalizer or SkillNormalizer.from_yaml()
    if not norm.entries:
        return 0

    dialect = db.bind.dialect.name if db.bind is not None else "postgresql"
    rows: list[dict[str, Any]] = [
        {
            "canonical": entry.canonical,
            "aliases": list(entry.aliases) + list(entry.exact_case_aliases),
            "category": entry.category,
        }
        for entry in norm.entries
    ]

    if dialect == "postgresql":
        stmt = pg_insert(SkillsTaxonomy).values(rows)
        stmt = stmt.on_conflict_do_update(
            index_elements=[SkillsTaxonomy.canonical],
            set_={
                "aliases": stmt.excluded.aliases,
                "category": stmt.excluded.category,
            },
        )
        db.execute(stmt)
    else:
        for row in rows:
            canonical = str(row["canonical"])
            aliases: list[str] = list(row["aliases"])
            category = str(row["category"])
            existing = db.get(SkillsTaxonomy, canonical)
            if existing is None:
                db.add(
                    SkillsTaxonomy(
                        canonical=canonical,
                        aliases=aliases,
                        category=category,
                    )
                )
            else:
                existing.aliases = aliases
                existing.category = category

    db.commit()
    return len(rows)
