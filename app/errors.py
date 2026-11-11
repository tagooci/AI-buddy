from uuid import UUID, uuid4

from flask import Flask, Response, current_app, g, jsonify
from sqlalchemy.exc import InterfaceError, OperationalError
from werkzeug.exceptions import HTTPException


class ApiError(Exception):
    def __init__(
        self,
        code: str,
        message: str,
        status_code: int = 400,
        retryable: bool = False,
        user_message_id: UUID | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.retryable = retryable
        self.user_message_id = user_message_id


def error_response(error: ApiError) -> Response:
    response = jsonify(
        error={"code": error.code, "message": error.message, "retryable": error.retryable},
        request_id=g.request_id,
        user_message_id=str(error.user_message_id) if error.user_message_id else None,
    )
    response.status_code = error.status_code
    return response


def init_errors(app: Flask) -> None:
    @app.before_request
    def assign_request_id() -> None:
        g.request_id = str(uuid4())

    app.register_error_handler(ApiError, error_response)

    @app.errorhandler(OperationalError)
    @app.errorhandler(InterfaceError)
    def handle_database_error(error: Exception) -> Response:
        current_app.logger.exception("Database error; request_id=%s", g.request_id)
        return error_response(
            ApiError("DATABASE_UNAVAILABLE", "База данных временно недоступна.", 503, True)
        )

    @app.errorhandler(HTTPException)
    def handle_http_error(error: HTTPException) -> Response:
        codes = {
            400: "INVALID_REQUEST",
            401: "UNAUTHORIZED",
            403: "FORBIDDEN",
            404: "NOT_FOUND",
            405: "METHOD_NOT_ALLOWED",
            413: "MESSAGE_TOO_LARGE",
            415: "UNSUPPORTED_MEDIA_TYPE",
            429: "RATE_LIMITED",
        }
        status = error.code or 500
        body = error_response(
            ApiError(codes.get(status, "INTERNAL_ERROR"), error.name, status, status == 429)
        )
        # Preserve protocol headers, including Allow for a 405 response.
        response = error.get_response()
        response.set_data(body.get_data())
        response.content_type = "application/json"
        return response

    @app.errorhandler(Exception)
    def handle_unexpected_error(error: Exception) -> Response:
        current_app.logger.exception("Unhandled error; request_id=%s", g.request_id)
        return error_response(ApiError("INTERNAL_ERROR", "Внутренняя ошибка сервера.", 500))
