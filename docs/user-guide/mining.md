# Pearl Mining

ALP can mine the Pearl Proof-of-Useful-Work chain through local LLM
inference. The main path supports NVIDIA H100/H200 hosts running vLLM
with Pearl's Docker miner. CPU and experimental Apple Silicon providers use the
same `MiningProvider` registry; see
[Pearl Mining on Apple Silicon](mining-apple-silicon.md).

## Prerequisites

| Requirement | Expectation |
|---|---|
| GPU | NVIDIA H100 or H200, sm_90a class, at least 70 GB VRAM |
| OS | Linux with `nvidia-container-toolkit` configured |
| Docker | Docker 24+ with GPU runtime access |
| Disk | At least 200 GB free for the 70B model and build cache |
| Pearl node | Reachable `pearld` JSON-RPC endpoint, default `http://localhost:44107` |
| Wallet | Pearl address beginning with `prl1q` or `prl1p` |

The default vLLM config uses `gpu_memory_utilization = 0.96` and
`max_model_len = 8192` for the Pearl 70B mining model on H100/H200 80 GB GPUs.

To generate a wallet address with Pearl's Oyster wallet, run Pearl's wallet
daemon and query it with `prlctl --wallet --skipverify -s localhost:44207
getnewaddress`. Do not reuse a wallet whose mnemonic has been pasted into logs,
chat, or issue trackers.

## Quick Start

```bash
uv sync --extra mining-pearl-vllm
export PEARLD_RPC_PASSWORD=<your-pearld-password>
export HF_TOKEN=<your-huggingface-token>

uv run alp mine init
uv run alp mine start
uv run alp mine status
```

`mine init` writes a `[mining]` config section and resolves the Pearl Docker
image. If Pearl has not published a suitable image for the pinned ref,
ALP falls back to building from the pinned Pearl source checkout. First
builds can take 30-60 minutes.

On a shared NVIDIA host, restrict the miner to idle GPUs:

```bash
uv run alp mine init --cuda-visible-devices 0
```

This writes `[mining.extra].cuda_visible_devices`, which `mine start` passes to
Docker instead of exposing every GPU on the machine.

## Commands

- `alp mine models` lists Pearl model support status.
- `alp mine inspect-model` checks a Pearl model artifact before GPU launch.
- `alp mine doctor` prints hardware, Docker, Pearl node, wallet, provider,
  and session checks.
- `alp mine init` writes the local mining config and resolves the image.
- `alp mine start` launches the Pearl miner container and writes the runtime
  sidecar.
- `alp mine stop` stops the provider and removes the sidecar.
- `alp mine status` reads live gateway metrics.
- `alp mine attach` writes a sidecar for a miner you launched manually.
- `alp mine logs` prints the Docker container log tail.
- `alp mine validate-model` probes the active vLLM miner and gateway before
  promoting a planned Pearl model to validated.

## Model Support

Run:

```bash
alp mine models
```

ALP only lists Pearl-compatible models published by the Pearl Research
Labs Hugging Face org. Raw Hugging Face base models such as
`meta-llama/Llama-3.3-70B-Instruct` or `google/gemma-4-31B-it` are not mineable
by themselves; they need corresponding `pearl-ai/*-pearl` variants.

The supported Pearl model ids are:

```text
pearl-ai/Llama-3.3-70B-Instruct-pearl
pearl-ai/Gemma-4-31B-it-pearl
pearl-ai/Llama-3.1-8B-Instruct-pearl
```

`pearl-ai/Llama-3.3-70B-Instruct-pearl` is the default validated model.
Additional public `pearl-ai/*` artifacts may remain marked `planned` until they
pass the ALP H100/H200 validation run.

When validating a Pearl org model on a mining host, run:

```bash
alp mine inspect-model \
  --model pearl-ai/Gemma-4-31B-it-pearl \
  --allow-planned

alp mine validate-model \
  --model pearl-ai/Gemma-4-31B-it-pearl \
  --allow-planned \
  --prompt "Say hello in one sentence." \
  --output gemma-4-31b-pearl-validation.json
```

Attach the JSON artifact to the validation issue when promoting additional
models.

## Scope

Mining is solo only. ALP does not hold funds, generate wallet keys, sign
transactions, run pools, or operate `pearld`. You provide your own Pearl node
and payout address.

Not supported:

- Pool mining
- AMD GPU mining and non-Pearl backends
- RTX 4090 or other non-Hopper NVIDIA GPUs

## Troubleshooting

Run:

```bash
uv run alp mine doctor
```

Read the rows top-down. Fix the first failing dependency before retrying
`mine start`. On a Mac or AMD machine the `vllm-pearl` provider reports itself as
unsupported; use `cpu-pearl` or `apple-mps-pearl` there.

## Production Readiness

The NVIDIA path counts as proven only after a validation run on real H100/H200
hardware. The developer runbook is
[`../development/mining-nvidia-validation.md`](../development/mining-nvidia-validation.md).
