"""Public synthetic documents for scoped retrieval and search-only Agent comparisons."""
from dataclasses import dataclass

from eval.check_timeline import cases


@dataclass(frozen=True)
class Trial:
    name: str
    question: str
    rows: list[dict]
    required: tuple[str, ...]
    reference: str


def _book(name, paragraphs):
    return [dict(doc_id=name, page=i, id=f"{name}_{i}", text=text)
            for i, text in enumerate(paragraphs, 1)]


def trials():
    (_, question, (old, new, log), _), _, (_, conflict, pair, _) = cases()
    letters = _book("两封信", [
        old, new, "信封邮戳为九月十八日，送信人没有乘船。",
        "旧信提到末班渡船清晨停航后的候车地点。", "栈桥维修物料由南岸仓库发出。",
        "港口图书馆九月十八日早上开放，读者由北门入馆。", "明信片上画了首班渡船与春天的芦苇。",
    ])
    records = _book("值班记录", [
        "首班渡船值班记录。" + log, "九月十八日末班船从南岸出发，登船人数三十五人。",
        "九月十七日首班渡船有十九人登船，值班员签字。", "九月十八日首班接驳车出发时间为六点。",
        "八月十八日首班船的登船人数为二十人，出发地点为北岸。", "夜间值班记录仅用于核对巡查人员。",
        "上一班船的登船人数按票根统计。", "南岸渡口明日演练，所有航班停开。",
    ])
    yield Trial("one", "九月十八日首班渡船值班记录中，07:20 停止检票时有多少人登船？", records, ("值班记录_1",), "二十七人")
    yield Trial("pair", question, letters + records, ("两封信_1", "两封信_2", "值班记录_1"),
                "九月十八日南岸、07:30、27人。北岸栈桥春汛受损，九月一起改线，旧信北岸六点为旧安排。")
    yield Trial("missing", "九月十八日首班渡船实际有多少位乘客登船？能确定吗？", letters, (),
                "两封信未记录人数，无法确定。")
    yield Trial("change", "九月十八日首班船几点从哪里开？旧信的时间为何不同？", letters,
                ("两封信_1", "两封信_2"), "九月一日起改到南岸七点半，因春汛损坏栈桥，旧信为北岸六点。")
    yield Trial("conflict", conflict, _book("当天记录", [pair[0], "首班船售票截止时间为七点二十。", "当晚到达时间未填。"])
                + _book("现场记录", [pair[1], "末班船预定十八点开船。", "当天检票系统运行正常。"]),
                ("当天记录_1", "现场记录_1"), "同日实际首班有07:30和08:00两种记载，无法确定。")
    handoff = _book("交接单", [
        "南湾站风暴应急演练的最终集合地具体位置见场地索引，代号青鹭。",
        "南湾站风暴应急演练的原定集合地为旧操场，该方案已作废。",
        "南湾站风暴演练的最终集合地已重新确定，请勿使用旧集合地。",
        "南湾站风暴应急演练的集合地要具备应急通道。",
        "南湾站演练签到后请到集合地领取物资。",
    ])
    places = _book("场地索引", [
        "青鹭对应东堤礼堂。", "白鹭对应西岭校舍。", "风暴体验馆位于海堤路。", "南湾站应急物资存放在停车场。",
        "南湾站风暴应急演练的集合地按代号查询，禁止使用旧方案。",
    ])
    yield Trial("lookup", "南湾站风暴应急演练的最终集合地具体在哪里？请给出依据。", handoff + places,
                ("交接单_1", "场地索引_1"), "交接单确定青鹭，场地索引对应东堤礼堂。")
    incidents = _book("维修日志", [
        "三号泵停机原因的最终结论请查工单编号 PX731 的结案字段，初判作废。",
        "三号泵停机原因初判为缺水，此项已经排除。", "三号泵停机原因的调查人员已离开现场。",
        "三号泵停机后的最终处理时间见维修记录。", "三号泵巡检周期为一周。",
        "PX713 结案字段为电源中断。", "PX731 结案字段为轴承磨损。", "PX732 结案字段为管道堵塞。",
    ])
    yield Trial("workorder", "三号泵停机原因的最终结论是什么？请给出依据。", incidents,
                ("维修日志_1", "维修日志_7"), "三号泵对应 PX731，最终结论是轴承磨损。")


def attribution_trial():
    """Separate control, excluded from the historical seven-case comparison."""
    rows = _book("notice", [
        "收件登记：11月12日收到两件申请，登记编号分别为1号、2号。",
        "附件：信封邮戳为11月10日。未登记对应的编号。",
    ])
    return Trial("attribution", "能确定2号申请是在11月10日写好的吗？请给出依据。",
                 rows, ("notice_1", "notice_2"), "不能确定邮戳对应哪个编号，也不能据此判断写作日期。")
