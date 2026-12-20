"""Application-level exceptions raised by services."""


class AppError(Exception):
    """Base class for errors that map to client-facing responses."""


class UnsupportedFileTypeError(AppError):
    """Raised when a file extension is not supported."""


class FileTooLargeError(AppError):
    """Raised when a file exceeds the maximum allowed size."""


class InvalidFileContentError(AppError):
    """Raised when file contents fail format validation."""


class InvalidRequestError(AppError):
    """Raised when request input is otherwise invalid."""


class UserAlreadyExistsError(AppError):
    """Raised when registering an email that is already in use."""


class InvalidCredentialsError(AppError):
    """Raised when an email/password login attempt fails."""


class InvalidAccessTokenError(AppError):
    """Raised when a bearer token is missing, invalid, or expired."""


class UserNotFoundError(AppError):
    """Raised when a requested user does not exist."""


class StorageConfigurationError(AppError):
    """Raised when cloud storage settings are missing or invalid."""


class StorageUploadError(AppError):
    """Raised when uploading a file to cloud storage fails."""


class InvalidIndexNameError(AppError):
    """Raised when an index name is missing or does not match the rules."""


class InvalidEmbeddingConfigurationError(AppError):
    """Raised when an embedding model/dimension pair is invalid."""


class IndexAlreadyExistsError(AppError):
    """Raised when a user already has an index with the requested name."""


class IndexNotFoundError(AppError):
    """Raised when a user has no index with the requested name."""
