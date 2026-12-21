"""Review explicit clock readings and potential source/event misattribution."""
import re
import unicodedata

from calendar_dates import dates
from cite_check import CITE_RE

_NUMBER = r"[\d零〇一二两三四五六七八九十]{1,3}"
_CLOCK = re.compile(
    r"(?<![\d零〇一二两三四五六七八九十])(?:(?P<period>凌晨|清晨|早上|上午|中午|下午|晚上|傍晚)\s*)?"
    rf"(?P<hour>{_NUMBER})\s*(?::\s*(?P<colon>\d{{2}})(?!\d)|"
    rf"[点时]\s*(?:(?P<quarter>半|一刻|三刻)|(?P<minute>{_NUMBER})\s*分(?!钟)|整|(?=停止|入场|进场|开|发车|出发|到达|截止|开始|结束|[，。；,]|$)))"
)
_MALFORMED = re.compile(rf"(?<![月\d零〇一二三四五六七八九十]){_NUMBER}日{_NUMBER}分(?!钟)")
_TRANSLATE = str.maketrans("零〇一二两三四五六七八九", "001223456789")


def _number(text):
    value = text.translate(_TRANSLATE)
    if value.isdecimal():
        return int(value)
    if re.fullmatch(r"\d?十\d?", value):
        tens, units = value.split("十")
        return int(tens or "1") * 10 + int(units or "0")
    return -1


def times(text):
    plain = unicodedata.normalize("NFKC", CITE_RE.sub("", text)).replace("**", "")
    values = set(_MALFORMED.findall(plain))
    for match in _CLOCK.finditer(plain):
        hour = _number(match["hour"])
        if match["colon"] and re.search(r"(?:比例|配比|比值|比分|比率)(?:为|是|约|约为)?\s*$", plain[:match.start()]):
            continue
        if not match["period"] and re.search(r"(?:强调|以下|这|总结|归纳|分为|提到|有|说|注意|包括)$", plain[:match.start()]):
            if not (match["quarter"] or match["colon"] or match["minute"]):
                continue
        minute = {"半": 30, "一刻": 15, "三刻": 45}.get(match["quarter"])
        if minute is None:
            minute = _number(match["colon"] or match["minute"] or "0")
        if hour == 12 and match["period"] in ("凌晨", "晚上"):
            hour = 0
        if match["period"] in ("下午", "晚上", "傍晚") and 0 < hour < 12:
            hour += 12
        if 0 <= hour < 24 and 0 <= minute < 60:
            values.add(f"{hour:02}:{minute:02}")
        else:
            values.add(match[0].strip())
    return values


_METADATA = re.compile(r"邮戳|收件章|收件日期|签收日期|上传日期|登记日期|发布日期|打印日期")
_EVENT = re.compile(r"写信|写成|写于|写稿|写作|成文|撰写|写好|起草|签署|签订|发生|完成|制作|出具")
_OWNER = re.compile(r"第[一二三四五六七八九十\d]+[封份件张篇本]|[一二三四五六七八九十\d]+号(?:申请|文件|合同)")
_UNCERTAIN = re.compile(r"无法|不能|不(?:是|能|意味着|表明|确定|等于|代表|说明|清楚|一定|足以)|未(?:知|提|说明|表明|写明)|没有|并非|不等同|是否|未必")


_ACTION = re.compile(r"停止检票|检票截止|入场|进场|开始|开演|结束|出发|启程|到达|抵达|起飞|降落|开放|关闭|关门|开门|发车|开船|签收|发货")


def _actions(text):
    for clause in re.split(r"[，,；。;\n]", text):
        values = times(clause)
        events = set(_ACTION.findall(clause))
        if len(events) == len(values) == 1 and not _UNCERTAIN.search(clause):
            yield events.pop(), values.pop()


def attribution_flags(claim, texts):
    """Limited to positive claims that transfer a document marker to another fact."""
    actions = {pair for text in texts for pair in _actions(text)}
    for action, value in _actions(claim):
        if (action, value) not in actions and any(a == action for a, _ in actions) and any(v == value for _, v in actions):
            yield "time_event"
    snippets = [part for t in texts for part in _clauses(t) if not _UNCERTAIN.search(part)]
    markers = [s for s in snippets if _METADATA.search(s)]
    carry = False
    for clause in _clauses(claim):
        uncertain, carry = carry or _UNCERTAIN.search(clause), bool(
            re.search(r"(?:无法|不能)(?:确定|认定|断言|证明|说明)$", clause)
        )
        if uncertain:
            continue
        marker = _METADATA.search(clause)
        if marker:
            evidence = [s for s in markers if marker[0] in s]
            if not evidence and any(_EVENT.search(s) and list(dates(s)) for s in snippets) and list(dates(clause)):
                yield "marker_event"
            for owner in _OWNER.findall(clause):
                if not any(owner in _OWNER.findall(s) for s in evidence):
                    yield "marker_owner"
        # A claim can drop the marker entirely, e.g. a receipt date becomes a signing date.
        days = {md for _, md, _ in dates(clause) if md}
        same_day = any(md in days for s in markers for _, md, _ in dates(s))
        if not (marker or same_day):
            continue
        for event in _EVENT.findall(clause):
            if not any(event in s and (not days or any(md in days for _, md, _ in dates(s))) for s in snippets):
                yield "marker_event"


def _clauses(text):
    plain = unicodedata.normalize("NFKC", text).replace("**", "")
    return re.split(r"[,；;。\n]", re.sub(r"\s+", "", plain))
