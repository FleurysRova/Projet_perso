"""Content rules for chat messages (cahier des charges §10, "Chats").

- at most 300 characters, after trimming; empty messages refused;
- links refused, except to allowed domains;
- phone numbers masked, so players cannot take a deal off the platform;
- forbidden words replaced by asterisks.

Everything here is pure (no I/O) so it can be tested exhaustively.
"""

import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass

MAX_LENGTH = 300
PHONE_MASK = "[numéro masqué]"

# Control and invisible characters (zero-width, bidi overrides...) are removed:
# they hide words from the filters and can scramble the display of other messages.
_INVISIBLE = re.compile(
    r"[\u0000-\u0008\u000b-\u001f\u007f-\u009f\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff]"
)
_SPACES = re.compile(r"[ \t]+")
_NEWLINES = re.compile(r"\n{3,}")

# A link: a scheme, "www.", or a host ending with a common top-level domain.
_TLDS = (
    "com|net|org|mg|fr|io|me|co|info|biz|xyz|link|site|online|app|ly|gl|gg|tv|"
    "us|uk|ru|cn|be|ch|ca|de|top|click|shop|store|live|cc|to|tk|ml|ga|cf"
)
_LINK = re.compile(
    rf"(?:[a-z][a-z0-9+.-]*://\S+)"  # http://..., https://..., tg://...
    rf"|(?:www\.\S+)"
    rf"|(?:\b(?:[a-z0-9-]+\.)+(?:{_TLDS})\b(?:/\S*)?)",
    re.IGNORECASE,
)
_HOST = re.compile(r"^(?:[a-z][a-z0-9+.-]*://)?(?:[^@/\s]*@)?([^/:?#\s]+)", re.IGNORECASE)

# A phone number: 8 digits or more, possibly separated by spaces, dots, dashes or
# parentheses, with an optional leading "+". Catches 034 12 345 67, +261341234567, ...
_PHONE = re.compile(r"\+?\d(?:[\s.\-()]{0,2}\d){7,}")

_WORD = re.compile(r"\w+", re.UNICODE)
_LEET = str.maketrans(
    {"0": "o", "1": "i", "3": "e", "4": "a", "5": "s", "7": "t", "@": "a", "$": "s"}
)
_REPEATS = re.compile(r"(.)\1+")

# Starter list; the moderators extend it with CHAT_BANNED_WORDS (French and Malagasy).
# Stored in normalised form (see normalize_word, defined below).
_STARTER_WORDS = ("connard", "connasse", "salope", "encule", "pute", "batard", "nique")


class ChatRejectedError(ValueError):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class ContentPolicy:
    allowed_domains: frozenset[str] = frozenset()
    banned_words: frozenset[str] = frozenset()

    @classmethod
    def build(
        cls, allowed_domains: Iterable[str], extra_banned_words: Iterable[str]
    ) -> "ContentPolicy":
        domains = frozenset(d.strip().lower().lstrip(".") for d in allowed_domains if d.strip())
        words = frozenset(normalize_word(w) for w in extra_banned_words if w.strip())
        return cls(allowed_domains=domains, banned_words=DEFAULT_BANNED_WORDS | words)


def normalize_word(word: str) -> str:
    """Folded form used to compare words: lower case, no accents, leetspeak undone,
    repeated letters collapsed. "C0nnaaard" and "connard" give the same result."""
    decomposed = unicodedata.normalize("NFKD", word.casefold())
    plain = "".join(c for c in decomposed if not unicodedata.combining(c))
    return _REPEATS.sub(r"\1", plain.translate(_LEET))


DEFAULT_BANNED_WORDS = frozenset(normalize_word(w) for w in _STARTER_WORDS)


def _is_allowed(link: str, allowed: frozenset[str]) -> bool:
    match = _HOST.match(link)
    if not match:
        return False
    host = match.group(1).lower().rstrip(".")
    host = host.removeprefix("www.")
    return any(host == d or host.endswith("." + d) for d in allowed)


def clean(content: str, policy: ContentPolicy) -> str:
    """Return the message as it will be shown, or raise ChatRejectedError."""
    text = unicodedata.normalize("NFC", content)
    text = _INVISIBLE.sub("", text.replace("\r\n", "\n").replace("\r", "\n"))
    text = _NEWLINES.sub("\n\n", _SPACES.sub(" ", text)).strip()
    if not text:
        raise ChatRejectedError("empty_message")
    if len(text) > MAX_LENGTH:
        raise ChatRejectedError("message_too_long")

    for match in _LINK.finditer(text):
        if not _is_allowed(match.group(0), policy.allowed_domains):
            raise ChatRejectedError("link_not_allowed")

    text = _PHONE.sub(PHONE_MASK, text)

    def censor(match: re.Match[str]) -> str:
        word = match.group(0)
        return "*" * len(word) if normalize_word(word) in policy.banned_words else word

    return _WORD.sub(censor, text)
