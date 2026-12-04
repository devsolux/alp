"""Learning primitive -- router policies, reward functions, learning."""

from __future__ import annotations

from alp.learning._stubs import (
    QueryAnalyzer,
    RewardFunction,
    RouterPolicy,
)
from alp.learning.agents.agent_evolver import AgentConfigEvolver
from alp.learning.learning_orchestrator import LearningOrchestrator
from alp.learning.optimize.llm_optimizer import LLMOptimizer
from alp.learning.optimize.optimizer import OptimizationEngine
from alp.learning.optimize.store import OptimizationStore
from alp.learning.routing.complexity import (
    ComplexityQueryAnalyzer,
    score_complexity,
)
from alp.learning.routing.heuristic_reward import HeuristicRewardFunction
from alp.learning.routing.router import (
    HeuristicRouter,
    build_routing_context,
)
from alp.learning.training.data import TrainingDataMiner
from alp.learning.training.lora import HAS_TORCH, LoRATrainer, LoRATrainingConfig


def ensure_registered() -> None:
    """Ensure all learning policies are registered in RouterPolicyRegistry."""
    from alp.learning.routing.heuristic_policy import (
        ensure_registered as _reg_heuristic,
    )

    _reg_heuristic()

    from alp.learning.routing.learned_router import (
        ensure_registered as _reg_learned,
    )

    _reg_learned()

    # Intelligence training (optional deps)
    try:
        import alp.learning.intelligence  # noqa: F401
    except ImportError:
        pass

    # Orchestrator-specific training (optional deps)
    try:
        import alp.learning.intelligence.orchestrator  # noqa: F401
    except ImportError:
        pass

    # Agent optimizers (optional deps)
    try:
        import alp.learning.agents.dspy_optimizer  # noqa: F401
    except ImportError:
        pass
    try:
        import alp.learning.agents.gepa_optimizer  # noqa: F401
    except ImportError:
        pass
    try:
        import alp.learning.agents.ace_optimizer  # noqa: F401
    except ImportError:
        pass


__all__ = [
    "AgentConfigEvolver",
    "ComplexityQueryAnalyzer",
    "HAS_TORCH",
    "HeuristicRewardFunction",
    "HeuristicRouter",
    "LLMOptimizer",
    "LearningOrchestrator",
    "LoRATrainer",
    "LoRATrainingConfig",
    "OptimizationEngine",
    "OptimizationStore",
    "QueryAnalyzer",
    "RewardFunction",
    "RouterPolicy",
    "TrainingDataMiner",
    "build_routing_context",
    "ensure_registered",
    "score_complexity",
]
