from review_gui import select_remaining_points


def test_mastery_is_not_a_completion_condition():
    points = [
        {"name": "mastery-is-100-but-unverified", "mastery": 100},
        {"name": "all-correct-at-98", "mastery": 98},
        {"name": "no-exam-node", "mastery": 0},
    ]
    resume = {
        "last_completed_point": None,
        "verified_completed_points": ["all-correct-at-98"],
        "skipped_no_exam_points": ["no-exam-node"],
    }
    remaining, skipped = select_remaining_points(points, resume)
    assert [p["name"] for p in remaining] == ["mastery-is-100-but-unverified"]
    assert skipped == 2


def test_unverified_97_percent_node_is_still_pending():
    points = [{"name": "quiz", "mastery": 97}]
    remaining, skipped = select_remaining_points(points, {
        "last_completed_point": None,
        "verified_completed_points": [],
        "skipped_no_exam_points": [],
    })
    assert [p["name"] for p in remaining] == ["quiz"]
    assert skipped == 0


def test_later_success_does_not_hide_an_earlier_unfinished_point():
    points = [
        {"uid": "p1", "name": "earlier-failed", "mastery": 98},
        {"uid": "p2", "name": "later-success", "mastery": 97},
        {"uid": "p3", "name": "still-pending", "mastery": 100},
    ]
    resume = {
        "last_completed_point": "later-success",
        "verified_completed_points": ["later-success"],
        "verified_completed_point_ids": ["p2"],
        "skipped_no_exam_points": [],
        "skipped_no_exam_point_ids": [],
    }
    remaining, skipped = select_remaining_points(points, resume)
    assert [p["uid"] for p in remaining] == ["p1", "p3"]
    assert skipped == 1


if __name__ == "__main__":
    test_mastery_is_not_a_completion_condition()
    test_unverified_97_percent_node_is_still_pending()
    test_later_success_does_not_hide_an_earlier_unfinished_point()
    print("COMPLETION_RULES_OK")
