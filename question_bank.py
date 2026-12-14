"""Question bank with source-aware precedence and metadata.

platform_verified entries outrank manually reviewed references. AI candidates are
never promoted to this bank until a platform result page confirms the answer.
"""
import hashlib
import json
import re
import time
from pathlib import Path

BANK_PATH = Path(__file__).parent / "question_bank.json"


def strip_html(html: str) -> str:
    text = re.sub(r"<[^>]+>", " ", html or "")
    text = re.sub(r"&nbsp;|&#160;", " ", text)
    text = re.sub(r"&[a-z]+;", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def option_key(html: str) -> str:
    text = strip_html(html)
    m = re.search(r'src="([^"]+)"', html or "")
    src = m.group(1).strip() if m else ""
    if text and src:
        return f"{text}|{src}"
    if text:
        return text
    return src


def normalize(text: str) -> str:
    text = re.sub(r"\s+", "", text or "")
    text = re.sub(r"[，。、；：？！,.;:?!‘’“”\"'（）()\[\]【】<>《》\-—_·…]", "", text)
    return text.lower()


def fingerprint(question_text: str) -> str:
    return hashlib.md5(normalize(question_text).encode("utf-8")).hexdigest()


def _source_priority(source: str) -> int:
    s = (source or "").lower()
    if s in {"platform_verified", "平台核验", "错题采集", "result字段"}:
        return 100
    if s in {"manual_reference", "人工核对", "手工核对"}:
        return 80
    if s in {"导入", "import"}:
        return 50
    if s in {"harvest", "legacy"}:
        return 40
    return 20


class QuestionBank:
    def __init__(self, path: Path = BANK_PATH):
        self.path = path
        if path.exists():
            self.data = json.loads(path.read_text(encoding="utf-8"))
        else:
            self.data = {}

    def _keys(self, qid, question_text: str):
        keys = []
        if qid:
            keys.append(f"id:{qid}")
        keys.append(f"fp:{fingerprint(question_text)}")
        return keys

    def lookup_entry(self, qid, question_text: str):
        candidates = []
        for key in self._keys(qid, question_text):
            entry = self.data.get(key)
            if entry and entry.get("answers") and not (entry.get("metadata") or {}).get("conflict"):
                candidates.append(entry)
        if not candidates:
            return None
        return max(candidates, key=lambda e: _source_priority(e.get("source", "")))

    def lookup(self, qid, question_text: str):
        entry = self.lookup_entry(qid, question_text)
        return list(entry["answers"]) if entry else None

    def save(self, qid, question_text: str, answers: list[str],
             source: str = "harvest", metadata: dict | None = None):
        question_text = (question_text or "").strip()
        answers = [str(x).strip() for x in (answers or []) if str(x).strip()]
        if not question_text or not answers:
            return False
        metadata = dict(metadata or {})
        entry = {
            "question": question_text[:1000],
            "answers": answers,
            "source": source,
            "priority": _source_priority(source),
            "time": time.strftime("%Y-%m-%d %H:%M:%S"),
            "metadata": metadata,
        }
        keys = self._keys(qid, question_text)
        changed = False
        for key in keys:
            old = self.data.get(key)
            old_priority = _source_priority(old.get("source", "")) if old else -1
            if old and old_priority > entry["priority"]:
                continue
            # A platform-verified answer may replace a manual reference; the reverse is forbidden.
            self.data[key] = entry
            changed = True
        if changed:
            self.path.write_text(
                json.dumps(self.data, ensure_ascii=False, indent=1), encoding="utf-8"
            )
        return changed

    def unique_entries(self):
        out = {}
        for key, entry in self.data.items():
            q = entry.get("question", "")
            if not q:
                continue
            fp = fingerprint(q)
            old = out.get(fp)
            if old is None or _source_priority(entry.get("source", "")) > _source_priority(old.get("source", "")):
                out[fp] = entry
        return list(out.values())

    def __len__(self):
        return len(self.unique_entries())
