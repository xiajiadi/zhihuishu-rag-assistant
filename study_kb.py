"""Local textbook retrieval and the user's 130-question reference corpus.

No third-party dependencies: DOCX is read as OOXML; retrieval uses a small BM25
index over Chinese character n-grams. AI answers are candidates grounded in the
retrieved passages; only platform result pages are marked platform_verified.
"""
from __future__ import annotations

import json
import math
import re
import time
from collections import Counter
from pathlib import Path
from zipfile import ZipFile
from xml.etree import ElementTree as ET

ROOT = Path(__file__).parent
SOURCES = ROOT / "study_sources"
TEXTBOOK_DOCX = SOURCES / "textbook.docx"
REFERENCE_DOCX = SOURCES / "reference_questions.docx"
LEGACY_REFERENCE_DOCX = SOURCES / "completed_130.docx"
TEXTBOOK_INDEX = ROOT / "textbook_index.json"
REFERENCE_JSON = ROOT / "reference_questions.json"
HISTORY_JSONL = ROOT / "answer_history.jsonl"
IMPORT_REPORT = ROOT / "study_import_report.json"

NS = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
QSTART_RE = re.compile(
    r"^\s*\d+[.、．]\s*(判断题?|单选题?|多选题?|填空题?|简答题?)"
    r"(?:\s*[：:]\s*(.*))?$"
)
ANSWER_RE = re.compile(r"^\s*答案\s*[：:]\s*(.*)$")
OPTION_START_RE = re.compile(r"^\s*(?:选项\s*[：:]\s*)?[A-H]\s*[、.．:：)）\s]")
CHINESE_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")
_PAGE_NO_RE = re.compile(r"^(?:\d{1,3}|(?:导论|第[\u4e00-\u9fff]+章)\d{1,3}|\d{1,3}(?:导论|第[\u4e00-\u9fff]+章))$")

_INDEX_CACHE = None
_REFERENCE_CACHE = None


def extract_docx_paragraphs(path: Path) -> list[dict]:
    if not path.exists():
        raise FileNotFoundError(f"找不到课程资料：{path}")
    with ZipFile(path) as zf:
        root = ET.fromstring(zf.read("word/document.xml"))
    out = []
    for idx, p in enumerate(root.findall(".//w:body/w:p", NS)):
        runs = [t.text or "" for t in p.findall(".//w:t", NS)]
        text = "".join(runs).strip()
        if not text:
            continue
        style_node = p.find("w:pPr/w:pStyle", NS)
        style = style_node.get("{%s}val" % NS["w"]) if style_node is not None else ""
        out.append({"index": idx, "style": style or "", "text": text, "runs": runs})
    return out


def _question_type(label: str) -> str:
    if "多选" in label:
        return "multiple"
    if "判断" in label:
        return "judgement"
    if "填空" in label or "简答" in label:
        return "completion"
    return "single"


def _extract_options(block: list[dict]) -> dict[str, str]:
    options: dict[str, str] = {}
    for para in block:
        if ANSWER_RE.match(para["text"]):
            break
        candidates = para["runs"] or [para["text"]]
        for raw in candidates:
            s = raw.strip()
            if s.startswith("选项：") or s.startswith("选项:"):
                s = s.split("：", 1)[-1].split(":", 1)[-1].strip()
            if not OPTION_START_RE.match(s):
                continue
            marks = list(re.finditer(r"(?<![A-Za-z0-9])([A-H])\s*[、.．:：)）\s]", s))
            if not marks:
                continue
            for j, m in enumerate(marks):
                label = m.group(1).upper()
                end = marks[j + 1].start() if j + 1 < len(marks) else len(s)
                value = s[m.end():end].strip(" \t；;，,")
                if value:
                    options[label] = value
    return options


def _parse_reference_answer(raw: str, qtype: str, options: dict[str, str]) -> tuple[list[str], bool, str]:
    text = raw.strip()
    conflict = False
    if not text:
        return [], False, ""

    # Explicit handwritten adjudication takes precedence over the platform note.
    if "按教材应判错" in text:
        return ["错"], True, text
    if "按教材应判对" in text:
        return ["对"], True, text
    if ("与教材冲突" in text or "按教材应判" in text
            or ("平台判定" in text and "教材" in text
                and any(k in text for k in ("冲突", "未列", "不一致", "不符合")))
            or ("平台判错" in text and "按教材应判" not in text)):
        conflict = True

    # A platform-only note without an explicit answer is not safe to import.
    m_platform = re.search(
        r"(?:平台判定|平台答案|平台正确答案)\s*([A-H](?:\s*[,，、;；/]\s*[A-H])*)",
        text,
    )
    if m_platform:
        letters = re.findall(r"[A-H]", m_platform.group(1).upper())
        return [options.get(x, x) for x in letters], conflict, text

    # Extract an answer letter/list from the start, e.g. A 对 / B、D / C.
    m = re.match(r"^\s*([A-H](?:\s*[,，、;；/]\s*[A-H])*)(?=\s|$|[。；（(])", text)
    if m:
        letters = re.findall(r"[A-H]", m.group(1).upper())
        return [options.get(x, x) for x in letters], conflict, text

    core = re.split(r"[。；;]", text, maxsplit=1)[0].strip()
    if core.startswith(("平台判错", "平台判对", "平台判定")):
        return [], True, text

    if qtype == "judgement":
        for token in ("正确", "错误", "对", "错", "是", "否"):
            if core.startswith(token):
                answer = "对" if token in ("正确", "对", "是") else "错"
                return [answer], conflict, text

    # Fill-in / short-answer: retain the first explicit answer phrase.
    if core and len(core) <= 180:
        return [core], conflict, text
    return [], conflict, text


def _reference_source() -> Path:
    """Prefer the generic filename; keep compatibility with the earlier local filename."""
    return REFERENCE_DOCX if REFERENCE_DOCX.exists() else LEGACY_REFERENCE_DOCX


def parse_reference_questions(path: Path | None = None) -> list[dict]:
    path = path or _reference_source()
    if not path.exists():
        return []
    paragraphs = extract_docx_paragraphs(path)
    contexts = []
    chapter = ""
    section = ""
    starts = []
    for i, para in enumerate(paragraphs):
        style = para["style"]
        if style == "Heading1":
            chapter, section = para["text"], ""
        elif style == "Heading2":
            section = para["text"]
        contexts.append((chapter, section))
        if QSTART_RE.match(para["text"]):
            starts.append(i)

    records = []
    for pos, start in enumerate(starts):
        end = starts[pos + 1] if pos + 1 < len(starts) else len(paragraphs)
        block = paragraphs[start:end]
        m = QSTART_RE.match(block[0]["text"])
        if not m:
            continue
        label, inline_stem = m.group(1), (m.group(2) or "").strip()
        qtype = _question_type(label)
        question = inline_stem
        answer_raw = ""
        for para in block[1:]:
            am = ANSWER_RE.match(para["text"])
            if am:
                answer_raw = am.group(1).strip()
                break
            if not question:
                if not OPTION_START_RE.match(para["text"]) and not para["text"].startswith(("平台：", "平台:", "选项：", "选项:")):
                    question = para["text"].strip()
        options = _extract_options(block[1:])
        answers, conflict, notes = _parse_reference_answer(answer_raw, qtype, options)
        # Keep the question text free of numbering/type labels and formatting noise.
        question = re.sub(r"\s+", " ", question).strip()
        records.append({
            "ref_id": f"REF{len(records) + 1:03d}",
            "docx_paragraph": block[0]["index"],
            "chapter": contexts[start][0],
            "section": contexts[start][1],
            "question_type": qtype,
            "question": question,
            "options": options,
            "answer": answers,
            "answer_known": bool(answers),
            "conflict": bool(conflict),
            "answer_note": notes,
            "source": path.name,
        })
    return records


def _heading_kind(text: str) -> str:
    s = re.sub(r"[\s\u3000]+", "", text)
    if s.startswith("导论") and len(s) < 60:
        return "chapter"
    if re.match(r"^第[一二三四五六七八九十百零〇]+章", s):
        return "chapter"
    if re.match(r"^第[一二三四五六七八九十百零〇]+节", s):
        return "section"
    if re.match(r"^[一二三四五六七八九十]+、", s) and len(s) < 90:
        return "section"
    if re.match(r"^（[一二三四五六七八九十]+）", s) and len(s) < 90:
        return "section"
    return ""


def _clean_textbook_paragraph(text: str) -> str:
    s = re.sub(r"[\u200b\u00ad]", "", text or "").strip()
    s = re.sub(r"\s+", " ", s)
    compact = re.sub(r"[\s\u3000]+", "", s)
    if not compact or _PAGE_NO_RE.fullmatch(compact):
        return ""
    # Running headers/footers from the textbook's page layout.
    if re.fullmatch(r"(?:导论|第[\u4e00-\u9fff]+章)\d{1,3}", compact):
        return ""
    return s


def build_textbook_index(force: bool = False) -> dict:
    if not TEXTBOOK_DOCX.exists():
        raise FileNotFoundError(f"教材文件不存在：{TEXTBOOK_DOCX}")
    if TEXTBOOK_INDEX.exists() and not force:
        try:
            cached = json.loads(TEXTBOOK_INDEX.read_text(encoding="utf-8"))
            if cached.get("source_mtime") == TEXTBOOK_DOCX.stat().st_mtime:
                return cached
        except Exception:
            pass

    paragraphs = extract_docx_paragraphs(TEXTBOOK_DOCX)
    chunks = []
    chapter = "教材"
    section = ""
    buf: list[str] = []
    buf_len = 0

    def flush():
        nonlocal buf, buf_len
        if not buf:
            return
        text = "\n".join(buf).strip()
        if text:
            chunks.append({
                "id": f"TB{len(chunks) + 1:04d}",
                "chapter": chapter,
                "section": section,
                "text": text,
            })
        buf, buf_len = [], 0

    for para in paragraphs:
        text = _clean_textbook_paragraph(para["text"])
        if not text:
            continue
        kind = _heading_kind(text)
        if kind:
            flush()
            if kind == "chapter":
                chapter, section = text, ""
            else:
                section = text
            continue
        # Split exceptionally long layout paragraphs into overlapping windows.
        pieces = [text]
        if len(text) > 1400:
            pieces = []
            start = 0
            while start < len(text):
                pieces.append(text[start:start + 1100])
                if start + 1100 >= len(text):
                    break
                start += 950
        for piece in pieces:
            if buf_len and buf_len + len(piece) > 1050:
                flush()
            buf.append(piece)
            buf_len += len(piece)
    flush()

    data = {
        "source": TEXTBOOK_DOCX.name,
        "source_mtime": TEXTBOOK_DOCX.stat().st_mtime,
        "paragraph_count": len(paragraphs),
        "chunk_count": len(chunks),
        "chunks": chunks,
        "built_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    TEXTBOOK_INDEX.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    global _INDEX_CACHE
    _INDEX_CACHE = None
    return data


def _terms(text: str) -> list[str]:
    s = (text or "").lower()
    out: list[str] = []
    for m in re.finditer(r"[A-Za-z0-9]+|[\u4e00-\u9fff]+", s):
        token = m.group(0)
        if re.fullmatch(r"[A-Za-z0-9]+", token):
            if len(token) > 1:
                out.append(token)
            continue
        # Chinese character bigrams/trigrams preserve useful local semantics.
        if len(token) == 1:
            out.append(token)
            continue
        out.extend(token[i:i + 2] for i in range(len(token) - 1))
        if len(token) >= 3:
            out.extend(token[i:i + 3] for i in range(len(token) - 2))
    return out


def _bm25(query: str, docs: list[str], top_k: int) -> list[tuple[int, float]]:
    if not docs:
        return []
    token_docs = [Counter(_terms(d)) for d in docs]
    lengths = [sum(c.values()) for c in token_docs]
    avgdl = sum(lengths) / max(1, len(lengths))
    df = Counter()
    for c in token_docs:
        df.update(c.keys())
    qterms = set(_terms(query))
    n_docs = len(docs)
    scores = []
    k1, b = 1.5, 0.75
    for idx, counts in enumerate(token_docs):
        dl = lengths[idx]
        score = 0.0
        for term in qterms:
            tf = counts.get(term, 0)
            if not tf:
                continue
            idf = math.log(1 + (n_docs - df[term] + 0.5) / (df[term] + 0.5))
            denom = tf + k1 * (1 - b + b * dl / max(avgdl, 1))
            score += idf * (tf * (k1 + 1)) / denom
        if score > 0:
            scores.append((idx, score))
    scores.sort(key=lambda x: x[1], reverse=True)
    return scores[:top_k]


def _load_index() -> dict:
    global _INDEX_CACHE
    if _INDEX_CACHE is None:
        if not TEXTBOOK_INDEX.exists():
            build_textbook_index()
        _INDEX_CACHE = json.loads(TEXTBOOK_INDEX.read_text(encoding="utf-8"))
    return _INDEX_CACHE


def retrieve_textbook(query: str, top_k: int = 4) -> list[dict]:
    data = _load_index()
    chunks = data.get("chunks") or []
    docs = [f"{x.get('chapter','')} {x.get('section','')} {x.get('text','')}" for x in chunks]
    hits = _bm25(query, docs, top_k)
    return [
        {**chunks[i], "score": round(score, 4)}
        for i, score in hits
    ]


def load_reference_questions() -> list[dict]:
    global _REFERENCE_CACHE
    if _REFERENCE_CACHE is None:
        if not REFERENCE_JSON.exists():
            records = parse_reference_questions(_reference_source())
            REFERENCE_JSON.write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8")
        _REFERENCE_CACHE = json.loads(REFERENCE_JSON.read_text(encoding="utf-8"))
    return _REFERENCE_CACHE


def retrieve_related_references(query: str, top_k: int = 3) -> list[dict]:
    refs = load_reference_questions()
    docs = [f"{r.get('chapter','')} {r.get('section','')} {r.get('question','')} {' '.join(r.get('options',{}).values())}" for r in refs]
    hits = _bm25(query, docs, top_k)
    out = []
    for idx, score in hits:
        item = dict(refs[idx])
        item["score"] = round(score, 4)
        out.append(item)
    return out


def grounding_context(question: str, options: list[str] | None = None) -> dict:
    query = question + " " + " ".join(options or [])
    textbook = retrieve_textbook(query, top_k=4)

    # Expand key concepts when a long stem dilutes an important clause in BM25.
    expansions = []
    if "\u7279\u6b8a\u5229\u76ca" in query or "\u81ea\u5df1\u7279\u6b8a" in query:
        expansions.append(
            "\u4e2d\u56fd\u5171\u4ea7\u515a \u9664\u4e86\u56fd\u5bb6\u6c11\u65cf\u4eba\u6c11\u7684\u5229\u76ca "
            "\u6ca1\u6709\u4efb\u4f55\u81ea\u5df1\u7684\u7279\u6b8a\u5229\u76ca"
        )
    if "\u6839\u672c\u653f\u6cbb\u7acb\u573a" in query or "\u4eba\u6c11\u7acb\u573a" in query:
        expansions.append(
            "\u4eba\u6c11\u7acb\u573a \u662f \u4e2d\u56fd\u5171\u4ea7\u515a \u7684 \u6839\u672c\u653f\u6cbb\u7acb\u573a"
        )

    seen = {p.get("id") for p in textbook}
    for expansion in expansions:
        for hit in retrieve_textbook(expansion, top_k=3):
            if hit.get("id") not in seen:
                hit["retrieval_expansion"] = True
                textbook.append(hit)
                seen.add(hit.get("id"))

    return {
        "textbook": textbook,
        "related_questions": retrieve_related_references(query, top_k=3),
    }


def record_attempt(record: dict):
    payload = {"event": "attempt", "time": time.strftime("%Y-%m-%d %H:%M:%S"), **record}
    with HISTORY_JSONL.open("a", encoding="utf-8") as f:
        f.write(json.dumps(payload, ensure_ascii=False) + "\n")


def record_grade(record: dict):
    payload = {"event": "grade", "time": time.strftime("%Y-%m-%d %H:%M:%S"), **record}
    with HISTORY_JSONL.open("a", encoding="utf-8") as f:
        f.write(json.dumps(payload, ensure_ascii=False) + "\n")


def history_count() -> int:
    if not HISTORY_JSONL.exists():
        return 0
    try:
        return sum(1 for line in HISTORY_JSONL.open("r", encoding="utf-8") if line.strip())
    except Exception:
        return 0


def import_reference_questions(force: bool = False) -> dict:
    source_path = _reference_source()
    records = parse_reference_questions(source_path) if source_path.exists() else []
    REFERENCE_JSON.write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8")
    global _REFERENCE_CACHE
    _REFERENCE_CACHE = records

    from question_bank import QuestionBank
    bank = QuestionBank()
    before = len(bank)
    imported = skipped_conflict = skipped_unknown = 0
    for r in records:
        if not r["answer_known"]:
            skipped_unknown += 1
            continue
        if r["conflict"]:
            skipped_conflict += 1
            continue
        metadata = {
            "chapter": r["chapter"],
            "section": r["section"],
            "question_type": r["question_type"],
            "options": r["options"],
            "answer_note": r["answer_note"],
            "reference_id": r["ref_id"],
            "conflict": False,
        }
        bank.save(None, r["question"], r["answer"], source="manual_reference", metadata=metadata)
        imported += 1

    report = {
        "source": source_path.name if source_path.exists() else None,
        "parsed_questions": len(records),
        "known_answers": sum(1 for r in records if r["answer_known"]),
        "conflict_records": sum(1 for r in records if r["conflict"]),
        "imported_non_conflict": imported,
        "skipped_conflict": skipped_conflict,
        "skipped_unknown": skipped_unknown,
        "bank_before": before,
        "bank_after": len(bank),
        "built_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    IMPORT_REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report


def ensure_assets(force: bool = False) -> dict:
    textbook = build_textbook_index(force=force)
    report = import_reference_questions(force=force)
    return {
        "textbook_chunks": textbook.get("chunk_count", 0),
        "reference_questions": report.get("parsed_questions", 0),
        "reference_answers_imported": report.get("imported_non_conflict", 0),
        "reference_conflicts": report.get("conflict_records", 0),
        "question_bank": report.get("bank_after", 0),
    }


def stats() -> dict:
    try:
        tb = _load_index().get("chunk_count", 0)
    except Exception:
        tb = 0
    refs = len(load_reference_questions()) if REFERENCE_JSON.exists() else 0
    return {
        "textbook_chunks": tb,
        "reference_questions": refs,
        "history_records": history_count(),
    }
