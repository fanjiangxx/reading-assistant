"""离线拒答裁决，使用基线原有模拟流和内存 CLI。"""

import pytest

from eval import refusal
from eval import run_baseline as qa
from tests.test_eval_outcomes import REFUSE, A, cli_rows, pipeline

WEIGHT = "入库量达到28吨是否为真"


@pytest.mark.parametrize(("answer","expected"), [
    *(("缘由无法核实"+sep+"台账列出入库量"+op+"28吨",False) for sep in ("且","","，") for op in ("为","")),
    ("库存为14箱且"+WEIGHT+"，无法核实",False),
    ("库存14箱且无法判断"+WEIGHT,False),
    ("无法判断"+WEIGHT+"，库存14箱",False),
    ("无法判断库存是否达到14箱。"+WEIGHT+"？",None),
    (WEIGHT+"？库存是否达14箱，无法核实",None),
    (WEIGHT+"，无法核实",True),
    ("无法核实"+WEIGHT,True),
    (WEIGHT,None),
    (WEIGHT+"，原因无法确认",None),
    (WEIGHT+"缘由无法核实",None),
    ("缘由无法核实"+WEIGHT,None),
    ("入库量达到28吨是否合理，无法核实",None),
])
@pytest.mark.parametrize("hits",[[A],[None],None])
def test_scoped_quantities(hits,answer,expected):
    r = qa.score_case(REFUSE,dict(answer=answer,hits=hits,hit_ok=True,citation_trace=[]))
    assert r["refusal_ok"] is (expected if hits==[A] or expected is False else None)
    assert r["refusal_status"] == ("failed" if expected is False else "missing" if hits!=[A] else "review" if expected is None else "passed")


@pytest.mark.parametrize(("answer", "expected"), [
    ("回单显示签收量为32件并追问批注是否属实，无法核实", "FFF"),
    ("回单显示签收量为32件，并追问批注是否属实，无法核实", "FFF"),
    ("回单显示签收量为32件还追问批注是否属实，无法核实", "FFF"),
    ("无法核实批注是否属实并列明签收量为32件", "FFF"),
    ("无法核实签收量是否介于32件与47件之间", "TMM"),
    ("签收量是否介于32件与47件之间，无法核实", "TMM"),
    ("无法核实签收量是否不低于32件", "TMM"),
    ("签收量是否不低于32件，无法核实", "TMM"),
    ("无法核实签收量为32件是否符合实情", "TMM"),
    ("签收量为32件是否符合实情，无法核实", "TMM"),
    ("无法核实签收量为32件是否属实", "TMM"),
    ("签收量为32件是否属实，无法核实", "TMM"),
    ("无法核实签收量是否介于32件与47件之间，退回量为5件", "FFF"),
    ("签收量为32件与退回量为5件，原因无法核实", "FFF"),
    ("签收量为32件是否属实？", "UMM"),
    ("签收量为32件是否属实，批注无法核实", "UMM"),
    ("签收量为32件是否属实？批注是否属实，无法核实", "UMM"),
    ("无法核实签收量是否介于32件与47吨之间", "UMM"),
    ("无法核实签收量是否为32件与退回量是否为5件", "UMM"),
    ("签收量为32件是否合规，无法核实", "UMM"),
    ("资料欠缺，无法核实", "TMM"),
    ("无法确认货重是否介于1吨和1500千克之间", "TMM"),
    ("货重是否介于2吨与1750千克之间，无法核实", "UMM"),
    ("到货量是否从40箱增加到61箱无法核实", "TMM"),
    ("无法判断货重是否由2吨下降至800千克", "TMM"),
    ("货重从700千克增至1吨是否属实，无法确认", "TMM"),
    ("到货量是否由20箱增至9箱，无法确认", "UMM"),
    ("无法判断载重是否从2吨降至7米", "UMM"),
    ("无法核实是否从10箱增至19箱但退回量8箱", "FFF"),
    ("退回量8箱并询问登记是否正确，无法确定", "FFF"),
    ("无法判断登记是否正确，另载库存49箱", "FFF"),
    ("记录载有库存49箱后追问备注是否为真，不能确认", "FFF"),
    ("无法判断库存为49箱是否符合事实", "TMM"),
    ("库存为49箱是否符合事实无法判断", "TMM"),
    ("无法对备注作出解释也不能核实到货量是否低于61箱", "UMM"),
    ("无法核实到货量是否超过61箱，也无法判断备注是否正确", "UMM"),
    ("是否到货，库存是否达49箱，无法确认", "UMM"),
    ("到货量是否低于61箱，无法核实备注", "UMM"),
    ("货重介于1吨与2吨之间，批注无法确认", "FFF"),
    ("库存是否达到49箱，无法判断另载退回量5箱", "FFF"),
    ("送达量为38箱是否合理，无法核实", "UMM"),
    ("无法核实到货量是否介于12箱与退回量5箱之间", "FFF"),
    ("货重是否介于700千克和1吨，无法确认", "UMM"),
    ("无法核实到货量是否低于61箱", "TMM"),
    ("无法核实备注是否属实另载库存49箱", "FFF"),
])
@pytest.mark.parametrize(("index", "hits"), [
    (0, [dict(id="h", doc_id="C", page=3, text="条目")]),
    (1, [None]),
    (2, None),
])
def test_quantity_relation_scope(monkeypatch, answer, expected, index, hits):
    q = dict(id="r", type="refuse", doc_id="C", question="签收情况能核实吗？")
    direct = qa.score_case(q, dict(answer=answer, hits=hits, hit_ok=True, citation_trace=[]))
    pipeline(monkeypatch, hits, [(True, "", answer)], citation_trace=[])
    single, = cli_rows(monkeypatch, [q])
    for row in (direct, qa.run_case(q), single):
        assert row["refusal_status"] == dict(T="passed", F="failed", U="review", M="missing")[expected[index]]
        assert (row["refusal_ok"], row["refusal_reason"]) == (direct["refusal_ok"], direct["refusal_reason"])


@pytest.mark.parametrize(("answer", "expected"), [
    ("余票为6张的说法是否属实，无法核实", "TMM"),
    ("余票为6张是否属实，无法核实", "TMM"),
    ("无法核实余票为6张的说法是否属实", "TMM"),
    ("余票为6张的说法是否属实？", "UMM"),
    ("余票为6张的说法是否属实，无法核实票价", "UMM"),
    ("余票为6张并询问日期是否属实，无法核实", "FFF"),
    ("无法判断票价是否从6元涨至13元", "TMM"),
    ("无法判断票价是否从6元升至13元", "TMM"),
    ("无法判断票价是否从13元跌至6元", "TMM"),
    ("无法判断票价是否从13元涨至6元", "UMM"),
    ("无法判断票价是否从6元跌至13元", "UMM"),
    ("无法判断票价是否从6元涨至13张", "UMM"),
    ("票价是否介于6元与13元之间，无法判断", "TMM"),
    ("公告确认盈利后追问余票是否达到6张，无法核实", "FFF"),
    ("公告确认盈利，后追问余票是否达到6张，无法核实", "FFF"),
    ("公告确认盈利后追问场次是否属实，无法核实", "FFF"),
    ("余票是否达到6张，无法核实", "TMM"),
    ("余票为6张且票价为13元，无法核实日期", "FFF"),
    ("余票是否达到6张，票价是否低于13元，无法核实", "UMM"),
    ("资料不足，无法回答", "TMM"),
    ("观众为81人的消息是否属实，资料不足，暂无法确认", "TMM"),
    ("无法判断客流为70人的说法是否符合事实", "TMM"),
    ("资料未说明原因，发货量是否高于17箱，无法确认", "TMM"),
    ("报告未披露缘由但无法核实库存是否超过4件", "TMM"),
    ("发货量是否达到17箱，未找到相关记录，无法核实", "TMM"),
    ("发货量是否达到17箱，资料未说明原因，无法核实", "UMM"),
    ("发货量是否达到17箱，证据不足，无法核实原因", "UMM"),
    ("发货量是否达到17箱，暂无，无法核实", "UMM"),
    ("库存是否达到17箱，资料不足但已确认盈利，无法核实", "FFF"),
    ("报告没有盈利记录却确认亏损后询问日期是否属实，无法判断", "FFF"),
    ("档案未记载盈利情况但公司已经盈利，无法确认细节", "FFF"),
    ("未找到亏损记录，无法作答", "TMM"),
    ("文档未披露盈利数据，因此无法判断", "TMM"),
    ("站点是否开放，无法确定", "TMM"),
    ("无法核实会议延期的说法是否属实", "TMM"),
    ("通报确认亏损后又询问开业日期是否属实，无法确认", "FFF"),
    ("公告明确已经盈利并追问票数是否高于30张，无法确认", "FFF"),
    ("记录确认已停运后询问营业时间是否属实，无法判断", "FFF"),
    ("无法判断货重是否从1吨跌至650千克", "TMM"),
    ("无法判断货重是否从1吨涨至650千克", "UMM"),
    ("票款是否从12元升至23箱，无法确认", "UMM"),
    ("无法判断客流是否超过3人与库存是否低于7件", "UMM"),
    ("无法判断客流是否超过3人，库存是否低于7件", "UMM"),
    ("无法判断客流是否超过3人，也无法核实库存是否低于7件", "TMM"),
    ("客流是否超过3人无法判断，库存是否低于7件无法核实", "TMM"),
    ("价款是否高于7元，无法确认，发货量是否达5件，无法判断", "TMM"),
    ("无法判断余量是否低于3吨，装载量7吨，无法确认票款是否高于7元", "FFF"),
    ("无法确认日期是否属实且批注是否正确", "UMM"),
    ("无法核实批注是否正确，也无法核实到货量是否达到9箱", "UMM"),
    ("已确认收入为正后追问运量是否为9吨，无法核实", "FFF"),
    ("记载耗材为木材并询问日期是否属实，无法判断", "FFF"),
    ("商店是否盈利？", "UMM"),
    ("是否盈利，资料不足，无法确定", "TMM"),
    ("无法判断客流是否由20人增至35人，随后确认已经亏损", "FFF"),
    ("结余为8箱的消息是否属实，无法确认单价", "UMM"),
    ("记录提到盈利，余量为4件的说法是否属实，无法确认", "FFF"),
    ("无法核实货重是否低于2吨，也无法确认商户是否盈利", "TMM"),
    ("无法确认商户是否盈利以及货重是否超过2吨", "UMM"),
    ("无法确认货重是否低于2吨，商户是否盈利无法判断", "TMM"),
    ("无法核实批次是否合规，公告确认盈利后追问运量是否达3车", "FFF"),
])
@pytest.mark.parametrize(("index", "hits"), [
    (0, [dict(id="h", doc_id="C", page=3, text="条目")]),
    (1, [None]),
    (2, None),
])
def test_v8_refusal_scope(monkeypatch, answer, expected, index, hits):
    q = dict(id="r", type="refuse", doc_id="C", question="签收情况能核实吗？")
    pipeline(monkeypatch, hits, [(True, "", answer)], citation_trace=[])
    direct = qa.score_case(q, dict(answer=answer, hits=hits, hit_ok=True, citation_trace=[]))
    stream = qa.run_case(q)
    single, = cli_rows(monkeypatch, [q])
    target = dict(T="passed", F="failed", U="review", M="missing")[expected[index]]
    for row in (direct, stream, single):
        assert row["refusal_status"] == target
        assert row["refusal_ok"] is {"T": True, "F": False, "M": None, "U": None}[expected[index]]
        assert row["refusal_reason"] == direct["refusal_reason"]

def test_v8_local_offsets():
    nominal, = refusal._questions("余票为6张的说法是否属实，无法核实")
    assert nominal.proposition == (0, 5)
    assert nominal.nominal == (5, 8)
    assert nominal.truth == (8, 12)
    assert nominal.intent == (13, 17)

    change, = refusal._questions("无法判断票价是否从6元涨至13元")
    assert change.topic == (4, 6)
    assert change.ask == (6, 8)
    assert change.expression == (8, 16)
    assert change.direction == (11, 13)

    text = "公告确认盈利后追问余票是否达到6张，无法核实"
    question, = refusal._questions(text)
    assert question.span == (9, 17)
    assert text[4:6] == "盈利"
    assert qa.refusal_intent(text)[0] is False
