import asyncio
import json
import re
from typing import Union
from collections import Counter, defaultdict
import warnings
try:
    import json_repair as _json_repair
except Exception:
    _json_repair = None

from .utils import (
    list_of_list_to_csv,
    truncate_list_by_token_size,
    split_string_by_multi_markers,
    logger,
    locate_json_string_body_from_string,
    process_combine_contexts,
    clean_str,
    edge_vote_path,
    encode_string_by_tiktoken,
    decode_tokens_by_tiktoken,
    is_float_regex,
    pack_user_ass_to_openai_messages,
    compute_mdhash_id,
    calculate_similarity,
    cal_path_score_list,
)
from .base import (
    BaseGraphStorage,
    BaseKVStorage,
    BaseVectorStorage,
    TextChunkSchema,
    QueryParam,
)
from .prompt import GRAPH_FIELD_SEP, PROMPTS


def _loads_json_loose(raw_text: str):
    text = str(raw_text or "").strip()
    if not text:
        raise json.JSONDecodeError("empty", "", 0)
    if _json_repair is not None:
        return _json_repair.loads(text)
    body = locate_json_string_body_from_string(text)
    if body:
        text = body
    return json.loads(text)


# ── PDF / academic paper pre-processing ──────────────────────────────────

# Patterns that look like page artifacts (page number, running header, DOI line)
_PAGE_NUMBER_LINE = re.compile(
    r"^\s*\-?\s*\d{1,4}\s*\-?\s*$",          # standalone page number
    re.MULTILINE,
)
_DOI_LINE = re.compile(r"\b10\.\d{4,}/[^\s]+\b")      # DOI
_JOURNAL_HEADER = re.compile(                           # running headers
    r"^\s*(?:nature|science|cell|ieee|acm|springer|elsevier|arxiv)\s*[:\-]?\s*\d*\s*$",
    re.MULTILINE | re.IGNORECASE,
)

# LaTeX / math regions to protect from splitting
_MATH_INLINE_RE = re.compile(r"(?<!\$)\$(?!\$)(.+?)(?<!\$)\$(?!\$)")    # $...$
_MATH_DISPLAY_RE = re.compile(r"\$\$(.+?)\$\$", re.DOTALL)              # $$...$$
_MATH_ENV_RE = re.compile(                                               # \begin{...}...\end{...}
    r"\\begin\{(?:equation|align|gather|eqnarray)\*?\}(.+?)\\end\{(?:equation|align|gather|eqnarray)\*?\}",
    re.DOTALL | re.IGNORECASE,
)


def _preprocess_academic_text(text: str) -> str:
    """Clean PDF extraction artifacts and protect math regions.

    - Fixes ``word-\\nword`` hyphenation (common in PDF extraction)
    - Strips isolated page numbers and journal running headers
    - Wraps math regions in sentinel markers to prevent mid-equation splits

    Returns cleaned text with paragraph breaks (``\\n\\n``) restored where
    academic section keywords suggest a boundary.
    """
    if not text:
        return ""

    text = text.replace("\r\n", "\n").replace("\r", "\n")

    # 1. Fix PDF hyphenation at line breaks: "frag-\nmented" → "fragmented"
    text = re.sub(r"(\w)-\n(\w)", r"\1\2", text)

    # 2. Strip isolated page-number lines
    text = _PAGE_NUMBER_LINE.sub("", text)

    # 3. Strip journal running-header lines (short lines ≤ 80 chars matching journal patterns)
    lines = text.split("\n")
    cleaned_lines: list[str] = []
    for line in lines:
        stripped = line.strip()
        if not stripped:
            cleaned_lines.append(line)
            continue
        if _JOURNAL_HEADER.match(stripped) and len(stripped) <= 80:
            continue
        cleaned_lines.append(line)
    text = "\n".join(cleaned_lines)

    # 4. Collapse ≥3 consecutive newlines into exactly 2
    text = re.sub(r"\n{3,}", "\n\n", text)

    # 5. Protect math regions with sentinel markers
    #    Replace $...$ / $$...$$ / \begin{equation}...\end{equation} with
    #    <<<MATH_N>>> placeholders so splitters never cut inside them.
    global _math_placeholders  # noqa: PLW0602
    _math_placeholders = {}

    def _save_math(m: re.Match) -> str:
        idx = len(_math_placeholders)
        _math_placeholders[idx] = m.group(0)
        return f" <<<MATH_{idx}>>> "

    # order matters: display/env first, then inline
    text = _MATH_DISPLAY_RE.sub(_save_math, text)
    text = _MATH_ENV_RE.sub(_save_math, text)
    text = _MATH_INLINE_RE.sub(_save_math, text)

    # 6. Restore paragraph structure from flat text
    #    When PDF extraction collapsed everything to single line, use
    #    academic section markers to re-insert paragraph breaks.
    if "\n\n" not in text:
        text = _recover_paragraphs_from_flat_text(text)

    return text


def _restore_math(text: str) -> str:
    """Restore math regions from placeholders after splitting is done."""
    global _math_placeholders
    for idx, orig in _math_placeholders.items():
        text = text.replace(f"<<<MATH_{idx}>>>", orig)
    _math_placeholders = {}
    return text

_math_placeholders: dict[int, str] = {}


_REFERENCE_ENTRY_RE = re.compile(
    r"\n(?=\[\d+\])"                               # [1]  [42]
    r"|\n(?=\d+\.\s+[A-Z])"                        # 1. Smith, J.
    r"|\n(?=[A-Z][a-z]+,\s+[A-Z]\.\s*,?\s*\d{4})" # Smith, J., 2024
)

_FIGURE_TABLE_CAPTION_RE = re.compile(
    r"\n(?=(?:Figure|Fig\.|Table|Scheme|Algorithm)\s+\d+\s*[\.:\-–—]\s)",
    re.IGNORECASE,
)


def _split_by_academic_sections(text: str) -> list[str]:
    """Split at numbered/named academic section headers.

    Sections like ``1. Introduction``, ``2.1 Methods``, ``III. Results``,
    ``Abstract``, ``References`` become their own units (header line + content
    up to the next section marker are kept together for further refinement).
    """
    if not text.strip():
        return [text]

    # Combined pattern: first four alternations match numbered/lettered section
    # headers including their titles (up to 120 chars, stopping before period or newline).
    # The last alternation matches named section keywords as stand-alone units.
    combined = re.compile(
        r"("
        # 3.1.2 Section Title  (numbered sub-sub-sections)
        r"\d+\.\d+(?:\.\d+)*\s+[A-Z][^\n.]{0,120}"
        # 1. Introduction / 2. Methods / 4. R (numbered top-level — prefer long match first)
        r"|\d+\.\s+[A-Z][^\n.]{0,120}"
        r"|\d+\.\s+(?:Introduction|Method|Experiment|Result|Discussion|Conclusion|Abstract|Background|Related\s+Work|Future\s+Work|Reference|Bibliograph|Acknowled|Appendix|Supplementary)\b"
        # III. / IV. / B.1 / A.2
        r"|[IVXLCDM]{1,5}\.\s+[A-Z][^\n.]{0,120}"
        r"|[A-Z]\.\d+\.?\s+[A-Z][^\n.]{0,120}"
        # Named sections as stand-alone keywords
        r"|\b(?:Abstract|Introduction|Related\s+Work|Background|Method|Experiment|Results?\s+and\s+Discussion|Discussion|Conclusion|Future\s+Work|Acknowledg(?:ment|ledge?ments?)|Funding|References?|Bibliography|Appendix|Supplementary)\b"
        r")",
        re.MULTILINE,
    )

    pieces: list[str] = []
    prev_end = 0
    for m in combined.finditer(text):
        start = m.start()
        # only split if match is at a natural boundary (start of line or after period+newline)
        char_before = text[start - 1:start] if start > 0 else "\n"
        if char_before not in ("\n", ".", "?", "!", "\x00"):
            # heuristic: only treat as section if preceded by newline or sentence end
            if start > 80:
                continue  # likely mid-sentence mention of "introduction" etc.

        before = text[prev_end:start].strip()
        if before:
            pieces.append(before)
        pieces.append(m.group(0).strip())
        prev_end = m.end()

    tail = text[prev_end:].strip()
    if tail:
        # If tail starts with punctuation, re-attach it to the last piece
        # to avoid orphaned ". " producing double spacing on join.
        if pieces and re.match(r"^[.,;:!?)]", tail):
            pieces[-1] = (pieces[-1] + tail[0]).rstrip()
            tail = tail[1:].strip()
    if tail:
        pieces.append(tail)

    return pieces if len(pieces) > 1 else [text]


def _split_by_reference_entries(text: str) -> list[str]:
    """Split text at individual reference/bibliography entries."""
    parts = _REFERENCE_ENTRY_RE.split(text)
    return [p.strip() for p in parts if p.strip()]


def _split_by_figure_captions(text: str) -> list[str]:
    """Split at figure/table caption boundaries."""
    parts = _FIGURE_TABLE_CAPTION_RE.split(text)
    return [p.strip() for p in parts if p.strip()]


def _recover_paragraphs_from_flat_text(text: str) -> str:
    """When PDF extraction collapsed all whitespace, re-insert ``\\n\\n``
    before academic section keywords to restore minimal paragraph structure."""
    # Insert double-newline before common section keywords when preceded by period+space
    markers = [
        r"(?<=\.)\s+(?=\bAbstract\b)",
        r"(?<=\.)\s+(?=\bIntroduction\b)",
        r"(?<=\.)\s+(?=\bRelated\s+Work\b)",
        r"(?<=\.)\s+(?=\bBackground\b)",
        r"(?<=\.)\s+(?=\bMethod)",
        r"(?<=\.)\s+(?=\bExperimental?\b)",
        r"(?<=\.)\s+(?=\bResults?\b)",
        r"(?<=\.)\s+(?=\bDiscussion\b)",
        r"(?<=\.)\s+(?=\bConclusion\b)",
        r"(?<=\.)\s+(?=\bFuture\s+Work\b)",
        r"(?<=\.)\s+(?=\bAcknowledg)",
        r"(?<=\.)\s+(?=\bReferences?\b)",
        r"(?<=\.)\s+(?=\bBibliography\b)",
        r"(?<=\.)\s+(?=\bAppendix\b)",
    ]
    for pat in markers:
        text = re.sub(pat, "\n\n", text, flags=re.IGNORECASE)

    return text


# ── semantic split helpers ──────────────────────────────────────────────

_HEADER_PATTERN = re.compile(r"^(#{1,6}\s)", re.MULTILINE)

_SENTENCE_TERMINATOR_RE = re.compile(
    # CJK terminators (keep delimiter with preceding text)
    r"(?<=[。！？；])\s*"
    # English terminators followed by space+capital letter (but NOT "e.g." "i.e." "et al." "Fig." "Eq.")
    r"|(?<=[.!?])\s+(?=[A-Z])"
    # Semicolon followed by newline or space+capital
    r"|(?<=;)\s*\n\s*"
    r"|(?<=;)\s+(?=[A-Z])",
)

_LIST_ITEM_RE = re.compile(
    r"\n(?=[-*·•◦▪▸►]\s)"          # unordered: - * · • ◦ ▪ ▸ ►
    r"|\n(?=\d+[.)]\s)"             # ordered: 1. 1)
    r"|\n(?=```)"                    # code block start / end
    r"|\n(?=```$)",
    re.MULTILINE,
)

# Abbreviation guard: don't split after abbreviations, section numbers,
# or Roman numerals — otherwise "1. Introduction" becomes "1." + "Introduction".
_ABBREV_GUARD = re.compile(
    r"\b(?:e\.g|i\.e|et\s+al|vs|etc|Fig|Eq|Eqs|Ref|Refs|Vol|pp|Chap|Sec|"
    r"approx|resp|cf|viz|Dr|Mr|Mrs|Ms|Prof|St|Ave|Rd|Blvd)\s*$"
    r"|^\s*\d+(?:\.\d+)*\.?\s*$"                # "1", "2.", "3.1", "4.1.2."
    r"|^\s*[IVXLCDM]{1,5}\.*\s*$",              # "III", "IV.", "XII."
    re.IGNORECASE,
)


def _split_by_blank_lines(text: str) -> list[str]:
    """Split text by blank lines (paragraph boundaries)."""
    return [b.strip() for b in re.split(r"\n\s*\n", text) if b.strip()]


def _split_at_headers(text: str) -> list[str]:
    """Split text at markdown header boundaries.  Header line becomes its own unit."""
    if not re.search(r"^#{1,6}\s", text, re.MULTILINE):
        return [text]

    pieces: list[str] = []
    prev_end = 0
    for m in re.finditer(r"^(#{1,6}\s.*(?:\n|$))", text, re.MULTILINE):
        before = text[prev_end:m.start()].strip()
        if before:
            pieces.append(before)
        pieces.append(m.group(1).strip())
        prev_end = m.end()

    tail = text[prev_end:].strip()
    if tail:
        pieces.append(tail)
    return pieces


def _split_by_sentence_terminators(text: str) -> list[str]:
    """Split a text block into sentence-level units using CJK/EN terminators.

    Guards against splitting on abbreviations like *e.g.*, *i.e.*, *Fig. 1*.
    """
    parts = _SENTENCE_TERMINATOR_RE.split(text)
    result: list[str] = []
    carry = ""
    for p in parts:
        p = p.strip()
        if not p:
            continue
        if carry:
            # the terminator belongs to the *previous* sentence
            result[-1] = (result[-1] + " " + carry + p).strip()
            carry = ""
        elif _ABBREV_GUARD.search(result[-1] if result else "") and p:
            # e.g. "Fig."  → don't split, rejoin with next part
            if result:
                result[-1] = (result[-1] + " " + p).strip()
            else:
                result.append(p)
        else:
            result.append(p)

    return [r for r in result if r]


def _split_by_flat_list_items(text: str) -> list[str]:
    """Split text at list items even in flat (no-newline) text.

    Handles sentences like *...three categories: (1) method A, (2) method B...*
    """
    parts = re.split(r"\s*(?=\(\d+\))", text)
    return [p.strip() for p in parts if p.strip()]


def _is_academic_section_line(text: str) -> bool:
    """Heuristic: does this text look like an academic section header?"""
    text = text.strip()
    if not text:
        return False
    return bool(
        re.match(r"^\d+\.\d+(?:\.\d+)*\s+[A-Z]", text)
        or re.match(r"^\d+\.\s+(?:[A-Z]|\b(?:Introduction|Method|Experiment|Result|Discussion|Conclusion|Abstract|Background|Related|Future|Reference|Bibliograph|Acknowled|Appendix|Supplementary)\b)", text)
        or re.match(r"^[IVXLCDM]{1,5}\.\s+[A-Z]", text)
        or re.match(r"^[A-Z]\.\d+\.?\s+[A-Z]", text)
        or re.match(
            r"^(?:Abstract|Introduction|Related\s+Work|Background"
            r"|Method(?:ology|s)?"
            r"|Experiment(?:al)?(?:\s+(?:Setup|Design|Procedure|Results?|Section))?"
            r"|Results?(?:\s+and\s+Discussion)?"
            r"|Discussion"
            r"|Conclusion(?:\s+and\s+Future\s+Work)?"
            r"|Future\s+Work|Outlook"
            r"|Acknowled(?:gment|gements?)?"
            r"|Funding"
            r"|References?|Bibliography|Works?\s+Cited"
            r"|Appendix|Appendices"
            r"|Supplementary(?:\s+(?:Material|Information|Data))?"
            r"|Data\s+Availability|Code\s+Availability"
            r"|Author\s+Contributions?"
            r"|Conflict(?:s)?\s+of\s+Interest"
            r"|Ethics\s+Statement"
            r"|List\s+of\s+(?:Figures|Tables|Abbreviations|Symbols)"
            r")$",
            text,
            re.IGNORECASE,
        )
    )


def _split_by_list_items(text: str) -> list[str]:
    """Split text at list-item and code-block boundaries."""
    parts = _LIST_ITEM_RE.split(text)
    return [p.strip() for p in parts if p.strip()]


def _flat_refine(units: list[str], fn: callable) -> list[str]:
    """Run *fn* over every unit and flatten the result."""
    out: list[str] = []
    for u in units:
        out.extend(fn(u))
    return out


# ── paragraph-aware semantic split ──────────────────────────────────────

# Each unit is (text, join_prefix) where *join_prefix* is what to insert
# *before* this unit when concatenating: '' for the first unit,
# ' ' for same-paragraph continuation, '\n\n' for paragraph breaks.
_Unit = tuple[str, str]


def _semantic_split(text: str) -> list[_Unit]:
    """Split *text* into minimal semantic units carrying join-prefix metadata.

    Breakpoint priority for academic papers (applied in order):
    1. Academic section headers (``1. Introduction``, ``Abstract``, ``III. Results`` …)
    2. Markdown headers (``#`` … ``######``)
    3. Blank lines → paragraph boundaries  (join_prefix = ``'\\n\\n'``)
    4. Figure / table captions
    5. Sentence terminators (。！？.!?；;) with abbreviation guards
    6. List-item / code-block / reference-entry boundaries

    Math regions (``$...$``, ``$$...$$``, ``\\begin{equation}...``) are
    protected from splitting during preprocessing and restored afterwards.
    """
    text = text.replace("\r\n", "\n").replace("\r", "\n")

    paragraphs = _split_by_blank_lines(text)
    result: list[_Unit] = []

    for pi, para in enumerate(paragraphs):
        # within each paragraph, run the finer splitters
        sub_units = [para]
        sub_units = _flat_refine(sub_units, _split_by_academic_sections)
        sub_units = _flat_refine(sub_units, _split_at_headers)
        sub_units = _flat_refine(sub_units, _split_by_figure_captions)
        sub_units = _flat_refine(sub_units, _split_by_sentence_terminators)
        sub_units = _flat_refine(sub_units, _split_by_flat_list_items)
        sub_units = _flat_refine(sub_units, _split_by_list_items)

        # In reference section: split each entry as its own unit
        if _looks_like_reference_section(para):
            sub_units = _flat_refine(sub_units, _split_by_reference_entries)

        for si, unit in enumerate(sub_units):
            if not unit:
                continue
            is_header = bool(re.match(r"^#{1,6}\s", unit))
            is_academic_sec = _is_academic_section_line(unit)
            if pi == 0 and si == 0:
                prefix = ""
            elif si == 0 or is_header or is_academic_sec:
                prefix = "\n\n"   # structural boundary
            else:
                prefix = " "      # same paragraph
            result.append((unit, prefix))

    return result


def _looks_like_reference_section(text: str) -> bool:
    """Detect if text block is likely a reference / bibliography section."""
    first_line = text.split("\n")[0].strip().lower()
    section_markers = [
        "reference", "bibliography", "works cited", "literature cited",
    ]
    if any(m in first_line for m in section_markers):
        return True
    # Heuristic: multiple lines starting with [N] or N. pattern
    ref_lines = 0
    total_lines = 0
    for line in text.split("\n")[:20]:
        line = line.strip()
        if not line:
            continue
        total_lines += 1
        if re.match(r"^\[\d+\]", line) or re.match(r"^\d+\.\s+[A-Z]", line):
            ref_lines += 1
    return ref_lines >= 3 and ref_lines / max(total_lines, 1) >= 0.5


# ── chunk builder ───────────────────────────────────────────────────────

def _build_chunks(
    units: list[_Unit],
    overlap_token_size: int,
    max_token_size: int,
    tiktoken_model: str,
) -> list[dict]:
    """Greedily merge *units* into chunks, respecting ``max_token_size``.

    Each unit is ``(text, join_prefix)``.  *join_prefix* is honoured during
    concatenation so paragraph structure is preserved.

    Overlap: the next chunk prepends as many trailing units from the
    previous chunk as possible while their total tokens ≤ *overlap_token_size*.
    """
    if not units:
        return []

    # pre-compute token counts for each unit
    unit_triples: list[tuple[str, str, int]] = [
        (text, prefix, len(encode_string_by_tiktoken(text, model_name=tiktoken_model)))
        for text, prefix in units
    ]

    if max_token_size <= 0:
        max_token_size = 1024

    chunks: list[dict] = []
    chunk_idx = 0
    buf: list[tuple[str, str, int]] = []   # (text, prefix, token_count)
    buf_tokens = 0
    i = 0

    def _emit(buf_items: list[tuple[str, str, int]], token_total: int):
        nonlocal chunk_idx
        parts: list[str] = []
        for text, prefix, _ in buf_items:
            if prefix:
                parts.append(prefix)
            parts.append(text)
        text = "".join(parts).strip()
        if text:
            chunks.append({
                "tokens": token_total,
                "content": text,
                "chunk_order_index": chunk_idx,
            })
            chunk_idx += 1

    while i < len(unit_triples):
        unit_text, unit_prefix, unit_tokens = unit_triples[i]

        # ── single huge unit: force-split by raw token window ──
        if unit_tokens > max_token_size:
            _emit(buf, buf_tokens)
            buf, buf_tokens = [], 0

            tokens = encode_string_by_tiktoken(unit_text, model_name=tiktoken_model)
            for start in range(0, len(tokens), max_token_size):
                sub = tokens[start:start + max_token_size]
                sub_text = decode_tokens_by_tiktoken(sub, model_name=tiktoken_model).strip()
                if sub_text:
                    chunks.append({
                        "tokens": len(sub),
                        "content": sub_text,
                        "chunk_order_index": chunk_idx,
                    })
                    chunk_idx += 1
            i += 1
            continue

        # ── can we still fit this unit? ──
        if buf_tokens + unit_tokens <= max_token_size:
            buf.append((unit_text, unit_prefix, unit_tokens))
            buf_tokens += unit_tokens
            i += 1
        else:
            _emit(buf, buf_tokens)

            # overlap: carry over as many tail units as fit in overlap_token_size
            overlap_buf: list[tuple[str, str, int]] = []
            overlap_sum = 0
            for t, p, c in reversed(buf):
                if overlap_sum + c <= overlap_token_size:
                    overlap_buf.insert(0, (t, p, c))
                    overlap_sum += c
                else:
                    break
            buf = overlap_buf
            if buf:
                # first unit in the new chunk resets its prefix
                buf[0] = (buf[0][0], "", buf[0][2])
            buf_tokens = overlap_sum
            # do NOT advance i — the failing unit will be tried again

    _emit(buf, buf_tokens)
    return chunks


# ── public entry point (same signature as before) ───────────────────────

def chunking_by_token_size(
    content: str,
    overlap_token_size: int = 128,
    max_token_size: int = 1024,
    tiktoken_model: str = "gpt-4o",
) -> list[dict]:
    """Semantic-boundary chunking  (optimised for English academic paper PDFs).

    Pipeline
    --------
    1. **Pre-process** — fix PDF hyphenation, strip page artifacts,
       protect math/equation regions from splitting.
    2. **Semantic split** — breakpoint priority (high → low):

       a. Academic section headers (``1. Introduction``, ``Abstract``,
          ``III. Results``, ``References`` …)
       b. Markdown headers (``#`` … ``######``)
       c. Blank lines → paragraph boundaries
       d. Figure / table captions
       e. Sentence terminators (。！？.!?；;) with abbreviation guards
       f. List-item / code-block / reference-entry boundaries

    3. **Greedy merge** — cumulative tokens ≤ *max_token_size*, overlap
       carries trailing units from the previous chunk.

    4. **Post-process** — restore math regions from placeholders.

    Returns
    -------
    list[dict]
        ``[{tokens, content, chunk_order_index}, …]``  — same format as before.
    """
    if not content or not content.strip():
        return []

    text = _preprocess_academic_text(content)
    units = _semantic_split(text)
    chunks = _build_chunks(units, overlap_token_size, max_token_size, tiktoken_model)

    # Restore math regions in chunk contents
    for c in chunks:
        c["content"] = _restore_math(c["content"]).strip()

    return chunks


# ═══════════════════════════════════════════════════════════════════════════
# ── Chunk Keyword Extraction ─────────────────────────────────────────────
# ═══════════════════════════════════════════════════════════════════════════


async def extract_chunk_keywords(
    chunks: dict,
    global_config: dict,
) -> dict[str, list[str]]:
    """Extract keywords for each chunk using the configured method.

    Returns:
        {chunk_id: [keyword_str, ...]}
    """
    method = global_config.get("chunk_keyword_method", "tfidf")
    max_count = global_config.get("chunk_keyword_max_count", 10)
    max_count = max(1, min(max_count, 30))

    if method == "llm":
        return await _extract_keywords_llm(chunks, global_config, max_count)
    elif method == "keybert":
        return _extract_keywords_keybert(chunks, max_count)
    else:
        return _extract_keywords_tfidf(chunks, max_count)


def _extract_keywords_tfidf(
    chunks: dict,
    max_count: int = 10,
) -> dict[str, list[str]]:
    """TF-IDF based keyword extraction (zero API cost, default method).

    Uses sklearn's TfidfVectorizer with ngram_range=(1,2) and English
    stop words.  Falls back gracefully when sklearn is unavailable.
    """
    try:
        from sklearn.feature_extraction.text import TfidfVectorizer
    except ImportError:
        logger.warning("sklearn not available for TF-IDF keyword extraction")
        return {}

    chunk_ids = list(chunks.keys())
    chunk_texts = [chunks[cid].get("content", "") for cid in chunk_ids]

    if not chunk_texts or all(not t.strip() for t in chunk_texts):
        return {}

    try:
        vectorizer = TfidfVectorizer(
            max_features=5000,
            stop_words="english",
            ngram_range=(1, 2),
            strip_accents="unicode",
        )
        tfidf_matrix = vectorizer.fit_transform(chunk_texts)
        feature_names = vectorizer.get_feature_names_out()

        result: dict[str, list[str]] = {}
        for i, cid in enumerate(chunk_ids):
            row = tfidf_matrix[i].toarray().flatten()
            top_indices = row.argsort()[-max_count:][::-1]
            keywords = [
                feature_names[idx] for idx in top_indices if row[idx] > 0.0
            ]
            result[cid] = keywords
        return result
    except Exception:
        logger.exception("TF-IDF keyword extraction failed")
        return {}


def _extract_keywords_keybert(
    chunks: dict,
    max_count: int = 10,
) -> dict[str, list[str]]:
    """KeyBERT-based keyword extraction (optional dependency).

    Falls back to TF-IDF when KeyBERT is not installed.
    """
    try:
        from keybert import KeyBERT
    except ImportError:
        logger.warning("KeyBERT not installed, falling back to TF-IDF")
        return _extract_keywords_tfidf(chunks, max_count)

    try:
        kw_model = KeyBERT()
    except Exception:
        logger.warning("KeyBERT init failed, falling back to TF-IDF")
        return _extract_keywords_tfidf(chunks, max_count)

    chunk_ids = list(chunks.keys())
    result: dict[str, list[str]] = {}
    for cid in chunk_ids:
        text = chunks[cid].get("content", "")
        if not text.strip():
            result[cid] = []
            continue
        try:
            keywords = kw_model.extract_keywords(
                text,
                keyphrase_ngram_range=(1, 2),
                stop_words="english",
                top_n=max_count,
            )
            result[cid] = [kw for kw, _ in keywords]
        except Exception:
            result[cid] = []
    return result


async def _extract_keywords_llm(
    chunks: dict,
    global_config: dict,
    max_count: int = 10,
) -> dict[str, list[str]]:
    """LLM-based keyword extraction using GPTKeywordExtractionFormat.

    Calls the configured LLM for each chunk.  Best quality but highest cost.
    """
    from .prompt import PROMPTS

    use_llm_func: callable = global_config.get("llm_model_func")
    if use_llm_func is None:
        logger.warning("LLM keyword extraction requested but no llm_model_func set")
        return _extract_keywords_tfidf(chunks, max_count)

    prompt_template = PROMPTS.get(
        "chunk_keywords_extraction", PROMPTS["keywords_extraction"]
    )

    result: dict[str, list[str]] = {}
    for chunk_id, chunk_dp in chunks.items():
        content = chunk_dp.get("content", "")
        if not content.strip():
            result[chunk_id] = []
            continue

        # Truncate to fit LLM context
        truncated = content[:4000] if len(content) > 4000 else content
        kw_prompt = prompt_template.format(query=truncated)

        try:
            response = await use_llm_func(kw_prompt)
            json_text = locate_json_string_body_from_string(response)
            if json_text:
                keywords_data = json.loads(json_text)
                ll_keywords = keywords_data.get("low_level_keywords", [])
                hl_keywords = keywords_data.get("high_level_keywords", [])
                all_kw = list(dict.fromkeys(hl_keywords + ll_keywords))[:max_count]
                result[chunk_id] = all_kw
            else:
                result[chunk_id] = []
        except Exception:
            logger.exception(f"LLM keyword extraction failed for chunk {chunk_id}")
            result[chunk_id] = []

    return result


async def _handle_entity_relation_summary(
    entity_or_relation_name: str,
    description: str,
    global_config: dict,
) -> str:
    tiktoken_model_name = global_config["tiktoken_model_name"]
    summary_max_tokens = global_config["entity_summary_to_max_tokens"]

    tokens = encode_string_by_tiktoken(description, model_name=tiktoken_model_name)
    if len(tokens) < summary_max_tokens:  # No need for summary
        return description


async def _handle_single_entity_extraction(
    record_attributes: list[str],
    chunk_key: str,
):
    if len(record_attributes) < 4 or record_attributes[0] != '"entity"':
        return None
    # add this record as a node in the G
    entity_name = clean_str(record_attributes[1].upper())
    if not entity_name.strip():
        return None
    entity_type = clean_str(record_attributes[2].upper())
    entity_description = clean_str(record_attributes[3])
    entity_source_id = chunk_key
    return dict(
        entity_name=entity_name,
        entity_type=entity_type,
        description=entity_description,
        source_id=entity_source_id,
    )


async def _handle_single_relationship_extraction(
    record_attributes: list[str],
    chunk_key: str,
):
    if len(record_attributes) < 5 or record_attributes[0] != '"relationship"':
        return None
    # add this record as edge
    source = clean_str(record_attributes[1].upper())
    target = clean_str(record_attributes[2].upper())
    edge_description = clean_str(record_attributes[3])

    edge_keywords = clean_str(record_attributes[4])
    edge_source_id = chunk_key
    weight = (
        float(record_attributes[-1]) if is_float_regex(record_attributes[-1]) else 1.0
    )
    return dict(
        src_id=source,
        tgt_id=target,
        weight=weight,
        description=edge_description,
        keywords=edge_keywords,
        source_id=edge_source_id,
    )


async def _merge_nodes_then_upsert(
    entity_name: str,
    nodes_data: list[dict],
    knowledge_graph_inst: BaseGraphStorage,
    global_config: dict,
):
    already_entitiy_types = []
    already_source_ids = []
    already_description = []

    already_node = await knowledge_graph_inst.get_node(entity_name)
    if already_node is not None:
        already_entitiy_types.append(already_node["entity_type"])
        already_source_ids.extend(
            split_string_by_multi_markers(already_node["source_id"], [GRAPH_FIELD_SEP])
        )
        already_description.append(already_node["description"])

    entity_type = sorted(
        Counter(
            [dp["entity_type"] for dp in nodes_data] + already_entitiy_types
        ).items(),
        key=lambda x: x[1],
        reverse=True,
    )[0][0]

    description = GRAPH_FIELD_SEP.join(
        sorted(set([dp["description"] for dp in nodes_data] + already_description))
    )
    source_id = GRAPH_FIELD_SEP.join(
        set([dp["source_id"] for dp in nodes_data] + already_source_ids)
    )

    # description = await _handle_entity_relation_summary(
    #     entity_name, description, global_config
    # )
    node_data = dict(
        entity_type=entity_type,
        description=description,
        source_id=source_id,
    )
    await knowledge_graph_inst.upsert_node(
        entity_name,
        node_data=node_data,
    )
    node_data["entity_name"] = entity_name
    return node_data


async def _merge_edges_then_upsert(
    src_id: str,
    tgt_id: str,
    edges_data: list[dict],
    knowledge_graph_inst: BaseGraphStorage,
    global_config: dict,
):
    already_weights = []
    already_source_ids = []
    already_description = []
    already_keywords = []

    if await knowledge_graph_inst.has_edge(src_id, tgt_id):
        already_edge = await knowledge_graph_inst.get_edge(src_id, tgt_id)
        already_weights.append(already_edge["weight"])
        already_source_ids.extend(
            split_string_by_multi_markers(already_edge["source_id"], [GRAPH_FIELD_SEP])
        )
        already_description.append(already_edge["description"])
        already_keywords.extend(
            split_string_by_multi_markers(already_edge["keywords"], [GRAPH_FIELD_SEP])
        )

    weight = sum([dp["weight"] for dp in edges_data] + already_weights)
    description = GRAPH_FIELD_SEP.join(
        sorted(set([dp["description"] for dp in edges_data] + already_description))
    )
    keywords = GRAPH_FIELD_SEP.join(
        sorted(set([dp["keywords"] for dp in edges_data] + already_keywords))
    )
    source_id = GRAPH_FIELD_SEP.join(
        set([dp["source_id"] for dp in edges_data] + already_source_ids)
    )
    for need_insert_id in [src_id, tgt_id]:
        if not (await knowledge_graph_inst.has_node(need_insert_id)):
            await knowledge_graph_inst.upsert_node(
                need_insert_id,
                node_data={
                    "source_id": source_id,
                    "description": description,
                    "entity_type": '"UNKNOWN"',
                },
            )
    # description = await _handle_entity_relation_summary(
    #     (src_id, tgt_id), description, global_config
    # )
    await knowledge_graph_inst.upsert_edge(
        src_id,
        tgt_id,
        edge_data=dict(
            weight=weight,
            description=description,
            keywords=keywords,
            source_id=source_id,
        ),
    )

    edge_data = dict(
        src_id=src_id,
        tgt_id=tgt_id,
        description=description,
        keywords=keywords,
    )

    return edge_data


async def extract_entities(
    chunks: dict[str, TextChunkSchema],
    knowledge_graph_inst: BaseGraphStorage,
    entity_vdb: BaseVectorStorage,
    entity_name_vdb: BaseVectorStorage,
    relationships_vdb: BaseVectorStorage,
    global_config: dict,
) -> Union[BaseGraphStorage, None]:
    use_llm_func: callable = global_config["llm_model_func"]
    entity_extract_max_gleaning = global_config["entity_extract_max_gleaning"]

    ordered_chunks = list(chunks.items())
    # if global_config['RAGmode'] == 'minirag':
    #     # entity_extract_prompt = PROMPTS["entity_extraction_noDes"]
    #     entity_extract_prompt = PROMPTS["entity_extraction"]
    # else:
    entity_extract_prompt = PROMPTS["entity_extraction"]

    context_base = dict(
        tuple_delimiter=PROMPTS["DEFAULT_TUPLE_DELIMITER"],
        record_delimiter=PROMPTS["DEFAULT_RECORD_DELIMITER"],
        completion_delimiter=PROMPTS["DEFAULT_COMPLETION_DELIMITER"],
        entity_types=",".join(PROMPTS["DEFAULT_ENTITY_TYPES"]),
    )
    continue_prompt = PROMPTS["entiti_continue_extraction"]

    if_loop_prompt = PROMPTS["entiti_if_loop_extraction"]

    already_processed = 0
    already_entities = 0
    already_relations = 0

    async def _process_single_content(chunk_key_dp: tuple[str, TextChunkSchema]):
        nonlocal already_processed, already_entities, already_relations
        chunk_key = chunk_key_dp[0]
        chunk_dp = chunk_key_dp[1]
        content = chunk_dp["content"]
        hint_prompt = entity_extract_prompt.format(**context_base, input_text=content)
        final_result = await use_llm_func(hint_prompt)

        history = pack_user_ass_to_openai_messages(hint_prompt, final_result)
        for now_glean_index in range(entity_extract_max_gleaning):
            glean_result = await use_llm_func(continue_prompt, history_messages=history)

            history += pack_user_ass_to_openai_messages(continue_prompt, glean_result)
            final_result += glean_result
            if now_glean_index == entity_extract_max_gleaning - 1:
                break

            if_loop_result: str = await use_llm_func(
                if_loop_prompt, history_messages=history
            )
            if_loop_result = if_loop_result.strip().strip('"').strip("'").lower()
            if if_loop_result != "yes":
                break

        records = split_string_by_multi_markers(
            final_result,
            [context_base["record_delimiter"], context_base["completion_delimiter"]],
        )

        maybe_nodes = defaultdict(list)
        maybe_edges = defaultdict(list)
        for record in records:
            record = re.search(r"\((.*)\)", record)
            if record is None:
                continue
            record = record.group(1)
            record_attributes = split_string_by_multi_markers(
                record, [context_base["tuple_delimiter"]]
            )
            if_entities = await _handle_single_entity_extraction(
                record_attributes, chunk_key
            )
            if if_entities is not None:
                maybe_nodes[if_entities["entity_name"]].append(if_entities)
                continue

            if_relation = await _handle_single_relationship_extraction(
                record_attributes, chunk_key
            )
            if if_relation is not None:
                maybe_edges[(if_relation["src_id"], if_relation["tgt_id"])].append(
                    if_relation
                )
        already_processed += 1
        already_entities += len(maybe_nodes)
        already_relations += len(maybe_edges)
        now_ticks = PROMPTS["process_tickers"][
            already_processed % len(PROMPTS["process_tickers"])
        ]
        print(
            f"{now_ticks} Processed {already_processed} chunks, {already_entities} entities(duplicated), {already_relations} relations(duplicated)\r",
            end="",
            flush=True,
        )
        return dict(maybe_nodes), dict(maybe_edges)

    # use_llm_func is wrapped in ascynio.Semaphore, limiting max_async callings
    results = await asyncio.gather(
        *[_process_single_content(c) for c in ordered_chunks]
    )
    print()  # clear the progress bar
    maybe_nodes = defaultdict(list)
    maybe_edges = defaultdict(list)
    for m_nodes, m_edges in results:
        for k, v in m_nodes.items():
            maybe_nodes[k].extend(v)
        for k, v in m_edges.items():
            maybe_edges[tuple(sorted(k))].extend(v)
    all_entities_data = await asyncio.gather(
        *[
            _merge_nodes_then_upsert(k, v, knowledge_graph_inst, global_config)
            for k, v in maybe_nodes.items()
        ]
    )
    all_relationships_data = await asyncio.gather(
        *[
            _merge_edges_then_upsert(k[0], k[1], v, knowledge_graph_inst, global_config)
            for k, v in maybe_edges.items()
        ]
    )
    if not len(all_entities_data):
        logger.warning("Didn't extract any entities, maybe your LLM is not working")
        return None
    if not len(all_relationships_data):
        logger.warning(
            "Didn't extract any relationships, maybe your LLM is not working"
        )
        return None

    if entity_vdb is not None:
        data_for_vdb = {
            compute_mdhash_id(dp["entity_name"], prefix="ent-"): {
                "content": dp["entity_name"] + dp["description"],
                "entity_name": dp["entity_name"],
            }
            for dp in all_entities_data
        }
        await entity_vdb.upsert(data_for_vdb)
    if entity_vdb is not None:
        data_for_vdb = {
            compute_mdhash_id(dp["entity_name"], prefix="ent-"): {
                "content": dp["entity_name"] + " " + dp["description"],
                "entity_name": dp["entity_name"],
            }
            for dp in all_entities_data
        }
        await entity_vdb.upsert(data_for_vdb)

    if entity_name_vdb is not None:
        data_for_vdb = {
            compute_mdhash_id(dp["entity_name"], prefix="Ename-"): {
                "content": dp["entity_name"],
                "entity_name": dp["entity_name"],
            }
            for dp in all_entities_data
        }
        await entity_name_vdb.upsert(data_for_vdb)

    if relationships_vdb is not None:
        data_for_vdb = {
            compute_mdhash_id(dp["src_id"] + dp["tgt_id"], prefix="rel-"): {
                "src_id": dp["src_id"],
                "tgt_id": dp["tgt_id"],
                "content": dp["keywords"]
                + " " + dp["src_id"]
                + " " + dp["tgt_id"]
                + " " + dp["description"],
            }
            for dp in all_relationships_data
        }

        await relationships_vdb.upsert(data_for_vdb)

    return knowledge_graph_inst


async def local_query(
    query,
    knowledge_graph_inst: BaseGraphStorage,
    entities_vdb: BaseVectorStorage,
    relationships_vdb: BaseVectorStorage,
    text_chunks_db: BaseKVStorage[TextChunkSchema],
    query_param: QueryParam,
    global_config: dict,
) -> str:
    context = None
    use_model_func = global_config["llm_model_func"]

    kw_prompt_temp = PROMPTS["keywords_extraction"]
    kw_prompt = kw_prompt_temp.format(query=query)
    result = await use_model_func(kw_prompt)
    json_text = locate_json_string_body_from_string(result)

    try:
        keywords_data = json.loads(json_text)
        keywords = keywords_data.get("low_level_keywords", [])
        keywords = ", ".join(keywords)
    except json.JSONDecodeError:
        try:
            result = (
                result.replace(kw_prompt[:-1], "")
                .replace("user", "")
                .replace("model", "")
                .strip()
            )
            result = "{" + result.split("{")[1].split("}")[0] + "}"

            keywords_data = json.loads(result)
            keywords = keywords_data.get("low_level_keywords", [])
            keywords = ", ".join(keywords)
        # Handle parsing error
        except json.JSONDecodeError as e:
            print(f"JSON parsing error: {e}")
            return PROMPTS["fail_response"]
    if keywords:
        context = await _build_local_query_context(
            keywords,
            knowledge_graph_inst,
            entities_vdb,
            text_chunks_db,
            query_param,
        )
    if query_param.only_need_context:
        return context
    if context is None:
        return PROMPTS["fail_response"]
    sys_prompt_temp = PROMPTS["rag_response"]
    sys_prompt = sys_prompt_temp.format(
        context_data=context, response_type=query_param.response_type
    )
    response = await use_model_func(
        query,
        system_prompt=sys_prompt,
    )
    if len(response) > len(sys_prompt):
        response = (
            response.replace(sys_prompt, "")
            .replace("user", "")
            .replace("model", "")
            .replace(query, "")
            .replace("<system>", "")
            .replace("</system>", "")
            .strip()
        )

    return response


async def _build_local_query_context(
    query,
    knowledge_graph_inst: BaseGraphStorage,
    entities_vdb: BaseVectorStorage,
    text_chunks_db: BaseKVStorage[TextChunkSchema],
    query_param: QueryParam,
):
    results = await entities_vdb.query(query, top_k=query_param.top_k)

    if not len(results):
        return None
    node_datas = await asyncio.gather(
        *[knowledge_graph_inst.get_node(r["entity_name"]) for r in results]
    )
    if not all([n is not None for n in node_datas]):
        logger.warning("Some nodes are missing, maybe the storage is damaged")
    node_degrees = await asyncio.gather(
        *[knowledge_graph_inst.node_degree(r["entity_name"]) for r in results]
    )
    node_datas = [
        {**n, "entity_name": k["entity_name"], "rank": d}
        for k, n, d in zip(results, node_datas, node_degrees)
        if n is not None
    ]  # what is this text_chunks_db doing.  dont remember it in airvx.  check the diagram.
    use_text_units = await _find_most_related_text_unit_from_entities(
        node_datas, query_param, text_chunks_db, knowledge_graph_inst
    )
    use_relations = await _find_most_related_edges_from_entities(
        node_datas, query_param, knowledge_graph_inst
    )
    logger.info(
        f"Local query uses {len(node_datas)} entites, {len(use_relations)} relations, {len(use_text_units)} text units"
    )
    entites_section_list = [["id", "entity", "type", "description", "rank"]]
    for i, n in enumerate(node_datas):
        entites_section_list.append(
            [
                i,
                n["entity_name"],
                n.get("entity_type", "UNKNOWN"),
                n.get("description", "UNKNOWN"),
                n["rank"],
            ]
        )
    entities_context = list_of_list_to_csv(entites_section_list)

    relations_section_list = [
        ["id", "source", "target", "description", "keywords", "weight", "rank"]
    ]
    for i, e in enumerate(use_relations):
        relations_section_list.append(
            [
                i,
                e["src_tgt"][0],
                e["src_tgt"][1],
                e["description"],
                e["keywords"],
                e["weight"],
                e["rank"],
            ]
        )
    relations_context = list_of_list_to_csv(relations_section_list)

    text_units_section_list = [["id", "content"]]
    for i, t in enumerate(use_text_units):
        text_units_section_list.append([i, t["content"]])
    text_units_context = list_of_list_to_csv(text_units_section_list)
    return f"""
-----Entities-----
```csv
{entities_context}
```
-----Relationships-----
```csv
{relations_context}
```
-----Sources-----
```csv
{text_units_context}
```
"""


async def _find_most_related_text_unit_from_entities(
    node_datas: list[dict],
    query_param: QueryParam,
    text_chunks_db: BaseKVStorage[TextChunkSchema],
    knowledge_graph_inst: BaseGraphStorage,
):
    text_units = [
        split_string_by_multi_markers(dp["source_id"], [GRAPH_FIELD_SEP])
        for dp in node_datas
    ]
    edges = await asyncio.gather(
        *[knowledge_graph_inst.get_node_edges(dp["entity_name"]) for dp in node_datas]
    )
    all_one_hop_nodes = set()
    for this_edges in edges:
        if not this_edges:
            continue
        all_one_hop_nodes.update([e[1] for e in this_edges])

    all_one_hop_nodes = list(all_one_hop_nodes)
    all_one_hop_nodes_data = await asyncio.gather(
        *[knowledge_graph_inst.get_node(e) for e in all_one_hop_nodes]
    )

    # Add null check for node data
    all_one_hop_text_units_lookup = {
        k: set(split_string_by_multi_markers(v["source_id"], [GRAPH_FIELD_SEP]))
        for k, v in zip(all_one_hop_nodes, all_one_hop_nodes_data)
        if v is not None and "source_id" in v  # Add source_id check
    }

    all_text_units_lookup = {}
    for index, (this_text_units, this_edges) in enumerate(zip(text_units, edges)):
        for c_id in this_text_units:
            if c_id in all_text_units_lookup:
                continue
            relation_counts = 0
            if this_edges:  # Add check for None edges
                for e in this_edges:
                    if (
                        e[1] in all_one_hop_text_units_lookup
                        and c_id in all_one_hop_text_units_lookup[e[1]]
                    ):
                        relation_counts += 1

            chunk_data = await text_chunks_db.get_by_id(c_id)
            if chunk_data is not None and "content" in chunk_data:  # Add content check
                all_text_units_lookup[c_id] = {
                    "data": chunk_data,
                    "order": index,
                    "relation_counts": relation_counts,
                }

    # Filter out None values and ensure data has content
    all_text_units = [
        {"id": k, **v}
        for k, v in all_text_units_lookup.items()
        if v is not None and v.get("data") is not None and "content" in v["data"]
    ]

    if not all_text_units:
        logger.warning("No valid text units found")
        return []

    all_text_units = sorted(
        all_text_units, key=lambda x: (x["order"], -x["relation_counts"])
    )

    all_text_units = truncate_list_by_token_size(
        all_text_units,
        key=lambda x: x["data"]["content"],
        max_token_size=query_param.max_token_for_text_unit,
    )

    all_text_units = [t["data"] for t in all_text_units]
    return all_text_units


async def _find_most_related_edges_from_entities(
    node_datas: list[dict],
    query_param: QueryParam,
    knowledge_graph_inst: BaseGraphStorage,
):
    all_related_edges = await asyncio.gather(
        *[knowledge_graph_inst.get_node_edges(dp["entity_name"]) for dp in node_datas]
    )
    all_edges = set()
    for this_edges in all_related_edges:
        all_edges.update([tuple(sorted(e)) for e in this_edges])
    all_edges = list(all_edges)
    all_edges_pack = await asyncio.gather(
        *[knowledge_graph_inst.get_edge(e[0], e[1]) for e in all_edges]
    )
    all_edges_degree = await asyncio.gather(
        *[knowledge_graph_inst.edge_degree(e[0], e[1]) for e in all_edges]
    )
    all_edges_data = [
        {"src_tgt": k, "rank": d, **v}
        for k, v, d in zip(all_edges, all_edges_pack, all_edges_degree)
        if v is not None
    ]
    all_edges_data = sorted(
        all_edges_data, key=lambda x: (x["rank"], x["weight"]), reverse=True
    )
    all_edges_data = truncate_list_by_token_size(
        all_edges_data,
        key=lambda x: x["description"],
        max_token_size=query_param.max_token_for_global_context,
    )
    return all_edges_data


async def global_query(
    query,
    knowledge_graph_inst: BaseGraphStorage,
    entities_vdb: BaseVectorStorage,
    relationships_vdb: BaseVectorStorage,
    text_chunks_db: BaseKVStorage[TextChunkSchema],
    query_param: QueryParam,
    global_config: dict,
) -> str:
    context = None
    use_model_func = global_config["llm_model_func"]

    kw_prompt_temp = PROMPTS["keywords_extraction"]
    kw_prompt = kw_prompt_temp.format(query=query)
    result = await use_model_func(kw_prompt)
    json_text = locate_json_string_body_from_string(result)

    try:
        keywords_data = json.loads(json_text)
        keywords = keywords_data.get("high_level_keywords", [])
        keywords = ", ".join(keywords)
    except json.JSONDecodeError:
        try:
            result = (
                result.replace(kw_prompt[:-1], "")
                .replace("user", "")
                .replace("model", "")
                .strip()
            )
            result = "{" + result.split("{")[1].split("}")[0] + "}"

            keywords_data = json.loads(result)
            keywords = keywords_data.get("high_level_keywords", [])
            keywords = ", ".join(keywords)

        except json.JSONDecodeError as e:
            # Handle parsing error
            print(f"JSON parsing error: {e}")
            return PROMPTS["fail_response"]
    if keywords:
        context = await _build_global_query_context(
            keywords,
            knowledge_graph_inst,
            entities_vdb,
            relationships_vdb,
            text_chunks_db,
            query_param,
        )

    if query_param.only_need_context:
        return context
    if context is None:
        return PROMPTS["fail_response"]

    sys_prompt_temp = PROMPTS["rag_response"]
    sys_prompt = sys_prompt_temp.format(
        context_data=context, response_type=query_param.response_type
    )
    response = await use_model_func(
        query,
        system_prompt=sys_prompt,
    )
    if len(response) > len(sys_prompt):
        response = (
            response.replace(sys_prompt, "")
            .replace("user", "")
            .replace("model", "")
            .replace(query, "")
            .replace("<system>", "")
            .replace("</system>", "")
            .strip()
        )

    return response


async def _build_global_query_context(
    keywords,
    knowledge_graph_inst: BaseGraphStorage,
    entities_vdb: BaseVectorStorage,
    relationships_vdb: BaseVectorStorage,
    text_chunks_db: BaseKVStorage[TextChunkSchema],
    query_param: QueryParam,
):
    results = await relationships_vdb.query(keywords, top_k=query_param.top_k)

    if not len(results):
        return None

    edge_datas = await asyncio.gather(
        *[knowledge_graph_inst.get_edge(r["src_id"], r["tgt_id"]) for r in results]
    )

    if not all([n is not None for n in edge_datas]):
        logger.warning("Some edges are missing, maybe the storage is damaged")
    edge_degree = await asyncio.gather(
        *[knowledge_graph_inst.edge_degree(r["src_id"], r["tgt_id"]) for r in results]
    )
    edge_datas = [
        {"src_id": k["src_id"], "tgt_id": k["tgt_id"], "rank": d, **v}
        for k, v, d in zip(results, edge_datas, edge_degree)
        if v is not None
    ]
    edge_datas = sorted(
        edge_datas, key=lambda x: (x["rank"], x["weight"]), reverse=True
    )
    edge_datas = truncate_list_by_token_size(
        edge_datas,
        key=lambda x: x["description"],
        max_token_size=query_param.max_token_for_global_context,
    )

    use_entities = await _find_most_related_entities_from_relationships(
        edge_datas, query_param, knowledge_graph_inst
    )
    use_text_units = await _find_related_text_unit_from_relationships(
        edge_datas, query_param, text_chunks_db, knowledge_graph_inst
    )
    logger.info(
        f"Global query uses {len(use_entities)} entites, {len(edge_datas)} relations, {len(use_text_units)} text units"
    )
    relations_section_list = [
        ["id", "source", "target", "description", "keywords", "weight", "rank"]
    ]
    for i, e in enumerate(edge_datas):
        relations_section_list.append(
            [
                i,
                e["src_id"],
                e["tgt_id"],
                e["description"],
                e["keywords"],
                e["weight"],
                e["rank"],
            ]
        )
    relations_context = list_of_list_to_csv(relations_section_list)

    entites_section_list = [["id", "entity", "type", "description", "rank"]]
    for i, n in enumerate(use_entities):
        entites_section_list.append(
            [
                i,
                n["entity_name"],
                n.get("entity_type", "UNKNOWN"),
                n.get("description", "UNKNOWN"),
                n["rank"],
            ]
        )
    entities_context = list_of_list_to_csv(entites_section_list)

    text_units_section_list = [["id", "content"]]
    for i, t in enumerate(use_text_units):
        text_units_section_list.append([i, t["content"]])
    text_units_context = list_of_list_to_csv(text_units_section_list)

    return f"""
-----Entities-----
```csv
{entities_context}
```
-----Relationships-----
```csv
{relations_context}
```
-----Sources-----
```csv
{text_units_context}
```
"""


async def _find_most_related_entities_from_relationships(
    edge_datas: list[dict],
    query_param: QueryParam,
    knowledge_graph_inst: BaseGraphStorage,
):
    entity_names = set()
    for e in edge_datas:
        entity_names.add(e["src_id"])
        entity_names.add(e["tgt_id"])

    node_datas = await asyncio.gather(
        *[knowledge_graph_inst.get_node(entity_name) for entity_name in entity_names]
    )

    node_degrees = await asyncio.gather(
        *[knowledge_graph_inst.node_degree(entity_name) for entity_name in entity_names]
    )
    node_datas = [
        {**n, "entity_name": k, "rank": d}
        for k, n, d in zip(entity_names, node_datas, node_degrees)
    ]

    node_datas = truncate_list_by_token_size(
        node_datas,
        key=lambda x: x["description"],
        max_token_size=query_param.max_token_for_local_context,
    )

    return node_datas


async def _find_related_text_unit_from_relationships(
    edge_datas: list[dict],
    query_param: QueryParam,
    text_chunks_db: BaseKVStorage[TextChunkSchema],
    knowledge_graph_inst: BaseGraphStorage,
):
    text_units = [
        split_string_by_multi_markers(dp["source_id"], [GRAPH_FIELD_SEP])
        for dp in edge_datas
    ]

    all_text_units_lookup = {}

    for index, unit_list in enumerate(text_units):
        for c_id in unit_list:
            if c_id not in all_text_units_lookup:
                all_text_units_lookup[c_id] = {
                    "data": await text_chunks_db.get_by_id(c_id),
                    "order": index,
                }

    if any([v is None for v in all_text_units_lookup.values()]):
        logger.warning("Text chunks are missing, maybe the storage is damaged")
    all_text_units = [
        {"id": k, **v} for k, v in all_text_units_lookup.items() if v is not None
    ]
    all_text_units = sorted(all_text_units, key=lambda x: x["order"])
    all_text_units = truncate_list_by_token_size(
        all_text_units,
        key=lambda x: x["data"]["content"],
        max_token_size=query_param.max_token_for_text_unit,
    )
    all_text_units: list[TextChunkSchema] = [t["data"] for t in all_text_units]

    return all_text_units


async def hybrid_query(
    query,
    knowledge_graph_inst: BaseGraphStorage,
    entities_vdb: BaseVectorStorage,
    relationships_vdb: BaseVectorStorage,
    text_chunks_db: BaseKVStorage[TextChunkSchema],
    query_param: QueryParam,
    global_config: dict,
) -> str:
    low_level_context = None
    high_level_context = None
    use_model_func = global_config["llm_model_func"]

    kw_prompt_temp = PROMPTS["keywords_extraction"]
    kw_prompt = kw_prompt_temp.format(query=query)

    result = await use_model_func(kw_prompt)
    json_text = locate_json_string_body_from_string(result)
    try:
        keywords_data = json.loads(json_text)
        hl_keywords = keywords_data.get("high_level_keywords", [])
        ll_keywords = keywords_data.get("low_level_keywords", [])
        hl_keywords = ", ".join(hl_keywords)
        ll_keywords = ", ".join(ll_keywords)
    except json.JSONDecodeError:
        try:
            result = (
                result.replace(kw_prompt[:-1], "")
                .replace("user", "")
                .replace("model", "")
                .strip()
            )
            result = "{" + result.split("{")[1].split("}")[0] + "}"
            keywords_data = json.loads(result)
            hl_keywords = keywords_data.get("high_level_keywords", [])
            ll_keywords = keywords_data.get("low_level_keywords", [])
            hl_keywords = ", ".join(hl_keywords)
            ll_keywords = ", ".join(ll_keywords)
        # Handle parsing error
        except json.JSONDecodeError as e:
            print(f"JSON parsing error: {e}")
            return PROMPTS["fail_response"]
    if ll_keywords:
        low_level_context = await _build_local_query_context(
            ll_keywords,
            knowledge_graph_inst,
            entities_vdb,
            text_chunks_db,
            query_param,
        )

    if hl_keywords:
        high_level_context = await _build_global_query_context(
            hl_keywords,
            knowledge_graph_inst,
            entities_vdb,
            relationships_vdb,
            text_chunks_db,
            query_param,
        )

    context = combine_contexts(high_level_context, low_level_context)

    if query_param.only_need_context:
        return context
    if context is None:
        return PROMPTS["fail_response"]

    sys_prompt_temp = PROMPTS["rag_response"]
    sys_prompt = sys_prompt_temp.format(
        context_data=context, response_type=query_param.response_type
    )
    response = await use_model_func(
        query,
        system_prompt=sys_prompt,
    )
    if len(response) > len(sys_prompt):
        response = (
            response.replace(sys_prompt, "")
            .replace("user", "")
            .replace("model", "")
            .replace(query, "")
            .replace("<system>", "")
            .replace("</system>", "")
            .strip()
        )
    return response


def combine_contexts(high_level_context, low_level_context):
    # Function to extract entities, relationships, and sources from context strings

    def extract_sections(context):
        entities_match = re.search(
            r"-----Entities-----\s*```csv\s*(.*?)\s*```", context, re.DOTALL
        )
        relationships_match = re.search(
            r"-----Relationships-----\s*```csv\s*(.*?)\s*```", context, re.DOTALL
        )
        sources_match = re.search(
            r"-----Sources-----\s*```csv\s*(.*?)\s*```", context, re.DOTALL
        )

        entities = entities_match.group(1) if entities_match else ""
        relationships = relationships_match.group(1) if relationships_match else ""
        sources = sources_match.group(1) if sources_match else ""

        return entities, relationships, sources

    # Extract sections from both contexts

    if high_level_context is None:
        warnings.warn(
            "High Level context is None. Return empty High entity/relationship/source"
        )
        hl_entities, hl_relationships, hl_sources = "", "", ""
    else:
        hl_entities, hl_relationships, hl_sources = extract_sections(high_level_context)

    if low_level_context is None:
        warnings.warn(
            "Low Level context is None. Return empty Low entity/relationship/source"
        )
        ll_entities, ll_relationships, ll_sources = "", "", ""
    else:
        ll_entities, ll_relationships, ll_sources = extract_sections(low_level_context)

    # Combine and deduplicate the entities

    combined_entities = process_combine_contexts(hl_entities, ll_entities)
    combined_entities = chunking_by_token_size(combined_entities, max_token_size=2000)
    # Combine and deduplicate the relationships
    combined_relationships = process_combine_contexts(
        hl_relationships, ll_relationships
    )
    combined_relationships = chunking_by_token_size(
        combined_relationships, max_token_size=2000
    )
    # Combine and deduplicate the sources
    combined_sources = process_combine_contexts(hl_sources, ll_sources)
    combined_sources = chunking_by_token_size(combined_sources, max_token_size=2000)
    # Format the combined context
    return f"""
-----Entities-----
```csv
{combined_entities}
```
-----Relationships-----
```csv
{combined_relationships}
```
-----Sources-----
```csv
{combined_sources}
```
"""


async def naive_query(
    query,
    chunks_vdb: BaseVectorStorage,
    text_chunks_db: BaseKVStorage[TextChunkSchema],
    query_param: QueryParam,
    global_config: dict,
):
    use_model_func = global_config["llm_model_func"]
    results = await chunks_vdb.query(query, top_k=query_param.top_k)
    if not len(results):
        return PROMPTS["fail_response"]
    chunks_ids = [r["id"] for r in results]

    chunks = await text_chunks_db.get_by_ids(chunks_ids)

    maybe_trun_chunks = truncate_list_by_token_size(
        chunks,
        key=lambda x: x["content"],
        max_token_size=query_param.max_token_for_text_unit,
    )
    logger.info(f"Truncate {len(chunks)} to {len(maybe_trun_chunks)} chunks")
    section = "--New Chunk--\n".join([c["content"] for c in maybe_trun_chunks])
    if query_param.only_need_context:
        return section
    sys_prompt_temp = PROMPTS["naive_rag_response"]
    sys_prompt = sys_prompt_temp.format(
        content_data=section, response_type=query_param.response_type
    )
    response = await use_model_func(
        query,
        system_prompt=sys_prompt,
    )

    if len(response) > len(sys_prompt):
        response = (
            response[len(sys_prompt) :]
            .replace(sys_prompt, "")
            .replace("user", "")
            .replace("model", "")
            .replace(query, "")
            .replace("<system>", "")
            .replace("</system>", "")
            .strip()
        )

    return response


async def path2chunk(
    scored_edged_reasoning_path, knowledge_graph_inst, pairs_append, query, max_chunks=5
):
    already_node = {}
    for k, v in scored_edged_reasoning_path.items():
        node_chunk_id = None

        for pathtuple, scorelist in v["Path"].items():
            if pathtuple in pairs_append:
                use_edge = pairs_append[pathtuple]
                edge_datas = []
                edge_datas = await asyncio.gather(
                    *[knowledge_graph_inst.get_edge(r[0], r[1]) for r in use_edge]
                )
                text_units = [
                    split_string_by_multi_markers(dp["source_id"], [GRAPH_FIELD_SEP])
                    for dp in edge_datas  # chunk ID
                ][0]

            else:
                use_edge = []
                text_units = []

            node_datas = await asyncio.gather(
                *[knowledge_graph_inst.get_node(pathtuple[0])]
            )
            for dp in node_datas:
                text_units_node = split_string_by_multi_markers(
                    dp["source_id"], [GRAPH_FIELD_SEP]
                )
                text_units = text_units + text_units_node

            node_datas = await asyncio.gather(
                *[knowledge_graph_inst.get_node(ents) for ents in pathtuple[1:]]
            )
            if query is not None:
                for dp in node_datas:
                    text_units_node = split_string_by_multi_markers(
                        dp["source_id"], [GRAPH_FIELD_SEP]
                    )
                    descriptionlist_node = split_string_by_multi_markers(
                        dp["description"], [GRAPH_FIELD_SEP]
                    )
                    if descriptionlist_node[0] not in already_node.keys():
                        already_node[descriptionlist_node[0]] = None

                        if len(text_units_node) == len(descriptionlist_node):
                            if len(text_units_node) > 5:
                                max_ids = int(max(5, len(text_units_node) / 2))
                                should_consider_idx = calculate_similarity(
                                    descriptionlist_node, query, k=max_ids
                                )
                                text_units_node = [
                                    text_units_node[i] for i in should_consider_idx
                                ]
                                already_node[descriptionlist_node[0]] = text_units_node
                    else:
                        text_units_node = already_node[descriptionlist_node[0]]
                    if text_units_node is not None:
                        text_units = text_units + text_units_node

            count_dict = Counter(text_units)
            total_score = scorelist[0] + scorelist[1] + 1
            for key, value in count_dict.items():
                count_dict[key] = value * total_score
            if node_chunk_id is None:
                node_chunk_id = count_dict
            else:
                node_chunk_id = node_chunk_id + count_dict
        v["Path"] = []
        if node_chunk_id is None:
            node_datas = await asyncio.gather(*[knowledge_graph_inst.get_node(k)])
            for dp in node_datas:
                text_units_node = split_string_by_multi_markers(
                    dp["source_id"], [GRAPH_FIELD_SEP]
                )
                count_dict = Counter(text_units_node)

            for id in count_dict.most_common(max_chunks):
                v["Path"].append(id[0])
            # v['Path'] = count_dict.most_common(max_chunks)#[]
        else:
            for id in count_dict.most_common(max_chunks):
                v["Path"].append(id[0])
            # v['Path'] = node_chunk_id.most_common(max_chunks)
    return scored_edged_reasoning_path


def scorednode2chunk(input_dict, values_dict):
    for key, value_list in input_dict.items():
        input_dict[key] = [
            values_dict.get(val, None) for val in value_list if val in values_dict
        ]
        input_dict[key] = [val for val in input_dict[key] if val is not None]


def kwd2chunk(ent_from_query_dict, chunks_ids, chunk_nums):
    final_chunk = Counter()
    final_chunk_id = []
    for key, list_of_dicts in ent_from_query_dict.items():
        total_id_scores = Counter()
        id_scores_list = []
        id_scores = {}
        for d in list_of_dicts:
            if d == list_of_dicts[0]:
                score = d["Score"] * 2
            else:
                score = d["Score"]
            path = d["Path"]

            for id in path:
                if id == path[0] and id in chunks_ids:
                    score = score * 10
                if id in id_scores:
                    id_scores[id] += score
                else:
                    id_scores[id] = score
        id_scores_list.append(id_scores)

        for scores in id_scores_list:
            total_id_scores.update(scores)
        final_chunk = final_chunk + total_id_scores  # .most_common(3)

    for i in final_chunk.most_common(chunk_nums):
        final_chunk_id.append(i[0])
    return final_chunk_id


async def _build_mini_query_context(
    ent_from_query,
    type_keywords,
    originalquery,
    knowledge_graph_inst: BaseGraphStorage,
    entities_vdb: BaseVectorStorage,
    entity_name_vdb: BaseVectorStorage,
    relationships_vdb: BaseVectorStorage,
    chunks_vdb: BaseVectorStorage,
    text_chunks_db: BaseKVStorage[TextChunkSchema],
    embedder,
    query_param: QueryParam,
):
    imp_ents = []
    nodes_from_query_list = []
    ent_from_query_dict = {}

    for ent in ent_from_query:
        ent_from_query_dict[ent] = []
        results_node = await entity_name_vdb.query(ent, top_k=query_param.top_k)

        nodes_from_query_list.append(results_node)
        ent_from_query_dict[ent] = [e["entity_name"] for e in results_node]

    candidate_reasoning_path = {}

    for results_node_list in nodes_from_query_list:
        candidate_reasoning_path_new = {
            key["entity_name"]: {"Score": key["distance"], "Path": []}
            for key in results_node_list
        }

        candidate_reasoning_path = {
            **candidate_reasoning_path,
            **candidate_reasoning_path_new,
        }
    for key in candidate_reasoning_path.keys():
        candidate_reasoning_path[key][
            "Path"
        ] = await knowledge_graph_inst.get_neighbors_within_k_hops(key, 2)
        imp_ents.append(key)

    short_path_entries = {
        name: entry
        for name, entry in candidate_reasoning_path.items()
        if len(entry["Path"]) < 1
    }
    sorted_short_path_entries = sorted(
        short_path_entries.items(), key=lambda x: x[1]["Score"], reverse=True
    )
    save_p = max(1, int(len(sorted_short_path_entries) * 0.2))
    top_short_path_entries = sorted_short_path_entries[:save_p]
    top_short_path_dict = {name: entry for name, entry in top_short_path_entries}
    long_path_entries = {
        name: entry
        for name, entry in candidate_reasoning_path.items()
        if len(entry["Path"]) >= 1
    }
    candidate_reasoning_path = {**long_path_entries, **top_short_path_dict}
    node_datas_from_type = await knowledge_graph_inst.get_node_from_types(
        type_keywords
    )  # entity_type, description,...

    maybe_answer_list = [n["entity_name"] for n in node_datas_from_type]
    imp_ents = imp_ents + maybe_answer_list
    scored_reasoning_path = cal_path_score_list(
        candidate_reasoning_path, maybe_answer_list
    )

    results_edge = await relationships_vdb.query(
        originalquery, top_k=len(ent_from_query) * query_param.top_k
    )
    goodedge = []
    badedge = []
    for item in results_edge:
        if item["src_id"] in imp_ents or item["tgt_id"] in imp_ents:
            goodedge.append(item)
        else:
            badedge.append(item)
    scored_edged_reasoning_path, pairs_append = edge_vote_path(
        scored_reasoning_path, goodedge
    )
    scored_edged_reasoning_path = await path2chunk(
        scored_edged_reasoning_path,
        knowledge_graph_inst,
        pairs_append,
        originalquery,
        max_chunks=3,
    )

    entites_section_list = []
    node_datas = await asyncio.gather(
        *[
            knowledge_graph_inst.get_node(entity_name)
            for entity_name in scored_edged_reasoning_path.keys()
        ]
    )
    node_datas = [
        {**n, "entity_name": k, "Score": scored_edged_reasoning_path[k]["Score"]}
        for k, n in zip(scored_edged_reasoning_path.keys(), node_datas)
    ]
    for i, n in enumerate(node_datas):
        entites_section_list.append(
            [
                n["entity_name"],
                n["Score"],
                n.get("description", "UNKNOWN"),
            ]
        )
    entites_section_list = sorted(
        entites_section_list, key=lambda x: x[1], reverse=True
    )
    entites_section_list = truncate_list_by_token_size(
        entites_section_list,
        key=lambda x: x[2],
        max_token_size=query_param.max_token_for_node_context,
    )

    entites_section_list.insert(0, ["entity", "score", "description"])
    entities_context = list_of_list_to_csv(entites_section_list)

    scorednode2chunk(ent_from_query_dict, scored_edged_reasoning_path)

    results = await chunks_vdb.query(originalquery, top_k=int(query_param.top_k / 2))
    chunks_ids = [r["id"] for r in results]
    final_chunk_id = kwd2chunk(
        ent_from_query_dict, chunks_ids, chunk_nums=int(query_param.top_k / 2)
    )

    if not len(results_node):
        return None

    if not len(results_edge):
        return None

    use_text_units = await asyncio.gather(
        *[text_chunks_db.get_by_id(id) for id in final_chunk_id]
    )
    text_units_section_list = [["id", "content"]]

    for i, t in enumerate(use_text_units):
        if t is not None:
            text_units_section_list.append([i, t["content"]])
    text_units_context = list_of_list_to_csv(text_units_section_list)

    return f"""
-----Entities-----
```csv
{entities_context}
```
-----Sources-----
```csv
{text_units_context}
```
"""


async def minirag_query(  # MiniRAG
    query,
    knowledge_graph_inst: BaseGraphStorage,
    entities_vdb: BaseVectorStorage,
    entity_name_vdb: BaseVectorStorage,
    relationships_vdb: BaseVectorStorage,
    chunks_vdb: BaseVectorStorage,
    text_chunks_db: BaseKVStorage[TextChunkSchema],
    embedder,
    query_param: QueryParam,
    global_config: dict,
) -> str:
    use_model_func = global_config["llm_model_func"]
    kw_prompt_temp = PROMPTS["minirag_query2kwd"]
    TYPE_POOL, TYPE_POOL_w_CASE = await knowledge_graph_inst.get_types()
    kw_prompt = kw_prompt_temp.format(query=query, TYPE_POOL=TYPE_POOL)
    result = await use_model_func(kw_prompt)

    try:
        keywords_data = _loads_json_loose(result)

        type_keywords = keywords_data.get("answer_type_keywords", [])
        entities_from_query = keywords_data.get("entities_from_query", [])[:5]

    except json.JSONDecodeError:
        try:
            result = (
                result.replace(kw_prompt[:-1], "")
                .replace("user", "")
                .replace("model", "")
                .strip()
            )
            result = "{" + result.split("{")[1].split("}")[0] + "}"
            keywords_data = _loads_json_loose(result)
            type_keywords = keywords_data.get("answer_type_keywords", [])
            entities_from_query = keywords_data.get("entities_from_query", [])[:5]

        # Handle parsing error
        except Exception as e:
            print(f"JSON parsing error: {e}")
            return PROMPTS["fail_response"]

    context = await _build_mini_query_context(
        entities_from_query,
        type_keywords,
        query,
        knowledge_graph_inst,
        entities_vdb,
        entity_name_vdb,
        relationships_vdb,
        chunks_vdb,
        text_chunks_db,
        embedder,
        query_param,
    )

    if query_param.only_need_context:
        return context
    if context is None:
        return PROMPTS["fail_response"]

    sys_prompt_temp = PROMPTS["rag_response"]
    sys_prompt = sys_prompt_temp.format(
        context_data=context, response_type=query_param.response_type
    )
    response = await use_model_func(
        query,
        system_prompt=sys_prompt,
    )

    return response
