# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Serve a Responses-API endpoint on Vertex AI for the Codex executor."""

from __future__ import annotations

import argparse
import json
import os
import secrets
import socket
import sys
from pathlib import Path

from tackle import config

LITELLM_CONFIG = """model_list:
  - model_name: {model}
    litellm_params:
      model: vertex_ai/{model}
      vertex_project: os.environ/GOOGLE_CLOUD_PROJECT
      vertex_location: os.environ/GOOGLE_CLOUD_LOCATION
litellm_settings:
  drop_params: true
general_settings:
  master_key: os.environ/TACKLE_BRIDGE_KEY
"""


def _free_port(host: str) -> int:
    with socket.socket() as s:
        s.bind((host, 0))
        return s.getsockname()[1]


_LOOPBACK = ("127.0.0.1", "localhost", "::1")
_ANY = ("0.0.0.0", "::", "")


def _write_private(path: Path, text: str) -> None:
    """Replace `path` with `text`, owner-readable only from the first byte (it holds the key)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.unlink(missing_ok=True)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


def _local_url(host: str, port: int) -> str:
    """The URL this host uses to reach the bridge: loopback when bound to every interface or
    to loopback, otherwise the specific address it is bound to."""
    if host in _ANY or host in _LOOPBACK:
        return f"http://127.0.0.1:{port}/v1"
    return f"http://[{host}]:{port}/v1" if ":" in host else f"http://{host}:{port}/v1"


def _endpoint(path: Path, host: str, port: int) -> dict:
    """Reuse the saved port and key, so the Codex config written by setup stays valid."""
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        saved = {}
    endpoint = {
        "port": port or saved.get("port") or _free_port(host),
        "key": saved.get("key") or secrets.token_urlsafe(24),
    }
    _write_private(path, json.dumps(endpoint) + "\n")
    return endpoint


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--model", default=config.SOLVER_MODEL_CX, help="Vertex model ID to serve")
    p.add_argument(
        "--host",
        default="127.0.0.1",
        help=(
            "interface to bind (default loopback). WorkBuddy containers need an address they "
            "can reach: prefer the Docker bridge address (e.g. 172.17.0.1) over 0.0.0.0, which "
            "exposes this Vertex-credentialed proxy on every interface behind one key"
        ),
    )
    p.add_argument("--port", type=int, default=0, help="default: the saved port, else a free one")
    args = p.parse_args(argv)

    litellm = Path(sys.executable).with_name("litellm")
    if not litellm.is_file():
        p.exit(1, "LiteLLM is not installed; run: uv pip install -e '.[render,bridge]'\n")
    if not config.VERTEX_PROJECT:
        p.exit(1, "Set GOOGLE_CLOUD_PROJECT in .env\n")

    root = config.DEPENDENCIES / "codex"
    endpoint = _endpoint(root / "bridge.json", args.host, args.port)
    port = endpoint["port"]
    litellm_config = root / "bridge.yaml"
    litellm_config.write_text(LITELLM_CONFIG.format(model=args.model), encoding="utf-8")

    if args.host in _ANY:
        print(
            "WARNING: binding to every interface; anything that can reach this machine and "
            "holds the key can spend your Vertex quota. Prefer the Docker bridge address.",
            file=sys.stderr,
            flush=True,
        )
    settings = {
        "TACKLE_CODEX_BASE_URL": _local_url(args.host, port),
        "TACKLE_CODEX_API_KEY": endpoint["key"],
        "TACKLE_CODEX_MODEL": args.model,
    }
    if args.host not in _LOOPBACK:
        settings["TACKLE_CODEX_CONTAINER_URL"] = f"http://host.docker.internal:{port}/v1"
    # The key goes to an owner-only file, not the terminal (scrollback, logs, screen shares).
    settings_file = root / "bridge.env"
    _write_private(settings_file, "".join(f"{k}={v}\n" for k, v in settings.items()))
    print(f"Append {settings_file} to .env, then run tackle-setup <bench> --substrate cx:")
    print(f"  cat {settings_file} >> .env")
    shown = {**settings, "TACKLE_CODEX_API_KEY": "<in that file>"}
    print("\n".join(f"  {name}={value}" for name, value in shown.items()), flush=True)

    env = {
        **os.environ,
        "TACKLE_BRIDGE_KEY": endpoint["key"],
        "GOOGLE_CLOUD_PROJECT": config.VERTEX_PROJECT,
        "GOOGLE_CLOUD_LOCATION": config.VERTEX_REGION,
    }
    command = [str(litellm), "--config", str(litellm_config), "--host", args.host]
    os.execve(str(litellm), [*command, "--port", str(port)], env)


if __name__ == "__main__":
    raise SystemExit(main())
