class AppError(Exception):
    status_code = 500

class EmailAlreadyRegisteredError(AppError):
    status_code = 409

class InvalidCredentialsError(AppError):
    status_code = 401

class InactiveUserError(AppError):
    status_code = 403

class InvalidRefreshTokenError(AppError):
    status_code = 401

class InvalidAccessTokenError(AppError):
    status_code = 401

class ProfileAlreadyExistsError(AppError):
    status_code = 409

class ProfileNotFoundError(AppError):
    status_code = 404

class TaskNotFoundError(AppError):
    status_code = 404

class AudioNotFoundError(AppError):
    status_code = 404

class InvalidTaskAnswersError(AppError):
    status_code = 400

class InvalidExamParametersError(AppError):
    status_code = 422

class InvalidTrainingError(AppError):
    status_code = 422

class TrainingItemAlreadyAnsweredError(AppError):
    status_code = 409

class TrainingNotFoundError(AppError):
    status_code = 404

class TrainingAlreadyCompletedError(AppError):
    status_code = 409

class TrainingNotCompletedError(AppError):
    status_code = 409

class TrainingCheckPendingError(AppError):
    status_code = 409

class TrainingSelectionConflictError(AppError):
    status_code = 409

class AICheckUnavailableError(AppError):
    status_code = 502

class AuditAlreadyExistError(AppError):
    status_code = 409

class AuditNotFoundError(AppError):
    status_code = 404



class AuditConfigurationError(AppError):
    status_code = 503


class AccessDeniedError(AppError):
    status_code = 403


class AiCheckLimitError(AppError):
    status_code = 409


class DailyPlanNotFoundError(AppError):
    status_code = 404


class DailyPlanConflictError(AppError):
    status_code = 409


class InvalidDailyPlanError(AppError):
    status_code = 422
