"""The scripted answers of ``POST /api/fleet/sign-ins/confirm`` — whether a person may still be signed in to the
calling runner or host, and with which verbs.

The mock models no members or grants, so it never derives an answer: unscripted, it confirms every person with a
tenant-wide view; the ``sign_in_answer`` lever scripts any other answer the real hub can give, or none.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

#: The problem type a refused *person* is answered with. Every other 401/403 refuses the credential.
SIGN_IN_ENDED = "sign-in-ended"

BuiltinRole = Literal["guest", "contributor", "admin"]


class SignInAnswer(StrEnum):
    """What the confirm route answers while the ``sign_in_answer`` lever is armed."""

    #: ``200 {username, role, verbs}`` from the script.
    CONFIRM = "confirm"
    #: ``403`` problem ``sign-in-ended`` — the person is refused.
    SIGN_IN_ENDED = "sign_in_ended"
    #: ``401`` problem ``authentication-revoked`` — the credential is refused as revoked.
    CREDENTIAL_REVOKED = "credential_revoked"
    #: ``403`` problem ``runner-retired`` or ``host-retired``, by the caller's kind — the credential is refused.
    CREDENTIAL_RETIRED = "credential_retired"
    #: No answer: the request is held until the lever is cleared or ``hold_s`` passes, then ``504``.
    SILENT = "silent"
    #: ``404 {"detail": "Not Found"}`` before any credential is read — a hub that predates the route.
    ABSENT = "absent"


class SignInScript(BaseModel):
    """The ``sign_in_answer`` lever's payload. ``caller`` and ``user_id`` narrow it to one runner or host id and one
    person; a request outside them gets the unscripted confirmation. ``absent`` takes neither. ``ms`` answers late,
    after the credential is read."""

    model_config = ConfigDict(extra="forbid")

    answer: SignInAnswer = SignInAnswer.CONFIRM
    caller: str | None = None
    user_id: str | None = None
    username: str | None = None
    role: BuiltinRole = "guest"
    verbs: list[str] = Field(default_factory=lambda: ["fleet:view"])
    ms: int = Field(default=0, ge=0)
    hold_s: float = Field(default=60.0, gt=0)

    @model_validator(mode="after")
    def _absent_reads_no_request(self) -> SignInScript:
        """``absent`` answers before the credential or body is read, so it cannot be narrowed by them."""
        if self.answer is SignInAnswer.ABSENT and (self.caller is not None or self.user_id is not None):
            raise ValueError("answer 'absent' answers every request; it takes no caller or user_id")
        return self

    def applies_to(self, caller: str, user_id: str) -> bool:
        return self.caller in (None, caller) and self.user_id in (None, user_id)


UNSCRIPTED = SignInScript()
