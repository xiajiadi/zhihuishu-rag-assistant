from pathlib import Path
import tempfile

import study_kb


def test_reference_questions_are_optional():
    missing = Path(tempfile.gettempdir()) / "zhihuishu-no-such-reference-file.docx"
    assert study_kb.parse_reference_questions(missing) == []


def test_chinese_bm25_retrieval():
    docs = [
        "人民立场是中国共产党的根本政治立场",
        "依法治国和宪法法律体系",
        "高质量发展与科技创新",
    ]
    hits = study_kb._bm25("中国共产党 人民立场", docs, top_k=2)
    assert hits and hits[0][0] == 0


if __name__ == "__main__":
    test_reference_questions_are_optional()
    test_chinese_bm25_retrieval()
    print("RAG_TESTS_OK")
