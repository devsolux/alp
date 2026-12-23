"""Build agents from configuration without losing settings.

The callers that build an agent by name (managed ticks, ``ALPSystem.ask``,
``alp ask`` and the SDK) hold more settings than any single constructor takes.
These helpers read what a class accepts, so one unsupported keyword never
costs the agent the others.
"""

from __future__ import annotations

import inspect
import logging
from typing import Any

from alp.agents._stubs import AgentContext, AgentResult
from alp.core.types import Message, Role

logger = logging.getLogger(__name__)

_GENERATION_KEYS = ("temperature", "max_tokens", "max_turns")
_SAMPLER_KEYS = (
    "top_p",
    "top_k",
    "min_p",
    "repetition_penalty",
    "frequency_penalty",
    "presence_penalty",
    "stop",
)
_USAGE_KEYS = ("prompt_tokens", "completion_tokens", "total_tokens")


def names_parameter(agent_cls: Any, name: str) -> bool:
    """Whether the constructor itself names the parameter *name*.

    This is the opt-in for ``prompt_builder``: an agent with its own prompt
    machinery must not get one through ``**kwargs``, because the builder's
    prompt would replace the agent's instructions.
    """
    return name in inspect.signature(agent_cls.__init__).parameters


def accepts_parameter(agent_cls: Any, name: str) -> bool:
    """Whether the constructor takes *name*, itself or through ``**kwargs``.

    ``**kwargs`` go to the next constructor in the class hierarchy, so that
    one decides. Only a hierarchy that ends in ``**kwargs`` accepts any name.
    """
    open_ended = False
    for cls in inspect.getmro(agent_cls):
        init = cls.__dict__.get("__init__")
        if init is None or cls is object:
            continue
        parameters = inspect.signature(init).parameters
        if name in parameters:
            return True
        open_ended = any(
            parameter.kind is inspect.Parameter.VAR_KEYWORD
            for parameter in parameters.values()
        )
        if not open_ended:
            break
    return open_ended


def supported_kwargs(agent_cls: Any, kwargs: dict[str, Any]) -> dict[str, Any]:
    """The entries of *kwargs* that the constructor takes."""
    return {
        name: value
        for name, value in kwargs.items()
        if accepts_parameter(agent_cls, name)
    }


def generation_kwargs(agent_cls: Any, config: dict[str, Any]) -> dict[str, Any]:
    """The constructor arguments that a managed agent's *config* sets.

    These are the generation limits and the strategies of the class. A
    strategy value that the class does not know keeps the class default: the
    constructor would refuse it, and the agent could not run at all.
    """
    kwargs = {
        key: config[key] for key in _GENERATION_KEYS if config.get(key) is not None
    }
    for key, choices in getattr(agent_cls, "strategy_choices", {}).items():
        value = config.get(key)
        if not value:
            continue
        if value in choices:
            kwargs[key] = value
        else:
            logger.warning(
                "Ignoring %s = %r, it must be one of: %s",
                key,
                value,
                ", ".join(sorted(choices)),
            )
    return kwargs


def sampler_params(config: dict[str, Any]) -> dict[str, Any]:
    """The sampler settings of a managed agent's *config*, for the engine."""
    return {key: config[key] for key in _SAMPLER_KEYS if config.get(key) is not None}


def place_system_prompt(
    agent_cls: Any,
    prompt: str,
    agent_kwargs: dict[str, Any],
    context: AgentContext,
) -> None:
    """Hand *prompt* to the agent in the way its class supports.

    It is the ``system_prompt`` argument where the class has one. Any other
    agent gets a system message at the start of *context*, which joins the
    agent's own instructions, unless *agent_kwargs* has a ``prompt_builder``:
    the caller made *prompt* the builder's template then.
    """
    if accepts_parameter(agent_cls, "system_prompt"):
        agent_kwargs["system_prompt"] = prompt
    elif "prompt_builder" not in agent_kwargs:
        context.conversation.messages.insert(
            0, Message(role=Role.SYSTEM, content=prompt)
        )


def result_usage(result: AgentResult) -> dict[str, int]:
    """The token counts an agent reported for its run (empty: none reported)."""
    metadata = getattr(result, "metadata", None) or {}
    return {key: metadata[key] for key in _USAGE_KEYS if key in metadata}


__all__ = [
    "accepts_parameter",
    "generation_kwargs",
    "names_parameter",
    "place_system_prompt",
    "result_usage",
    "sampler_params",
    "supported_kwargs",
]
