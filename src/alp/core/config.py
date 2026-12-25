"""Configuration loading, hardware detection, and engine recommendation.

User configuration lives at ``~/.alp/config.toml``.  ``load_config()``
detects hardware, fills sensible defaults, then overlays any user overrides
found in the TOML file.
"""

from __future__ import annotations

import functools
import logging
import os
import platform
import shutil
import subprocess
from dataclasses import dataclass, field, is_dataclass
from pathlib import Path
from types import NoneType, UnionType
from typing import (
    TYPE_CHECKING,
    Any,
    get_args,
    get_origin,
    get_type_hints,
)

from alp.core.paths import (
    ConfigurationError,
    get_cache_dir,
    get_config_dir,
    get_config_path,
    get_data_dir,
)

if TYPE_CHECKING:
    # Only used by type-checkers (mypy/pyright) for the ``ALPConfig.mining``
    # field annotation. The runtime import is deferred inside
    # ``_parse_mining_section()`` to break the import cycle:
    # ``mining/_stubs.py`` imports ``HardwareInfo`` from this module at its
    # top level.
    from alp.mining._stubs import MiningConfig

import tomllib

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Hardware dataclasses
# ---------------------------------------------------------------------------

# Import-time defaults. They are resolved once at import via the env-aware
# resolver in ``alp.core.paths`` (the install-script model: ``ALP_HOME`` /
# ``XDG_DATA_HOME`` are set before the process starts). They are real module
# attributes — not computed lazily — so tests can ``monkeypatch.setattr`` them
# and so dataclass-instance defaults stay consistent. Code that must react to a
# mid-process env change (or wants the override regardless of import order)
# should call ``get_config_dir()`` / ``get_config_path()`` directly; the
# dataclass field defaults below already do this via ``default_factory``.
DEFAULT_CONFIG_DIR = get_config_dir()
DEFAULT_CONFIG_PATH = get_config_path()


def _ensure_config_dir() -> Path:
    """Ensure the config directory exists with restrictive permissions."""
    from alp.security.file_utils import secure_mkdir

    return secure_mkdir(get_config_dir())


@dataclass(slots=True)
class GpuInfo:
    """Detected GPU metadata."""

    vendor: str = ""
    name: str = ""
    vram_gb: float = 0.0
    compute_capability: str = ""
    count: int = 0


@dataclass(slots=True)
class HardwareInfo:
    """Detected system hardware."""

    platform: str = ""
    cpu_brand: str = ""
    cpu_count: int = 0
    ram_gb: float = 0.0
    gpu: GpuInfo | None = None


# ---------------------------------------------------------------------------
# Hardware detection helpers
# ---------------------------------------------------------------------------


def _run_cmd(cmd: list[str]) -> str:
    """Run a command and return stripped stdout, or empty string on failure."""
    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=10,  # noqa: S603
        )
        return result.stdout.strip()
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return ""


def _detect_nvidia_gpu() -> GpuInfo | None:
    if not shutil.which("nvidia-smi"):
        return None
    raw = _run_cmd(
        [
            "nvidia-smi",
            "--query-gpu=name,memory.total,count,compute_cap",
            "--format=csv,noheader,nounits",
        ]
    )
    if not raw:
        return None
    try:
        first_line = raw.splitlines()[0]
        parts = [p.strip() for p in first_line.split(",")]
        name = parts[0]
        vram_mb = float(parts[1])
        count = int(parts[2])
        compute_capability = parts[3] if len(parts) > 3 else ""
        return GpuInfo(
            vendor="nvidia",
            name=name,
            vram_gb=round(vram_mb / 1024, 1),
            compute_capability=compute_capability,
            count=count,
        )
    except (IndexError, ValueError):
        return None


def _detect_amd_gpu() -> GpuInfo | None:
    if not shutil.which("rocm-smi"):
        return None
    raw = _run_cmd(["rocm-smi", "--showproductname"])
    if not raw:
        return None
    name = raw.splitlines()[0] if raw else "AMD GPU"

    # Parse VRAM from rocm-smi --showmeminfo vram
    vram_gb = 0.0
    try:
        vram_raw = _run_cmd(["rocm-smi", "--showmeminfo", "vram"])
        for line in vram_raw.splitlines():
            if "Total Memory (B):" in line:
                vram_bytes = int(line.split(":")[-1].strip())
                vram_gb = round(vram_bytes / (1024**3), 1)
                break
    except (ValueError, IndexError):
        vram_gb = 0.0

    # Parse GPU count from rocm-smi --showallinfo
    count = 1
    try:
        allinfo_raw = _run_cmd(["rocm-smi", "--showallinfo"])
        import re

        gpu_ids = set(re.findall(r"GPU\[(\d+)\]", allinfo_raw))
        if gpu_ids:
            count = len(gpu_ids)
    except (ValueError, IndexError):
        count = 1

    return GpuInfo(vendor="amd", name=name, vram_gb=vram_gb, count=count)


def _detect_apple_gpu() -> GpuInfo | None:
    if platform.system() != "Darwin":
        return None
    raw = _run_cmd(["system_profiler", "SPDisplaysDataType"])
    if "Apple" not in raw:
        return None
    # Rough extraction — "Apple M2 Max" etc.
    ram_gb = _total_ram_gb()
    for line in raw.splitlines():
        line = line.strip()
        if "Chipset Model" in line:
            name = line.split(":")[-1].strip()
            return GpuInfo(vendor="apple", name=name, vram_gb=ram_gb, count=1)
    return GpuInfo(vendor="apple", name="Apple Silicon", vram_gb=ram_gb, count=1)


def _detect_cpu_brand() -> str:
    """Best-effort CPU brand string."""
    if platform.system() == "Darwin":
        brand = _run_cmd(["sysctl", "-n", "machdep.cpu.brand_string"])
        if brand:
            return brand
    cpuinfo = Path("/proc/cpuinfo")
    if cpuinfo.exists():
        try:
            for line in cpuinfo.read_text().splitlines():
                if line.startswith("model name"):
                    return line.split(":", 1)[1].strip()
        except OSError:
            pass
    return platform.processor() or "unknown"


def _total_ram_gb() -> float:
    try:
        if platform.system() == "Darwin":
            raw = _run_cmd(["sysctl", "-n", "hw.memsize"])
            return round(int(raw) / (1024**3), 1) if raw else 0.0
        if platform.system() == "Windows":
            import ctypes

            class _MemoryStatusEx(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("sullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            stat = _MemoryStatusEx()
            stat.dwLength = ctypes.sizeof(_MemoryStatusEx)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
                return round(stat.ullTotalPhys / (1024**3), 1)
            return 0.0
        meminfo = Path("/proc/meminfo")
        if meminfo.exists():
            for line in meminfo.read_text().splitlines():
                if line.startswith("MemTotal"):
                    kb = int(line.split()[1])
                    return round(kb / (1024**2), 1)
    except (OSError, ValueError, AttributeError):
        pass
    return 0.0


def detect_hardware() -> HardwareInfo:
    """Auto-detect hardware capabilities with graceful fallbacks."""
    gpu = _detect_nvidia_gpu() or _detect_amd_gpu() or _detect_apple_gpu()
    return HardwareInfo(
        platform=platform.system().lower(),
        cpu_brand=_detect_cpu_brand(),
        cpu_count=os.cpu_count() or 1,
        ram_gb=_total_ram_gb(),
        gpu=gpu,
    )


# ---------------------------------------------------------------------------
# Engine recommendation
# ---------------------------------------------------------------------------


def recommend_engine(hw: HardwareInfo) -> str:
    """Suggest the best inference engine for the detected hardware."""
    gpu = hw.gpu
    if gpu is None:
        return "llamacpp"
    if gpu.vendor == "apple":
        return "mlx"
    if gpu.vendor == "nvidia":
        # Datacenter cards (A100, H100, L40, etc.) → vllm; consumer → ollama
        datacenter_keywords = ("A100", "H100", "H200", "L40", "A10", "A30")
        if any(kw in gpu.name for kw in datacenter_keywords):
            return "vllm"
        return "ollama"
    if gpu.vendor == "amd":
        # Datacenter cards (MI300, MI325, MI350, MI355) → vllm; consumer → lemonade
        amd_datacenter_keywords = ("MI300", "MI325", "MI350", "MI355")
        if any(kw in gpu.name for kw in amd_datacenter_keywords):
            return "vllm"
        return "lemonade"
    return "llamacpp"


def _available_memory_gb(hw: HardwareInfo) -> float:
    """Return usable memory in GB for model loading."""
    gpu = hw.gpu
    if gpu and gpu.vram_gb > 0:
        return gpu.vram_gb * max(gpu.count, 1) * 0.9
    if hw.ram_gb > 0:
        return (hw.ram_gb - 4) * 0.8
    return 0.0


# Explicit tier table: (max_available_gb, model_id), smallest model first.
# Walked in order — the first tier whose bound is above the usable memory is
# chosen; at or above the last bound, _MODEL_TIER_FALLBACK. Each bound is the
# next model's q4 download plus about 4 GB of headroom, the same ladder the
# desktop app uses (0.8b 4, 2b 6, 4b 8, 9b 12, 27b 24, 35b 32, qwen4 48,
# 122b 96).
_MODEL_TIERS = [
    (6, "qwen3.5:0.8b"),
    (8, "qwen3.5:2b"),
    (12, "qwen3.5:4b"),
    (24, "qwen3.5:9b"),
    (32, "qwen3.8:27b"),
    (48, "qwen3.6:35b"),
    (96, "qwen4:35b-a3b"),
]
_MODEL_TIER_FALLBACK = "qwen3.5:122b"
_LEMONADE_DEFAULT_MODEL = "Qwen3.6-35B-A3B-GGUF"


def recommend_model(hw: HardwareInfo, engine: str) -> str:
    """Suggest a default model for the selected engine and hardware.

    For Lemonade, prefer the validated Qwen3.6 35B A3B GGUF default.
    For other local engines, use the Qwen tier ladder; when the engine can't
    run the tier's model, step down to the largest smaller one it can.
    """
    from alp.intelligence.model_catalog import BUILTIN_MODELS

    available_gb = _available_memory_gb(hw)
    if available_gb <= 0:
        return ""

    if engine == "lemonade":
        return _LEMONADE_DEFAULT_MODEL

    # Build a lookup for quick engine-compatibility checks
    catalog = {spec.model_id: spec for spec in BUILTIN_MODELS}

    # Try explicit tier mapping first
    ladder = [tier_model for _, tier_model in _MODEL_TIERS]
    ladder.append(_MODEL_TIER_FALLBACK)
    tier = len(ladder) - 1
    for index, (max_gb, _) in enumerate(_MODEL_TIERS):
        if available_gb < max_gb:
            tier = index
            break

    # Fallback: the largest model at or below the tier the engine can run
    for model_id in reversed(ladder[: tier + 1]):
        spec = catalog.get(model_id)
        if spec and engine in spec.supported_engines:
            return model_id

    return ""


def estimated_download_gb(parameter_count_b: float) -> float:
    """Estimate download size in GB for Q4_K_M quantized model."""
    return parameter_count_b * 0.5 * 1.1


# ---------------------------------------------------------------------------
# Configuration hierarchy
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class OllamaEngineConfig:
    """Per-engine config for Ollama."""

    host: str = ""


@dataclass(slots=True)
class VLLMEngineConfig:
    """Per-engine config for vLLM."""

    host: str = "http://localhost:8000"


@dataclass(slots=True)
class SGLangEngineConfig:
    """Per-engine config for SGLang."""

    host: str = "http://localhost:30000"


@dataclass(slots=True)
class LlamaCppEngineConfig:
    """Per-engine config for llama.cpp."""

    host: str = "http://localhost:8080"
    binary_path: str = ""


@dataclass(slots=True)
class MLXEngineConfig:
    """Per-engine config for MLX."""

    host: str = "http://localhost:8080"


@dataclass(slots=True)
class LMStudioEngineConfig:
    """Per-engine config for LM Studio."""

    host: str = "http://localhost:1234"


@dataclass(slots=True)
class ExoEngineConfig:
    """Per-engine config for Exo."""

    host: str = "http://localhost:52415"


@dataclass(slots=True)
class NexaEngineConfig:
    """Per-engine config for Nexa."""

    host: str = "http://localhost:18181"
    device: str = ""


@dataclass(slots=True)
class UzuEngineConfig:
    """Per-engine config for Uzu."""

    host: str = "http://localhost:8000"


@dataclass(slots=True)
class AppleFmEngineConfig:
    """Per-engine config for Apple Foundation Models."""

    host: str = "http://localhost:8079"


@dataclass(slots=True)
class GemmaCppEngineConfig:
    """Per-engine config for gemma.cpp."""

    model_path: str = ""
    tokenizer_path: str = ""
    model_type: str = ""
    num_threads: int = 0


@dataclass(slots=True)
class AfmEngineConfig:
    """Per-engine config for in-process Apple Foundation Models.

    No ``host``: this engine runs the SDK in-process rather than talking to a
    server. (The separate ``apple_fm`` engine does have a host — it speaks to
    the FastAPI shim.)
    """

    # Standing instructions applied to every session, on top of any system
    # message in the request.
    instructions: str = ""
    # "general" or "content_tagging".
    use_case: str = "general"
    # "default" or "permissive_content_transformations".
    guardrails: str = "default"
    # "greedy" (reproducible, the default here) or "random" (the SDK default).
    sampling: str = "greedy"


@dataclass(slots=True)
class LemonadeEngineConfig:
    """Per-engine config for Lemonade."""

    host: str = "http://localhost:13305"


@dataclass
class EngineConfig:
    """Inference engine settings with nested per-engine configs."""

    default: str = "ollama"
    ollama: OllamaEngineConfig = field(default_factory=OllamaEngineConfig)
    vllm: VLLMEngineConfig = field(default_factory=VLLMEngineConfig)
    sglang: SGLangEngineConfig = field(default_factory=SGLangEngineConfig)
    llamacpp: LlamaCppEngineConfig = field(default_factory=LlamaCppEngineConfig)
    mlx: MLXEngineConfig = field(default_factory=MLXEngineConfig)
    lmstudio: LMStudioEngineConfig = field(default_factory=LMStudioEngineConfig)
    exo: ExoEngineConfig = field(default_factory=ExoEngineConfig)
    nexa: NexaEngineConfig = field(default_factory=NexaEngineConfig)
    uzu: UzuEngineConfig = field(default_factory=UzuEngineConfig)
    apple_fm: AppleFmEngineConfig = field(default_factory=AppleFmEngineConfig)
    afm: AfmEngineConfig = field(default_factory=AfmEngineConfig)
    gemma_cpp: GemmaCppEngineConfig = field(default_factory=GemmaCppEngineConfig)
    lemonade: LemonadeEngineConfig = field(default_factory=LemonadeEngineConfig)


@dataclass(slots=True)
class IntelligenceConfig:
    """The model — identity, paths, quantization, and generation defaults."""

    default_model: str = ""
    # Optional per-CLI preset (used when ``-m`` omitted or ``-m smart``).
    model_chat: str = ""
    model_short: str = ""
    model_long: str = ""
    model_code: str = ""
    fallback_model: str = ""
    model_path: str = ""  # Local weights (HF repo, GGUF file, etc.)
    checkpoint_path: str = ""  # Checkpoint/adapter path
    quantization: str = "none"  # none, fp8, int8, int4, gguf_q4, gguf_q8
    preferred_engine: str = ""  # Override engine for this model (e.g., "vllm")
    provider: str = ""  # local, openai, anthropic, google
    # Generation defaults (overridable per-call)
    temperature: float = 0.7
    max_tokens: int = 1024
    # Not sent unless set: the model's own defaults fit it better.
    top_p: float | None = None
    top_k: int | None = None
    repetition_penalty: float | None = None
    stop_sequences: str = ""  # Comma-separated stop strings


@dataclass(slots=True)
class DeepResearchConfig:
    """Planner settings for the web Deep Research endpoint."""

    engine: str = ""  # Empty means use the active chat engine.
    model: str = ""  # Empty means use the active chat model.


@dataclass(slots=True)
class RoutingLearningConfig:
    """Routing sub-policy config within Learning."""

    policy: str = "heuristic"  # heuristic | learned
    min_samples: int = 5  # Min traces before trusting learned routing


@dataclass(slots=True)
class SFTConfig:
    """General-purpose SFT training config. Maps to [learning.intelligence.sft]."""

    model_name: str = "Qwen/Qwen3.5-2B"
    max_seq_length: int = 4096
    num_epochs: int = 3
    batch_size: int = 8
    learning_rate: float = 2e-5
    weight_decay: float = 0.01
    warmup_ratio: float = 0.1
    max_grad_norm: float = 1.0
    gradient_checkpointing: bool = True
    use_lora: bool = True
    lora_rank: int = 16
    lora_alpha: int = 32
    lora_dropout: float = 0.05
    target_modules: str = "q_proj,v_proj"  # comma-separated for TOML compat
    use_4bit: bool = False
    checkpoint_dir: str = "checkpoints/sft"
    min_pairs: int = 10
    agent_filter: str = ""


@dataclass(slots=True)
class GRPOConfig:
    """General-purpose GRPO training config. Maps to [learning.intelligence.grpo]."""

    model_name: str = "Qwen/Qwen3.5-2B"
    max_seq_length: int = 4096
    max_response_length: int = 2048
    num_epochs: int = 10
    batch_size: int = 16
    learning_rate: float = 1e-6
    max_grad_norm: float = 1.0
    gradient_checkpointing: bool = True
    num_samples_per_prompt: int = 8
    temperature: float = 1.0
    kl_coef: float = 0.0001
    clip_ratio: float = 0.2
    use_8bit_ref: bool = True
    checkpoint_dir: str = "checkpoints/grpo"
    save_every_n_epochs: int = 1
    keep_last_n: int = 3
    min_prompts: int = 10
    agent_filter: str = ""


@dataclass(slots=True)
class DSPyOptimizerConfig:
    """DSPy agent optimizer config. Maps to [learning.agent.dspy]."""

    optimizer: str = "BootstrapFewShotWithRandomSearch"
    task_lm: str = ""
    teacher_lm: str = ""
    max_bootstrapped_demos: int = 4
    max_labeled_demos: int = 4
    num_candidate_programs: int = 10
    max_rounds: int = 1
    optimize_system_prompt: bool = True
    optimize_few_shot: bool = True
    optimize_tool_descriptions: bool = True
    min_traces: int = 20
    metric_threshold: float = 0.7
    agent_filter: str = ""
    config_dir: str = ""


@dataclass(slots=True)
class GEPAOptimizerConfig:
    """GEPA agent optimizer config. Maps to [learning.agent.gepa]."""

    reflection_lm: str = ""
    max_metric_calls: int = 150
    population_size: int = 10
    optimize_system_prompt: bool = True
    optimize_tools: bool = True
    optimize_max_turns: bool = True
    optimize_temperature: bool = True
    min_traces: int = 20
    assessment_batch_size: int = 10
    agent_filter: str = ""
    config_dir: str = ""


@dataclass(slots=True)
class ACEOptimizerConfig:
    """ACE agent optimizer config. Maps to ``[learning.agent.ace]``.

    ACE (Agentic Context Engineering) evolves a *playbook* — annotated
    natural-language strategies that get prepended to the agent's
    context — using a Generator / Reflector / Curator triad. Unlike
    DSPy (few-shot bootstrapping) or GEPA (Pareto-evolutionary prompt
    mutation), ACE writes a textual playbook that the agent reads at
    inference time.

    See https://github.com/ace-agent/ace for the upstream reference.
    ACE is not on PyPI: docs/learning/ace.md says how to install it.
    """

    # Models for ACE's three roles. Empty string = inherit from the
    # intelligence primitive's default cloud model.
    generator_model: str = ""
    reflector_model: str = ""
    curator_model: str = ""

    # Provider passed to ACE (``sambanova`` | ``together`` | ``openai``
    # | ``commonstack``). We default to ``openai`` since that's what
    # most ALP users have credentials for.
    api_provider: str = "openai"

    # Run parameters. Defaults mirror ACE's offline-mode quickstart.
    num_epochs: int = 1
    max_num_rounds: int = 3
    eval_steps: int = 100
    playbook_token_budget: int = 80_000
    max_tokens: int = 4_096

    # Where ACE writes intermediate playbooks + final_results.json.
    # Empty string defaults to ``~/.alp/learning/ace/<task>/``.
    save_dir: str = ""
    task_name: str = "alp"

    # Standard filter / threshold knobs shared with DSPy / GEPA.
    min_traces: int = 20
    agent_filter: str = ""
    config_dir: str = ""


@dataclass(slots=True)
class IntelligenceLearningConfig:
    """Intelligence sub-policy config within Learning."""

    policy: str = "none"  # none | sft | grpo
    sft: SFTConfig = field(default_factory=SFTConfig)
    grpo: GRPOConfig = field(default_factory=GRPOConfig)


@dataclass(slots=True)
class AgentLearningConfig:
    """Agent sub-policy config within Learning."""

    policy: str = "none"  # none | dspy | gepa | ace
    dspy: DSPyOptimizerConfig = field(default_factory=DSPyOptimizerConfig)
    gepa: GEPAOptimizerConfig = field(default_factory=GEPAOptimizerConfig)
    ace: ACEOptimizerConfig = field(default_factory=ACEOptimizerConfig)


@dataclass(slots=True)
class SkillsLearningConfig:
    """Configuration for the skills learning loop."""

    auto_optimize: bool = False  # opt in via config
    optimizer: str = "dspy"  # "dspy" or "gepa"
    min_traces_per_skill: int = 20
    optimization_interval_seconds: int = 86400
    overlay_dir: str = field(
        default_factory=lambda: str(get_config_dir() / "learning" / "skills")
    )


@dataclass(slots=True)
class MetricsConfig:
    """Reward / optimization metric weights."""

    accuracy_weight: float = 0.6
    latency_weight: float = 0.2
    token_weight: float = 0.1
    efficiency_weight: float = 0.1


@dataclass(slots=True)
class SpecSearchCompositeRewardConfig:
    """Composite reward weights for Intelligence-edit training (paper Eq. 1).

    R(q, y) = alpha * R_acc - beta * E_hat - gamma * L_hat - delta * T_hat

    E, L and T are energy, latency and token count, z-scored within the batch.
    """

    alpha: float = 0.5
    beta: float = 0.1
    gamma: float = 0.1
    delta: float = 0.3


@dataclass(slots=True)
class SpecSearchLearningConfig:
    """LLM-guided spec search config (paper §3.3, Algorithm 1).

    Maps to ``[learning.spec_search]`` and is consumed by
    ``SpecSearchOrchestrator.from_config`` and ``SpecSearchLoop``.
    """

    enabled: bool = False
    teacher_model: str = "claude-opus-4-6"
    teacher_engine: str = "cloud"  # registry key for the cloud engine
    autonomy_mode: str = "tiered"  # auto | tiered | manual

    # Per-session bounds (one diagnose/plan/execute pass)
    min_traces: int = 20
    max_tokens_per_session: int = 1_000_000  # teacher tokens, prompt + completion
    max_tool_calls_per_diagnosis: int = 30

    # Multi-session loop (paper Algorithm 1)
    stagnation_k: int = 5
    max_total_tokens: int = 10_000_000  # teacher tokens across all sessions
    stagnation_eps: float = 0.001  # gate-score delta below this counts as no progress

    # Gate (GateOK predicate)
    max_regression: float = 0.01  # paper default: epsilon = 1%
    min_improvement: float = 0.0
    benchmark_subsample_size: int = 50
    benchmark_version: str = "personal_v1"

    # Composite reward (only used when an Intelligence edit triggers training)
    composite_reward: SpecSearchCompositeRewardConfig = field(
        default_factory=SpecSearchCompositeRewardConfig,
    )


@dataclass
class LearningConfig:
    """Learning system settings with per-primitive sub-policies."""

    enabled: bool = False
    update_interval: int = 100
    auto_update: bool = False
    routing: RoutingLearningConfig = field(default_factory=RoutingLearningConfig)
    intelligence: IntelligenceLearningConfig = field(
        default_factory=IntelligenceLearningConfig,
    )
    agent: AgentLearningConfig = field(default_factory=AgentLearningConfig)
    skills: SkillsLearningConfig = field(default_factory=SkillsLearningConfig)
    spec_search: SpecSearchLearningConfig = field(
        default_factory=SpecSearchLearningConfig,
    )
    metrics: MetricsConfig = field(default_factory=MetricsConfig)

    # Training pipeline
    training_enabled: bool = False
    training_schedule: str = ""
    min_improvement: float = 0.02


@dataclass(slots=True)
class StorageConfig:
    """Storage (memory) backend settings.

    Covers both the retrieval/document store (``default_backend``, ``db_path``,
    chunking, context injection) and the automatic long-term memory service
    (``enabled``, ``backend``, ``extraction_model``, ``max_facts``,
    ``facts_path``), configured under ``[tools.storage]`` in ``config.toml``.
    """

    default_backend: str = "sqlite"
    db_path: str = field(default_factory=lambda: str(get_config_dir() / "memory.db"))
    context_top_k: int = 5
    context_min_score: float = 0.0
    context_max_tokens: int = 2048
    chunk_size: int = 512
    chunk_overlap: int = 64
    # Ollama model that embeds memory and knowledge for semantic search. Every
    # dense retriever uses it, so one change re-points all of them; passages
    # embedded with another model are searched by keyword until re-embedded.
    embedding_model: str = "nomic-embed-text"

    # Automatic memory service — extracts durable facts from conversations in
    # the background and persists them across sessions (see alp.memory).
    enabled: bool = False  # start the memory service with serve/chat
    backend: str = "local"  # fact-store backend ("local" = on-disk JSONL)
    extraction_model: str = ""  # model for fact extraction ("" = active model)
    max_facts: int = 1000  # cap on stored facts (oldest evicted past the cap)
    facts_path: str = field(
        default_factory=lambda: str(get_config_dir() / "memory_facts.jsonl")
    )


@dataclass(slots=True)
class MCPConfig:
    """MCP (Model Context Protocol) settings."""

    enabled: bool = True
    servers: str = ""  # JSON list of MCP server configs (inline or a file path)
    # Who may add servers from the web UI and what they may reach:
    # auto (local on a loopback bind, restricted otherwise), local,
    # restricted (no commands, public HTTPS only) or off.
    management: str = "auto"
    # Restricted mode: hosts managed HTTP servers may connect to
    # ("mcp.example.com", "*.example.com"). Empty = any public HTTPS host.
    allowed_hosts: list[str] = field(default_factory=list)
    # While `alp serve` runs, move pinned npx/uvx server packages to the
    # newest release in the same major line once a day. Asks the npm and
    # PyPI registries (docs/telemetry.md). Off by default.
    auto_update: bool = False
    # A release must be at least this many days old before ALP pins it, so a
    # broken or compromised release can be pulled first. 0 to 365.
    update_min_age_days: int = 3
    # Let the operator's chat search the public directory at mcpservers.org
    # for servers to add (docs/telemetry.md). Off by default.
    directory_search: bool = False


_MAX_EXTERNAL_JSON_BYTES = 4 * 1024 * 1024


def resolve_json_or_file(raw: str, config_dir: Path) -> Any:
    """Resolve a config value that is either inline JSON or a path to a JSON file.

    Parameters
    ----------
    raw:
        Either a JSON string (starts with '[' or '{') or a file path
        to a .json file containing the data.
    config_dir:
        Directory of config.toml, used to resolve relative file paths.

    Returns
    -------
    Parsed JSON value (dict, list, etc.), or ``None`` if *raw* is empty.

    Raises
    ------
    ValueError: If a relative path escapes the config directory.
    FileNotFoundError: If the referenced file does not exist.
    json.JSONDecodeError: If the JSON content is malformed.
    """
    import json

    if not isinstance(raw, str):
        raise TypeError("JSON config value must be a string")

    stripped = raw.strip()
    if not stripped:
        return None

    # Inline JSON
    if stripped.startswith("[") or stripped.startswith("{"):
        return json.loads(stripped)

    # File path reference
    file_path = Path(stripped).expanduser()
    was_relative = not file_path.is_absolute()
    if was_relative:
        file_path = config_dir / file_path

    resolved = file_path.resolve()

    # Security check: relative paths must not escape the config directory
    if was_relative:
        config_resolved = config_dir.expanduser().resolve()
        try:
            resolved.relative_to(config_resolved)
        except ValueError as exc:
            raise ValueError(
                f"Path '{stripped}' resolves to '{resolved}' which is outside "
                f"the config directory '{config_resolved}'"
            ) from exc

    if not resolved.exists():
        raise FileNotFoundError(
            f"MCP config file not found: {resolved} (from '{stripped}')"
        )
    if not resolved.is_file():
        raise ValueError(f"JSON config path is not a regular file: {resolved}")
    if resolved.stat().st_size > _MAX_EXTERNAL_JSON_BYTES:
        raise ValueError(
            f"JSON config file exceeds {_MAX_EXTERNAL_JSON_BYTES} bytes: {resolved}"
        )

    content = resolved.read_text(encoding="utf-8")
    return json.loads(content)


def resolve_mcp_servers(raw: str, config_dir: Path) -> list[dict[str, Any]]:
    """Resolve MCP server configuration from inline JSON or an external file.

    Wraps :func:`resolve_json_or_file` with MCP-specific validation:
    a single server object ``{...}`` is automatically wrapped in a list,
    and the result must be a ``list``.
    """

    result = resolve_json_or_file(raw, config_dir)
    if result is None:
        return []
    if isinstance(result, dict):
        result = [result]
    if not isinstance(result, list):
        raise ValueError(
            "MCP servers config must be a JSON array or object, "
            f"got {type(result).__name__}"
        )

    servers: list[dict[str, Any]] = []
    for index, server in enumerate(result):
        if not isinstance(server, dict):
            raise ValueError(f"MCP server entry {index} must be a JSON object")
        servers.append(server)
    return servers


@dataclass(slots=True)
class BrowserConfig:
    """Browser automation settings (Playwright)."""

    headless: bool = True
    timeout_ms: int = 30000
    viewport_width: int = 1280
    viewport_height: int = 720


@dataclass(slots=True)
class WeatherToolConfig:
    """Native weather tool settings (credentials stay outside config.toml)."""

    provider: str = "openweathermap"
    default_location: str = ""
    units: str = "metric"
    lang: str = "en"


@dataclass(slots=True)
class ToolsConfig:
    """Tools primitive settings — wraps storage and MCP configuration."""

    storage: StorageConfig = field(default_factory=StorageConfig)
    mcp: MCPConfig = field(default_factory=MCPConfig)
    browser: BrowserConfig = field(default_factory=BrowserConfig)
    weather: WeatherToolConfig = field(default_factory=WeatherToolConfig)
    enabled: str = ""  # comma-separated default tools
    # An agent's connector and MCP tools beyond this many are reached through
    # find_tools/call_tool instead of being advertised one by one.
    max_advertised_tools: int = 40


@dataclass
class AgentConfig:
    """Agent harness settings — orchestration, tools, system prompt."""

    default_agent: str = "simple"
    max_turns: int = 10
    tools: str = ""  # comma-separated tool names
    objective: str = ""  # concise purpose for routing/learning/docs
    system_prompt: str = ""  # inline system prompt (takes precedence if set)
    system_prompt_path: str = ""  # path to system prompt file (.txt, .md)
    context_from_memory: bool = True  # inject relevant memory context into prompts
    default_system_prompt: str = (
        "You are ALP, a helpful AI assistant running locally on the "
        "user's own hardware. You are not a cloud service, and you are not "
        "Claude, ChatGPT, Gemini, or any other branded assistant. If asked "
        "who or what you are, identify yourself as ALP. Respond "
        "helpfully, concisely, and accurately."
    )


@dataclass(slots=True)
class ServerConfig:
    """API server settings."""

    host: str = "127.0.0.1"
    port: int = 8000
    agent: str = "orchestrator"
    model: str = ""
    workers: int = 1
    # Offer the operator's chat the tools that manage agents, skills, MCP
    # servers, connector grants and teams. Only on a loopback bind, and only
    # to runs started with an operator session; every change asks first.
    control_tools: bool = False
    cors_origins: list = field(
        default_factory=lambda: [
            "http://localhost:3000",
            "http://localhost:5173",
            "http://localhost:5174",
            "http://127.0.0.1:3000",
            "http://127.0.0.1:5173",
            "http://127.0.0.1:5174",
            # Tauri 2 production webview origins.
            # macOS / Linux / iOS use the custom scheme; Windows /
            # Android use http(s)://tauri.localhost. All three must
            # be allowed so the desktop app's chat-completions stream
            # is not blocked by CORS in production builds.
            "tauri://localhost",
            "http://tauri.localhost",
            "https://tauri.localhost",
        ]
    )


@dataclass(slots=True)
class TelemetryConfig:
    """Local telemetry persistence settings.

    Off by default. When enabled, per-inference metrics (timing, tokens,
    energy) go to a SQLite file on this machine; nothing is sent anywhere.
    """

    enabled: bool = False
    db_path: str = field(default_factory=lambda: str(get_config_dir() / "telemetry.db"))
    gpu_metrics: bool = False
    gpu_poll_interval_ms: int = 50
    energy_vendor: str = ""  # auto-detect or force "nvidia"/"amd"/"apple"/"cpu_rapl"
    # Permit a modelled energy estimate when no hardware counters are
    # readable. Off by default: an estimate written to the telemetry DB is
    # indistinguishable from a measurement at query time except via
    # `energy_method`, and on Apple Silicon the estimate is a function of
    # wall-clock alone, so it cannot tell an idle window from a busy one.
    allow_energy_estimates: bool = False
    warmup_samples: int = 0
    steady_state_window: int = 5
    steady_state_threshold: float = 0.05


@dataclass(slots=True)
class TracesConfig:
    """Trace system settings."""

    enabled: bool = True
    db_path: str = field(default_factory=lambda: str(get_config_dir() / "traces.db"))


@dataclass(slots=True)
class ProactiveConfig:
    """Proactive agent — autonomous action scheduling and approval routing."""

    enabled: bool = False
    schedule: str = "0 5 * * *"  # cron expression (default: 5am daily)
    hours_back: int = 24  # how many hours of unacted items to scan
    timezone: str = "Europe/Berlin"
    # Channel to send approval notifications and receive yes/no replies.
    # Format: "{type}:{id}", e.g. "imessage:+15551234567" or "telegram:123456789"
    notification_channel: str = ""


@dataclass(slots=True)
class TelegramChannelConfig:
    """Per-channel config for Telegram."""

    bot_token: str = ""
    parse_mode: str = "Markdown"
    # Platform sender IDs this channel answers; empty answers nobody and
    # "*" answers anyone (see alp.channels.allowlist).
    allowed_senders: list[str] = field(default_factory=list)


@dataclass(slots=True)
class DiscordChannelConfig:
    """Per-channel config for Discord."""

    bot_token: str = ""
    # Platform sender IDs this channel answers; empty answers nobody and
    # "*" answers anyone (see alp.channels.allowlist).
    allowed_senders: list[str] = field(default_factory=list)


@dataclass(slots=True)
class SlackChannelConfig:
    """Per-channel config for Slack."""

    bot_token: str = ""
    app_token: str = ""
    # Platform sender IDs this channel answers; empty answers nobody and
    # "*" answers anyone (see alp.channels.allowlist).
    allowed_senders: list[str] = field(default_factory=list)


@dataclass(slots=True)
class WebhookChannelConfig:
    """Per-channel config for generic webhooks."""

    url: str = ""
    secret: str = ""
    method: str = "POST"


@dataclass(slots=True)
class EmailChannelConfig:
    """Per-channel config for email (SMTP/IMAP)."""

    smtp_host: str = ""
    smtp_port: int = 587
    imap_host: str = ""
    imap_port: int = 993
    username: str = ""
    password: str = ""
    use_tls: bool = True
    # Platform sender IDs this channel answers; empty answers nobody and
    # "*" answers anyone (see alp.channels.allowlist).
    allowed_senders: list[str] = field(default_factory=list)


@dataclass(slots=True)
class GmailChannelConfig:
    """Per-channel config for the Gmail API channel."""

    # Platform sender IDs this channel answers; empty answers nobody and
    # "*" answers anyone (see alp.channels.allowlist).
    allowed_senders: list[str] = field(default_factory=list)


@dataclass(slots=True)
class WhatsAppChannelConfig:
    """Per-channel config for WhatsApp Cloud API."""

    access_token: str = ""
    phone_number_id: str = ""
    # Platform sender IDs this channel answers; empty answers nobody and
    # "*" answers anyone (see alp.channels.allowlist).
    allowed_senders: list[str] = field(default_factory=list)


@dataclass(slots=True)
class SignalChannelConfig:
    """Per-channel config for Signal (via signal-cli REST API)."""

    api_url: str = ""
    phone_number: str = ""


@dataclass(slots=True)
class GoogleChatChannelConfig:
    """Per-channel config for Google Chat webhooks."""

    webhook_url: str = ""


@dataclass(slots=True)
class IRCChannelConfig:
    """Per-channel config for IRC."""

    server: str = ""
    port: int = 6667
    nick: str = ""
    password: str = ""
    use_tls: bool = False


@dataclass(slots=True)
class WebChatChannelConfig:
    """Per-channel config for in-memory webchat."""

    pass


@dataclass(slots=True)
class TeamsChannelConfig:
    """Per-channel config for Microsoft Teams (Bot Framework)."""

    app_id: str = ""
    app_password: str = ""
    service_url: str = ""


@dataclass(slots=True)
class MatrixChannelConfig:
    """Per-channel config for Matrix."""

    homeserver: str = ""
    access_token: str = ""


@dataclass(slots=True)
class MattermostChannelConfig:
    """Per-channel config for Mattermost."""

    url: str = ""
    token: str = ""


@dataclass(slots=True)
class FeishuChannelConfig:
    """Per-channel config for Feishu (Lark)."""

    app_id: str = ""
    app_secret: str = ""


@dataclass(slots=True)
class BlueBubblesChannelConfig:
    """Per-channel config for BlueBubbles (iMessage bridge)."""

    url: str = ""
    password: str = ""
    # Platform sender IDs this channel answers; empty answers nobody and
    # "*" answers anyone (see alp.channels.allowlist).
    allowed_senders: list[str] = field(default_factory=list)


@dataclass(slots=True)
class WhatsAppBaileysChannelConfig:
    """Per-channel config for WhatsApp via Baileys protocol."""

    auth_dir: str = ""  # Defaults to ~/.alp/whatsapp_auth
    assistant_name: str = "ALP"
    assistant_has_own_number: bool = False
    # Platform sender IDs this channel answers; empty answers nobody and
    # "*" answers anyone (see alp.channels.allowlist).
    allowed_senders: list[str] = field(default_factory=list)


@dataclass(slots=True)
class TwilioChannelConfig:
    """Per-channel config for Twilio SMS (credentials come from TWILIO_* env)."""

    # Platform sender IDs this channel answers; empty answers nobody and
    # "*" answers anyone (see alp.channels.allowlist).
    allowed_senders: list[str] = field(default_factory=list)


@dataclass(slots=True)
class SendBlueChannelConfig:
    """Per-channel config for SendBlue (iMessage/SMS)."""

    api_key_id: str = ""
    api_secret_key: str = ""
    from_number: str = ""
    # Secret SendBlue sends with each webhook (sb-signing-secret header);
    # /webhooks/sendblue refuses every request until it is set.
    webhook_secret: str = ""
    # Platform sender IDs this channel answers; empty answers nobody and
    # "*" answers anyone (see alp.channels.allowlist).
    allowed_senders: list[str] = field(default_factory=list)


@dataclass(slots=True)
class TwitterChannelConfig:
    """Per-channel config for X (Twitter) mentions."""

    # Platform sender IDs this channel answers; empty answers nobody and
    # "*" answers anyone (see alp.channels.allowlist).
    allowed_senders: list[str] = field(default_factory=list)


@dataclass
class ChannelConfig:
    """Channel messaging settings."""

    enabled: bool = False
    default_channel: str = ""
    default_agent: str = "simple"
    telegram: TelegramChannelConfig = field(default_factory=TelegramChannelConfig)
    discord: DiscordChannelConfig = field(default_factory=DiscordChannelConfig)
    slack: SlackChannelConfig = field(default_factory=SlackChannelConfig)
    webhook: WebhookChannelConfig = field(default_factory=WebhookChannelConfig)
    email: EmailChannelConfig = field(default_factory=EmailChannelConfig)
    whatsapp: WhatsAppChannelConfig = field(default_factory=WhatsAppChannelConfig)
    signal: SignalChannelConfig = field(default_factory=SignalChannelConfig)
    google_chat: GoogleChatChannelConfig = field(
        default_factory=GoogleChatChannelConfig,
    )
    irc: IRCChannelConfig = field(default_factory=IRCChannelConfig)
    webchat: WebChatChannelConfig = field(default_factory=WebChatChannelConfig)
    teams: TeamsChannelConfig = field(default_factory=TeamsChannelConfig)
    matrix: MatrixChannelConfig = field(default_factory=MatrixChannelConfig)
    mattermost: MattermostChannelConfig = field(default_factory=MattermostChannelConfig)
    feishu: FeishuChannelConfig = field(default_factory=FeishuChannelConfig)
    bluebubbles: BlueBubblesChannelConfig = field(
        default_factory=BlueBubblesChannelConfig,
    )
    whatsapp_baileys: WhatsAppBaileysChannelConfig = field(
        default_factory=WhatsAppBaileysChannelConfig,
    )
    gmail: GmailChannelConfig = field(default_factory=GmailChannelConfig)
    twilio: TwilioChannelConfig = field(default_factory=TwilioChannelConfig)
    sendblue: SendBlueChannelConfig = field(default_factory=SendBlueChannelConfig)
    twitter: TwitterChannelConfig = field(default_factory=TwitterChannelConfig)


@dataclass(slots=True)
class CapabilitiesConfig:
    """RBAC capability system settings."""

    enabled: bool = False
    policy_path: str = ""
    default_deny: bool = False


@dataclass(slots=True)
class SecurityConfig:
    """Security guardrails settings."""

    enabled: bool = True
    scan_input: bool = True
    scan_output: bool = True
    mode: str = "redact"  # "redact" | "warn" | "block"
    secret_scanner: bool = True
    pii_scanner: bool = True
    audit_log_path: str = field(
        default_factory=lambda: str(get_config_dir() / "audit.db")
    )
    enforce_tool_confirmation: bool = True
    # How long a guarded tool call waits for the operator's decision before
    # it expires (also capped by the run's own deadline).
    approval_timeout_seconds: int = 300
    # Guarded calls that may wait for a decision at the same time; more are
    # refused with "busy" instead of piling up threads.
    max_approval_waiters: int = 8
    # MCP tools whose effect is reading only, as "mcp:<server>/<tool>". MCP
    # tools are treated as writes otherwise, whatever their annotations say.
    trusted_read_tools: list[str] = field(default_factory=list)
    merkle_audit: bool = True
    signing_key_path: str = ""
    ssrf_protection: bool = True
    rate_limit_enabled: bool = True
    rate_limit_rpm: int = 60
    rate_limit_burst: int = 10
    local_engine_bypass: bool = False
    local_tool_bypass: bool = False
    profile: str = ""
    # Directories file_read/file_write may touch; empty means unrestricted.
    allowed_dirs: list[str] = field(default_factory=list)
    vault_key_path: str = field(
        default_factory=lambda: str(get_config_dir() / ".vault_key")
    )
    capabilities: CapabilitiesConfig = field(default_factory=CapabilitiesConfig)


# ---------------------------------------------------------------------------
# Security profile presets
# ---------------------------------------------------------------------------

_SECURITY_PROFILES: dict[str, dict[str, dict[str, Any]]] = {
    "personal": {
        "security": {
            "mode": "redact",
            "rate_limit_enabled": True,
            "local_engine_bypass": False,
            "local_tool_bypass": False,
        },
        "server": {
            "host": "127.0.0.1",
        },
    },
    "shared": {
        "security": {
            "mode": "redact",
            "rate_limit_enabled": True,
            "local_engine_bypass": False,
            "local_tool_bypass": False,
            "capabilities": {"enabled": True, "default_deny": True},
        },
        "server": {
            "host": "127.0.0.1",
        },
    },
    "server": {
        "security": {
            "mode": "block",
            "rate_limit_enabled": True,
            "rate_limit_rpm": 30,
            "rate_limit_burst": 5,
            "local_engine_bypass": False,
            "local_tool_bypass": False,
            "capabilities": {"enabled": True, "default_deny": True},
        },
        "server": {
            "host": "0.0.0.0",
        },
    },
}


def apply_security_profile(
    security_cfg: SecurityConfig,
    server_cfg: ServerConfig | None,
    *,
    overrides: set[str] | None = None,
) -> None:
    """Expand a named security profile into config fields.

    Fields in *overrides* (explicitly set by the user in TOML) are
    not overwritten by the profile. Security fields are named as in
    ``[security]`` (``"mode"``, ``"capabilities.enabled"``); server fields
    carry a ``server.`` prefix (``"server.host"``).
    """
    profile = security_cfg.profile
    if not profile:
        return

    if profile not in _SECURITY_PROFILES:
        raise ValueError(
            f"Unknown security profile '{profile}'. "
            f"Valid profiles: {', '.join(_SECURITY_PROFILES)}"
        )

    _overrides = overrides or set()
    pdef = _SECURITY_PROFILES[profile]

    for key, value in pdef.get("security", {}).items():
        if key == "capabilities" and isinstance(value, dict):
            # Preserve explicitly selected fields while inheriting the
            # profile's remaining defaults. A policy_path alone must not
            # silently disable the profile's capability gate.
            if "capabilities" in _overrides:
                continue
            for cap_key, cap_value in value.items():
                if f"capabilities.{cap_key}" not in _overrides and hasattr(
                    security_cfg.capabilities, cap_key
                ):
                    setattr(security_cfg.capabilities, cap_key, cap_value)
            continue
        if key not in _overrides and hasattr(security_cfg, key):
            setattr(security_cfg, key, value)

    if server_cfg is not None:
        for key, value in pdef.get("server", {}).items():
            if f"server.{key}" not in _overrides and hasattr(server_cfg, key):
                setattr(server_cfg, key, value)


@dataclass(slots=True)
class SandboxConfig:
    """Container sandbox settings."""

    enabled: bool = False
    image: str = "alp-sandbox:latest"
    timeout: int = 300
    workspace: str = ""
    mount_allowlist_path: str = ""
    max_concurrent: int = 5
    runtime: str = "docker"
    wasm_fuel_limit: int = 1_000_000
    wasm_memory_limit_mb: int = 256


@dataclass(slots=True)
class SchedulerConfig:
    """Task scheduler settings."""

    enabled: bool = False
    poll_interval: int = 60
    db_path: str = ""  # Defaults to ~/.alp/scheduler.db


@dataclass(slots=True)
class WorkflowConfig:
    """Workflow engine settings."""

    enabled: bool = False
    max_parallel: int = 4
    default_node_timeout: int = 300


@dataclass(slots=True)
class SessionConfig:
    """Cross-channel session settings."""

    enabled: bool = False
    max_age_hours: float = 24.0
    consolidation_threshold: int = 100
    db_path: str = field(default_factory=lambda: str(get_config_dir() / "sessions.db"))


@dataclass(slots=True)
class A2AConfig:
    """Settings for A2A integrations and configuration diagnostics.

    The built-in ``alp serve`` app does not mount A2A endpoints; ``enabled``
    does not change that app's route surface. Library integrations using
    ``A2AServer`` must configure their transport and authentication explicitly.
    """

    enabled: bool = False
    # Bearer token required for inbound A2A requests. Empty = unauthenticated
    # (only safe on a trusted network). See ``A2AServer(auth_token=...)``.
    auth_token: str = ""


@dataclass(slots=True)
class OperatorsConfig:
    """Operator lifecycle settings."""

    enabled: bool = False
    manifests_dir: str = field(
        default_factory=lambda: str(get_config_dir() / "operators")
    )
    auto_activate: str = ""  # Comma-separated operator IDs


@dataclass(slots=True)
class SpeechConfig:
    """Speech-to-text settings."""

    backend: str = "auto"  # "auto", "faster-whisper", "openai", "deepgram"
    model: str = "base"  # Whisper model: alp.speech.catalog.WHISPER_MODELS
    language: str = ""  # Empty = auto-detect
    device: str = "auto"  # "auto", "cpu", "cuda"
    compute_type: str = "float16"  # "float16", "int8", "float32"
    # Text-to-speech. ``voice_id`` is interpreted by ``tts_backend`` only --
    # voice IDs are not portable between backends, so if voice output falls
    # back to a different backend that backend's own default voice is used.
    # Kokoro IDs: bm_george / bm_lewis (British male), bf_emma / bf_isabella
    # (British female), af_* / am_* (American).
    tts_backend: str = "kokoro"  # "kokoro", "openai_tts", "cartesia", "elevenlabs"
    voice_id: str = "bm_george"
    voice_speed: float = 1.0


@dataclass(slots=True)
class OptimizeConfig:
    """Configuration optimization settings."""

    max_trials: int = 20
    early_stop_patience: int = 5
    optimizer_model: str = "claude-sonnet-4-6"
    optimizer_provider: str = "anthropic"
    benchmark: str = ""
    max_samples: int = 50
    judge_model: str = "gpt-6.1-terra"
    db_path: str = field(default_factory=lambda: str(get_config_dir() / "optimize.db"))


@dataclass(slots=True)
class AgentManagerConfig:
    """Persistent agent manager settings."""

    enabled: bool = True
    db_path: str = field(default_factory=lambda: str(get_config_dir() / "agents.db"))


@dataclass(slots=True)
class TeamsConfig:
    """Instance limits for team runs (a lead agent delegating to members).

    Every run of every team shares these bounds; a team's own settings can
    only lower them.
    """

    enabled: bool = True
    # Agents on one team, the lead included.
    max_members: int = 8
    # Nesting below the root: a lead (depth 0) delegates to members (depth 1),
    # who may lead a linked team of their own (depth 2).
    max_depth: int = 2
    # Delegations admitted per root run, across every level.
    max_delegations: int = 12
    # Member tasks running at once across every level of one root run.
    max_active_delegations: int = 3
    # Root runs at once on this instance.
    max_root_runs: int = 2
    # Deadline of a root run, in seconds; approvals wait within it.
    run_timeout_seconds: int = 600
    # Token budget of a root run, and the share reserved before each
    # delegation (from the root and from the member's remaining budget).
    run_token_budget: int = 40_000
    delegation_token_reservation: int = 4_000
    # Poll interval of the team scheduler, in seconds.
    schedule_poll_seconds: float = 5.0


@dataclass(slots=True)
class MemoryFilesConfig:
    """Persistent memory-file paths and nudge settings."""

    soul_path: str = field(default_factory=lambda: str(get_config_dir() / "SOUL.md"))
    memory_path: str = field(
        default_factory=lambda: str(get_config_dir() / "MEMORY.md")
    )
    user_path: str = field(default_factory=lambda: str(get_config_dir() / "USER.md"))
    nudge_interval: int = 10
    persona_name: str = ""  # named persona dir under <config-dir>/personas/<name>/


@dataclass(slots=True)
class SystemPromptConfig:
    """Limits and strategy for system-prompt assembly."""

    prefix: str = ""
    soul_max_chars: int = 4000
    memory_max_chars: int = 2500
    user_max_chars: int = 1500
    truncation_strategy: str = "head_tail"
    # Tell the model the user's time zone and local time so it converts UTC
    # timestamps from tools. ``timezone`` is an IANA name such as
    # "Africa/Cairo"; empty uses the server machine's zone. The web UI sends
    # the device's zone (or the one picked in Settings) per request instead.
    include_current_time: bool = True
    timezone: str = ""


@dataclass(slots=True)
class CompressionConfig:
    """Configuration for context compression."""

    enabled: bool = True
    threshold: float = 0.50
    strategy: str = "session_consolidation"


@dataclass(slots=True)
class SkillSourceConfig:
    """Configuration for a single skill source (Hermes, OpenClaw, GitHub)."""

    source: str = ""  # "hermes", "openclaw", or "github"
    url: str = ""  # required when source = "github"
    filter: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class SkillsConfig:
    """Skill packages (``alp.skills.packages``) and the ones chat may use."""

    enabled: bool = True
    # Local packages live in <skills_dir>/local/<name>/, imported ones in
    # <skills_dir>/<source>/<name>/.
    skills_dir: str = field(default_factory=lambda: str(get_config_dir() / "skills"))
    # Packages chat may use: comma-separated package IDs such as
    # "builtin:email-draft,local:my-skill", or exactly "*" for every eligible
    # installed package. Empty selects none. Managed agents use their own
    # assignments instead.
    active: str = ""
    sources: list[SkillSourceConfig] = field(default_factory=list)


@dataclass
class DigestSectionConfig:
    """Configuration for a single digest section."""

    sources: list[str] = field(default_factory=list)
    max_items: int = 10
    priority_contacts: list[str] = field(default_factory=list)


@dataclass
class DigestConfig:
    """Configuration for the morning digest feature."""

    enabled: bool = False
    schedule: str = "0 6 * * *"
    timezone: str = "Europe/Berlin"
    persona: str = "alp"
    sections: list[str] = field(
        default_factory=lambda: ["messages", "calendar", "health", "world"]
    )
    optional_sections: list[str] = field(
        default_factory=lambda: ["github", "financial", "music", "fitness"]
    )
    honorific: str = "sir"
    voice_id: str = ""
    voice_speed: float = 1.0
    tts_backend: str = "cartesia"
    messages: DigestSectionConfig = field(
        default_factory=lambda: DigestSectionConfig(
            sources=["gmail", "slack", "google_tasks"]
        )
    )
    calendar: DigestSectionConfig = field(
        default_factory=lambda: DigestSectionConfig(sources=["gcalendar"])
    )
    health: DigestSectionConfig = field(
        default_factory=lambda: DigestSectionConfig(sources=["oura", "apple_health"])
    )
    world: DigestSectionConfig = field(
        default_factory=lambda: DigestSectionConfig(sources=[])
    )


@dataclass
class ALPConfig:
    """Top-level configuration for ALP."""

    installed_at: str = ""
    installer_version: str = ""
    hardware: HardwareInfo = field(default_factory=HardwareInfo)
    engine: EngineConfig = field(default_factory=EngineConfig)
    intelligence: IntelligenceConfig = field(default_factory=IntelligenceConfig)
    deep_research: DeepResearchConfig = field(default_factory=DeepResearchConfig)
    learning: LearningConfig = field(default_factory=LearningConfig)
    tools: ToolsConfig = field(default_factory=ToolsConfig)
    agent: AgentConfig = field(default_factory=AgentConfig)
    server: ServerConfig = field(default_factory=ServerConfig)
    telemetry: TelemetryConfig = field(default_factory=TelemetryConfig)
    traces: TracesConfig = field(default_factory=TracesConfig)
    channel: ChannelConfig = field(default_factory=ChannelConfig)
    security: SecurityConfig = field(default_factory=SecurityConfig)
    sandbox: SandboxConfig = field(default_factory=SandboxConfig)
    scheduler: SchedulerConfig = field(default_factory=SchedulerConfig)
    workflow: WorkflowConfig = field(default_factory=WorkflowConfig)
    sessions: SessionConfig = field(default_factory=SessionConfig)
    a2a: A2AConfig = field(default_factory=A2AConfig)
    operators: OperatorsConfig = field(default_factory=OperatorsConfig)
    speech: SpeechConfig = field(default_factory=SpeechConfig)
    optimize: OptimizeConfig = field(default_factory=OptimizeConfig)
    agent_manager: AgentManagerConfig = field(default_factory=AgentManagerConfig)
    teams: TeamsConfig = field(default_factory=TeamsConfig)
    memory_files: MemoryFilesConfig = field(default_factory=MemoryFilesConfig)
    system_prompt: SystemPromptConfig = field(default_factory=SystemPromptConfig)
    compression: CompressionConfig = field(default_factory=CompressionConfig)
    skills: SkillsConfig = field(default_factory=SkillsConfig)
    digest: DigestConfig = field(default_factory=DigestConfig)
    proactive: ProactiveConfig = field(default_factory=ProactiveConfig)
    mining: MiningConfig | None = None

    @property
    def _config_dir(self) -> Path:
        """Directory containing the loaded config, or the env-aware default."""
        return self.__dict__.get("_config_source_dir", get_config_dir())

    @_config_dir.setter
    def _config_dir(self, value: Path) -> None:
        self.__dict__["_config_source_dir"] = Path(value)

    @property
    def _config_path(self) -> Path:
        """Loaded config file, or the configured default for new instances."""
        source = self.__dict__.get("_config_source_path")
        if source is not None:
            return source
        if custom_path := os.environ.get("ALP_CONFIG"):
            return Path(custom_path).expanduser().resolve()
        return get_config_path()

    @_config_path.setter
    def _config_path(self, value: Path) -> None:
        self.__dict__["_config_source_path"] = Path(value)


# ---------------------------------------------------------------------------
# Config key validation
# ---------------------------------------------------------------------------

# Sections that users may set via ``alp config set``.
# ``hardware`` is auto-detected and not user-settable.
_SETTABLE_SECTIONS = frozenset(ALPConfig.__dataclass_fields__.keys()) - {
    "hardware",
    "mining",
}


def _config_field_types(cls: type) -> dict[str, Any]:
    """Resolve the postponed (string) annotations of a config dataclass.

    ``typing.get_type_hints`` evaluates each annotation in the namespace of the
    module that defines the class, so no annotation string is ``eval``-ed here.
    ``MiningConfig`` is supplied explicitly because this module imports it only
    for type checkers (see the ``TYPE_CHECKING`` block at the top).
    """
    from alp.mining._stubs import MiningConfig

    return get_type_hints(cls, localns={"MiningConfig": MiningConfig})


def validate_config_key(dotted_key: str) -> type:
    """Validate a dotted config key and return the leaf field's Python type.

    Raises :class:`ValueError` when the key does not map to a known field.
    The function walks the ``ALPConfig`` dataclass hierarchy using
    ``dataclasses.fields()``.

    Examples::

        validate_config_key("engine.ollama.host")      # -> str
        validate_config_key("intelligence.temperature") # -> float
    """
    from dataclasses import fields as dc_fields

    def contains_dataclass(annotation: Any) -> bool:
        if is_dataclass(annotation):
            return True
        return any(contains_dataclass(arg) for arg in get_args(annotation))

    parts = dotted_key.split(".")
    if len(parts) < 2:
        raise ValueError(
            f"Config key must have at least two segments (e.g. engine.default), "
            f"got: {dotted_key!r}"
        )

    if parts[0] not in _SETTABLE_SECTIONS:
        raise ValueError(
            f"Unknown config key: {dotted_key!r} "
            f"(valid top-level sections: {sorted(_SETTABLE_SECTIONS)})"
        )

    # Walk the dataclass tree
    current_cls = ALPConfig
    for i, part in enumerate(parts):
        field_map = {f.name: f for f in dc_fields(current_cls)}
        if part not in field_map:
            path_so_far = ".".join(parts[: i + 1])
            raise ValueError(
                f"Unknown config key: {dotted_key!r} "
                f"(no field {part!r} at {path_so_far}; "
                f"valid fields: {sorted(field_map.keys())})"
            )
        fld_type = _config_field_types(current_cls)[part]

        if i == len(parts) - 1:
            if contains_dataclass(fld_type):
                suggestions = ""
                if is_dataclass(fld_type):
                    child_keys = [
                        f"{dotted_key}.{child.name}" for child in dc_fields(fld_type)
                    ]
                    suggestions = f"; set one of: {', '.join(child_keys)}"
                raise ValueError(
                    f"Config key {dotted_key!r} names a section, not a settable value"
                    f"{suggestions}"
                )
            # Leaf — return the primitive/container type, without the ``None``
            # of a setting that can be unset
            if get_origin(fld_type) is UnionType:
                (fld_type,) = (t for t in get_args(fld_type) if t is not NoneType)
            return fld_type
        else:
            # Must be a nested dataclass
            if not hasattr(fld_type, "__dataclass_fields__"):
                path_so_far = ".".join(parts[: i + 1])
                raise ValueError(
                    f"Unknown config key: {dotted_key!r} "
                    f"({path_so_far} is a leaf of type {fld_type.__name__}, "
                    f"not a section)"
                )
            current_cls = fld_type

    # Should not reach here, but satisfy type checker
    raise ValueError(f"Unknown config key: {dotted_key!r}")


# ---------------------------------------------------------------------------
# TOML loading
# ---------------------------------------------------------------------------


# Keys that other modules read straight from config.toml rather than through
# ``ALPConfig`` (``[updates]`` in cli/_version_check.py, ``[server.auth]`` in
# cli/serve.py). They are valid even though no dataclass field matches them.
_RAW_CONFIG_KEYS = frozenset({"updates", "server.auth"})


def _apply_toml_section(target: Any, section: dict[str, Any], _path: str = "") -> None:
    """Overlay TOML key/value pairs onto a dataclass instance.

    Recursively handles nested dicts when the target attribute is itself
    a dataclass, including dict entries in lists of dataclasses.  Normalises
    TOML arrays to comma-separated strings for dataclass fields annotated as
    ``str``. Keys with no matching attribute are ignored with a warning so a
    misspelt or unsupported setting does not silently change behaviour.
    """
    try:
        type_hints = get_type_hints(type(target))
    except (NameError, TypeError):
        # Some config types contain optional runtime-only forward references.
        type_hints = {}

    for key, value in section.items():
        dotted = f"{_path}.{key}" if _path else key
        if not hasattr(target, key):
            if dotted not in _RAW_CONFIG_KEYS:
                logger.warning("Ignoring unknown config key %r", dotted)
            continue
        if isinstance(value, dict):
            nested = getattr(target, key)
            if hasattr(nested, "__dataclass_fields__"):
                _apply_toml_section(nested, value, dotted)
            else:
                setattr(target, key, value)
        else:
            # Normalise TOML arrays → comma-separated string.
            if isinstance(value, list):
                is_str_field = False
                item_dataclass = None
                if hasattr(target, "__dataclass_fields__"):
                    field_obj = target.__dataclass_fields__.get(key)
                    if field_obj is not None:
                        field_type = type_hints.get(key, field_obj.type)
                        type_args = get_args(field_type)
                        if (
                            get_origin(field_type) is list
                            and len(type_args) == 1
                            and is_dataclass(type_args[0])
                        ):
                            item_dataclass = type_args[0]
                        elif field_obj.type in ("str", str):
                            is_str_field = True

                if item_dataclass is not None:
                    converted = []
                    for item in value:
                        if isinstance(item, dict):
                            nested = item_dataclass()
                            _apply_toml_section(nested, item, dotted)
                            converted.append(nested)
                        else:
                            converted.append(item)
                    value = converted
                elif is_str_field:
                    value = ",".join(str(v) for v in value)
            setattr(target, key, value)


def _parse_mining_section(data: dict) -> MiningConfig | None:
    """Parse the ``[mining]`` TOML section into a ``MiningConfig``.

    Returns None if the section is absent. ``submit_target`` must be
    ``"solo"``: shares go to the pearld node in ``extra.pearld_rpc_url``.
    """
    if "mining" not in data:
        return None

    # Lazy runtime import to break the import cycle: ``mining/_stubs.py``
    # imports ``HardwareInfo`` from this module at its top level. By the
    # time ``_parse_mining_section`` is called, ``core.config`` is already
    # fully initialized in ``sys.modules``, so the cycle is harmless.
    from alp.mining._stubs import MiningConfig, SoloTarget

    section = data["mining"]
    extra = section.get("extra", {}) or {}

    target_str = section.get("submit_target", "solo")
    if target_str != "solo":
        raise ValueError(f"[mining].submit_target must be 'solo', got {target_str!r}")
    submit_target = SoloTarget(
        pearld_rpc_url=extra.get("pearld_rpc_url", "http://localhost:44107")
    )

    return MiningConfig(
        provider=section["provider"],
        wallet_address=section["wallet_address"],
        submit_target=submit_target,
        extra={k: v for k, v in extra.items()},
    )


def write_config_values(path: Path, values: dict[str, Any]) -> None:
    """Set dotted *values* in the TOML file at *path*, keeping its comments.

    Each key must pass :func:`validate_config_key`. Missing tables are
    created. The file is replaced atomically, so a crash or a concurrent
    reader never sees half a config, and its permissions are kept.
    """
    import tempfile

    import tomlkit

    for key in values:
        validate_config_key(key)

    text = path.read_text(encoding="utf-8") if path.exists() else ""
    doc = tomlkit.parse(text)
    for key, value in values.items():
        *tables, leaf = key.split(".")
        current: Any = doc
        for part in tables:
            if part not in current:
                current.add(part, tomlkit.table())
            current = current[part]
        current[leaf] = value

    path.parent.mkdir(parents=True, exist_ok=True)
    mode = path.stat().st_mode & 0o777 if path.exists() else 0o600
    fd, tmp_name = tempfile.mkstemp(prefix=".config-", suffix=".toml", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(tomlkit.dumps(doc))
        os.chmod(tmp_name, mode)
        os.replace(tmp_name, path)
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise


@functools.lru_cache(maxsize=1)
def load_config(path: Path | None = None) -> ALPConfig:
    """Detect hardware, build defaults, overlay TOML overrides.

    Parameters
    ----------
    path:
        Explicit config file. If not set, uses ``ALP_CONFIG`` when set,
        otherwise ``~/.alp/config.toml``.
    """
    _ensure_config_dir()
    hw = detect_hardware()
    cfg = ALPConfig(hardware=hw)
    cfg.engine.default = recommend_engine(hw)

    if path is not None:
        config_path = Path(path).expanduser().resolve()
    elif os.environ.get("ALP_CONFIG"):
        config_path = Path(os.environ["ALP_CONFIG"]).expanduser().resolve()
    else:
        config_path = get_config_path()
    cfg._config_path = config_path
    cfg._config_dir = config_path.parent
    if config_path.exists():
        with open(config_path, "rb") as fh:
            data = tomllib.load(fh)

        # All top-level sections — recursive _apply_toml_section handles
        # nested sub-configs (engine.ollama, learning.routing, channel.*, etc.)
        top_sections = (
            "engine",
            "intelligence",
            "deep_research",
            "learning",
            "agent",
            "server",
            "telemetry",
            "traces",
            "security",
            "channel",
            "tools",
            "sandbox",
            "scheduler",
            "workflow",
            "sessions",
            "a2a",
            "operators",
            "speech",
            "optimize",
            "agent_manager",
            "teams",
            "digest",
            "proactive",
            "memory_files",
            "system_prompt",
            "compression",
            "skills",
        )
        for section_name in top_sections:
            if section_name in data:
                _apply_toml_section(
                    getattr(cfg, section_name),
                    data[section_name],
                    section_name,
                )
        known_top_level = {
            *top_sections,
            "mining",
            "installed_at",
            "installer_version",
            *_RAW_CONFIG_KEYS,
        }
        for name in data:
            if name not in known_top_level:
                logger.warning(
                    "Ignoring unknown config section %r in %s", name, config_path
                )

        # Top-level install provenance (installed_at, installer_version)
        for key in ("installed_at", "installer_version"):
            if key in data:
                setattr(cfg, key, data[key])

        # Expand security profile (user TOML overrides take precedence)
        _security_data = data.get("security", {})
        _user_security_keys = set(_security_data)
        if isinstance(_security_data.get("capabilities"), dict):
            _user_security_keys.discard("capabilities")
            _user_security_keys.update(
                f"capabilities.{key}" for key in _security_data["capabilities"]
            )
        _server_data = data.get("server", {})
        if isinstance(_server_data, dict):
            _user_security_keys.update(f"server.{key}" for key in _server_data)
        apply_security_profile(cfg.security, cfg.server, overrides=_user_security_keys)

        # Mining: dedicated parser for submit_target
        cfg.mining = _parse_mining_section(data)

    # Apply profile even without a config file (in case defaults set one)
    if not config_path.exists() and cfg.security.profile:
        apply_security_profile(cfg.security, cfg.server)

    return cfg


# ---------------------------------------------------------------------------
# Default TOML generation (for ``alp init``)
# ---------------------------------------------------------------------------


def generate_minimal_toml(
    hw: HardwareInfo, engine: str | None = None, *, host: str | None = None
) -> str:
    """Render a minimal TOML config with only essential settings."""
    engine = engine or recommend_engine(hw)
    model = recommend_model(hw, engine)
    gpu_comment = ""
    if hw.gpu:
        mem_label = "unified memory" if hw.gpu.vendor == "apple" else "VRAM"
        gpu_comment = f"\n# GPU: {hw.gpu.name} ({hw.gpu.vram_gb} GB {mem_label})"
    if host:
        engine_host_section = f'\n[engine.{engine}]\nhost = "{_toml_escape(host)}"\n'
    else:
        engine_host_section = (
            f"\n[engine.{engine}]\n"
            f'# host = "http://localhost:11434"  '
            f"# set to remote URL if engine runs elsewhere\n"
        )
    return f"""\
# ALP configuration
# Hardware: {hw.cpu_brand} ({hw.cpu_count} cores, {hw.ram_gb} GB RAM){gpu_comment}
# Full reference config: alp init --full

[engine]
default = "{engine}"
{engine_host_section}
[intelligence]
default_model = "{model}"

[agent]
default_agent = "simple"

[tools]
enabled = ["code_interpreter", "web_search", "file_read", "shell_exec"]
"""


def _toml_escape(value: str) -> str:
    """Escape *value* for a TOML basic string."""
    import json

    # JSON escapes the same C0 controls as TOML. Keep Unicode characters intact
    # to avoid surrogate-pair escapes, which TOML rejects, and also escape DEL.
    return json.dumps(value, ensure_ascii=False)[1:-1].replace("\x7f", "\\u007f")


def _set_toml_host(toml_text: str, engine: str, host: str) -> str:
    """Return *toml_text* with ``host`` set inside ``[engine.<engine>]``.

    Written line-wise rather than as one regex over the whole document, so the
    template's layout is not load-bearing: a comment between the header and
    the host line, or an engine whose section is commented out or absent
    (nexa, uzu, apple_fm), never silently keeps the template's localhost.
    The host is escaped for TOML, so a quote or backslash in it is safe.

    The key is replaced in place when present, inserted under the header when
    the section exists without it, and the section is appended when missing.
    """
    header = f"[engine.{engine}]"
    host_line = f'host = "{_toml_escape(host)}"'

    lines = toml_text.splitlines()
    in_section = False
    section_start = None
    for index, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            if in_section:
                # Left the section without finding a host key: add one.
                lines.insert(section_start + 1, host_line)
                return "\n".join(lines) + ("\n" if toml_text.endswith("\n") else "")
            in_section = stripped == header
            if in_section:
                section_start = index
            continue
        if in_section and stripped.split("=")[0].strip() == "host":
            lines[index] = host_line
            return "\n".join(lines) + ("\n" if toml_text.endswith("\n") else "")

    if in_section and section_start is not None:
        lines.insert(section_start + 1, host_line)
    else:
        # No such section: the engine's block is commented out or absent.
        lines.extend(["", header, host_line])
    return "\n".join(lines) + ("\n" if toml_text.endswith("\n") else "")


def generate_default_toml(
    hw: HardwareInfo, engine: str | None = None, *, host: str | None = None
) -> str:
    """Render a commented TOML string suitable for ``~/.alp/config.toml``."""
    engine = engine or recommend_engine(hw)
    model = recommend_model(hw, engine)
    gpu_line = ""
    if hw.gpu:
        gpu_line = f"# Detected GPU: {hw.gpu.name} ({hw.gpu.vram_gb} GB VRAM)"

    model_comment = ""
    if model:
        model_comment = "  # recommended for your hardware"

    result = f"""\
# ALP configuration
# Generated by `alp init`
#
# Hardware: {hw.cpu_brand} ({hw.cpu_count} cores, {hw.ram_gb} GB RAM)
{gpu_line}

[engine]
default = "{engine}"

[engine.ollama]
host = "http://localhost:11434"

[engine.vllm]
host = "http://localhost:8000"

[engine.sglang]
host = "http://localhost:30000"

# [engine.llamacpp]
# host = "http://localhost:8080"
# binary_path = ""

[engine.mlx]
host = "http://localhost:8080"

# [engine.lmstudio]
# host = "http://localhost:1234"

# [engine.exo]
# host = "http://localhost:52415"

# [engine.nexa]
# host = "http://localhost:18181"
# device = ""  # cpu, gpu, npu

# [engine.uzu]
# host = "http://localhost:8080"

# [engine.apple_fm]
# host = "http://localhost:8079"

[intelligence]
default_model = "{model}"{model_comment}
fallback_model = ""
# model_path = ""              # Local weights (HF repo, GGUF file, etc.)
# checkpoint_path = ""         # Checkpoint/adapter path
# quantization = "none"        # none, fp8, int8, int4, gguf_q4, gguf_q8
# preferred_engine = ""        # Override engine for this model (e.g., "vllm")
# provider = ""                # local, openai, anthropic, google
temperature = 0.7
max_tokens = 1024
# top_p = 0.9                  # unset: the model's own default, also for the next two
# top_k = 40
# repetition_penalty = 1.1
# stop_sequences = ""          # comma-separated

# [deep_research]
# engine = ""                  # empty = use [engine].default
# model = ""                   # empty = use [intelligence].default_model

[agent]
default_agent = "simple"
max_turns = 10
# tools = ""                   # Comma-separated tool names
# objective = ""               # Concise purpose string
# system_prompt = ""           # Inline system prompt
# system_prompt_path = ""      # Path to system prompt file
context_from_memory = true

[tools]
# Agents get the tools of every connected connector and every active MCP
# server. Beyond this many, the model finds and runs them through two tools
# (find_tools, call_tool) instead of seeing each one. 0 always does that.
max_advertised_tools = 40

[tools.storage]
default_backend = "sqlite"
embedding_model = "nomic-embed-text"  # Ollama model for semantic search
# Automatic long-term memory: extracts durable facts from conversations in the
# background and persists them. Starts/stops with `alp serve` and
# `alp chat`; manage stored facts with `alp memory list` / `clear`.
enabled = false               # set true to enable the memory service
backend = "local"             # fact-store backend (local = on-disk JSONL)
extraction_model = ""         # model for fact extraction ("" = active model)
max_facts = 1000              # cap on stored facts

[tools.mcp]
enabled = true
# External MCP servers: add them on the MCP Servers page, with `alp add`, or
# list them here (inline JSON or a path to a JSON file).
# servers = "mcp-servers.json"
# Who may manage servers from the web UI: auto, local, restricted or off.
# auto = local when the server listens on loopback, restricted otherwise
# (restricted: no local commands, public HTTPS endpoints only).
management = "auto"
# Restricted mode only: hosts managed HTTP servers may reach.
# allowed_hosts = ["mcp.example.com", "*.example.org"]
# Move pinned npx/uvx server packages to the newest release in the same
# major line once a day while `alp serve` runs (asks npm and PyPI).
auto_update = false
# A release must be this many days old before ALP pins it (0 to 365).
update_min_age_days = 3
# Let the operator's chat search mcpservers.org for servers to add.
directory_search = false

# [tools.browser]
# headless = true
# timeout_ms = 30000
# viewport_width = 1280
# viewport_height = 720

# Weather API credentials belong in credentials.toml or the environment, not here.
# [tools.weather]
# provider = "openweathermap"
# default_location = ""
# units = "metric"             # metric or imperial
# lang = "en"                  # OpenWeatherMap language code

[server]
# Loopback is safe for local use and works without API authentication.
host = "127.0.0.1"
# To serve other machines, configure an API key before using:
# host = "0.0.0.0"
port = 8000
agent = "orchestrator"
# Chat tools that manage agents, skills, MCP servers, connector grants and
# teams. Loopback bind and an operator session only; each change asks first.
control_tools = false

[learning]
enabled = false
update_interval = 100
# auto_update = false

[learning.routing]
policy = "heuristic"
# min_samples = 5

# [learning.intelligence]
# policy = "none"              # "sft" to learn from traces

# [learning.agent]
# policy = "none"              # "dspy" | "gepa" | "ace"

# [learning.metrics]
# accuracy_weight = 0.6
# latency_weight = 0.2
# token_weight = 0.1
# efficiency_weight = 0.1

# Local metrics (latency, tokens, energy) in ~/.alp/telemetry.db.
# Off by default; nothing leaves this machine. Turn on for the energy
# dashboard and `alp telemetry stats`.
[telemetry]
enabled = false
# gpu_metrics = false
# gpu_poll_interval_ms = 50

[traces]
enabled = false

# Skill packages (`alp skill list` shows their IDs). `active` picks the ones
# chat may use: comma-separated IDs such as "builtin:email-draft,local:notes",
# or "*" for every eligible installed package. Empty: none.
[skills]
enabled = true
active = ""
# skills_dir = "~/.alp/skills"

# Catalog sources for `alp skill search/install/sync`. Only
# `alp skill refresh` downloads from them.
# [[skills.sources]]
# source = "hermes"  # "hermes", "openclaw" or "github" (with url = "...")
# filter = {{ category = ["research"] }}

[channel]
enabled = false
default_agent = "simple"

# A channel that receives messages answers only the senders listed in its
# allowed_senders: phone numbers in E.164 ("+15551234567"), email addresses
# or the platform's user IDs. Empty (the default) answers nobody; ["*"]
# answers anyone who can reach the channel.

# [channel.telegram]
# bot_token = ""  # Or set TELEGRAM_BOT_TOKEN env var
# allowed_senders = []   # Telegram user IDs, e.g. ["123456789"]

# [channel.discord]
# bot_token = ""  # Or set DISCORD_BOT_TOKEN env var
# allowed_senders = []   # Discord user IDs

# [channel.slack]
# bot_token = ""  # Or set SLACK_BOT_TOKEN env var
# app_token = ""
# allowed_senders = []   # Slack member IDs, e.g. ["U012AB3CD"]

# [channel.webhook]
# url = ""

# [channel.email]
# smtp_host = ""
# imap_host = ""
# username = ""
# allowed_senders = []   # Email addresses, e.g. ["you@example.com"]

# [channel.gmail]
# allowed_senders = []   # Email addresses

# [channel.whatsapp]
# access_token = ""      # Or set WHATSAPP_ACCESS_TOKEN env var
# phone_number_id = ""   # Or set WHATSAPP_PHONE_NUMBER_ID env var
# allowed_senders = []   # Phone numbers, e.g. ["+15551234567"]

# [channel.signal]
# api_url = ""            # signal-cli REST API URL
# phone_number = ""       # Or set SIGNAL_PHONE_NUMBER env var

# [channel.google_chat]
# webhook_url = ""        # Or set GOOGLE_CHAT_WEBHOOK_URL env var

# [channel.irc]
# server = ""
# port = 6667
# nick = ""
# use_tls = false

# [channel.teams]
# app_id = ""             # Or set TEAMS_APP_ID env var
# app_password = ""       # Or set TEAMS_APP_PASSWORD env var

# [channel.matrix]
# homeserver = ""         # Or set MATRIX_HOMESERVER env var
# access_token = ""       # Or set MATRIX_ACCESS_TOKEN env var

# [channel.mattermost]
# url = ""                # Or set MATTERMOST_URL env var
# token = ""              # Or set MATTERMOST_TOKEN env var

# [channel.feishu]
# app_id = ""             # Or set FEISHU_APP_ID env var
# app_secret = ""         # Or set FEISHU_APP_SECRET env var

# [channel.bluebubbles]
# url = ""                # Or set BLUEBUBBLES_URL env var
# password = ""           # Or set BLUEBUBBLES_PASSWORD env var
# allowed_senders = []    # Phone numbers or Apple ID email addresses

# [channel.twilio]
# allowed_senders = []    # Phone numbers (TWILIO_* env vars hold the account)

# [channel.sendblue]
# api_key_id = ""         # Or set SENDBLUE_API_KEY_ID env var
# api_secret_key = ""     # Or set SENDBLUE_API_SECRET_KEY env var
# from_number = ""        # Or set SENDBLUE_FROM_NUMBER env var
# webhook_secret = ""     # Or set SENDBLUE_WEBHOOK_SECRET env var
# allowed_senders = []    # Phone numbers or Apple ID email addresses

# [channel.twitter]
# allowed_senders = []    # X user IDs

[security]
enabled = true
mode = "redact"             # "warn" | "redact" | "block"
scan_input = true
scan_output = true
secret_scanner = true
pii_scanner = true
enforce_tool_confirmation = true
# Seconds a guarded tool call waits for your decision, and how many may wait.
approval_timeout_seconds = 300
max_approval_waiters = 8
# MCP tools that only read, as "mcp:<server>/<tool>" (others count as writes).
trusted_read_tools = []
ssrf_protection = true
# rate_limit_enabled = false
# rate_limit_rpm = 60
# rate_limit_burst = 10

# [sandbox]
# enabled = false
# image = "alp-sandbox:latest"
# timeout = 300
# max_concurrent = 5
# runtime = "docker"

# [scheduler]
# enabled = false
# poll_interval = 60
# db_path = ""                # Defaults to ~/.alp/scheduler.db

# Limits shared by every team run on this instance. A team's own
# settings can only lower them.
# [teams]
# enabled = true
# max_members = 8                    # Lead included
# max_depth = 2                      # Lead -> member -> linked team's member
# max_delegations = 12               # Per root run, every level
# max_active_delegations = 3         # Member tasks at once per root run
# max_root_runs = 2                  # Team runs at once
# run_timeout_seconds = 600
# run_token_budget = 40000
# delegation_token_reservation = 4000
# schedule_poll_seconds = 5

# [channel.whatsapp_baileys]
# auth_dir = ""               # Defaults to ~/.alp/whatsapp_auth
# assistant_name = "ALP"
# assistant_has_own_number = false
# allowed_senders = []        # Phone numbers, e.g. ["+15551234567"]
"""
    if host:
        result = _set_toml_host(result, engine, host)
    return result


__all__ = [
    "A2AConfig",
    "AgentConfig",
    "AgentManagerConfig",
    "OperatorsConfig",
    "AgentLearningConfig",
    "BlueBubblesChannelConfig",
    "BrowserConfig",
    "CapabilitiesConfig",
    "ChannelConfig",
    "ConfigurationError",
    "DEFAULT_CONFIG_DIR",
    "DEFAULT_CONFIG_PATH",
    "DiscordChannelConfig",
    "DeepResearchConfig",
    "get_cache_dir",
    "get_config_dir",
    "get_config_path",
    "get_data_dir",
    "EmailChannelConfig",
    "EngineConfig",
    "FeishuChannelConfig",
    "GmailChannelConfig",
    "GoogleChatChannelConfig",
    "GpuInfo",
    "HardwareInfo",
    "IRCChannelConfig",
    "IntelligenceConfig",
    "IntelligenceLearningConfig",
    "ALPConfig",
    "LearningConfig",
    "LMStudioEngineConfig",
    "LlamaCppEngineConfig",
    "MCPConfig",
    "MLXEngineConfig",
    "MatrixChannelConfig",
    "MattermostChannelConfig",
    "MetricsConfig",
    "OllamaEngineConfig",
    "OptimizeConfig",
    "RoutingLearningConfig",
    "SGLangEngineConfig",
    "SandboxConfig",
    "SchedulerConfig",
    "SecurityConfig",
    "SendBlueChannelConfig",
    "ServerConfig",
    "SessionConfig",
    "SignalChannelConfig",
    "SlackChannelConfig",
    "SpeechConfig",
    "StorageConfig",
    "TeamsChannelConfig",
    "TelegramChannelConfig",
    "TelemetryConfig",
    "ToolsConfig",
    "TracesConfig",
    "TwilioChannelConfig",
    "TwitterChannelConfig",
    "VLLMEngineConfig",
    "WebChatChannelConfig",
    "WebhookChannelConfig",
    "WeatherToolConfig",
    "WhatsAppBaileysChannelConfig",
    "WhatsAppChannelConfig",
    "WorkflowConfig",
    "detect_hardware",
    "generate_default_toml",
    "generate_minimal_toml",
    "load_config",
    "recommend_engine",
    "recommend_model",
    "validate_config_key",
]
