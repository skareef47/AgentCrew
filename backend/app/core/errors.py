"""Shared application errors with a consistent API error format."""


class AppError(Exception):
    def __init__(self, status_code: int, code: str, message: str, details=None):
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details


def not_found(message: str = "Resource not found") -> AppError:
    return AppError(404, "not_found", message)


def forbidden(message: str = "You do not have permission to perform this action") -> AppError:
    return AppError(403, "forbidden", message)


def unauthorized(message: str = "Authentication required") -> AppError:
    return AppError(401, "unauthorized", message)


def conflict(message: str) -> AppError:
    return AppError(409, "conflict", message)


def bad_request(message: str) -> AppError:
    return AppError(400, "bad_request", message)


def too_many_requests(message: str = "Too many requests") -> AppError:
    return AppError(429, "too_many_requests", message)
