"""Domain errors with stable machine-readable codes."""

from __future__ import annotations

from typing import Any


class SteelheadError(Exception):
    code = "INTERNAL_ERROR"

    def __init__(self, message: str, *, code: str | None = None, details: dict[str, Any] | None = None):
        super().__init__(message)
        if code is not None:
            self.code = code
        self.details = details or {}

    def as_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"code": self.code, "message": str(self)}
        if self.details:
            data["details"] = self.details
        return data


class ValidationFailure(SteelheadError):
    code = "VALIDATION_ERROR"


class InvalidScopeForCategory(SteelheadError):
    code = "INVALID_SCOPE_FOR_CATEGORY"


class DuplicateKey(SteelheadError):
    code = "DUPLICATE_KEY"


class StaleWrite(SteelheadError):
    code = "STALE_WRITE"


class InvalidState(SteelheadError):
    code = "INVALID_STATE"


class InvalidTarget(SteelheadError):
    code = "INVALID_TARGET"


class NotFound(SteelheadError):
    code = "NOT_FOUND"


class DatabaseIntegrity(SteelheadError):
    code = "DATABASE_INTEGRITY"


class ScopeForbidden(SteelheadError):
    code = "SCOPE_FORBIDDEN"


class ProfileMismatch(SteelheadError):
    code = "PROFILE_MISMATCH"


class ModeUnavailable(SteelheadError):
    code = "MODE_UNAVAILABLE"


class RedactionRejected(SteelheadError):
    code = "REDACTION_REJECTED"


class TaskInvalid(SteelheadError):
    code = "TASK_INVALID"


class PolicyProtected(SteelheadError):
    code = "POLICY_PROTECTED"


class RemoteBackupConfig(SteelheadError):
    code = "REMOTE_BACKUP_CONFIG"


class RemoteBackupFailed(SteelheadError):
    code = "REMOTE_BACKUP_FAILED"
