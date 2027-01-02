"""A store call that cannot be done. The message is a plain sentence that is safe to show."""


class Refused(Exception):
    def __init__(self, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.message = message
        self.status = status
