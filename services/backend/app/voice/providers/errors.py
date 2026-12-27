"""Errors raised by voice providers."""


class ProviderConnectError(Exception):
    """A vendor session could not be opened. The message never contains credentials."""
