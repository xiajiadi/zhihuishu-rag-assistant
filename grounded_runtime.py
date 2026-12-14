"""Runtime patches for the Zhihuishu mastery helper.

Keeps the upstream Playwright navigation but replaces answer resolution with
textbook-grounded RAG, adds attempt/grade history, and blocks submission when
an answer cannot be mapped or verified.
"""
import asyncio
import json
import re
import time
import uuid

import study_kb


def install(shuati):
    if getattr(shuati, "_grounded_runtime_installed", False):
        return
    shuati._grounded_runtime_installed = True

    STATUS = shuati.STATUS
    original_on_resp = shuati.Sniffer._on_resp
    original_submit = shuati.submit_exam
    original_goto_harvest = shuati.goto_exam_preview_and_harvest
    original_grind_point = shuati.grind_point
    original_run_sweep = shuati.run_sweep

    STATUS.update({
        "halt_requested": False,
        "result_verified": False,
        "last_answer_review": None,
    })

    async def on_resp(self, page, resp):
        await original_on_resp(self, page, resp)
        try:
            if "/exam/user/submit" in resp.url:
                st = self.st(page)
                st["submit_status"] = int(resp.status)
                st["submit_done"] = 200 <= int(resp.status) < 400
        except Exception:
            pass

    shuati.Sniffer._on_resp = on_resp

    def _answers_as_letters(qdata, answers):
        """Map option text to the live question's A/B/C... indices when possible."""
        opts = [
            shuati.option_key(o.get("content") or "")
            for o in qdata.get("optionVos") or []
        ]
        if not opts:
            return None
        qtype = shuati.q_type(qdata)
        mapped = []
        for answer in answers:
            raw = str(answer).strip()
            parsed = shuati._parse_option_letters(raw)
            if parsed:
                mapped.extend(parsed)
                continue
            target = shuati.normalize(raw)
            matches = [
                i for i, option in enumerate(opts)
                if target and target == shuati.normalize(option)
            ]
            if len(matches) == 1:
                mapped.append(chr(65 + matches[0]))
                continue
            if qtype == shuati.TYPE_JUDGE:
                def judge_value(value):
                    value = shuati.normalize(value)
                    if value in {"\u5bf9", "\u6b63\u786e", "\u662f", "\u221a", "true"}:
                        return True
                    if value in {"\u9519", "\u9519\u8bef", "\u5426", "\u00d7", "false"}:
                        return False
                    return None
                target_value = judge_value(raw)
                judge_matches = [
                    i for i, option in enumerate(opts)
                    if target_value is not None and judge_value(option) == target_value
                ]
                if len(judge_matches) == 1:
                    mapped.append(chr(65 + judge_matches[0]))
                    continue
            return None
        return mapped if mapped else None


    def resolve_grounded(qdata, png, ai, bank):
        qid = qdata.get("id")
        qtext = shuati.strip_html(qdata.get("content") or "")
        qtype = shuati.q_type(qdata)
        options = [
            shuati.strip_html(o.get("content") or "")
            for o in qdata.get("optionVos") or []
        ]

        entry = bank.lookup_entry(qid, qtext) if hasattr(bank, "lookup_entry") else None
        if entry:
            source = "题库-平台核验" if entry.get("source") == "platform_verified" else "题库-人工核对"
            return {
                "answers": list(entry.get("answers") or []),
                "source": source,
                "confidence": 1.0,
                "evidence": [],
                "reason": "命中已核验的本地题库记录",
                "needs_review": False,
                "related_questions": [],
            }

        context = study_kb.grounding_context(qtext, options)
        passages = context.get("textbook") or []
        related = context.get("related_questions") or []
        result = None
        if passages and float(passages[0].get("score", 0)) >= 1.0:
            result = ai.ask_grounded(
                qtext, options, qtype, passages, related, image_png=png or None,
            )
        fallback = result is None or result.get("needs_review") or not result.get("answer")
        if fallback:
            result = ai.ask_grounded(
                qtext, options, qtype, passages, related, image_png=png or None,
                allow_model_knowledge=True,
            )
        return {
            "answers": result.get("answer") or [],
            "source": ("\u9700\u4eba\u5de5\u6838\u9a8c" if result.get("needs_review") else
                       ("AI-\u81ea\u8eab\u77e5\u8bc6" if fallback else "AI-\u6559\u6750")),
            "confidence": result.get("confidence", 0.0),
            "evidence": [] if fallback else result.get("evidence") or [],
            "reason": result.get("reason", ""),
            "needs_review": bool(result.get("needs_review")),
            "related_questions": related,
        }

    def _record(qdata, detail, status, selected=None, save_signal=None):
        try:
            options = [
                shuati.strip_html(o.get("content") or "")
                for o in qdata.get("optionVos") or []
            ]
            study_kb.record_attempt({
                "attempt_id": uuid.uuid4().hex,
                "course_id": STATUS.get("course_id"),
                "point": STATUS.get("point"),
                "pass": STATUS.get("pass"),
                "question_id": str(qdata.get("id") or ""),
                "question_type": qdata.get("questionTypeName") or "",
                "question": shuati.strip_html(qdata.get("content") or ""),
                "options": options,
                "candidate_answer": detail.get("answers") or [],
                "selected_answer": selected,
                "source": detail.get("source"),
                "confidence": detail.get("confidence"),
                "textbook_evidence": detail.get("evidence") or [],
                "reason": detail.get("reason", ""),
                "related_reference_ids": [
                    x.get("ref_id") for x in detail.get("related_questions") or []
                ],
                "status": status,
                "save_signal": save_signal,
            })
        except Exception as e:
            shuati.log(f"    ⚠️ 题目历史记录写入失败：{type(e).__name__}")

    async def _selected(item):
        try:
            return bool(await item.evaluate(
                """el => {
                  const input = el.querySelector('input[type=checkbox],input[type=radio]');
                  if (input) return !!input.checked;
                  return !!el.querySelector('.el-checkbox__input.is-checked, i.checkedIcon, .is-checked, .checkedIcon')
                    || /checked/i.test(String(el.className || ''));
                }"""
            ))
        except Exception:
            return False

    async def _wait_save_signal(st, before, timeout=2.5):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if st.get("saves", 0) > before:
                return True
            await asyncio.sleep(0.2)
        return False

    async def answer_current(exam_page, qdata, ai, bank, cfg, dry_run=False,
                             t_start=None, sniffer=None):
        qtype = shuati.q_type(qdata)
        png = b""
        if shuati.is_image_question(qdata):
            el = await exam_page.query_selector(".questionContent")
            if el:
                try:
                    png = await el.screenshot(type="png")
                except Exception:
                    png = b""

        detail = await asyncio.to_thread(resolve_grounded, qdata, png, ai, bank)
        answers = detail.get("answers") or []
        if qtype in (shuati.TYPE_SINGLE, shuati.TYPE_MULTI, shuati.TYPE_JUDGE):
            mapped_answers = _answers_as_letters(qdata, answers)
            if mapped_answers is not None:
                answers = mapped_answers
                detail["answers"] = mapped_answers
        source = detail.get("source") or "需人工核验"
        if detail.get("needs_review") or not answers:
            _record(qdata, detail, "needs_review")
            STATUS["last_answer_review"] = {
                "question": shuati.strip_html(qdata.get("content") or "")[:200],
                "reason": detail.get("reason", ""),
            }
            shuati.log(
                f"    ⏸️ 需要人工核验：{detail.get('reason','教材证据不足')} "
                f"(置信度 {detail.get('confidence',0):.2f})"
            )
            return "需人工核验"

        if dry_run:
            _record(qdata, detail, "preview")
            shuati.log(
                f"    [dry-run] {source} -> {answers} "
                f"(证据 {','.join(detail.get('evidence') or []) or '本地核对题库'})"
            )
            return "预演"

        if t_start is not None:
            remain = float(cfg.get("min_seconds_per_question", 0.4)) - (time.time() - t_start)
            if remain > 0:
                await asyncio.sleep(remain)

        st = sniffer.st(exam_page) if sniffer else {}
        before_saves = st.get("saves", 0)

        if qtype == shuati.TYPE_FILL:
            inputs = await exam_page.query_selector_all(
                ".questionContent input:not([type=hidden]):not([type=radio]):not([type=checkbox]),"
                ".questionContent textarea,"
                ".questionContent [contenteditable=true], .questionContent [contenteditable='']"
            )
            if inputs:
                flat = []
                for a in answers:
                    flat.extend(x.strip() for x in re.split(r"[；;、|]", str(a)) if x.strip())
                if len(inputs) > 1 and len(flat) < len(inputs):
                    flat = [x.strip() for a in answers for x in re.split(r"[，,]", str(a)) if x.strip()]
                if len(flat) < len(inputs):
                    _record(qdata, detail, "unmatched_fill")
                    return "未匹配"
                values = (flat + [""] * len(inputs))[:len(inputs)]
                for inp, value in zip(inputs, values):
                    await inp.click(timeout=3000)
                    await inp.fill(value, timeout=5000)
                observed = []
                for inp in inputs:
                    try:
                        observed.append(await inp.input_value(timeout=2000))
                    except Exception:
                        observed.append(await inp.evaluate("(el)=>el.innerText || el.textContent || ''"))
                if any(not x.strip() for x in observed):
                    _record(qdata, detail, "fill_not_verified", observed, False)
                    return "未保存"
                saved = await _wait_save_signal(st, before_saves, timeout=1.5)
                _record(qdata, detail, "filled", observed, saved)
                if not saved:
                    shuati.log("    填空内容已回读；未捕获单题保存事件，交由提交结果复核")
                return source

        # Choice / judgement: reconcile the entire option set, not just click targets.
        letters = []
        for a in answers:
            letters.extend(shuati._parse_option_letters(str(a)))
        clicked_items = []
        if letters:
            if len(set(letters)) != len(letters):
                _record(qdata, detail, "duplicate_answer_letters")
                return "unmatched"
            selector = (
                ".checkbox-views label.el-checkbox"
                if qtype == shuati.TYPE_MULTI else
                ".radio-view li.clearfix"
            )
            all_items = await exam_page.query_selector_all(selector)
            if not all_items:
                all_items = await exam_page.query_selector_all(
                    ".questionContent li, .questionContent label"
                )
            option_count = len(qdata.get("optionVos") or [])
            indices = [ord(x.upper()) - 65 for x in letters]
            if (not all_items or len(all_items) != option_count
                    or any(i < 0 or i >= option_count for i in indices)):
                _record(qdata, detail, "option_dom_mismatch")
                return "unmatched"

            desired = set(indices)
            if qtype == shuati.TYPE_MULTI:
                for i, item in enumerate(all_items):
                    is_selected = await _selected(item)
                    should_select = i in desired
                    if is_selected and should_select:
                        # A previous attempt can leave a visually checked but unsaved
                        # checkbox. Toggle off/on so the final state is correct and the
                        # platform receives a fresh change event.
                        await shuati.click_option(item, shuati.TYPE_MULTI)
                        await asyncio.sleep(0.08)
                        await shuati.click_option(item, shuati.TYPE_MULTI)
                        await asyncio.sleep(0.12)
                    elif is_selected != should_select:
                        await shuati.click_option(item, shuati.TYPE_MULTI)
                        await asyncio.sleep(0.12)
            else:
                if len(desired) != 1:
                    _record(qdata, detail, "single_answer_count_mismatch")
                    return "unmatched"
                target_index = next(iter(desired))
                # A checked radio can be a cached visual state that has not been
                # persisted. If it is already selected, briefly select another
                # option and then restore the intended option to force change events.
                if await _selected(all_items[target_index]) and option_count > 1:
                    temporary_index = 0 if target_index != 0 else 1
                    await shuati.click_option(all_items[temporary_index], shuati.TYPE_SINGLE)
                    await asyncio.sleep(0.08)
                await shuati.click_option(all_items[target_index], shuati.TYPE_SINGLE)
                await asyncio.sleep(0.18)

            states = [await _selected(item) for item in all_items]
            if qtype == shuati.TYPE_MULTI:
                verified = all(states[i] == (i in desired) for i in range(option_count))
            else:
                verified = (sum(states) == 1 and states[target_index])
            if not verified:
                _record(qdata, detail, "selection_not_verified", states, False)
                return "unmatched"
            clicked_items = [all_items[i] for i in indices]
        else:
            clicked_items = await shuati.match_option_elements(qdata, answers, exam_page)
            if len(clicked_items) != len(answers):
                _record(qdata, detail, "option_text_unmatched")
                shuati.log(f"    Option text could not be mapped: {answers}")
                return "unmatched"
            click_type = shuati.TYPE_MULTI if qtype == shuati.TYPE_MULTI or len(clicked_items) > 1 else shuati.TYPE_SINGLE
            for item in clicked_items:
                if not await _selected(item):
                    await shuati.click_option(item, click_type)
                    await asyncio.sleep(0.12)
            selected = [await _selected(item) for item in clicked_items]
            if not selected or not all(selected):
                _record(qdata, detail, "selection_not_verified", selected, False)
                return "unmatched"

        saved = await _wait_save_signal(st, before_saves, timeout=2.5)
        _record(qdata, detail, "selected", answers, saved)
        if not saved:
            shuati.log("    ⚠️ 页面已选中，但未捕获 saveAnswer 响应；最终以平台提交判分为准")
        return source

    async def run_exam(exam_page, sniffer, ai, bank, cfg, dry_run=False):
        await exam_page.wait_for_selector(".questionContent", timeout=20000)
        exam_page.set_default_timeout(8000)
        await asyncio.sleep(0.8)
        st = sniffer.st(exam_page)
        deadline = time.time() + 20
        while time.time() < deadline and st.get("question") is None:
            await asyncio.sleep(0.3)
        if st.get("question") is None:
            raise RuntimeError("BLOCKED_QUESTION_CAPTURE: ?????????")

        answered = set()
        unresolved = []
        total = (st.get("sheet") or {}).get("questionCount")
        t0 = time.time()

        async def process_question(q):
            if not q or q.get("id") in answered:
                return
            answered.add(q.get("id"))
            qtext = shuati.strip_html(q.get("content") or "")
            shuati.log(
                f"    ?{len(answered)}/{total or '?'}? "
                f"[{q.get('questionTypeName')}] {qtext[:42]}"
            )
            source = await answer_current(
                exam_page, q, ai, bank, cfg, dry_run,
                t_start=time.time(), sniffer=sniffer,
            )
            if source in ("unmatched", "\u672a\u5339\u914d", "\u9700\u4eba\u5de5\u6838\u9a8c", "\u672a\u4fdd\u5b58"):
                unresolved.append(qtext[:100])

        # Zhihuishu can reopen an attempt on its last question while earlier
        # questions are already marked in the answer card. Traverse card numbers
        # explicitly so resuming never assumes the page starts at question 1.
        cards = await exam_page.query_selector_all("span.custom-tree-answer-normal")
        card_numbers = []
        for card in cards:
            try:
                label = (await card.inner_text()).strip()
                if re.fullmatch(r"\d+", label):
                    card_numbers.append(int(label))
            except Exception:
                continue
        card_numbers = sorted(set(card_numbers))
        expected_numbers = list(range(1, int(total) + 1)) if total else []

        if total and card_numbers == expected_numbers:
            shuati.log(f"    ??????????{len(card_numbers)} ?")
            for number in card_numbers:
                # Reacquire after each Vue update so stale element handles are not reused.
                current_cards = await exam_page.query_selector_all("span.custom-tree-answer-normal")
                card = None
                for candidate in current_cards:
                    try:
                        if (await candidate.inner_text()).strip() == str(number):
                            card = candidate
                            break
                    except Exception:
                        continue
                if card is None:
                    unresolved.append(f"????{number}?????")
                    continue

                before = st.get("question") or {}
                before_id = before.get("id")
                try:
                    await card.scroll_into_view_if_needed(timeout=3000)
                    await card.evaluate("(el) => el.parentElement.click()")
                except Exception as e:
                    unresolved.append(f"????{number}??????{type(e).__name__}")
                    continue

                await asyncio.sleep(0.35)
                current = st.get("question")
                if before_id is not None and current and current.get("id") == before_id:
                    try:
                        dom_text = await exam_page.locator(".questionContent").inner_text(timeout=2000)
                        old_text = shuati.normalize(shuati.strip_html(before.get("content") or ""))
                        dom_norm = shuati.normalize(dom_text)
                        if not old_text or old_text[:min(18, len(old_text))] not in dom_norm:
                            await sniffer.wait_question_change(exam_page, before_id, timeout=8)
                    except Exception:
                        await sniffer.wait_question_change(exam_page, before_id, timeout=4)

                q = st.get("question")
                if q is None:
                    unresolved.append(f"????{number}????????")
                    continue
                await process_question(q)
        else:
            # Compatibility fallback for older layouts without a question card.
            shuati.log("    ????????????????????")
            while True:
                q = st.get("question")
                await process_question(q)
                nxt = await exam_page.query_selector(".next-topic.next-t")
                if not nxt or not await nxt.is_visible():
                    break
                prev_id = (q or {}).get("id")
                await nxt.click()
                if prev_id is not None:
                    await sniffer.wait_question_change(exam_page, prev_id, timeout=8)
                await asyncio.sleep(float(cfg.get("answer_delay_seconds", 0.5)))

        used = time.time() - t0
        shuati.log(f"    ??? {len(answered)} ? / {used:.0f}s")
        if dry_run:
            shuati.log("    ????????????????")
            return {"seconds": used, "count": len(answered), "unresolved": len(unresolved)}
        if total and len(answered) < int(total):
            unresolved.append(f"??????????{len(answered)}/{total}")
        if not dry_run and card_numbers:
            # Zhihuishu commits the last radio/checkbox answer when focus leaves
            # that question. The final card has no "next" button, so return to
            # question 1 once to commit the last answer before checking the sheet.
            first_cards = await exam_page.query_selector_all("span.custom-tree-answer-normal")
            first_card = None
            for candidate in first_cards:
                try:
                    if (await candidate.inner_text()).strip() == "1":
                        first_card = candidate
                        break
                except Exception:
                    continue
            if first_card is not None:
                before_last = (st.get("question") or {}).get("id")
                await first_card.evaluate("(el) => el.parentElement.click()")
                await asyncio.sleep(0.6)
                current_after_leave = st.get("question") or {}
                if before_last is not None and current_after_leave.get("id") == before_last:
                    await sniffer.wait_question_change(exam_page, before_last, timeout=5)

            current_cards = await exam_page.query_selector_all("span.custom-tree-answer-normal")
            card_status = []
            for card in current_cards:
                try:
                    label = (await card.inner_text()).strip()
                    cls = await card.get_attribute("class") or ""
                    if label.isdigit():
                        card_status.append({"number": int(label), "class": cls})
                        if "no-answer" in cls:
                            unresolved.append(f"ANSWER_CARD_UNANSWERED:{label}")
                except Exception:
                    continue
            if any("no-answer" in x["class"] for x in card_status):
                try:
                    (study_kb.ROOT / "answer_card_status.json").write_text(
                        json.dumps(card_status, ensure_ascii=False, indent=2), encoding="utf-8")
                    await exam_page.screenshot(path=str(study_kb.ROOT / "answer_card_unanswered.png"))
                except Exception:
                    pass
        if unresolved:
            shuati.log(
                f"    ? ?????????{len(unresolved)} ????????"
                "????????????????????"
            )
            raise RuntimeError("BLOCKED_UNRESOLVED: " + " | ".join(unresolved[:3]))

        # Capture the post-submit point URL. Zhihuishu may redirect
        # to a result route that no longer contains the /point/ identifiers.
        st["expected_question_count"] = int(total) if total else None
        await submit_exam(exam_page, sniffer)
        # submit_exam waits for the platform's post-submit point route.
        st["point_url"] = exam_page.url
        # The result page is fetched explicitly by goto_harvest; waiting for a
        # second /point/ navigation here can hang for 60s after a valid submit.
        await asyncio.sleep(0.4)
        shuati.log("    ????????? ?")
        return {"seconds": used, "count": len(answered), "unresolved": 0}

    async def submit_exam(exam_page, sniffer=None):
        st = sniffer.st(exam_page) if sniffer else {}
        st["submit_done"] = False
        st["submit_status"] = None
        await original_submit(exam_page)
        if sniffer:
            deadline = time.time() + 10
            while time.time() < deadline and st.get("submit_status") is None:
                await asyncio.sleep(0.2)
            status = st.get("submit_status")
            if status is not None and not (200 <= int(status) < 400):
                raise RuntimeError(f"BLOCKED_SUBMIT_FAILED: 平台提交接口返回HTTP {status}")
            if status is None and "/point/" not in exam_page.url:
                raise RuntimeError("BLOCKED_SUBMIT_UNVERIFIED: 未确认平台收到提交请求")
        return True

    def _advance_resume(point_name, point_id=None, mastery=None, result_type="all_correct"):
        if not point_name:
            return False
        path = study_kb.ROOT / "resume.json"
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if str(data.get("course_id")) != str(STATUS.get("course_id")):
                return False
            if str(data.get("class_id")) != str(STATUS.get("class_id")):
                return False
            if result_type == "no_exam":
                no_exam = data.get("skipped_no_exam_points") or []
                if point_name not in no_exam:
                    no_exam.append(point_name)
                data["skipped_no_exam_points"] = no_exam
                no_exam_ids = data.get("skipped_no_exam_point_ids") or []
                if point_id and str(point_id) not in no_exam_ids:
                    no_exam_ids.append(str(point_id))
                data["skipped_no_exam_point_ids"] = no_exam_ids
            else:
                completed = data.get("verified_completed_points") or []
                if point_name not in completed:
                    completed.append(point_name)
                data["verified_completed_points"] = completed
                completed_ids = data.get("verified_completed_point_ids") or []
                if point_id and str(point_id) not in completed_ids:
                    completed_ids.append(str(point_id))
                data["verified_completed_point_ids"] = completed_ids
            data["last_completed_point"] = point_name
            if point_id:
                data["last_completed_point_uid"] = str(point_id)
            if mastery is not None:
                data["last_completed_point_mastery"] = int(mastery)
            data["last_verified_result"] = result_type
            data["last_verified_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            tmp = path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(path)
            label = "平台全题全对" if result_type == "all_correct" else "平台确认无练习卷"
            shuati.log(f"    ✓ 已保存续接记录：{point_name}（{label}）")
            return True
        except Exception as e:
            shuati.log(f"    ⚠️ 续接记录写入失败：{type(e).__name__}")
            return False

    def harvest_result(result, bank):
        if result and "aiExamQuestionInfo" not in result and isinstance(result.get("data"), dict):
            result = result["data"]
        questions = result.get("aiExamQuestionInfo") or []
        if not questions:
            return 0, False, False

        n = 0
        all_correct = True
        all_verdicts = True
        has_dead = False
        for q in questions:
            qtext = shuati.strip_html(q.get("content") or "")
            option_dtos = q.get("optionDtos") or []
            correct = [
                shuati.option_key(o.get("content") or "")
                for o in option_dtos if o.get("isCorrect") == 1
            ]
            correct = [x for x in correct if x]
            user_answers = []
            saw_verdict = False
            for ua in q.get("userAnswerDtos") or []:
                saw_verdict = True
                ans_raw = str(ua.get("answer") or "")
                opts = {
                    str(o.get("id")): shuati.option_key(o.get("content") or "")
                    for o in option_dtos
                }
                mine = [opts.get(a, a) for a in re.split(r"#@#|,", ans_raw) if a]
                user_answers.extend(mine)
                if ua.get("isCorrect") != 1:
                    all_correct = False
                    correct_cmp = correct or [str(q.get("result") or "")]
                    shuati.log(
                        f"    ❌ 平台判错：{qtext[:38]} | 作答：{mine} | 正确：{correct_cmp}"
                    )
                    if option_dtos:
                        correct_ids = {
                            str(o.get("id")) for o in option_dtos if o.get("isCorrect") == 1
                        }
                        submitted_ids = {a for a in re.split(r"#@#|,", ans_raw) if a}
                        if submitted_ids and submitted_ids == correct_ids:
                            has_dead = True
                    elif mine and shuati.normalize(";".join(mine)) == shuati.normalize(";".join(correct_cmp)):
                        has_dead = True

            if not saw_verdict:
                all_verdicts = False

            if correct:
                bank.save(
                    q.get("id"), qtext, correct, source="platform_verified",
                    metadata={
                        "question_type": q.get("questionTypeName", ""),
                        "options": [shuati.option_key(o.get("content") or "") for o in option_dtos],
                        "platform_result": q.get("result", ""),
                        "user_answers": user_answers,
                        "conflict": False,
                    },
                )
                n += 1
            else:
                result_text = str(q.get("result") or "").strip()
                if result_text:
                    bank.save(
                        q.get("id"), qtext, [result_text], source="platform_verified",
                        metadata={"question_type": q.get("questionTypeName", ""), "conflict": False},
                    )
                    n += 1

            study_kb.record_grade({
                "course_id": STATUS.get("course_id"),
                "point": STATUS.get("point"),
                "pass": STATUS.get("pass"),
                "question_id": str(q.get("id") or ""),
                "question": qtext,
                "question_type": q.get("questionTypeName", ""),
                "candidate_or_user_answer": user_answers,
                "platform_correct_answer": correct or [q.get("result", "")],
                "is_correct": all(ua.get("isCorrect") == 1 for ua in (q.get("userAnswerDtos") or []))
                    if saw_verdict else None,
                "source": "platform_result_page",
            })
        return n, all_correct and all_verdicts and bool(questions), has_dead

    async def goto_harvest(exam_page, sniffer, bank):
        STATUS["result_verified"] = False
        result = await original_goto_harvest(exam_page, sniffer, bank)
        st = sniffer.st(exam_page)
        if not st.get("result"):
            raise RuntimeError("BLOCKED_RESULT_UNVERIFIED: 已提交但未读取到平台解析结果")
        payload = st.get("result")
        if payload and "aiExamQuestionInfo" not in payload and isinstance(payload.get("data"), dict):
            payload = payload["data"]
        result_questions = payload.get("aiExamQuestionInfo") or []
        expected = st.get("expected_question_count")
        if expected is not None and len(result_questions) != int(expected):
            raise RuntimeError(
                f"BLOCKED_RESULT_COUNT: 题目数不一致，预期 {expected} 题，平台结果页返回 {len(result_questions)} 题"
            )
        STATUS["result_verified"] = True
        try:
            _, all_correct, has_dead = result
            STATUS["last_round_all_correct"] = bool(all_correct)
            STATUS["last_round_has_dead"] = bool(has_dead)
        except Exception:
            STATUS["last_round_all_correct"] = False
            STATUS["last_round_has_dead"] = False
        return result

    async def guarded_grind_point(*args, **kwargs):
        if STATUS.get("halt_requested"):
            point = args[6] if len(args) > 6 else kwargs.get("point", {})
            return point.get("mastery", 0), 0, False
        try:
            result = await original_grind_point(*args, **kwargs)
            high, passes, stopped = result
            point = args[6] if len(args) > 6 else kwargs.get("point", {})
            if (
                STATUS.get("last_point_completed") is True
                and STATUS.get("result_verified") is True
                and STATUS.get("last_round_all_correct") is True
                and STATUS.get("last_round_has_dead") is False
            ):
                _advance_resume(
                    STATUS.get("point"),
                    STATUS.get("point_id") or point.get("uid"),
                    high,
                    result_type="all_correct",
                )
            elif STATUS.get("last_point_no_exam") is True:
                _advance_resume(
                    STATUS.get("point"),
                    STATUS.get("point_id") or point.get("uid"),
                    high,
                    result_type="no_exam",
                )
            return high, passes, stopped
        except Exception as e:
            if "BLOCKED_" in str(e):
                STATUS["halt_requested"] = True
            raise

    async def guarded_run_sweep(*args, **kwargs):
        STATUS["halt_requested"] = False
        STATUS["result_verified"] = False
        return await original_run_sweep(*args, **kwargs)

    shuati.answer_current = answer_current
    shuati.run_exam = run_exam
    shuati.submit_exam = submit_exam
    shuati.harvest_result = harvest_result
    shuati.goto_exam_preview_and_harvest = goto_harvest
    shuati.grind_point = guarded_grind_point
    shuati.run_sweep = guarded_run_sweep
