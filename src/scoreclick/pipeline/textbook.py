"""Stage 04 · textbook indexing: page extraction, section indexing, retrieval, and citation check."""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from dataclasses import dataclass, field
from io import BytesIO
from typing import Any, Callable

import pypdfium2 as pdfium
from sqlalchemy import text

from scoreclick.core.auth import Scope
from scoreclick.core.errors import InvalidInputError
from scoreclick.db.engine import DatabaseService
from scoreclick.pipeline.exam_intake import DocumentRef
from scoreclick.storage.blobs import PrivateBlobStorage

OcrReader = Callable[[bytes], str]

_STOPWORDS = frozenset(
    {
        "a", "an", "and", "are", "as", "at", "be", "by", "for", "from", "has",
        "have", "in", "is", "it", "its", "of", "on", "or", "that", "the", "to",
        "was", "were", "what", "when", "where", "which", "with",
    }
)

_PRINTED_PAGE_RE = re.compile(
    r"^(?:page\s*[:\-]?\s*)?[-–]?\s*(\d{1,4})\s*[-–]?$",
    re.IGNORECASE,
)
_CHAPTER_HEADING_RE = re.compile(
    r"^(?:chapter|unit)\s+(\d+)(?:\s*[:.\-]\s*(.+))?$",
    re.IGNORECASE,
)
_SECTION_HEADING_RE = re.compile(
    r"^(?:section\s+)?(\d+\.\d+(?:\.\d+)?)\s+([A-Za-z].{2,100})$",
    re.IGNORECASE,
)
_AMBIGUOUS_PAGE_RE = re.compile(
    r"\b(fig\.?|figure|diagram|table|activity)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class BookPage:
    """Extracted textbook page keeping PDF and printed page numbers distinct."""

    pdf_page: int
    printed_page: int | None
    text: str
    lines: tuple[str, ...]
    used_ocr: bool = False
    ambiguous_material: bool = False
    page_image_blob_key: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "pdf_page": self.pdf_page,
            "printed_page": self.printed_page,
            "text": self.text,
            "lines": list(self.lines),
            "used_ocr": self.used_ocr,
            "ambiguous_material": self.ambiguous_material,
            "page_image_blob_key": self.page_image_blob_key,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> BookPage:
        printed = raw.get("printed_page")
        return cls(
            pdf_page=int(raw["pdf_page"]),
            printed_page=int(printed) if printed is not None else None,
            text=str(raw.get("text", "")),
            lines=tuple(str(x) for x in raw.get("lines", [])),
            used_ocr=bool(raw.get("used_ocr", False)),
            ambiguous_material=bool(raw.get("ambiguous_material", False)),
            page_image_blob_key=raw.get("page_image_blob_key"),
        )


@dataclass(frozen=True, slots=True)
class PageNumberMapping:
    """Explicit mapping between PDF page index and printed page number."""

    pdf_page: int
    printed_page: int | None

    def to_dict(self) -> dict[str, Any]:
        return {"pdf_page": self.pdf_page, "printed_page": self.printed_page}

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> PageNumberMapping:
        p = raw.get("printed_page")
        return cls(pdf_page=int(raw["pdf_page"]), printed_page=int(p) if p is not None else None)


@dataclass(frozen=True, slots=True)
class BookSection:
    """Verified textbook section within a pinned edition."""

    section_id: str
    title: str
    chapter_number: str | None
    section_number: str | None
    pdf_page_start: int
    pdf_page_end: int
    printed_page_start: int | None
    printed_page_end: int | None
    page_mappings: tuple[PageNumberMapping, ...]
    content_text: str
    page_image_refs: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "section_id": self.section_id,
            "title": self.title,
            "chapter_number": self.chapter_number,
            "section_number": self.section_number,
            "pdf_page_start": self.pdf_page_start,
            "pdf_page_end": self.pdf_page_end,
            "printed_page_start": self.printed_page_start,
            "printed_page_end": self.printed_page_end,
            "page_mappings": [m.to_dict() for m in self.page_mappings],
            "content_text": self.content_text,
            "page_image_refs": list(self.page_image_refs),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> BookSection:
        ps = raw.get("printed_page_start")
        pe = raw.get("printed_page_end")
        return cls(
            section_id=str(raw["section_id"]),
            title=str(raw["title"]),
            chapter_number=raw.get("chapter_number"),
            section_number=raw.get("section_number"),
            pdf_page_start=int(raw["pdf_page_start"]),
            pdf_page_end=int(raw["pdf_page_end"]),
            printed_page_start=int(ps) if ps is not None else None,
            printed_page_end=int(pe) if pe is not None else None,
            page_mappings=tuple(
                PageNumberMapping.from_dict(m) for m in raw.get("page_mappings", [])
            ),
            content_text=str(raw.get("content_text", "")),
            page_image_refs=tuple(str(x) for x in raw.get("page_image_refs", [])),
        )


@dataclass(frozen=True, slots=True)
class IndexRevision:
    """Immutable edition-pinned textbook section index."""

    index_revision_id: str
    edition: str
    document_id: str
    index_hash: str
    page_count: int
    sections: tuple[BookSection, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "index_revision_id": self.index_revision_id,
            "edition": self.edition,
            "document_id": self.document_id,
            "index_hash": self.index_hash,
            "page_count": self.page_count,
            "sections": [s.to_dict() for s in self.sections],
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> IndexRevision:
        return cls(
            index_revision_id=str(raw["index_revision_id"]),
            edition=str(raw["edition"]),
            document_id=str(raw.get("document_id", "")),
            index_hash=str(raw["index_hash"]),
            page_count=int(raw["page_count"]),
            sections=tuple(BookSection.from_dict(s) for s in raw.get("sections", [])),
        )


@dataclass(frozen=True, slots=True)
class Source:
    """Ranked textbook excerpt with explicit edition and distinct page locators."""

    edition: str
    index_revision_id: str
    section_id: str
    section_title: str
    pdf_page_start: int
    pdf_page_end: int
    printed_page_start: int | None
    printed_page_end: int | None
    excerpt: str
    score: float
    page_image_refs: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "edition": self.edition,
            "index_revision_id": self.index_revision_id,
            "section_id": self.section_id,
            "section_title": self.section_title,
            "pdf_page_start": self.pdf_page_start,
            "pdf_page_end": self.pdf_page_end,
            "printed_page_start": self.printed_page_start,
            "printed_page_end": self.printed_page_end,
            "excerpt": self.excerpt,
            "score": round(self.score, 4),
            "page_image_refs": list(self.page_image_refs),
        }


@dataclass(frozen=True, slots=True)
class ProposedRef:
    """Candidate textbook citation proposed for student feedback."""

    edition: str
    section_id: str
    excerpt: str
    pdf_page: int | None = None
    printed_page: int | None = None


@dataclass(frozen=True, slots=True)
class VerifiedRef:
    """Verified textbook citation safe to display in student feedback."""

    verified: bool
    edition: str
    index_revision_id: str
    section_id: str
    section_title: str
    pdf_page: int | None
    printed_page: int | None
    excerpt: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "verified": self.verified,
            "edition": self.edition,
            "index_revision_id": self.index_revision_id,
            "section_id": self.section_id,
            "section_title": self.section_title,
            "pdf_page": self.pdf_page,
            "printed_page": self.printed_page,
            "excerpt": self.excerpt,
        }


@dataclass(frozen=True, slots=True)
class UnresolvedRef:
    """Rejected or unverified textbook citation."""

    verified: bool
    reason: str
    edition: str
    section_id: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "verified": self.verified,
            "reason": self.reason,
            "edition": self.edition,
            "section_id": self.section_id,
        }


def _detect_printed_page(lines: list[str]) -> tuple[int | None, list[str]]:
    """Inspect top/bottom boundary lines for a printed page number without modifying PDF page."""
    if not lines:
        return None, lines
    candidates = [0, len(lines) - 1]
    for idx in reversed(candidates):
        if idx < 0 or idx >= len(lines):
            continue
        m = _PRINTED_PAGE_RE.match(lines[idx].strip())
        if m:
            num = int(m.group(1))
            if 1 <= num <= 1000:
                remaining = [ln for i, ln in enumerate(lines) if i != idx]
                return num, remaining
    return None, lines


def _render_page_png(page: pdfium.PdfPage, dpi: int = 150) -> bytes:
    img = page.render(scale=dpi / 72.0).to_pil()
    buf = BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


# 1. extract_book_pages
def extract_book_pages(
    document: DocumentRef,
    *,
    scope: Scope,
    storage: PrivateBlobStorage,
    ocr_reader: OcrReader | None = None,
    min_text_chars: int = 20,
) -> tuple[BookPage, ...]:
    """Extract textbook pages with page refs; use OCR and retain page images only when needed."""
    if scope.centre_id != document.centre_id:
        raise InvalidInputError("Scope centre_id does not match textbook document centre_id")

    pdf_bytes = storage.read_bytes(scope, document.blob_key)
    pdf = pdfium.PdfDocument(pdf_bytes)
    pages: list[BookPage] = []

    try:
        for idx in range(len(pdf)):
            pdf_page_num = idx + 1
            page = pdf[idx]
            try:
                textpage = page.get_textpage()
                try:
                    raw_text = textpage.get_text_range()
                finally:
                    textpage.close()

                cleaned_lines = [
                    re.sub(r"\s+", " ", ln).strip()
                    for ln in raw_text.splitlines()
                    if re.sub(r"\s+", " ", ln).strip()
                ]
                joined_len = sum(len(ln) for ln in cleaned_lines)
                used_ocr = False
                ambiguous = False
                image_blob_key: str | None = None

                if joined_len < min_text_chars:
                    ambiguous = True
                    png_bytes = _render_page_png(page, dpi=150)
                    image_blob_key = f"textbook/{document.document_id}/pages/page_{pdf_page_num:04d}.png"
                    storage.write_bytes(scope, image_blob_key, png_bytes)
                    if ocr_reader is not None:
                        ocr_text = ocr_reader(png_bytes)
                        used_ocr = True
                        cleaned_lines = [
                            re.sub(r"\s+", " ", ln).strip()
                            for ln in ocr_text.splitlines()
                            if re.sub(r"\s+", " ", ln).strip()
                        ]
                elif _AMBIGUOUS_PAGE_RE.search("\n".join(cleaned_lines)):
                    ambiguous = True
                    png_bytes = _render_page_png(page, dpi=150)
                    image_blob_key = f"textbook/{document.document_id}/pages/page_{pdf_page_num:04d}.png"
                    storage.write_bytes(scope, image_blob_key, png_bytes)

                printed_page, body_lines = _detect_printed_page(cleaned_lines)
                pages.append(
                    BookPage(
                        pdf_page=pdf_page_num,
                        printed_page=printed_page,
                        text="\n".join(body_lines),
                        lines=tuple(body_lines),
                        used_ocr=used_ocr,
                        ambiguous_material=ambiguous,
                        page_image_blob_key=image_blob_key,
                    )
                )
            finally:
                page.close()
    finally:
        pdf.close()

    return tuple(pages)


def _slugify(val: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9]+", "_", val).strip("_").lower()
    return cleaned[:32] or "book"


# 2. build_section_index
def build_section_index(
    pages: tuple[BookPage, ...] | list[BookPage],
    edition: str,
    *,
    document_id: str = "",
    scope: Scope | None = None,
    db: DatabaseService | None = None,
) -> IndexRevision:
    """Group textbook pages into verified sections keeping printed and PDF pages distinct."""
    edition_clean = edition.strip()
    if not edition_clean:
        raise InvalidInputError("Textbook edition is required to build section index")
    if not pages:
        raise InvalidInputError("Cannot build textbook index from empty pages")

    sections_raw: list[dict[str, Any]] = []
    current_chapter: str | None = None
    current_section: dict[str, Any] | None = None

    def _start_section(
        *,
        title: str,
        chapter_num: str | None,
        section_num: str | None,
        pdf_page: int,
        printed_page: int | None,
        img_ref: str | None,
    ) -> dict[str, Any]:
        key_base = section_num or (f"ch{chapter_num}" if chapter_num else f"p{pdf_page}")
        sec_id = f"SEC_{key_base.replace('.', '_')}"
        existing_ids = {s["section_id"] for s in sections_raw}
        if sec_id in existing_ids:
            sec_id = f"{sec_id}_p{pdf_page}"
        return {
            "section_id": sec_id,
            "title": title.strip(),
            "chapter_number": chapter_num,
            "section_number": section_num,
            "page_map": {pdf_page: printed_page},
            "lines": [],
            "image_refs": [img_ref] if img_ref else [],
        }

    for pg in pages:
        page_lines = list(pg.lines) if pg.lines else [ln.strip() for ln in pg.text.splitlines() if ln.strip()]
        for ln in page_lines:
            ch_m = _CHAPTER_HEADING_RE.match(ln)
            if ch_m:
                current_chapter = ch_m.group(1)
                ch_title = ln.strip()
                if current_section is not None:
                    sections_raw.append(current_section)
                current_section = _start_section(
                    title=ch_title,
                    chapter_num=current_chapter,
                    section_num=None,
                    pdf_page=pg.pdf_page,
                    printed_page=pg.printed_page,
                    img_ref=pg.page_image_blob_key,
                )
                current_section["lines"].append(ln)
                continue

            sec_m = _SECTION_HEADING_RE.match(ln)
            if sec_m:
                sec_num = sec_m.group(1)
                ch_from_sec = sec_num.split(".")[0]
                current_chapter = current_chapter or ch_from_sec
                if current_section is not None:
                    sections_raw.append(current_section)
                current_section = _start_section(
                    title=ln.strip(),
                    chapter_num=current_chapter,
                    section_num=sec_num,
                    pdf_page=pg.pdf_page,
                    printed_page=pg.printed_page,
                    img_ref=pg.page_image_blob_key,
                )
                current_section["lines"].append(ln)
                continue

            if current_section is None:
                current_section = _start_section(
                    title="Front Matter / Unheaded Content",
                    chapter_num=current_chapter,
                    section_num=None,
                    pdf_page=pg.pdf_page,
                    printed_page=pg.printed_page,
                    img_ref=pg.page_image_blob_key,
                )

            current_section["page_map"].setdefault(pg.pdf_page, pg.printed_page)
            if pg.page_image_blob_key and pg.page_image_blob_key not in current_section["image_refs"]:
                current_section["image_refs"].append(pg.page_image_blob_key)
            current_section["lines"].append(ln)

        if current_section is not None:
            current_section["page_map"].setdefault(pg.pdf_page, pg.printed_page)

    if current_section is not None:
        sections_raw.append(current_section)

    sections: list[BookSection] = []
    for raw in sections_raw:
        pmap = raw["page_map"]
        pdf_pages = sorted(pmap)
        printed_vals = [pmap[p] for p in pdf_pages if pmap[p] is not None]
        sections.append(
            BookSection(
                section_id=raw["section_id"],
                title=raw["title"],
                chapter_number=raw["chapter_number"],
                section_number=raw["section_number"],
                pdf_page_start=pdf_pages[0],
                pdf_page_end=pdf_pages[-1],
                printed_page_start=min(printed_vals) if printed_vals else None,
                printed_page_end=max(printed_vals) if printed_vals else None,
                page_mappings=tuple(
                    PageNumberMapping(pdf_page=p, printed_page=pmap[p]) for p in pdf_pages
                ),
                content_text="\n".join(raw["lines"]),
                page_image_refs=tuple(raw["image_refs"]),
            )
        )

    canonical_payload = {
        "edition": edition_clean,
        "document_id": document_id,
        "page_count": len(pages),
        "sections": [s.to_dict() for s in sections],
    }
    canonical_str = json.dumps(canonical_payload, sort_keys=True, separators=(",", ":"))
    index_hash = hashlib.sha256(canonical_str.encode("utf-8")).hexdigest()
    index_revision_id = f"idx_{_slugify(edition_clean)}_{index_hash[:12]}"

    index_rev = IndexRevision(
        index_revision_id=index_revision_id,
        edition=edition_clean,
        document_id=document_id,
        index_hash=index_hash,
        page_count=len(pages),
        sections=tuple(sections),
    )

    if db is not None and scope is not None and document_id:
        with db.engine.begin() as conn:
            existing = conn.execute(
                text(
                    "SELECT index_revision_id FROM book_index_revisions "
                    "WHERE centre_id = :cid AND document_id = :did AND edition = :ed AND index_hash = :ihash"
                ),
                {
                    "cid": scope.centre_id,
                    "did": document_id,
                    "ed": edition_clean,
                    "ihash": index_hash,
                },
            ).first()
            if existing:
                index_rev = IndexRevision(
                    index_revision_id=str(existing[0]),
                    edition=edition_clean,
                    document_id=document_id,
                    index_hash=index_hash,
                    page_count=len(pages),
                    sections=tuple(sections),
                )
            else:
                conn.execute(
                    text(
                        "INSERT INTO book_index_revisions "
                        "(index_revision_id, centre_id, document_id, edition, index_hash, "
                        "page_count, section_count, index_json) "
                        "VALUES (:irid, :cid, :did, :ed, :ihash, :pcnt, :scnt, CAST(:ij AS jsonb))"
                    ),
                    {
                        "irid": index_revision_id,
                        "cid": scope.centre_id,
                        "did": document_id,
                        "ed": edition_clean,
                        "ihash": index_hash,
                        "pcnt": len(pages),
                        "scnt": len(sections),
                        "ij": canonical_str,
                    },
                )
                for sec in sections:
                    conn.execute(
                        text(
                            "INSERT INTO book_sections "
                            "(section_pk, index_revision_id, centre_id, edition, section_id, title, "
                            "chapter_number, section_number, pdf_page_start, pdf_page_end, "
                            "printed_page_start, printed_page_end, content_text, page_image_refs_json) "
                            "VALUES (:spk, :irid, :cid, :ed, :sid, :title, :ch, :snum, :pps, :ppe, "
                            ":prs, :pre, :txt, CAST(:irefs AS jsonb))"
                        ),
                        {
                            "spk": f"{index_revision_id}:{sec.section_id}",
                            "irid": index_revision_id,
                            "cid": scope.centre_id,
                            "ed": edition_clean,
                            "sid": sec.section_id,
                            "title": sec.title,
                            "ch": sec.chapter_number,
                            "snum": sec.section_number,
                            "pps": sec.pdf_page_start,
                            "ppe": sec.pdf_page_end,
                            "prs": sec.printed_page_start,
                            "pre": sec.printed_page_end,
                            "txt": sec.content_text,
                            "irefs": json.dumps(list(sec.page_image_refs)),
                        },
                    )

    return index_rev


def _tokenize_query(text_val: str) -> list[str]:
    normalized = re.sub(r"'s\b", "", text_val.lower())
    raw = re.findall(r"[a-z0-9]+", normalized)
    return [tok for tok in raw if len(tok) >= 2 and tok not in _STOPWORDS]


def _extract_best_excerpt(content_text: str, terms: list[str], max_chars: int = 240) -> str:
    lines = [ln.strip() for ln in content_text.splitlines() if ln.strip()]
    if not lines:
        return ""
    best_line = lines[0]
    best_hits = -1
    for ln in lines:
        low = ln.lower()
        hits = sum(1 for t in terms if t in low)
        if hits > best_hits:
            best_hits = hits
            best_line = ln
    return best_line[:max_chars]


# 3. retrieve_revision_sources
def retrieve_revision_sources(
    index: IndexRevision,
    concept: str,
    query: str,
    *,
    top_k: int = 5,
    min_score: float = 0.5,
) -> tuple[Source, ...]:
    """Rank sections in the pinned edition; return empty tuple on weak evidence."""
    combined_query = f"{concept} {query}".strip()
    terms = list(dict.fromkeys(_tokenize_query(combined_query)))
    if not terms:
        return ()

    phrase_clean = re.sub(r"'s\b", "", query.strip().lower())
    ranked: list[Source] = []

    for sec in index.sections:
        title_low = re.sub(r"'s\b", "", sec.title.lower())
        body_low = re.sub(r"'s\b", "", sec.content_text.lower())

        title_tokens = set(_tokenize_query(title_low))
        body_tokens = set(_tokenize_query(body_low))
        all_tokens = title_tokens | body_tokens

        matched_terms = [t for t in terms if t in all_tokens]
        if not matched_terms:
            continue

        coverage = len(matched_terms) / len(terms)
        title_coverage = sum(1 for t in terms if t in title_tokens) / len(terms)
        phrase_bonus = 0.35 if (phrase_clean and len(phrase_clean) >= 4 and phrase_clean in body_low) else 0.0
        title_phrase_bonus = 0.25 if (phrase_clean and len(phrase_clean) >= 4 and phrase_clean in title_low) else 0.0

        score = (0.65 * coverage) + (0.35 * title_coverage) + phrase_bonus + title_phrase_bonus
        if score < min_score:
            continue

        excerpt = _extract_best_excerpt(sec.content_text, matched_terms)
        ranked.append(
            Source(
                edition=index.edition,
                index_revision_id=index.index_revision_id,
                section_id=sec.section_id,
                section_title=sec.title,
                pdf_page_start=sec.pdf_page_start,
                pdf_page_end=sec.pdf_page_end,
                printed_page_start=sec.printed_page_start,
                printed_page_end=sec.printed_page_end,
                excerpt=excerpt,
                score=score,
                page_image_refs=sec.page_image_refs,
            )
        )

    ranked.sort(key=lambda s: (-s.score, s.pdf_page_start, s.section_id))
    return tuple(ranked[:top_k])


def _normalize_ws(val: str) -> str:
    return re.sub(r"\s+", " ", val).strip().lower()


# 4. verify_book_reference
def verify_book_reference(
    index: IndexRevision,
    proposed_ref: ProposedRef,
) -> VerifiedRef | UnresolvedRef:
    """Verify exact edition, PDF/printed page locators, and supporting quote before citing."""
    if proposed_ref.edition.strip() != index.edition:
        return UnresolvedRef(
            verified=False,
            reason=f"Edition mismatch: expected '{index.edition}', got '{proposed_ref.edition}'",
            edition=proposed_ref.edition,
            section_id=proposed_ref.section_id,
        )

    section = next((s for s in index.sections if s.section_id == proposed_ref.section_id), None)
    if section is None:
        return UnresolvedRef(
            verified=False,
            reason=f"Unknown section_id '{proposed_ref.section_id}' in edition '{index.edition}'",
            edition=proposed_ref.edition,
            section_id=proposed_ref.section_id,
        )

    if proposed_ref.pdf_page is not None:
        if not (section.pdf_page_start <= proposed_ref.pdf_page <= section.pdf_page_end):
            return UnresolvedRef(
                verified=False,
                reason=f"pdf_page {proposed_ref.pdf_page} outside section range [{section.pdf_page_start}, {section.pdf_page_end}]",
                edition=proposed_ref.edition,
                section_id=proposed_ref.section_id,
            )

    if proposed_ref.printed_page is not None:
        valid_printed = {m.printed_page for m in section.page_mappings if m.printed_page is not None}
        if proposed_ref.printed_page not in valid_printed:
            return UnresolvedRef(
                verified=False,
                reason=f"printed_page {proposed_ref.printed_page} not found in section '{section.section_id}'",
                edition=proposed_ref.edition,
                section_id=proposed_ref.section_id,
            )

    if proposed_ref.pdf_page is not None and proposed_ref.printed_page is not None:
        matching_map = next(
            (m for m in section.page_mappings if m.pdf_page == proposed_ref.pdf_page),
            None,
        )
        if matching_map is None or matching_map.printed_page != proposed_ref.printed_page:
            return UnresolvedRef(
                verified=False,
                reason=(
                    f"pdf_page {proposed_ref.pdf_page} does not correspond to "
                    f"printed_page {proposed_ref.printed_page}"
                ),
                edition=proposed_ref.edition,
                section_id=proposed_ref.section_id,
            )

    excerpt_norm = _normalize_ws(proposed_ref.excerpt)
    if len(excerpt_norm) < 5:
        return UnresolvedRef(
            verified=False,
            reason="Supporting excerpt is missing or too short to verify",
            edition=proposed_ref.edition,
            section_id=proposed_ref.section_id,
        )

    section_norm = _normalize_ws(section.content_text)
    if excerpt_norm not in section_norm:
        return UnresolvedRef(
            verified=False,
            reason="Supporting excerpt not found in pinned section text",
            edition=proposed_ref.edition,
            section_id=proposed_ref.section_id,
        )

    resolved_pdf = proposed_ref.pdf_page or section.pdf_page_start
    resolved_printed = proposed_ref.printed_page
    if resolved_printed is None:
        m = next((pm for pm in section.page_mappings if pm.pdf_page == resolved_pdf), None)
        resolved_printed = m.printed_page if m else section.printed_page_start

    return VerifiedRef(
        verified=True,
        edition=index.edition,
        index_revision_id=index.index_revision_id,
        section_id=section.section_id,
        section_title=section.title,
        pdf_page=resolved_pdf,
        printed_page=resolved_printed,
        excerpt=proposed_ref.excerpt.strip(),
    )
