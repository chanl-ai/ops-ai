"""Python on WASM: CPython 3.12 compiled to WASI, run by wasmtime with a memory cap, a time limit and no network.

The guest's only channel out is its stdin and stdout, two fifos in the run's own directory. The prelude reads one
request line (source, entry, input); `ops.call` writes a call line and blocks reading the answer; the run ends with one
result or error line. CPython in WASI cannot call host functions without ctypes, so the pipes are the bridge. WASI
preview 1 has no sockets, the guest's environment is empty, its only directory is the run's, read-only and deleted after
it, its prints are a bounded tail in memory, and a wait in the host (a sleep) is refused."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import select
import shutil
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypedDict, cast

from wasmtime import Config, Engine, ExitTrap, FuncType, Linker, Module, Store, Trap, ValType, WasiConfig

from ops_service_kit.http import JsonValue
from ops_service_kit.settings import RunnerWaits

from .domain import CallAnswer, CallReply, Failure, Limits, RunResult, failure


def _no_calls(_tool: str, _args: dict[str, JsonValue]) -> CallReply:
    return {"ok": False, "error": failure("calls_unavailable", "This run cannot call tools.")}


LOG_CAP = 8192
OUTPUT_CAP = 1 << 20
# WASI's `nosys`. The epoch limit stops only running code, so a guest parked in a host wait (`poll_oneoff`: a sleep, a
# select) would outlive its run, holding its thread and memory outside `runner_concurrency`. Waits are refused instead.
_NOSYS = 52

# What the guest runs first: reads the request, gives the function `ops`, and writes one result line (guest.py).
PRELUDE = (Path(__file__).parent / "guest.py").read_text()


# Run once in the guest: the standard-library modules this build imports. A module the WASI build leaves out, or one
# that cannot load there, is dropped. The skipped ones open windows or print when imported.
IMPORTS_PROBE = """
def main(_):
    import importlib, sys
    found = []
    for name in sorted(sys.stdlib_module_names):
        if name.startswith("_") or name in ("antigravity", "this", "idlelib", "tkinter", "turtle", "turtledemo"):
            continue
        try:
            importlib.import_module(name)
        except BaseException:
            continue
        found.append(name)
    return found
"""


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


class WasmPython:
    """One engine and one compiled module for the process; each run gets its own store, directory and pipes.

    `waits` (settings.runner_waits): a run's time limit is counted in epoch ticks on its own store, so overlapping
    runs on the one engine each keep their own limit; a per-run timer advancing the shared epoch would stop every run
    in flight. The host's pipe waits are joins on the guest's thread, so each ends at once when the guest ends."""

    def __init__(self, wasm: Path, *, sha256: str, compiled_dir: Path, waits: RunnerWaits) -> None:
        if not wasm.is_file():
            raise SystemExit(f"The runner's Python build is missing at {wasm}: run `make runner-wasm`.")
        if (found := sha256_of(wasm)) != sha256:
            raise SystemExit(f"The runner's Python build at {wasm} has SHA-256 {found}, not the pinned {sha256}.")
        self.waits = waits
        cfg = Config()
        cfg.epoch_interruption = True
        # wasmtime's compiled-module cache, in a directory the service owns: a systemd unit has no writable home.
        compiled_dir.mkdir(parents=True, exist_ok=True)
        toml = compiled_dir / "wasmtime-cache.toml"
        toml.write_text(f'[cache]\ndirectory = "{compiled_dir}"\n')
        cfg.cache = str(toml)
        self.engine = Engine(cfg)
        self.module: Module = Module.from_file(self.engine, str(wasm))  # pyright: ignore[reportUnknownMemberType]
        self._stop = threading.Event()
        self._imports: list[str] | None = None
        self._imports_lock = threading.Lock()
        threading.Thread(target=self._tick, daemon=True, name="wasm-epoch").start()

    def _tick(self) -> None:
        while not self._stop.wait(timeout=self.waits.tick_s):
            self.engine.increment_epoch()

    def close(self) -> None:
        self._stop.set()

    def importable(self) -> list[str]:
        """The top-level modules a function may import, read from the guest once and kept for the process."""
        with self._imports_lock:
            if self._imports is None:
                result = self.run(IMPORTS_PROBE, "main", None, Limits(memory_mb=256, time_s=30, calls=0), _no_calls)
                if not result.ok or not isinstance(result.output, list):
                    raise RuntimeError(f"the imports probe failed: {result.error}")
                self._imports = [str(m) for m in cast(list[Any], result.output)]
            return self._imports

    def run(self, source: str, entry: str, input: Any, limits: Limits, answer: CallAnswer) -> RunResult:
        """Runs `entry(input)` from `source`. Each `ops.call` is handed to `answer` on this thread, which blocks the
        guest until it returns; the call limit is counted here, so the guest cannot raise it."""
        started = time.monotonic()
        work = Path(tempfile.mkdtemp(prefix="ops-run-"))
        try:
            return _Run(self, work, started, limits, answer).execute(source, entry, input)
        finally:
            shutil.rmtree(work, ignore_errors=True)


class _Request(TypedDict):
    """The one line the guest reads first (guest.py)."""

    source: str
    entry: str
    input: JsonValue


@dataclass
class _Ended:
    """How the guest's thread ended: its exit code, the trap that stopped it, or what kept it from starting."""

    exit: int | None = None
    trap: str | None = None
    setup: str | None = None


class _Run:
    """One run's directory, pipes and guest thread, and the conversation with the guest over them."""

    def __init__(self, runtime: WasmPython, work: Path, started: float, limits: Limits, answer: CallAnswer) -> None:
        self.runtime = runtime
        self.work = work
        self.started = started
        self.limits = limits
        self.answer = answer
        self.app = work / "app"
        self.stdin, self.stdout = (str(work / n) for n in ("in", "out"))
        # The log is the last LOG_CAP bytes the guest printed, kept in memory: a file would let it fill the disk.
        self.log = bytearray()
        self.ended = _Ended()

    def _print(self, data: bytes) -> None:
        self.log.extend(data)
        del self.log[:-LOG_CAP]

    def _guest(self) -> None:
        store = Store(self.runtime.engine)
        try:
            store.set_limits(memory_size=self.limits.memory_mb << 20)
            store.set_epoch_deadline(max(1, round(self.limits.time_s / self.runtime.waits.tick_s)))
            wasi = WasiConfig()
            wasi.argv = ["python", "-I", "-S", "/app/main.py"]
            # Read-only, so a function cannot write files to the runner's disk; it holds only the prelude.
            wasi.preopen_dir(str(self.app), "/app", fs_mutable=False)
            wasi.stdin_file = self.stdin
            wasi.stdout_file = self.stdout
            wasi.stderr_custom = self._print
            store.set_wasi(wasi)
            linker = Linker(self.runtime.engine)
            linker.define_wasi()
            linker.allow_shadowing = True
            # A fresh type each time: define_func takes ownership of it, and a shared one aborts the next run.
            wait = FuncType([ValType.i32()] * 4, [ValType.i32()])
            linker.define_func("wasi_snapshot_preview1", "poll_oneoff", wait, lambda *_: _NOSYS)
            instance = linker.instantiate(store, self.runtime.module)
            start: Callable[..., Any] = instance.exports(store)["_start"]  # pyright: ignore[reportAssignmentType]
            start(store)
        except ExitTrap as e:
            self.ended.exit = e.code
        except Trap as e:
            self.ended.trap = str(e)
        except Exception as e:  # a wasmtime error before the guest starts
            self.ended.setup = f"{type(e).__name__}: {e}"
        finally:
            # Dropping the store closes the guest's ends of the pipes, so the host's reads see end of file.
            del store

    def execute(self, source: str, entry: str, input: Any) -> RunResult:
        self.app.mkdir()
        (self.app / "main.py").write_text(PRELUDE)
        os.mkfifo(self.stdin)
        os.mkfifo(self.stdout)
        thread = threading.Thread(target=self._guest, daemon=True, name="wasm-guest")
        thread.start()
        # A fifo's open blocks until the other end opens. Non-blocking opens keep a guest that dies during set-up from
        # hanging the host.
        out_fd = os.open(self.stdout, os.O_RDONLY | os.O_NONBLOCK)
        deadline = self.started + self.limits.time_s + self.runtime.waits.grace_s
        in_fd = _open_writer(self.stdin, thread, self.runtime.waits.open_poll_s, deadline)
        result = RunResult(ok=False, create_ms=self._ms())
        try:
            if in_fd is not None:
                _write(in_fd, {"source": source, "entry": entry, "input": input})
            self._converse(result, thread, out_fd, in_fd, deadline)
        finally:
            if in_fd is not None:
                os.close(in_fd)
            thread.join(timeout=self.runtime.waits.grace_s)
            os.close(out_fd)
        if not result.ok and result.error is None:
            result.error = self._why(thread)
        result.log = self.log.decode(errors="replace")
        result.execute_ms = self._ms() - result.create_ms
        return result

    def _converse(
        self, result: RunResult, thread: threading.Thread, out_fd: int, in_fd: int | None, deadline: float
    ) -> None:
        buf = bytearray()
        while (left := deadline - time.monotonic()) > 0:
            readable, _, _ = select.select([out_fd], [], [], min(left, 0.2))
            if not readable:
                if not thread.is_alive():
                    return
                continue
            chunk: bytes = os.read(out_fd, 65536)
            if not chunk:
                if not thread.is_alive():
                    return
                # No writer: the guest has not opened stdout, or closed it and is ending.
                thread.join(timeout=self.runtime.waits.read_poll_s)
                continue
            buf.extend(chunk)
            if len(buf) > OUTPUT_CAP:
                result.error = failure("output_too_large", "The function wrote more than 1 MB at once.")
                return
            while (end := buf.find(b"\n")) >= 0:
                line = bytes(buf[:end])
                del buf[: end + 1]
                try:
                    msg: JsonValue = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(msg, dict):
                    continue
                if "call" in msg:
                    reply = self._call(result, str(msg["call"]), msg.get("args"))
                    if in_fd is not None:
                        _write(in_fd, reply)
                elif "result" in msg:
                    result.ok, result.output = True, msg["result"]
                    return
                elif "error" in msg:
                    error = msg["error"] if isinstance(msg["error"], dict) else {}
                    result.error = failure(str(error.get("code")), str(error.get("message")))
                    return

    def _call(self, result: RunResult, tool: str, args: JsonValue) -> CallReply:
        result.calls += 1
        if result.calls > self.limits.calls:
            reply: CallReply = {
                "ok": False,
                "error": failure("call_limit", f"At most {self.limits.calls} calls per run."),
            }
        elif not isinstance(args, dict):
            reply = {"ok": False, "error": failure("invalid_input", "A call's arguments are an object.")}
        else:
            reply = self.answer(tool, args)
        error = reply.get("error")
        result.trace.append({"tool": tool, "ok": bool(reply.get("ok")), "code": error["code"] if error else None})
        return reply

    def _why(self, thread: threading.Thread) -> Failure:
        trap = self.ended.trap or ""
        if "interrupt" in trap or thread.is_alive() or time.monotonic() >= self.started + self.limits.time_s:
            return failure("time_limit", f"The function ran past its {self.limits.time_s:g} s limit.")
        why = trap or self.ended.setup or f"exit {self.ended.exit}"
        return failure("runner_error", str(why).splitlines()[0][:300])

    def _ms(self) -> int:
        return int((time.monotonic() - self.started) * 1000)


def _open_writer(path: str, thread: threading.Thread, poll_s: float, deadline: float) -> int | None:
    """The host's end of the guest's stdin, once the guest opens its own; None when the guest ends first or the run's
    deadline passes, so a guest stuck in set-up cannot hold the host."""
    while True:
        try:
            return os.open(path, os.O_WRONLY | os.O_NONBLOCK)
        except OSError:  # ENXIO: the guest has not opened its stdin yet
            if not thread.is_alive() or time.monotonic() >= deadline:
                return None
            thread.join(timeout=poll_s)


def _write(fd: int, msg: _Request | CallReply) -> None:
    os.set_blocking(fd, True)
    # A broken pipe means the guest ended; its outcome is read from the trap.
    with contextlib.suppress(BrokenPipeError):
        os.write(fd, (json.dumps(msg) + "\n").encode())
