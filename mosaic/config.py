"""Settings from the environment."""

import os


def setting(name: str) -> str | None:
    """Return a setting, or None if it isn't set.

    Azure DevOps passes an undefined variable as its own literal text, "$(NAME)".
    """
    value = (os.environ.get(name) or "").strip()
    return None if not value or value.startswith("$(") else value
