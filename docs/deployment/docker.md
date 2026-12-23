# Docker Deployment

ALP provides Docker images for both CPU-only and GPU-accelerated deployments, along with a Docker Compose configuration that bundles the API server with an Ollama inference backend.

## Quick Start

The container binds `0.0.0.0`, so an **API key is required** — the server
refuses to start on a non-loopback address without one. Set it first:

```bash
cd deploy/docker
cp .env.example .env
export ALP_API_KEY="$(openssl rand -hex 32)"
```

Then start both the API server and an Ollama backend with Docker Compose:

```bash
docker compose up -d
```

`docker compose` reads `ALP_API_KEY` from `.env` (or your shell
environment) and fails fast if it is unset. Clients must then send
`Authorization: Bearer <key>` on `/v1/*` and `/api/*` requests.
Keep this key available in your shell, or save its value in `.env` for later
Compose invocations. The example uses OpenSSL to generate a random key.

This brings up two services:

| Service  | Port  | Description                        |
|----------|-------|------------------------------------|
| `alp`    | 8000  | ALP API server                     |
| `ollama` | 11434 | Ollama inference engine, published on `127.0.0.1` only |

Ollama has no authentication, so Compose does not publish it to your network.
The `alp` service reaches it over the Compose network.

Verify the server is running:

```bash
curl http://localhost:8000/health
```

Expected response:

```json
{"status": "ok"}
```

## Docker Images

### CPU-Only Image (`Dockerfile`)

The default `deploy/docker/Dockerfile` uses a multi-stage build based on the Python 3.13 slim image, pinned by digest, to produce a minimal image.

**Build stages:**

1. **Frontend stage** -- builds the web UI.
2. **Builder stage** -- installs the locked dependencies from `uv.lock`, the `alp` package and the native `alp_rust` extension.
3. **Runtime stage** -- copies only the installed packages from the builder and runs as the unprivileged user `alp` (uid 10001). ALP keeps its state in `/home/alp/.alp`.

`.dockerignore` keeps `.git`, `.env` files and local build output out of the build context.

Build it manually from the repository root:

```bash
docker build -f deploy/docker/Dockerfile -t alp:latest .
```

The image contains no model server and no packages for cloud providers, and `alp serve` stops
when it finds no engine. Connect it to a model server, as below, or use Docker Compose, which
starts Ollama too.

### Running the built image with a host Ollama server

Use the `alp:latest` image built above. Ollama must already be running
on the host with a model installed and listening on an address reachable from
containers. On Linux, its default loopback-only binding is not reachable via
the Docker host gateway; configure its binding using the
[Ollama server instructions](https://docs.ollama.com/faq#how-do-i-configure-ollama-server)
and restrict access to trusted container traffic.

Set an API key and map each container to a different loopback host port:

```bash
export ALP_API_KEY="$(openssl rand -hex 32)"

docker run -d --name alp-8001 \
  -e ALP_API_KEY \
  -e OLLAMA_HOST=http://host.docker.internal:11434 \
  -p 127.0.0.1:8001:8000 \
  --add-host host.docker.internal:host-gateway \
  alp:latest serve --engine ollama --host 0.0.0.0 --port 8000

docker run -d --name alp-8003 \
  -e ALP_API_KEY \
  -e OLLAMA_HOST=http://host.docker.internal:11434 \
  -p 127.0.0.1:8003:8000 \
  --add-host host.docker.internal:host-gateway \
  alp:latest serve --engine ollama --host 0.0.0.0 --port 8000
```

The API is available at `http://localhost:8001` and
`http://localhost:8003`. Keep the API key out of source control; the commands
read it from the shell environment.

### GPU Image (`Dockerfile.gpu`)

The GPU image is built on `nvidia/cuda:12.4.0-runtime-ubuntu22.04` and includes the CUDA 12.4 runtime libraries, enabling GPU-accelerated inference when paired with a GPU-capable engine like vLLM or SGLang.

Build the GPU image:

```bash
docker build -f deploy/docker/Dockerfile.gpu -t alp:gpu .
```

Run with GPU access (requires the [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html)):

```bash
docker run -d --gpus all -e ALP_API_KEY -p 127.0.0.1:8000:8000 alp:gpu
```

!!! note "NVIDIA Container Toolkit required"
    The host machine must have the NVIDIA Container Toolkit installed for `--gpus` to work. See the [NVIDIA installation guide](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html) for setup instructions.

## Docker Compose Configuration

[`deploy/docker/docker-compose.yml`](https://github.com/devsolux/alp/blob/main/deploy/docker/docker-compose.yml) defines a complete deployment with the ALP API server and an Ollama backend. To change it, add a `docker-compose.override.yml` next to it with only the keys you want to change; Compose merges the two files.

### Environment Variables

The `alp` service is configured through environment variables:

| Variable      | Description                                         | Value in Compose                     |
|---------------|-----------------------------------------------------|--------------------------------------|
| `ALP_API_KEY` | API key that clients must send                      | Required; read from `.env`           |
| `OLLAMA_HOST` | URL of the Ollama server (the Compose service name) | `http://ollama:11434`                |

To choose another engine, pass `--engine` in the service's `command`, or set `[engine] default` in a mounted `config.toml`.

### Volumes

The `alp-data` named volume holds ALP's state (`/home/alp/.alp`): configuration, memory, conversations, traces and approvals. The `ollama-models` named volume persists downloaded models across container restarts, so models do not need to be re-pulled after a `docker compose down` / `docker compose up` cycle.

### Service Dependencies

The `alp` service waits until Ollama's health check passes before it starts. Both services use `restart: unless-stopped` to automatically recover from crashes.

## Custom Configuration

### Mounting a Configuration File

To use a custom `config.toml`, mount it at `/home/alp/.alp/config.toml` in `docker-compose.override.yml`:

```yaml
services:
  alp:
    volumes:
      - ./my-config.toml:/home/alp/.alp/config.toml:ro
```

The file must be readable by uid 10001. With a read-only mount, settings that you change in the web UI cannot be saved.

### Persisting Data

Compose keeps all state in the `alp-data` volume, including across `docker compose down`. `docker compose down -v` deletes it.

With plain `docker run`, mount a volume yourself:

```bash
docker run -d -e ALP_API_KEY -p 127.0.0.1:8000:8000 \
  -v alp-data:/home/alp/.alp alp:latest
```

A host directory works too, but it must be writable by uid 10001.

### Using the GPU Image with Compose

Add the override file for your GPU, from the repository root:

```bash
# NVIDIA
docker compose -f deploy/docker/docker-compose.yml \
  -f deploy/docker/docker-compose.gpu.nvidia.yml up -d

# AMD (ROCm)
docker compose -f deploy/docker/docker-compose.yml \
  -f deploy/docker/docker-compose.gpu.rocm.yml up -d
```

## Health Check

The API server exposes a `GET /health` endpoint that checks whether the underlying inference engine is responsive:

```bash
curl http://localhost:8000/health
```

A healthy response returns HTTP 200:

```json
{"status": "ok"}
```

An unhealthy engine returns HTTP 503:

```json
{"detail": "Engine unhealthy"}
```

You can integrate this into your Docker Compose healthcheck:

```yaml
services:
  alp:
    # ... other config ...
    healthcheck:
      test: ["CMD", "python3", "-c", "import urllib.request; urllib.request.urlopen('http://localhost:8000/health')"]
      interval: 30s
      timeout: 10s
      retries: 3
      start_period: 15s
```

## Building Custom Images

### Adding Extra Dependencies

To include additional engine backends (such as vLLM or ColBERT memory), modify the install command in the Dockerfile:

```dockerfile
RUN pip install --no-cache-dir uv && \
    uv pip install --system ".[server,inference-vllm,memory-colbert]"
```

### Overriding the Default Command

The entrypoint is `alp` and the default command is `serve --host 0.0.0.0 --port 8000`. Override the command to change server options:

```bash
docker run -d -p 9000:9000 alp:latest \
  serve --host 0.0.0.0 --port 9000 --engine ollama --model qwen3.5:9b
```

Or in Docker Compose:

```yaml
services:
  alp:
    build: .
    command: ["serve", "--host", "0.0.0.0", "--port", "9000", "--model", "qwen3.5:9b"]
    ports:
      - "9000:9000"
```

### Available CLI Options for `alp serve`

| Option               | Description                                         |
|----------------------|-----------------------------------------------------|
| `--host`             | Bind address (default: from config, typically `0.0.0.0`) |
| `--port`             | Port number (default: from config, typically `8000`)     |
| `-e` / `--engine`    | Engine backend (`ollama`, `vllm`, `llamacpp`, `sglang`)  |
| `-m` / `--model`     | Default model name                                       |
| `-a` / `--agent`     | Agent for non-streaming requests (`simple`, `orchestrator`, `react`, `openhands`) |

## Pulling Models

After starting the Ollama container, you need to pull at least one model before the API server can serve requests:

```bash
docker compose exec ollama ollama pull qwen3.5:9b
```

Verify models are available through the API:

```bash
curl http://localhost:8000/v1/models
```
