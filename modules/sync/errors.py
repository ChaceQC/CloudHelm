"""同步边界错误，只暴露公开错误码与 HTTP 状态码。"""


class SyncBoundaryError(RuntimeError):
    def __init__(self, code: str, status_code: int = 409) -> None:
        super().__init__(code)
        self.code = code
        self.status_code = status_code
