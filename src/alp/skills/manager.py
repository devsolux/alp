"""SkillManager: the skills one run may use, as tools, catalog and few-shot examples."""

from __future__ import annotations

import html
import logging
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from alp.core.events import EventBus
from alp.core.paths import get_config_dir
from alp.skills.dependency import DependencyCycleError, validate_dependencies
from alp.skills.executor import SkillExecutor, SkillResult
from alp.skills.tool_adapter import SkillTool
from alp.skills.types import SkillManifest
from alp.tools._stubs import BaseTool, ToolExecutor

logger = logging.getLogger(__name__)


class SkillManager:
    """Hold a fixed set of skills and run them.

    :func:`alp.skills.packages.skill_manager_for` builds one from installed
    packages; the manager never reads skill directories itself.

    Parameters
    ----------
    bus:
        Event bus for publishing lifecycle events.
    skills:
        The manifests to hold. The first manifest with a name wins, and skills
        in a dependency cycle are dropped. Optimization overlays from
        *overlay_dir* are applied to these manifests in place.
    overlay_dir:
        Where optimization overlays live; ``<config dir>/learning/skills``
        when not given.
    """

    def __init__(
        self,
        bus: EventBus,
        skills: Iterable[SkillManifest] = (),
        *,
        overlay_dir: Path | None = None,
    ) -> None:
        self._bus = bus
        self._tool_executor: ToolExecutor | None = None
        if overlay_dir is None:
            overlay_dir = get_config_dir() / "learning" / "skills"
        self._overlay_dir = Path(overlay_dir).expanduser()
        self._skills: dict[str, SkillManifest] = {}
        for manifest in skills:
            self._skills.setdefault(manifest.name, manifest)
        self._drop_dependency_cycles()
        self._load_overlays()

    def _drop_dependency_cycles(self) -> None:
        """Drop the skills in a dependency cycle; keep every other skill (#781).

        Each pass removes the skills the error names and checks again, since
        removing them can free skills that only depended on the cycle.
        """
        while self._skills:
            try:
                validate_dependencies(self._skills)
                return
            except DependencyCycleError as exc:
                if not exc.skills:
                    return
                for name in sorted(exc.skills):
                    logger.warning(
                        "Skill '%s' skipped: part of a dependency cycle", name
                    )
                    self._skills.pop(name, None)
            except Exception:
                logger.warning("Skill dependencies are too deep", exc_info=True)
                return

    def _load_overlays(self) -> None:
        """Apply optimization overlays to the skills.

        For each skill, look for ``<overlay_dir>/<skill-name>/optimized.toml``.
        If present, override the manifest description and stash few-shot
        examples under ``manifest.metadata.alp.few_shot``.

        Bad overlays are ignored with a warning; they never stop a skill
        from loading.
        """
        from alp.skills.overlay import SkillOverlayLoader

        loader = SkillOverlayLoader(self._overlay_dir)
        for name, manifest in self._skills.items():
            overlay = loader.load(name)
            if overlay is None:
                continue
            if overlay.description:
                manifest.description = overlay.description
            if overlay.few_shot:
                new_metadata = dict(manifest.metadata) if manifest.metadata else {}
                alp_meta = dict(new_metadata.get("alp", {}) or {})
                alp_meta["few_shot"] = list(overlay.few_shot)
                new_metadata["alp"] = alp_meta
                manifest.metadata = new_metadata

    # ------------------------------------------------------------------
    # Resolve / introspect
    # ------------------------------------------------------------------

    def resolve(self, name: str) -> SkillManifest:
        """Return the manifest for a skill by name.

        Raises
        ------
        KeyError
            If *name* is not registered.
        """
        if name not in self._skills:
            raise KeyError(f"Skill '{name}' not found")
        return self._skills[name]

    def skill_names(self) -> list[str]:
        """Return the names of all registered skills."""
        return list(self._skills.keys())

    # ------------------------------------------------------------------
    # Tool wrapping
    # ------------------------------------------------------------------

    def get_skill_tools(
        self, *, tool_executor: ToolExecutor | None = None
    ) -> list[BaseTool]:
        """Wrap each registered skill as a :class:`SkillTool` (a :class:`BaseTool`).

        Parameters
        ----------
        tool_executor:
            Tool executor to use when running skill pipelines.  Falls back to
            the one set via :meth:`set_tool_executor` if not provided here.

        Returns
        -------
        list[BaseTool]
            One :class:`SkillTool` per registered skill.
        """
        executor = tool_executor or self._tool_executor
        tools: list[BaseTool] = []

        for manifest in self._skills.values():
            if manifest.disable_model_invocation:
                continue
            real_executor = executor or _NullToolExecutor()
            skill_exec = SkillExecutor(real_executor, bus=self._bus)

            # Wire sub-skill resolver so nested skill_name steps can delegate back
            skill_exec.set_skill_resolver(self._make_resolver())

            skill_tool = SkillTool(manifest, skill_exec, skill_manager=self)
            tools.append(skill_tool)

        return tools

    def _make_resolver(self):
        """Return a resolver callback that delegates sub-skill execution."""

        def _resolver(name: str, context: dict[str, Any]) -> SkillResult:
            manifest = self.resolve(name)
            skill_exec = SkillExecutor(
                self._tool_executor or _NullToolExecutor(),
                bus=self._bus,
            )
            skill_exec.set_skill_resolver(_resolver)
            return skill_exec.run(manifest, initial_context=context)

        return _resolver

    # ------------------------------------------------------------------
    # Catalog
    # ------------------------------------------------------------------

    def get_catalog_xml(self) -> str:
        """Generate an ``<available_skills>`` XML catalog.

        Skills with ``disable_model_invocation=True`` are excluded so that
        internal or automation-only skills are not surfaced to the model.
        """
        lines: list[str] = ["<available_skills>"]

        for manifest in self._skills.values():
            if manifest.disable_model_invocation:
                continue
            escaped_name = html.escape(manifest.name)
            escaped_desc = html.escape(manifest.description or manifest.name)
            lines.append(
                f"  <skill name={escaped_name!r} description={escaped_desc!r} />"
            )

        lines.append("</available_skills>")
        return "\n".join(lines)

    def get_few_shot_examples(self) -> list[str]:
        """Return formatted few-shot example strings ready for system prompt.

        Pulls from ``manifest.metadata.alp.few_shot`` for every
        registered skill.  Returns one formatted string per example.
        """
        examples: list[str] = []
        for name, manifest in self._skills.items():
            if manifest.disable_model_invocation:
                continue
            alp_meta = manifest.metadata.get("alp", {}) if manifest.metadata else {}
            few_shot = alp_meta.get("few_shot", []) or []
            for ex in few_shot:
                if not isinstance(ex, dict):
                    continue
                inp = str(ex.get("input", ""))
                out = str(ex.get("output", ""))
                if inp or out:
                    examples.append(f"### {name}\nInput: {inp}\nOutput: {out}")
        return examples

    # ------------------------------------------------------------------
    # Execution
    # ------------------------------------------------------------------

    def execute(
        self,
        name: str,
        context: dict[str, Any] | None = None,
    ) -> SkillResult:
        """Resolve and execute a skill by name.

        Parameters
        ----------
        name:
            Skill name to execute.
        context:
            Initial context dict passed to the executor.

        Returns
        -------
        SkillResult
        """
        manifest = self.resolve(name)
        executor = SkillExecutor(
            self._tool_executor or _NullToolExecutor(),
            bus=self._bus,
        )
        executor.set_skill_resolver(self._make_resolver())
        return executor.run(manifest, initial_context=context)

    # ------------------------------------------------------------------
    # Configuration
    # ------------------------------------------------------------------

    def set_tool_executor(self, tool_executor: ToolExecutor) -> None:
        """Attach a :class:`ToolExecutor` for running tool steps in skill pipelines."""
        self._tool_executor = tool_executor


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


class _NullToolExecutor(ToolExecutor):
    """A no-op ToolExecutor used when no real executor is available.

    Allows SkillTool/SkillExecutor construction to succeed even before a
    real tool executor is wired in; any actual tool call will produce an
    error ToolResult rather than raising.
    """

    def __init__(self) -> None:
        super().__init__(tools=[], bus=None)


__all__ = ["SkillManager"]
