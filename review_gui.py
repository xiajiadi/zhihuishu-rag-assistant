"""Course-scoped entry point with a portable, user-local resume file."""
import asyncio
import json
import re
from pathlib import Path

import shuati
import webgui
import study_kb
import grounded_runtime

ROOT = Path(__file__).parent
RESUME_PATH = ROOT / "resume.json"

grounded_runtime.install(shuati)
TRIAL_LIMIT = 0
webgui.run_sweep = shuati.run_sweep
_original_run_sweep = webgui.run_sweep


def _empty_resume():
    return {
        "course_id": None,
        "class_id": None,
        "completed_questions": 0,
        "last_completed_point": None,
        "verified_completed_points": [],
        "skipped_no_exam_points": [],
        "last_verified_result": None,
        "last_verified_at": None,
    }


def load_resume():
    if not RESUME_PATH.exists():
        return _empty_resume()
    data = json.loads(RESUME_PATH.read_text(encoding="utf-8"))
    defaults = _empty_resume()
    defaults.update(data)
    return defaults


def save_resume(data):
    tmp = RESUME_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(RESUME_PATH)


def _norm(value):
    return re.sub(r"[\W_]+", "", str(value or ""))


def select_remaining_points(points, resume):
    """Skip only explicitly verified-all-correct or confirmed no-exam points.

    The last-point marker is informational only. It must not hide an earlier
    failed point if later points happened to complete successfully.
    """
    completed_names = {_norm(x) for x in resume.get("verified_completed_points", [])}
    no_exam_names = {_norm(x) for x in resume.get("skipped_no_exam_points", [])}
    completed_ids = {str(x) for x in resume.get("verified_completed_point_ids", [])}
    no_exam_ids = {str(x) for x in resume.get("skipped_no_exam_point_ids", [])}

    remaining = []
    for point in points:
        name = _norm(point.get("name", ""))
        uid = str(point.get("uid") or "")
        done = (
            name in completed_names
            or name in no_exam_names
            or (uid and uid in completed_ids)
            or (uid and uid in no_exam_ids)
        )
        if not done:
            remaining.append(point)
    return remaining, len(points) - len(remaining)

async def review_only(ctx, sniffer, ai, bank, cfg, course, cls, points,
                      dry_run=False, **kwargs):
    resume = load_resume()
    saved_course = str(resume.get("course_id") or "")
    saved_class = str(resume.get("class_id") or "")
    if saved_course or saved_class:
        if saved_course != str(course) or saved_class != str(cls):
            raise ValueError(
                "本地 resume.json 已绑定另一门课程/班课。若要切换课程，请先备份并删除 resume.json，再重新启动。"
            )
    else:
        resume["course_id"] = str(course)
        resume["class_id"] = str(cls)
        save_resume(resume)

    remaining, skipped = select_remaining_points(points, resume)
    remaining = remaining[:TRIAL_LIMIT] if TRIAL_LIMIT else remaining
    cfg["concurrency"] = 1
    webgui.log(
        f"续接保护：跳过 {skipped} 个已有平台全对记录/确认无练习卷的知识点；"
        f"本次待检查 {len(remaining)} 个。掌握度百分比不作为完成条件。"
    )
    mode = "预演（不选择、不提交）" if dry_run else "正式练习（教材RAG、逐题作答、平台判分核验）"
    webgui.log(
        f"完成标准：一轮完整练习中每道题均经平台判分为正确；"
        f"掌握度即使为97%/98%也不重复追刷。{mode}。"
    )
    webgui.log(
        "安全保护：题目读取不完整、选项无法映射、平台结果缺失或判分不全时，"
        "该知识点不会标记完成。"
    )
    return await _original_run_sweep(
        ctx, sniffer, ai, bank, cfg, course, cls, remaining,
        dry_run=bool(dry_run), course_name=kwargs.get("course_name"),
    )


webgui.run_sweep = review_only


async def main():
    report = study_kb.ensure_assets()
    shuati.log(
        "本地学习资料就绪：教材片段 {textbook_chunks}，"
        "可选参考题 {reference_questions}，可复用参考答案 {reference_answers_imported}，"
        "冲突记录 {reference_conflicts}。".format(**report)
    )
    await webgui.main()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("WebGUI 已退出")
