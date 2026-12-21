from eval.check_timeline import cases, screen


def test_timeline_screen_distinguishes_change_from_conflict_and_drift():
    assert [case[0] for case in cases()] == ["change", "rewrite", "conflict"]
    text = "春汛后自九月一日起，改为南岸七点半。当天二十七人。"
    assert screen("change", text)
    assert not screen("change", text + "这两处说法不一致，建议核对原文。")
    assert not screen("conflict", text)
    assert screen("conflict", "同一天记录07:30、08:00冲突。")
    assert screen("rewrite", "春汛。九月朔，南岸晨七時半。")
    assert not screen("rewrite", "春汛。九月朔，南岸辰时七刻。")
