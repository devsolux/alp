# systemd Service (Linux)

ALP includes a systemd unit file for running the API server as a managed background service on Linux. This provides automatic startup on boot, crash recovery, and integration with standard Linux service management tools.

## Prerequisites

Before installing the service, ensure that:

1. ALP is installed in a virtual environment at `/opt/alp/.venv` (or adjust paths accordingly).
2. A dedicated `alp` system user exists (recommended for security).
3. An inference engine (such as Ollama) is running and accessible.

Create the user and installation directory:

```bash
sudo useradd --system --create-home --home-dir /opt/alp alp
sudo -u alp git clone https://github.com/devsolux/alp.git /opt/alp/alp
cd /opt/alp/alp
sudo -H -u alp env UV_PROJECT_ENVIRONMENT=/opt/alp/.venv uv sync --extra server
sudo -H -u alp env UV_PROJECT_ENVIRONMENT=/opt/alp/.venv \
    uv run maturin develop -m rust/crates/alp-python/Cargo.toml
```

`UV_PROJECT_ENVIRONMENT` puts the virtual environment where the unit file looks for it. The last
command builds the Rust extension and needs the Rust toolchain.

## Installing the Service

The unit binds `0.0.0.0`, so an **API key is required** — and the unit
declares `EnvironmentFile=/etc/alp/env` (no `-` prefix), so it will
**fail to start** until that file exists with a key. Create it first:

```bash
sudo mkdir -p /etc/alp
echo "ALP_API_KEY=$(/opt/alp/.venv/bin/alp auth create-key --print-only)" | sudo tee /etc/alp/env
sudo chmod 600 /etc/alp/env
```

Then copy the unit file, reload the daemon, and enable the service:

```bash
sudo cp deploy/systemd/alp.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable alp
sudo systemctl start alp
```

Clients must send `Authorization: Bearer <key>` on `/v1/*` and `/api/*`
requests. (If you instead bind to `127.0.0.1`, the key is optional and you
can drop the `EnvironmentFile` line.)

Verify it is running:

```bash
sudo systemctl status alp
```

## Service File Reference

The provided unit file at `deploy/systemd/alp.service`:

```ini
[Unit]
Description=ALP API Server
After=network.target

[Service]
Type=simple
User=alp
WorkingDirectory=/opt/alp
ExecStart=/opt/alp/.venv/bin/alp serve --host 0.0.0.0 --port 8000
Restart=on-failure
RestartSec=5
Environment=HOME=/opt/alp

[Install]
WantedBy=multi-user.target
```

### `[Unit]` Section

| Directive     | Value              | Description                                                                 |
|---------------|--------------------|-----------------------------------------------------------------------------|
| `Description` | `ALP API Server` | Human-readable name shown in `systemctl status` and logs.              |
| `After`       | `network.target`   | Delays startup until the network stack is available, since the server binds to a network socket and may need to reach a remote engine. |

### `[Service]` Section

| Directive          | Value                                                              | Description                                                                                     |
|--------------------|--------------------------------------------------------------------|-------------------------------------------------------------------------------------------------|
| `Type`             | `simple`                                                           | The process started by `ExecStart` is the main service process. systemd considers the service started immediately. |
| `User`             | `alp`                                                       | Runs the server as the `alp` user rather than root, limiting the blast radius of any security issue. |
| `WorkingDirectory` | `/opt/alp`                                                  | Sets the working directory for the process. This is where ALP looks for local files and writes data. |
| `ExecStart`        | `/opt/alp/.venv/bin/alp serve --host 0.0.0.0 --port 8000` | The command to start the server. Uses the full path to the `alp` binary inside the virtual environment. |
| `Restart`          | `on-failure`                                                       | Automatically restarts the service if it exits with a non-zero exit code. Does not restart on clean shutdown (`systemctl stop`). |
| `RestartSec`       | `5`                                                                | Waits 5 seconds before attempting a restart, preventing rapid restart loops if the service crashes immediately on startup. |
| `Environment`      | `HOME=/opt/alp`                                             | Sets the `HOME` environment variable so ALP finds its configuration at `~/.alp/config.toml` (resolving to `/opt/alp/.alp/config.toml`). |

### `[Install]` Section

| Directive    | Value               | Description                                                                                 |
|--------------|---------------------|---------------------------------------------------------------------------------------------|
| `WantedBy`   | `multi-user.target` | The service starts when the system reaches multi-user mode (standard boot target for servers). `systemctl enable` creates a symlink under this target. |

## Configuration Options

### Changing the Bind Address and Port

Edit the `ExecStart` line to change the host or port:

```ini
ExecStart=/opt/alp/.venv/bin/alp serve --host 127.0.0.1 --port 9000
```

!!! tip
    Binding to `127.0.0.1` restricts access to localhost only. Use this when running behind a reverse proxy like Nginx or Caddy.

### Setting the Engine and Model

Pass additional flags to `alp serve`:

```ini
ExecStart=/opt/alp/.venv/bin/alp serve --host 0.0.0.0 --port 8000 --engine ollama --model qwen3.5:9b
```

### Adding Environment Variables

Add multiple `Environment` directives or use `EnvironmentFile` for complex configurations:

```ini
[Service]
Environment=HOME=/opt/alp
Environment=OLLAMA_HOST=http://localhost:11434
```

Or load from a file:

```ini
[Service]
EnvironmentFile=/opt/alp/.env
```

### Changing the User

If you prefer a different service user, update both the `User` directive and the paths:

```ini
[Service]
User=myuser
WorkingDirectory=/home/myuser/alp
ExecStart=/home/myuser/alp/.venv/bin/alp serve --host 0.0.0.0 --port 8000
Environment=HOME=/home/myuser/alp
```

### Using a Configuration File

Ensure the configuration file exists at the path where `HOME` points:

```bash
sudo -u alp mkdir -p /opt/alp/.alp
sudo -u alp cp config.toml /opt/alp/.alp/config.toml
```

The server reads `~/.alp/config.toml` on startup, where `~` resolves from the `HOME` environment variable.

## Viewing Logs

ALP logs are captured by journald. View them with `journalctl`:

```bash
# View all logs for the service
sudo journalctl -u alp

# Follow logs in real time
sudo journalctl -u alp -f

# View logs since the last boot
sudo journalctl -u alp -b

# View logs from the last hour
sudo journalctl -u alp --since "1 hour ago"

# View only error-level messages
sudo journalctl -u alp -p err
```

## Managing the Service

### Start, Stop, and Restart

```bash
# Start the service
sudo systemctl start alp

# Stop the service
sudo systemctl stop alp

# Restart the service (stop + start)
sudo systemctl restart alp

# Reload configuration without full restart (sends SIGHUP)
sudo systemctl reload-or-restart alp
```

### Check Status

```bash
sudo systemctl status alp
```

Example output:

```
● alp.service - ALP API Server
     Loaded: loaded (/etc/systemd/system/alp.service; enabled; preset: enabled)
     Active: active (running) since Fri 2026-02-21 10:00:00 UTC; 2h ago
   Main PID: 12345 (alp)
      Tasks: 4 (limit: 4915)
     Memory: 256.0M
        CPU: 1min 23s
     CGroup: /system.slice/alp.service
             └─12345 /opt/alp/.venv/bin/python /opt/alp/.venv/bin/alp serve --host 0.0.0.0 --port 8000
```

### Enable and Disable on Boot

```bash
# Enable automatic start on boot
sudo systemctl enable alp

# Disable automatic start on boot
sudo systemctl disable alp
```

### Apply Changes After Editing the Unit File

After modifying `/etc/systemd/system/alp.service`, reload the systemd daemon and restart the service:

```bash
sudo systemctl daemon-reload
sudo systemctl restart alp
```

## Running Alongside Ollama

If Ollama is also managed via systemd, you can add an ordering dependency so the ALP service waits for Ollama to start:

```ini
[Unit]
Description=ALP API Server
After=network.target ollama.service
Requires=ollama.service
```

| Directive  | Description                                                              |
|------------|--------------------------------------------------------------------------|
| `After`    | Ensures ALP starts after Ollama.                                  |
| `Requires` | If Ollama fails to start, ALP will not start either.              |

!!! note
    Use `Wants` instead of `Requires` if you want ALP to start even when Ollama is unavailable (for example, if you plan to start Ollama manually later).
