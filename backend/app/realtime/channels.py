"""Which channels exist and who may subscribe to them."""

import re

# The 8 games of the platform (§1); codes used in channels, configs and URLs.
GAME_CODES = frozenset(
    {"tsabo_sivy", "poker", "rami", "echecs", "ludo", "domino", "course_gravite", "loto"}
)

GLOBAL_CHAT = "chat:global"
_GAME_CHAT = re.compile(r"^chat:game:([a-z_]+)$")


def game_chat(game_code: str) -> str:
    return f"chat:game:{game_code}"


def is_chat_channel(channel: str) -> bool:
    if channel == GLOBAL_CHAT:
        return True
    match = _GAME_CHAT.fullmatch(channel)
    return bool(match and match.group(1) in GAME_CODES)


def can_subscribe(channel: str) -> bool:
    """Channels a client may join by itself. ``user:<id>`` is joined automatically,
    match channels arrive with the game engine (step 4)."""
    return is_chat_channel(channel)
