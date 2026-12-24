# Base images are pinned to an immutable digest (in addition to a human-readable
# tag) so every build resolves the exact same layers — reproducible builds and
# safe rollbacks (#563).

# Stage 1: Build frontend SPA
FROM node:24.24.0-slim@sha256:57701ab7c5e907b8a28c043c4ae5dad66156fc2016bc05602f07d688cf2c0202 AS frontend

WORKDIR /frontend
COPY frontend/package.json frontend/package-lock.json frontend/.npmrc ./
RUN npm install --global "$(node -p 'require("./package.json").packageManager')" && \
    npm ci --ignore-scripts
COPY frontend/ .
RUN npm run build

# Stage 2: Build Python package
FROM python:3.13.18-slim-bookworm@sha256:e7eb637a371cde6969075753238611dfda78dc9eeea4b5790708ebf4f1addee7 AS builder

RUN apt-get update && \
    apt-get install -y --no-install-recommends build-essential ca-certificates curl && \
    rm -rf /var/lib/apt/lists/*

ENV PATH="/root/.cargo/bin:${PATH}"

RUN curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | \
        sh -s -- -y --profile minimal --default-toolchain none && \
    rustup toolchain install 1.100.1 --profile minimal && \
    rustup default 1.100.1

WORKDIR /app

# Install dependencies from the committed lockfile (#567). `uv export --frozen`
# reads uv.lock as-is (no re-resolution) and emits a fully pinned, hash-verified
# requirements set; `--no-deps` then installs exactly that set. This is a
# separate layer from the source copy so dependency installs stay cached when
# only application code changes.
COPY pyproject.toml uv.lock README.md ./
RUN pip install --no-cache-dir uv && \
    uv export --frozen --no-dev --extra server --no-emit-project > requirements.txt && \
    uv pip install --system --no-deps -r requirements.txt && \
    uv pip install --system --no-deps "maturin>=1.17.0,<2"

# Copy the source and the non-src force-include paths (see pyproject
# [tool.hatch.build.targets.wheel.force-include]) before building the project.
COPY src/ src/
COPY rust/ rust/
COPY scripts/install scripts/install
COPY deploy/windows deploy/windows
COPY configs/alp/examples configs/alp/examples

# Copy built frontend into the server static directory
COPY --from=frontend /src/alp/server/static src/alp/server/static/

# Install the project itself without re-resolving dependencies.
RUN uv pip install --system --no-deps . && \
    maturin build --release \
        --manifest-path rust/crates/alp-python/Cargo.toml \
        --interpreter python3 \
        --out /tmp/alp-rust-wheel && \
    uv pip install --system --no-deps /tmp/alp-rust-wheel/*.whl && \
    python3 -c "import alp_rust; print('alp_rust ok')" && \
    python3 -m pip uninstall -y maturin && \
    rm -rf /tmp/alp-rust-wheel rust

# Stage 3: Runtime
FROM python:3.13.18-slim-bookworm@sha256:e7eb637a371cde6969075753238611dfda78dc9eeea4b5790708ebf4f1addee7

COPY --from=builder /usr/local /usr/local
COPY --from=builder /app /app
WORKDIR /app

# The server installs nothing at runtime, and pip brings its own copies of other libraries,
# which get security fixes only with a new pip.
RUN python -m pip uninstall --yes --root-user-action=ignore pip

# Run as an unprivileged user — the server needs no root privileges, so dropping
# them limits the blast radius of a compromise (#565). The app writes only to
# $HOME (config/cache/state), which is owned by this user.
# ~/.alp must exist with that owner: Docker gives a new volume mounted there the
# ownership it finds in the image.
RUN groupadd --system --gid 10001 alp && \
    useradd --system --uid 10001 --gid alp \
        --create-home --home-dir /home/alp alp && \
    install -d -o alp -g alp -m 700 /home/alp/.alp
ENV HOME=/home/alp
USER alp

EXPOSE 8000

# Keep `alp` as the image entrypoint so Docker and Compose command overrides
# remain subcommands (for example, `docker run IMAGE serve ...`). Platforms
# such as Render replace CMD while preserving this entrypoint.
ENTRYPOINT ["alp"]
CMD ["serve", "--host", "0.0.0.0", "--port", "8000"]
