"""Test doubles shared by several test modules."""


class FakeSms:
    """Records the SMS instead of sending them."""

    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []

    async def send(self, phone: str, message: str) -> None:
        self.sent.append((phone, message))

    def last_code(self) -> str:
        return self.sent[-1][1].split("code est ")[1][:6]
