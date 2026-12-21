REFUSAL_SENTENCE = "无法从书中确认这个问题"
OUTPUT_LIMIT_NOTICE = "（已达到输出上限，回答不完整）"


class OutputLimitError(RuntimeError):
    """The provider explicitly reported a length limit."""

    def __init__(self):
        super().__init__(OUTPUT_LIMIT_NOTICE)


FACT_RULE = (
    "逐项核对日期、时刻、数量分别属于哪个对象和事件，照录关键数字。"
    "题面日期只是查询条件。按规则推算时说明依据，不当成当天实录。"
    "资料上的标记日期不能替代事件发生日期。未写明归属时不猜测，也不补充无关旁证。"
    "只回答所问和解释结论必需的事实。逐句核对引文能否证明整句话，尤其是括号、补充说明和否定判断。"
    "总数和个案同时出现，不能据此认定个案计入或排除在外；局部变化或部件故障不能推出整体状态。"
    "关系有明确证据时照实回答；无依据的附带推断直接省略，若用户追问这一关系则说明无法确定。"
)
