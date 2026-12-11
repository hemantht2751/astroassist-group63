from dataclasses import dataclass, field

from flask import jsonify


@dataclass(frozen=True)
class RuleResult:
    ok: bool
    error_code: str | None = None


@dataclass(frozen=True)
class ChatRequest:
    session_id: str
    user_id: str
    intent: str
    message: str
    entities: dict
    issues: dict


@dataclass(frozen=True)
class ChatResult:
    module: str
    status: str
    message: str
    data: dict = field(default_factory=dict)
    error_code: str | None = None

    def response(self, session_id=None, http_status=200, *, orchestration=None):
        payload = {
            "success": self.status != "REJECTED",
            "module": self.module,
            "status": self.status,
            "message": self.message,
            "data": self.data,
            "session_id": session_id,
        }
        if self.error_code:
            payload["error_code"] = self.error_code
        if orchestration:
            payload["orchestration"] = orchestration
        return jsonify(payload), http_status


def success_response(message, data=None, status_code=200):
    return jsonify({"success": True, "message": message, "data": data}), status_code


def error_response(message, status_code=400, details=None):
    return jsonify({"success": False, "message": message, "details": details}), status_code
