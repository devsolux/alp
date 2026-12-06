"""Chat background-work status — renders BgStatus as a one-line string."""

from __future__ import annotations

from alp.cli._bg_state import BgStatus


def render_background_status(status: BgStatus) -> str:
    """Return a one-line status, or an empty string once all background work is done."""
    if status.all_ready():
        return ""

    parts: list[str] = []

    if status.rust_extension == "pending":
        parts.append("Rust extension building")
    elif status.rust_extension == "failed":
        parts.append("⚠ Rust extension failed (run `alp doctor`)")

    for model_id, state in status.models.items():
        if state == "downloading":
            parts.append(f"{model_id} downloading")
        elif state == "failed":
            parts.append(f"⚠ {model_id} failed (run `alp doctor`)")
        # 'ready' models don't show in the status line.

    if not parts:
        return ""
    return "Background: " + " · ".join(parts) + ". Type to start."
