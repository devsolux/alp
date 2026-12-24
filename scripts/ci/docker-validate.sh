#!/usr/bin/env bash
# Build a runtime image from the source tree and smoke-test it offline.
#   docker-validate.sh <dockerfile> <cpu|gpu|sandbox>
# Env: IMAGE (tag), PLATFORM (e.g. linux/amd64 to emulate x86_64 on Apple Silicon).
set -euo pipefail
# shellcheck source=scripts/ci/lib.sh
source "$(dirname "$0")/lib.sh"
cd "$ROOT"

usage="usage: docker-validate.sh <dockerfile> <cpu|gpu|sandbox>"
dockerfile="${1:?$usage}"
kind="${2:?$usage}"
image="${IMAGE:-alp-validation:local}"

echo "docker-validate: building $image from $dockerfile ${PLATFORM:+for $PLATFORM}"
source_tar | docker build ${platform_args[@]+"${platform_args[@]}"} --progress=plain \
  --file "$dockerfile" --tag "$image" -

run=(docker run --rm ${platform_args[@]+"${platform_args[@]}"} --network none)

if [[ "$kind" == cpu ]]; then
  "${run[@]}" "$image" --version
  "${run[@]}" --entrypoint python "$image" -c '
import os
from pathlib import Path
from importlib.resources import files
from importlib.util import find_spec
import alp_rust
from alp.cli._presets import available_presets
assert find_spec("pip") is None, "the server needs no pip"
assert os.getuid() != 0, "runtime must use an unprivileged user"
assert os.access(Path.home(), os.W_OK), "runtime home must be writable"
assert files("alp.server").joinpath("static/index.html").is_file()
assert available_presets(), "starter presets must be bundled"
print("Container runtime smoke checks passed")
'
elif [[ "$kind" == sandbox ]]; then
  "${run[@]}" --entrypoint node "$image" --version
  "${run[@]}" --entrypoint python "$image" -c '
import os
import alp, alp_rust
assert os.getuid() != 0, "the sandbox must use an unprivileged user"
print("Sandbox image runtime checks passed")
'

  # One request through the real entry point, as ContainerRunner sends it. The engine is a stub
  # that repeats the prompt. Both containers share one network namespace, which has only loopback.
  engine="alp-validation-engine-$$"
  trap 'docker rm --force "$engine" >/dev/null 2>&1 || true' EXIT
  "${run[@]}" --detach --name "$engine" --entrypoint python "$image" -c '
import json
from http.server import BaseHTTPRequestHandler, HTTPServer

class Engine(BaseHTTPRequestHandler):
    def reply(self, body):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps(body).encode())

    def do_GET(self):
        self.reply({"data": [{"id": "stub"}]})

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        message = {"role": "assistant", "content": "echo: " + request["messages"][-1]["content"]}
        self.reply({"choices": [{"message": message, "finish_reason": "stop"}]})

HTTPServer(("127.0.0.1", 8080), Engine).serve_forever()
' >/dev/null
  docker exec "$engine" python -c '
import socket, time
for attempt in range(60):
    try:
        socket.create_connection(("127.0.0.1", 8080), 1).close()
        break
    except OSError:
        time.sleep(0.5)
else:
    raise SystemExit("the stub engine did not start")
'
  answer="$(printf '%s' '{"prompt": "ping", "agent_id": "simple", "model": "stub"}' |
    docker run --rm --interactive ${platform_args[@]+"${platform_args[@]}"} \
      --network "container:$engine" "$image")"
  printf '%s' "$answer" | "${run[@]}" --interactive --entrypoint python "$image" -c '
import sys
from alp.sandbox.runner import ContainerRunner
result = ContainerRunner._parse_output(sys.stdin.read())
assert result["content"] == "echo: ping" and result["error"] is False, result
print("Sandbox entry point answered one request:", result["content"])
'
else
  "${run[@]}" --env NVIDIA_DISABLE_REQUIRE=true "$image" --version
  "${run[@]}" --entrypoint python "$image" -c '
import os, sys
from pathlib import Path
import datasets, lxml.etree, alp_rust
assert (3, 11) <= sys.version_info[:2] < (3, 14)
assert sys.prefix == "/opt/alp/venv"
assert os.getuid() != 0
assert os.access(Path.home(), os.W_OK)
print("GPU image Python/native runtime checks passed without GPU hardware")
'
fi
