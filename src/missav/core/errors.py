"""Shared exceptions. Site adapters may define more specific subclasses."""


class MissavError(Exception):
    """Base exception for application errors."""


class ConfigurationError(MissavError):
    """Raised when application configuration is invalid."""


class SiteError(MissavError):
    """Base exception for site adapter failures."""


class SiteNotFoundError(SiteError):
    """Raised when no adapter is registered for a site identifier."""


class SiteRequestError(SiteError):
    """Raised when a site request fails or returns an unusable response."""
