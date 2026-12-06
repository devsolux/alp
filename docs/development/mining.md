# Adding a Mining Provider

The `alp.mining` subsystem follows the same registry pattern as engines,
agents, tools, memory, and channels. New mining paths should be provider
modules, not special cases in the CLI or engine layer.

## Architecture

| Module | Role |
|---|---|
| `_stubs.py` | `MiningProvider` ABC and the `MiningCapabilities`, `MiningConfig`, `MiningStats` and `Sidecar` types |
| `_discovery.py` | The capability checks behind `alp mine doctor`: Docker, disk space, `pearld`, the wallet address and model support |
| `_docker.py` | `PearlDockerLauncher`: image acquisition and container lifecycle for `vllm-pearl` |
| `_pearl_subprocess.py` | `PearlSubprocessLauncher`: the gateway and miner-loop subprocesses for the CPU and MPS providers |
| `_miner_loop_main.py`, `_mps_miner_loop_main.py` | Miner-loop entry points: get work from the gateway (`getMiningInfo`), mine, submit (`submitPlainProof`) |
| `_metrics.py`, `_collector.py` | Parse the Pearl gateway's Prometheus metrics into `MiningStats`; `MiningTelemetryCollector` polls them |
| `_constants.py` | The Pearl repository and pinned ref, the image tag, default ports and paths |

ALP ships three providers:

| Provider | Hardware | How it mines |
|---|---|---|
| `vllm-pearl` | NVIDIA H100/H200 on Linux | Runs Pearl's vLLM miner in Docker. Inference through that vLLM is the mining work. |
| `cpu-pearl` | Any host where Pearl's Rust miner builds, including Apple Silicon | Starts Pearl's `pearl-gateway` and a miner loop as subprocesses, separate from inference |
| `apple-mps-pearl` | Apple Silicon (experimental) | The `cpu-pearl` design, with the NoisyGEMM matmuls on PyTorch MPS |

`alp mine init --provider auto` picks `apple-mps-pearl` on a Mac with an Apple GPU,
`vllm-pearl` on Linux with an NVIDIA GPU, and `cpu-pearl` everywhere else.

For `vllm-pearl`, `PearlDockerLauncher.ensure_image()` uses a local image when one exists,
then tries to pull it. For ALP's default tag (`PEARL_IMAGE_TAG`) it falls back to cloning Pearl
at `PEARL_PINNED_REF` into `~/.alp/cache/pearl` and building with `docker buildx build`.

Mining is solo only: providers submit to the user's own `pearld` through the Pearl gateway.
ALP does not hold or route funds, generate wallet keys, sign transactions, run pools or manage
`pearld`. The user supplies a payout address.

## Provider Contract

Every provider implements `alp.mining.MiningProvider`:

- `detect(hw, engine_id, model)` is pure capability detection. It must not
  start subprocesses, hit the network, or mutate state.
- `start(config)` owns provider lifecycle setup and writes the mining sidecar.
- `stop()` tears down provider-owned processes or containers.
- `is_running()` answers from provider-owned state.
- `stats()` returns `MiningStats` using the provider's most stable telemetry
  surface.

Register providers through `MinerRegistry` and expose idempotent
`ensure_registered()`:

```python
from alp.core.registry import MinerRegistry


def ensure_registered() -> None:
    if not MinerRegistry.contains("my-provider"):
        MinerRegistry.register_value("my-provider", MyProvider)
```

`tests/conftest.py` clears registries between tests, so test fixtures and CLI
entry points should call `ensure_registered()` before relying on a provider.

## Optional Dependencies

Provider dependencies belong in scoped extras:

- `mining-pearl-vllm` for the NVIDIA/vLLM Docker provider
- `mining-pearl-cpu` for the CPU and MPS providers. Pearl's Python packages
  (`py-pearl-mining`, `miner-base`, `pearl-gateway`) are not on PyPI, so this
  extra installs nothing; build them from a Pearl checkout as
  [Mining on Apple Silicon](../user-guide/mining-apple-silicon.md#install) describes.

A new provider with its own dependencies gets its own extra. Avoid a generic
`mining-pearl` extra until there is a shared dependency set that every provider
actually needs.

## Sidecar Contract

The runtime sidecar lives at `~/.alp/runtime/mining.json`. `vllm-pearl` writes
`vllm_endpoint`, `model`, `gateway_url`, `gateway_metrics_url` and `container_id`;
`cpu-pearl` and `apple-mps-pearl` write `gateway_url`, `metrics_url`, `gateway_pid` and
`miner_loop_pid`. Both record `provider`, `wallet_address` and `started_at`.

Engine handoff is data-driven:

- If the sidecar has `vllm_endpoint`, engine discovery registers
  `vllm-pearl-mining`.
- A provider that mines alongside the user's normal engine omits
  `vllm_endpoint`, and engine discovery ignores it.

Do not branch on `provider == "vllm-pearl"` in generic code. Branch on sidecar
shape or provider capability.

## Adding a Provider

A new provider adds its own module and reuses:

- `MiningProvider`
- `MinerRegistry`
- `MiningConfig`
- `MiningStats`
- `Sidecar`
- `alp mine doctor` capability iteration

It should not need changes to the other providers, the CLI group, the telemetry
collector or the engine sidecar handoff.

## NVIDIA Release Gate

The NVIDIA provider counts as proven only after the H100/H200 runbook passes on
real hardware. See
[`mining-nvidia-validation.md`](./mining-nvidia-validation.md) for the required
commands, artifacts, and pass criteria.

## Model Enablement

New Pearl-compatible language models are tracked separately from provider
support. See [`pearl-model-enablement.md`](./pearl-model-enablement.md) for the
conversion and validation checklist.
