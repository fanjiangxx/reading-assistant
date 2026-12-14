REFUSAL_SENTENCE = "无法从书中确认这个问题"
OUTPUT_LIMIT_NOTICE = "（已达到输出上限，回答不完整）"


class OutputLimitError(RuntimeError):
    """The provider explicitly reported a length limit."""

    def __init__(self):
        super().__init__(OUTPUT_LIMIT_NOTICE)
