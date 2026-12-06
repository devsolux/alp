"""LoRA fine-tuning edits are proposed only, never applied.

The planner can emit LORA_FINETUNE edits so the diagnosis surfaces
"this should be a weight update" pressure to the user; the executor
refuses to apply them.
"""

from __future__ import annotations

from alp.learning.spec_search.execute.base import (
    ApplyContext,
    ApplyResult,
    EditApplier,
    ValidationResult,
)
from alp.learning.spec_search.models import Edit, EditOp


class LoraStubApplier(EditApplier):
    """Refuses LORA_FINETUNE: the edit is a proposal the executor does not apply."""

    op = EditOp.LORA_FINETUNE

    def validate(self, edit: Edit, ctx: ApplyContext) -> ValidationResult:
        return ValidationResult(
            ok=False,
            reason="LORA_FINETUNE edits are proposed only, not applied. "
            "The planner emitted this edit to signal that weight updates "
            "would help; the executor does not apply them.",
        )

    def apply(self, edit: Edit, ctx: ApplyContext) -> ApplyResult:
        raise NotImplementedError("LORA_FINETUNE edits are proposed only, not applied")

    def rollback(self, edit: Edit, ctx: ApplyContext) -> None:
        pass
