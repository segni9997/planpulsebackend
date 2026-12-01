#!/usr/bin/env python
"""Command-line utility for the Hadaf API."""
import os
import sys


def main() -> None:
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
    try:
        from django.core.management import execute_from_command_line
    except ImportError as exc:  # pragma: no cover
        raise ImportError(
            "Django is not installed. Run scripts/bootstrap.ps1 first."
        ) from exc
    execute_from_command_line(sys.argv)


if __name__ == "__main__":
    main()
