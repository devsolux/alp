"""Startup banner — ALP wordmark + tagline."""

from __future__ import annotations

# "ALP" rendered in the figlet "standard" font. Stored as plain text
# (no inline Rich markup) so the backslashes in the glyphs don't collide with
# Rich's [tag] markup or Python raw-string escaping — colour is applied at
# print time via a style argument.
_WORDMARK = (
    "    _    _     ____  ",
    "   / \\  | |   |  _ \\ ",
    "  / _ \\ | |   | |_) |",
    " / ___ \\| |___|  __/ ",
    "/_/   \\_\\_____|_|    ",
)

_TAGLINE = "Local-first AI agents"


def print_banner(quiet: bool = False) -> None:
    """Print the ALP startup banner. No-op when quiet."""
    if quiet:
        return
    try:
        from rich.console import Console

        console = Console()
        for line in _WORDMARK:
            console.print(line, style="bold bright_blue", highlight=False, markup=False)
        console.print(_TAGLINE, style="cyan", highlight=False, markup=False)
        console.print()
    except ImportError:
        for line in _WORDMARK:
            print(line)
        print(_TAGLINE)
        print()
