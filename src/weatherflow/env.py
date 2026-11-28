"""Load secrets from the environment (.env). Never from code or config files."""
import os

from dotenv import load_dotenv


class MissingSecretError(RuntimeError):
    """A required environment variable is not set."""


def require_env(name: str) -> str:
    """Return the value of an environment variable or raise MissingSecretError.

    The error message names the variable but never prints any value.
    """
    load_dotenv()
    value = os.environ.get(name, "").strip()
    if not value or value == "your_key_here":
        raise MissingSecretError(
            f"{name} is not set. Copy .env.example to .env and add your key."
        )
    return value