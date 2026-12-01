"""T-028 loopback sidecar CLI with ephemeral-port readiness handshake.

Usage (the Electron main process supplies a fresh token in the environment):

    python -m desktop --port 0 --ready-file <temp.json>

The legacy ``uvicorn app:app`` and bat/dev entry points remain supported.  This
CLI never generates a token or falls back to unauthenticated desktop listening.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
import tempfile
from pathlib import Path
from typing import Any, Optional, Sequence

try:  # uvicorn/fastapi live in `runtime\server` only: the bundled slim python
    import uvicorn  # must still be able to run --check-json/--plan-json/--install.
except ImportError:  # pragma: no cover - clean-machine bundled runtime
    uvicorn = None  # type: ignore[assignment]

SERVER_DIR = Path(__file__).resolve().parent
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

LOGGER = logging.getLogger("studyhack.desktop")
HOST = "127.0.0.1"


def _server_base() -> Any:
    """`uvicorn.Server` when the sidecar env exists, else a plain object."""
    return uvicorn.Server if uvicorn is not None else object


def _port(value: str) -> int:
    try:
        port = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("port must be an integer") from exc
    if not 0 <= port <= 65535:
        raise argparse.ArgumentTypeError("port must be between 0 and 65535")
    return port


def write_ready_file(path: Path, port: int) -> None:
    """Atomically publish only ``{"port": actual_port}``; never include a token."""
    target = Path(path)
    fd, temporary = tempfile.mkstemp(
        prefix=".{0}.".format(target.name), suffix=".tmp", dir=str(target.parent)
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            json.dump({"port": int(port)}, handle, separators=(",", ":"))
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


class ReadyServer(_server_base()):  # type: ignore[misc,valid-type]
    """Write readiness after lifespan startup and the actual loopback bind."""

    def __init__(self, config: uvicorn.Config, ready_file: Optional[Path]):
        super().__init__(config)
        self.ready_file = ready_file
        self.ready_written = False

    async def startup(self, sockets: Optional[list] = None) -> None:
        await super().startup(sockets=sockets)
        if not self.started or self.ready_file is None:
            return
        try:
            port = self.bound_port()
            write_ready_file(self.ready_file, port)
            self.ready_written = True
        except Exception:
            # A failed handshake must not leave the Runner alive.
            self.should_exit = True
            await self.lifespan.shutdown()
            raise

    def bound_port(self) -> int:
        for server in self.servers:
            for sock in server.sockets or ():
                address = sock.getsockname()
                if isinstance(address, tuple) and len(address) >= 2:
                    return int(address[1])
        raise RuntimeError("the loopback listener did not expose its bound port")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="studyHack T-028 loopback desktop sidecar")
    parser.add_argument("--port", type=_port, default=8000, help="loopback port (0 = ephemeral)")
    parser.add_argument("--ready-file", type=Path, help="temporary JSON readiness handshake")
    parser.add_argument("--web-dist", type=Path, help="built web/dist directory to serve")
    setup = parser.add_argument_group(
        "T-034 first-run setup (read-only, no sidecar, no token required)"
    )
    setup.add_argument(
        "--check-json",
        action="store_true",
        help="print the T-034 environment report as JSON and exit",
    )
    setup.add_argument(
        "--plan-json",
        action="store_true",
        help="print the T-035 read-only install plan as JSON and exit",
    )
    setup.add_argument(
        "--install",
        action="store_true",
        help="run the T-035 consented installer (requires --plan-id and --accepted)",
    )
    setup.add_argument("--plan-id", default="", help="plan id echoed from --plan-json")
    setup.add_argument(
        "--accepted",
        action="store_true",
        help="explicit user consent for dependency install and model download",
    )
    setup.add_argument(
        "--runtime-root",
        type=Path,
        help="runtime venv root (default %%APPDATA%%\\studyHack\\runtime)",
    )
    setup.add_argument(
        "--models-dir",
        type=Path,
        help=(
            "explicit model root (install layout: <install>\\models); "
            "default <data-dir>\\models"
        ),
    )
    setup.add_argument("--python", type=Path, help="bundled python executable")
    setup.add_argument(
        "--steps",
        default="",
        help="comma separated step subset (per-workflow download)",
    )
    setup.add_argument(
        "--allow-patterns",
        default="",
        help="diagnostic only: restrict model download to these glob patterns",
    )
    setup.add_argument(
        "--data-dir",
        type=Path,
        help="data directory used by --check-json/--plan-json/--install",
    )
    return parser


def _setup_mode_exit_code(args: argparse.Namespace) -> Optional[int]:
    """Bridge the T-034/T-035 setup CLI without touching the sidecar contract.

    The check must be able to run *before* a sidecar (and therefore before any
    token/ready-file handshake) exists, so this is the sidecar CLI's passthrough
    to ``desktop_check`` rather than a new HTTP route.  ``--check-json`` stays
    read-only; ``--plan-json`` is the read-only plan; ``--install`` is the
    consented executor and writes nothing without ``--accepted``.
    """
    if not (args.check_json or args.plan_json or args.install):
        return None
    import desktop_check  # same directory; no model imports

    argv: list = ["--json" if args.check_json else ("--install" if args.install else "--plan")]
    if args.data_dir is not None:
        argv.extend(["--data-dir", str(args.data_dir)])
    # T-037: the runtime root also feeds the check report (python_runtime
    # wording + additive disk_preflight), so forward it for --check-json too.
    if args.runtime_root is not None:
        argv.extend(["--runtime-root", str(args.runtime_root)])
    # T-040: same pass-through for the explicit model root -- the sidecar never
    # guesses a default, so an absent flag keeps desktop_check's own fallback.
    if args.models_dir is not None:
        argv.extend(["--models-dir", str(args.models_dir)])
    if args.plan_json or args.install:
        if args.python is not None:
            argv.extend(["--python", str(args.python)])
        if args.steps:
            argv.extend(["--steps", args.steps])
    if args.install:
        argv.extend(["--plan-id", args.plan_id])
        if args.accepted:
            argv.append("--accepted")
        if args.allow_patterns:
            argv.extend(["--allow-patterns", args.allow_patterns])
    return desktop_check.main(argv)


async def _serve(server: ReadyServer, application) -> int:
    try:
        await server.serve()
    except SystemExit as exc:
        return int(exc.code or 0)
    except KeyboardInterrupt:
        return 0
    except Exception as exc:
        # Exception text can contain environment values; log only its type.
        LOGGER.error("desktop sidecar failed (%s)", type(exc).__name__)
        return 1
    return 1 if application.state.shutdown_failed else 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    setup_code = _setup_mode_exit_code(args)
    if setup_code is not None:
        return setup_code
    if uvicorn is None:
        # Point the shell back at the wizard instead of raising an ImportError.
        LOGGER.error("desktop sidecar requires runtime\\server (uvicorn missing)")
        return 1
    try:
        # Imported here, not at module import: `api.*` needs fastapi, which the
        # bundled python lacks; the setup modes above must not depend on it.
        from api.desktop import desktop_token_from_env
        from api.deps import configure_project_root

        # Validate before importing/constructing the app or binding a socket.
        token = desktop_token_from_env()
        configure_project_root()
        from app import create_app

        application = create_app(
            desktop_token=token,
            web_dist=args.web_dist,
            runner_stopper=None,
        )
        config = uvicorn.Config(
            application,
            host=HOST,
            port=args.port,
            workers=1,
            loop="asyncio",
            http="h11",
            access_log=False,
            log_level="info",
        )
        server = ReadyServer(config, args.ready_file)
        application.state.shutdown_callback = lambda: setattr(server, "should_exit", True)
        return asyncio.run(_serve(server, application))
    except SystemExit:
        raise
    except KeyboardInterrupt:
        return 0
    except Exception as exc:
        LOGGER.error("desktop sidecar startup failed (%s)", type(exc).__name__)
        return 1


if __name__ == "__main__":
    sys.exit(main())
