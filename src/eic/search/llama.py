"""Bundled llama.cpp embedding server: download (pinned build, SHA256), start, reuse, stop.

Files live under the EIC install folder (``EIC_HOME``, default: the source checkout):
``runtime/<variant>/`` holds a llama-server build, ``models/`` the GGUF, and
``runtime/server.json`` records the running server (pid, port, last use). A watcher process
(``python -m eic.search.llama --watch``) stops the server after ``idle_minutes`` unused.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import platform
import shutil
import socket
import subprocess
import sys
import tarfile
import time
import urllib.error
import urllib.request
import zipfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

LLAMA_BUILD = "b13516"
RELEASE_URL = f"https://github.com/ggml-org/llama.cpp/releases/download/{LLAMA_BUILD}/"


@dataclass(frozen=True)
class Asset:
    """One downloadable file with its pinned SHA256 and size."""

    name: str
    url: str
    sha256: str
    size: int


def _rel(name: str, sha: str, size: int) -> Asset:
    return Asset(name, RELEASE_URL + name, sha, size)


# (platform, variant) -> llama-server build. Only win-x64 is verified; the others are listed
# so the same code paths work there (SHA256 from the GitHub release; the macOS build uses
# Metal). Each platform tries Vulkan first, then CPU.
RUNTIMES: dict[tuple[str, str], Asset] = {
    ("win-x64", "vulkan"): _rel(
        f"llama-{LLAMA_BUILD}-bin-win-vulkan-x64.zip",
        "f158be1e071f2188400c9756b06ffe0992442aedb1ac001241acbaad0df7cfeb",
        31045097,
    ),
    ("win-x64", "cpu"): _rel(
        f"llama-{LLAMA_BUILD}-bin-win-cpu-x64.zip",
        "a8aa31500ff71da837b6ce96bdebccb782f6b4cded65f0f2c5008ad196cc288e",
        27718268,
    ),
    ("win-arm64", "vulkan"): _rel(
        f"llama-{LLAMA_BUILD}-bin-win-vulkan-arm64.zip",
        "e2f608ab827f0278340ed208ba73539282b82d8143f439d0fec5033a752a71bc",
        19227300,
    ),
    ("win-arm64", "cpu"): _rel(
        f"llama-{LLAMA_BUILD}-bin-win-cpu-arm64.zip",
        "7c90a3db1a6362ef416401476f22d48376ba00013a831589ea62c4cd0f082dc8",
        15551416,
    ),
    ("linux-x64", "vulkan"): _rel(
        f"llama-{LLAMA_BUILD}-bin-ubuntu-vulkan-x64.tar.gz",
        "90301bfea3967839f8dc0f30e178f48bbe461445bcb3ef970258f85df201ad4a",
        29361180,
    ),
    ("linux-x64", "cpu"): _rel(
        f"llama-{LLAMA_BUILD}-bin-ubuntu-x64.tar.gz",
        "134b9f01012e0fc317a8cea0bf80dc5702a6a1869253f76d30568a967a64e645",
        24790149,
    ),
    ("linux-arm64", "vulkan"): _rel(
        f"llama-{LLAMA_BUILD}-bin-ubuntu-vulkan-arm64.tar.gz",
        "2170492ba9dd5f650a00e243e5749aff37066cda741e593a25bf5ad791c76ec8",
        24744649,
    ),
    ("linux-arm64", "cpu"): _rel(
        f"llama-{LLAMA_BUILD}-bin-ubuntu-arm64.tar.gz",
        "a3acc2f831755f8663639a36e9efa185e47755a89a51da02fcb235910a842537",
        20194322,
    ),
    ("macos-arm64", "cpu"): _rel(
        f"llama-{LLAMA_BUILD}-bin-macos-arm64.tar.gz",
        "f2ebde5a7b1cd9288923478b7c59a093a38b40d92b249a669a16cb592d62e260",
        17857971,
    ),
}
MODEL = Asset(
    "Qwen3-Embedding-0.6B-Q8_0.gguf",
    "https://huggingface.co/Qwen/Qwen3-Embedding-0.6B-GGUF/resolve/main/"
    "Qwen3-Embedding-0.6B-Q8_0.gguf",
    "06507c7b42688469c4e7298b0a1e16deff06caf291cf0a5b278c308249c3e439",
    639150592,
)
MODEL_ID = "llamacpp:Qwen3-Embedding-0.6B-Q8_0"
VARIANTS = ("vulkan", "cpu")
SERVER_ARGS = ["--embedding", "--pooling", "last", "-c", "8192", "-b", "8192", "-ub", "8192"]
HEALTH_TIMEOUT_S = 90.0
WATCH_INTERVAL_S = 30.0
MARKER = ".eic_asset"
SERVER_IMAGE = "llama-server"  # executable name checked before killing a recorded pid


class LlamaError(RuntimeError):
    """Download, verification or server start failed."""


# --- locations ------------------------------------------------------------------------
def home() -> Path:
    """The EIC install folder: ``$EIC_HOME`` or the checkout this module runs from."""
    env = os.environ.get("EIC_HOME")
    return Path(env).resolve() if env else Path(__file__).resolve().parents[3]


def runtime_dir() -> Path:
    return home() / "runtime"


def models_dir() -> Path:
    return home() / "models"


def model_path() -> Path:
    return models_dir() / MODEL.name


def state_path() -> Path:
    return runtime_dir() / "server.json"


def platform_key() -> str:
    """``win-x64`` / ``linux-x64`` / ``macos-arm64`` (others: ``<system>-<machine>``)."""
    system = {"Windows": "win", "Linux": "linux", "Darwin": "macos"}.get(
        platform.system(), platform.system().lower()
    )
    machine = platform.machine().lower()
    arch = {"amd64": "x64", "x86_64": "x64", "arm64": "arm64", "aarch64": "arm64"}.get(
        machine, machine
    )
    return f"{system}-{arch}"


def variants_for(key: str | None = None) -> list[str]:
    """Variants available for this platform, in the order they are tried."""
    k = key or platform_key()
    return [v for v in VARIANTS if (k, v) in RUNTIMES]


def server_exe(variant: str) -> Path | None:
    """The installed llama-server of ``variant``, or None."""
    d = runtime_dir() / variant
    if not d.is_dir():
        return None
    name = "llama-server.exe" if os.name == "nt" else "llama-server"
    hits = sorted(d.rglob(name), key=lambda p: len(p.parts))
    return hits[0] if hits else None


def installed_variants() -> list[str]:
    return [v for v in variants_for() if server_exe(v) is not None]


def is_installed() -> bool:
    """A server build and the model are present (not re-hashed: ``pull`` verifies)."""
    return bool(installed_variants()) and model_path().is_file()


# --- download ---------------------------------------------------------------------------
Progress = Callable[[str], None]


def _say(progress: Progress | None, msg: str) -> None:
    if progress is not None:
        progress(msg)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


DOWNLOAD_TRIES = 3  # http(s) only; waits 1 s, 2 s between tries
SOURCE_ENV = "EIC_MODEL_SOURCE"  # a folder with the asset files (same as `--from`)


def asset_url(asset: Asset) -> str:
    """``asset.url`` with a mirror applied: ``EIC_LLAMA_BASE_URL`` replaces the llama.cpp
    release folder, ``HF_ENDPOINT`` replaces ``https://huggingface.co``."""
    base = os.environ.get("EIC_LLAMA_BASE_URL", "").strip()
    if base and asset.url.startswith(RELEASE_URL):
        return base.rstrip("/") + "/" + asset.url[len(RELEASE_URL) :]
    hf = os.environ.get("HF_ENDPOINT", "").strip()
    if hf and asset.url.startswith("https://huggingface.co/"):
        return hf.rstrip("/") + asset.url[len("https://huggingface.co") :]
    return asset.url


def _fetch_once(url: str, part: Path, asset: Asset, progress: Progress | None) -> None:
    """Append to ``part`` from ``url``; resume with a Range request when ``part`` has data."""
    have = part.stat().st_size if part.is_file() else 0
    headers = {"User-Agent": "eic-model-pull"}
    resumable = have > 0 and url.startswith(("http://", "https://"))
    if resumable:
        headers["Range"] = f"bytes={have}-"
    else:
        have = 0  # cannot resume (no data, or not http): rewrite the part file
    req = urllib.request.Request(url, headers=headers)
    try:
        resp_cm = urllib.request.urlopen(req, timeout=60)  # noqa: S310
    except urllib.error.HTTPError as e:
        if e.code == 416 and have:  # nothing left to send: the file is complete (or bad)
            return
        raise
    with resp_cm as resp:
        if resumable and getattr(resp, "status", None) != 206:
            have = 0  # the server ignored Range: start over
        got = have
        next_report = (got / asset.size) // 0.25 * 0.25 + 0.25 if asset.size else 1.0
        with part.open("ab" if have else "wb") as out:
            while True:
                chunk = resp.read(1 << 20)
                if not chunk:
                    break
                out.write(chunk)
                got += len(chunk)
                if asset.size and got / asset.size >= next_report:
                    _say(progress, f"  {asset.name}: {got * 100 // asset.size}%")
                    next_report += 0.25


def _retryable(e: Exception) -> bool:
    if isinstance(e, urllib.error.HTTPError):
        return e.code in (408, 429) or e.code >= 500
    return isinstance(e, urllib.error.URLError | OSError)


def download(
    asset: Asset, dest: Path, progress: Progress | None = None, source: Path | None = None
) -> Path:
    """Fetch ``asset`` to ``dest`` (via ``dest.part``) and check its SHA256.

    ``source`` (or ``$EIC_MODEL_SOURCE``): a folder holding a file named ``asset.name``,
    copied instead of downloaded. Over http(s) a failed transfer is retried and resumed from
    the ``.part`` file; mirrors come from ``asset_url``."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    src_dir = source or (Path(os.environ[SOURCE_ENV]) if os.environ.get(SOURCE_ENV) else None)
    local = src_dir / asset.name if src_dir is not None else None
    if local is not None and local.is_file():
        _say(progress, f"  {asset.name}: copying from {local.parent}")
        try:
            shutil.copyfile(local, part)
        except OSError as e:
            part.unlink(missing_ok=True)
            raise LlamaError(f"cannot copy {local}: {e}") from e
        where = str(local)
    else:
        url = asset_url(asset)
        where = url
        tries = DOWNLOAD_TRIES if url.startswith(("http://", "https://")) else 1
        for attempt in range(tries):
            try:
                _fetch_once(url, part, asset, progress)
                break
            except (urllib.error.URLError, OSError) as e:
                if attempt + 1 >= tries or not _retryable(e):
                    if not url.startswith(("http://", "https://")):
                        part.unlink(missing_ok=True)
                    raise LlamaError(
                        f"download of {url} failed: {e} (run the same command again to resume; "
                        f"a mirror can be set with EIC_LLAMA_BASE_URL / HF_ENDPOINT, or files "
                        f"downloaded elsewhere installed with --from <folder>)"
                    ) from e
                _say(progress, f"  {asset.name}: {e}; retrying")
                time.sleep(2**attempt)
    digest = sha256_file(part)
    if digest != asset.sha256:
        part.unlink(missing_ok=True)
        raise LlamaError(
            f"SHA256 mismatch for {asset.name} from {where}: expected {asset.sha256}, got {digest}"
        )
    os.replace(part, dest)
    return dest


def _extract(archive: Path, dest: Path) -> None:
    if archive.name.endswith(".zip"):
        with zipfile.ZipFile(archive) as z:
            for m in z.namelist():
                target = (dest / m).resolve()
                if not target.is_relative_to(dest.resolve()):
                    raise LlamaError(f"unsafe path in {archive.name}: {m}")
            z.extractall(dest)
    else:
        with tarfile.open(archive) as t:
            t.extractall(dest, filter="data")
    if os.name != "nt":
        for p in dest.rglob("llama-server"):
            p.chmod(0o755)


def pull_runtime(
    variant: str, progress: Progress | None = None, source: Path | None = None
) -> Path:
    """Install the ``variant`` build (re-run: only verify the recorded SHA256)."""
    asset = RUNTIMES.get((platform_key(), variant))
    if asset is None:
        raise LlamaError(f"no {variant} llama-server build for {platform_key()}")
    d = runtime_dir() / variant
    marker = d / MARKER
    exe = server_exe(variant)
    if exe is not None and marker.is_file() and marker.read_text().strip() == asset.sha256:
        _say(progress, f"{variant}: ok ({asset.name})")
        return exe
    _say(progress, f"{variant}: downloading {asset.name} ({asset.size / 1e6:.0f} MB)")
    if d.exists():
        shutil.rmtree(d)
    d.mkdir(parents=True)
    archive = download(asset, runtime_dir() / asset.name, progress, source)
    try:
        _extract(archive, d)
    finally:
        archive.unlink(missing_ok=True)
    exe = server_exe(variant)
    if exe is None:
        raise LlamaError(f"{asset.name} has no llama-server")
    marker.write_text(asset.sha256 + "\n")
    return exe


def pull_model(progress: Progress | None = None, source: Path | None = None) -> Path:
    """Install the GGUF (re-run: re-hash the existing file)."""
    dest = model_path()
    if dest.is_file():
        if sha256_file(dest) == MODEL.sha256:
            _say(progress, f"model: ok ({MODEL.name})")
            return dest
        _say(progress, f"model: {MODEL.name} is corrupt, downloading again")
        dest.unlink()
    _say(progress, f"model: downloading {MODEL.name} ({MODEL.size / 1e6:.0f} MB)")
    return download(MODEL, dest, progress, source)


def supported_platforms() -> list[str]:
    return sorted({k for k, _ in RUNTIMES})


def pull(
    variant: str = "auto", progress: Progress | None = None, source: Path | None = None
) -> list[Path]:
    """``eic model pull``: the server build(s) and the model. ``auto`` = every variant of this
    platform (Vulkan and CPU where both exist). ``source``: see ``download``."""
    avail = variants_for()
    if not avail:
        raise LlamaError(
            f"this platform ({platform_key()}) has no prebuilt llama-server in llama.cpp "
            f"{LLAMA_BUILD}; supported: {', '.join(supported_platforms())}. "
            "Use EIC with --no-embed on each command"
        )
    if variant in ("auto", "all"):
        chosen = avail
    elif variant in avail:
        chosen = [variant]
    else:
        raise LlamaError(f"variant {variant!r} is not available for {platform_key()} ({avail})")
    try:
        out = [pull_runtime(v, progress, source) for v in chosen]
        out.append(pull_model(progress, source))
    except LlamaError as e:
        urls = [asset_url(RUNTIMES[(platform_key(), v)]) for v in chosen] + [asset_url(MODEL)]
        raise LlamaError(f"{e}. Files for --from <folder>: {' '.join(urls)}") from e
    return out


# --- server state -------------------------------------------------------------------------
def read_state() -> dict[str, Any] | None:
    try:
        data = json.loads(state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def write_state(data: dict[str, Any]) -> None:
    p = state_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f"server.json.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    for _ in range(20):
        try:
            os.replace(tmp, p)
            return
        except PermissionError:  # Windows: a reader has it open
            time.sleep(0.05)
    tmp.unlink(missing_ok=True)


def used_path() -> Path:
    """Its mtime is the last use (kept apart from server.json so touching never races it)."""
    return runtime_dir() / "server.used"


def touch() -> None:
    """Record a use now (the watcher measures idle time from it)."""
    p = used_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.touch()
    os.utime(p)


def last_used(st: dict[str, Any] | None = None) -> float:
    """Time of the last use: server.used, else the server's start."""
    try:
        return used_path().stat().st_mtime
    except OSError:
        return float((st or {}).get("started_at", 0))


def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes

        k32 = getattr(ctypes, "windll").kernel32  # noqa: B009 - Windows only
        h = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        code = ctypes.c_ulong()
        ok = k32.GetExitCodeProcess(h, ctypes.byref(code))
        k32.CloseHandle(h)
        return bool(ok) and code.value == 259  # STILL_ACTIVE
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def image_name(pid: int) -> str:
    """Lower-case executable name of ``pid`` ("" when unknown)."""
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        k32 = getattr(ctypes, "windll").kernel32  # noqa: B009 - Windows only
        h = k32.OpenProcess(0x1000, False, pid)
        if not h:
            return ""
        buf = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(1024)
        ok = k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size))
        k32.CloseHandle(h)
        return Path(buf.value).name.lower() if ok else ""
    try:
        return Path(f"/proc/{pid}/exe").resolve().name.lower()
    except OSError:
        cp = subprocess.run(["ps", "-p", str(pid), "-o", "comm="], capture_output=True, text=True)
        return Path(cp.stdout.strip()).name.lower()


def kill(pid: int, expect: str = "") -> None:
    """Kill ``pid`` (and its children); with ``expect``, only when its executable name contains
    it, so a reused pid of an unrelated process is left alone."""
    if not pid_alive(pid) or pid == os.getpid():
        return
    if expect and expect not in image_name(pid):
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True, check=False)
    else:
        import signal

        with contextlib.suppress(OSError):
            os.kill(pid, signal.SIGTERM)


def health(url: str, timeout: float = 2.0) -> bool:
    try:
        with urllib.request.urlopen(url + "/health", timeout=timeout) as r:  # noqa: S310
            return r.status == 200
    except (urllib.error.URLError, OSError, ValueError):
        return False


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _try_lock(fd: int) -> bool:
    try:
        if sys.platform == "win32":  # (narrows the type for mypy)
            import msvcrt

            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return False
    return True


def _unlock(fd: int) -> None:
    with contextlib.suppress(OSError):
        if sys.platform == "win32":  # (narrows the type for mypy)
            import msvcrt

            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_UN)


@contextlib.contextmanager
def _lock(timeout: float = HEALTH_TIMEOUT_S * 2 + 30) -> Iterator[None]:
    """Cross-process lock around server start/stop: an OS file lock, released by the kernel
    when its holder dies, so no stale lock is ever left behind."""
    p = runtime_dir() / "server.lock"
    p.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(p, os.O_RDWR | os.O_CREAT)
    try:
        t0 = time.time()
        while not _try_lock(fd):
            if time.time() - t0 > timeout:
                raise LlamaError(f"timed out waiting for {p}")
            time.sleep(0.2)
        try:
            yield
        finally:
            _unlock(fd)
    finally:
        os.close(fd)


def _detached() -> dict[str, Any]:
    if os.name == "nt":
        flags = 0x00000008 | 0x00000200 | 0x08000000  # DETACHED | NEW_GROUP | NO_WINDOW
        return {"creationflags": flags, "close_fds": True}
    return {"start_new_session": True, "close_fds": True}


def running(patience: float = 2.0) -> dict[str, Any] | None:
    """The state of a live, healthy server, else None. ``patience``: how long a live but
    busy server may take to answer /health."""
    st = read_state()
    if st is None or not pid_alive(int(st.get("pid", 0))):
        return None
    t0 = time.time()
    while not health(str(st.get("url", "")), timeout=min(patience, 5.0)):
        if time.time() - t0 >= patience or not pid_alive(int(st.get("pid", 0))):
            return None
        time.sleep(0.5)
    return st


def server_command(variant: str, port: int) -> list[str]:
    """The llama-server command line for ``variant`` on ``port``."""
    exe = server_exe(variant)
    if exe is None:
        raise LlamaError(f"{variant} llama-server is not installed")
    cmd = [str(exe), "-m", str(model_path()), "--host", "127.0.0.1", "--port", str(port)]
    return cmd + SERVER_ARGS


def _start_one(variant: str, idle_minutes: float) -> dict[str, Any]:
    port = free_port()
    cmd = server_command(variant, port)
    url = f"http://127.0.0.1:{port}"
    log = runtime_dir() / f"server-{variant}.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    try:
        with log.open("wb") as out:
            proc = subprocess.Popen(  # noqa: S603
                cmd, stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, **_detached()
            )
    except OSError as e:
        raise LlamaError(f"cannot start {variant} llama-server: {e}") from e
    t0 = time.time()
    while time.time() - t0 < HEALTH_TIMEOUT_S:
        if proc.poll() is not None:
            raise LlamaError(f"{variant} llama-server exited with {proc.returncode} (see {log})")
        if health(url):
            now = time.time()
            return {
                "pid": proc.pid,
                "port": port,
                "url": url,
                "variant": variant,
                "model": MODEL.name,
                "build": LLAMA_BUILD,
                "started_at": now,
                "idle_minutes": idle_minutes,
            }
        time.sleep(0.25)
    kill(proc.pid)
    raise LlamaError(f"{variant} llama-server did not answer /health in {HEALTH_TIMEOUT_S:.0f}s")


def _spawn_watcher() -> int:
    env = dict(os.environ)
    src = str(Path(__file__).resolve().parents[2])
    env["PYTHONPATH"] = src + os.pathsep + env.get("PYTHONPATH", "")
    exe = sys.executable
    if os.name == "nt":  # no console window for the watcher
        w = Path(exe).with_name("pythonw.exe")
        exe = str(w) if w.is_file() else exe
    proc = subprocess.Popen(  # noqa: S603
        [exe, "-m", "eic.search.llama", "--watch"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=env,
        **_detached(),
    )
    return int(proc.pid)


def ensure_server(variant: str = "auto", idle_minutes: float = 30.0, watch: bool = True) -> str:
    """URL of a running server, starting one (Vulkan first, then CPU) when needed."""
    st = running()
    if st is not None:
        touch()
        return str(st["url"])
    if not is_installed():
        raise LlamaError("llama-server or the embedding model is missing (run `eic setup`)")
    with _lock():
        st = running(patience=30.0)  # started meanwhile, or alive but busy
        if st is not None:
            touch()
            return str(st["url"])
        old = read_state()
        if old is not None:  # dead, or alive but not answering for 30 s
            state_path().unlink(missing_ok=True)
            kill(int(old.get("pid", 0)), expect=SERVER_IMAGE)
            kill(int(old.get("watch_pid", 0)), expect="python")
        order = installed_variants() if variant == "auto" else [variant]
        errors: list[str] = []
        for v in order:
            try:
                st = _start_one(v, idle_minutes)
            except LlamaError as e:
                errors.append(str(e))
                continue
            write_state(st)
            touch()
            st["watch_pid"] = _spawn_watcher() if watch else 0
            write_state(st)
            return str(st["url"])
        raise LlamaError("; ".join(errors) or f"variant {variant!r} is not installed")


def stop(kill_watcher: bool = True) -> bool:
    """Stop the server (and, unless called by it, its watcher); True when one was running.
    The state goes first, so a watcher killed here finds nothing to restore."""
    with _lock():
        st = read_state()
        if st is None:
            return False
        state_path().unlink(missing_ok=True)
        was = pid_alive(int(st.get("pid", 0)))
        kill(int(st.get("pid", 0)), expect=SERVER_IMAGE)
        if kill_watcher:
            kill(int(st.get("watch_pid", 0)), expect="python")
        return was


def status() -> dict[str, Any]:
    """Installed builds, model, and the running server (if any)."""
    st = read_state()
    alive = st is not None and pid_alive(int(st.get("pid", 0)))
    out: dict[str, Any] = {
        "home": str(home()),
        "platform": platform_key(),
        "build": LLAMA_BUILD,
        "installed": installed_variants(),
        "available": variants_for(),
        "model": str(model_path()) if model_path().is_file() else None,
        "server": None,
    }
    if st is not None and alive:
        idle = time.time() - last_used(st)
        out["server"] = {
            "url": st.get("url"),
            "pid": st.get("pid"),
            "variant": st.get("variant"),
            "healthy": health(str(st.get("url", ""))),
            "idle_s": round(idle),
            "stops_in_s": max(0, round(float(st.get("idle_minutes", 30)) * 60 - idle)),
        }
    return out


# --- one-step setup ------------------------------------------------------------------------
PROBE_TEXT = "EIC setup check: PlayerController.ApplyDamage reduces health."


def probe(url: str, timeout: float = 120.0) -> int:
    """Embed one sentence on the server at ``url``; the vector length (raises LlamaError)."""
    body = json.dumps({"input": [PROBE_TEXT], "model": "eic"}).encode("utf-8")
    req = urllib.request.Request(
        url + "/v1/embeddings", data=body, headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
            data = json.loads(resp.read().decode("utf-8"))
        vec = [float(x) for x in data["data"][0]["embedding"]]
    except (urllib.error.URLError, OSError, ValueError, KeyError, IndexError, TypeError) as e:
        raise LlamaError(f"the embedding test request to {url} failed: {e}") from e
    if not vec or any(x != x or x in (float("inf"), float("-inf")) for x in vec):
        raise LlamaError(f"the server at {url} returned an unusable vector")
    if not any(vec):
        raise LlamaError(f"the server at {url} returned an all-zero vector")
    return len(vec)


def setup(
    variant: str = "auto",
    source: Path | None = None,
    progress: Progress | None = None,
    idle_minutes: float = 30.0,
) -> dict[str, Any]:
    """``eic setup``: install (SHA256), start the server, embed one sentence. When the first
    build (Vulkan) starts but cannot embed, the CPU build is tried. The server keeps running
    and stops by itself after ``idle_minutes``."""
    t0 = time.time()
    pull(variant, progress, source)
    want = "auto" if variant in ("auto", "all") else variant
    errors: list[str] = []
    tried: list[str] = []
    for attempt in (want, "cpu"):
        if tried and (attempt in tried or attempt not in installed_variants()):
            break
        _say(progress, f"server: starting ({attempt})")
        try:
            url = ensure_server(attempt, idle_minutes)
        except LlamaError as e:
            errors.append(f"{attempt}: {e}")
            tried.append(attempt)
            continue
        st = read_state() or {}
        used = str(st.get("variant", attempt))
        tried.append(used)
        try:
            dim = probe(url)
        except LlamaError as e:
            errors.append(f"{used}: {e}")
            stop()
            continue
        return {
            "ok": True,
            "platform": platform_key(),
            "build": LLAMA_BUILD,
            "variant": used,
            "model": MODEL.name,
            "dim": dim,
            "url": url,
            "home": str(home()),
            "seconds": round(time.time() - t0, 1),
            "idle_minutes": idle_minutes,
        }
    raise LlamaError("; ".join(errors) or "no llama-server could embed")


# --- idle watcher -------------------------------------------------------------------------
def watch(interval: float = WATCH_INTERVAL_S) -> int:
    """Stop the server once it has been idle for ``idle_minutes`` (or exit when it is gone)."""
    first = read_state()
    if first is None:
        return 0
    pid = int(first.get("pid", 0))
    while True:
        time.sleep(interval)
        st = read_state()
        if st is None or int(st.get("pid", 0)) != pid:
            return 0  # stopped or replaced
        if not pid_alive(pid):
            with contextlib.suppress(LlamaError), _lock():
                if (cur := read_state()) is not None and int(cur.get("pid", 0)) == pid:
                    state_path().unlink(missing_ok=True)
            return 0
        idle = time.time() - last_used(st)
        if idle > float(st.get("idle_minutes", 30)) * 60:
            with contextlib.suppress(LlamaError):
                stop(kill_watcher=False)
            return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m eic.search.llama")
    p.add_argument("--watch", action="store_true", help="idle watcher (started by EIC)")
    p.add_argument("--interval", type=float, default=WATCH_INTERVAL_S)
    args = p.parse_args(argv)
    if args.watch:
        return watch(args.interval)
    print(json.dumps(status(), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
