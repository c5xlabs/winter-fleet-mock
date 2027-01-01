"""The token the hub issues to software acting in it: a step's, or a sentinel's conversation's. Only its digest is
kept."""

from __future__ import annotations

import hashlib
import re
import secrets
import string

AGENT_TOKEN_PREFIX = "wfw_"
#: An access key (``wfk_``) or an agent token, kept in step by hand with the real ``token_redaction.TOKEN_PATTERN``.
_TOKEN = re.compile(r"wf[kw]_[0-9A-Za-z]{49}(?=wf[kw]_|[^0-9A-Za-z]|\Z)")


def mint_agent_token() -> str:
    """A fresh token: the prefix and 49 base62 characters."""
    return AGENT_TOKEN_PREFIX + "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(49))


def token_digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def redact_tokens(text: str) -> str:
    """``text`` with every access key and agent token replaced."""
    return _TOKEN.sub("[redacted]", text)
