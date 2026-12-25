class NoteFlowError(Exception):
    def __init__(self, code: str, stage: str, message: str, detail: str = ""):
        super().__init__(message)
        self.code = code
        self.stage = stage
        self.detail = detail
