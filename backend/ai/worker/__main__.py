"""Start the worker:  python -m backend.ai.worker   (from the repository root)

Environment: MM_WORKER_TOKEN (required), MM_SERVER_URL (default http://127.0.0.1:8775), MM_MODEL_DIR
(default D:\\MediaManagerData\\private\\data\\models, must be outside the repository), MM_WORKER_THREADS
(default 2), MM_WORKER_LOG (default INFO). Ctrl+C once: finish the current photo, give the other jobs back,
exit. Ctrl+C twice: exit at once (leases run out by themselves).
"""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import sys


def lower_priority() -> None:
    """Below normal, so the API, the NAS runner and the desktop on this PC stay responsive."""
    try:
        if sys.platform == "win32":
            import ctypes

            BELOW_NORMAL_PRIORITY_CLASS = 0x00004000
            ctypes.windll.kernel32.SetPriorityClass(
                ctypes.windll.kernel32.GetCurrentProcess(), BELOW_NORMAL_PRIORITY_CLASS
            )
        else:
            os.nice(10)
    except OSError:
        logging.getLogger("worker").warning("could not lower the process priority")


def limit_threads(threads: int) -> None:
    """Before numpy and onnxruntime are imported: BLAS (grouping) and OpenCV obey it too."""
    for name in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
        os.environ[name] = str(threads)


async def amain(cfg) -> int:
    from backend.ai.worker.api import Api
    from backend.ai.worker.models import OnnxModels
    from backend.ai.worker.runner import Worker

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    presses = 0

    def on_signal(*_: object) -> None:
        nonlocal presses
        presses += 1
        if presses == 1:
            logging.getLogger("worker").info("stopping: finishing the current photo, giving the rest back")
            loop.call_soon_threadsafe(stop.set)
        else:
            os._exit(130)

    signal.signal(signal.SIGINT, on_signal)
    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, on_signal)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, on_signal)

    import cv2

    cv2.setNumThreads(cfg.threads)
    api = Api(cfg.server_url, cfg.token, stop)
    try:
        await Worker(api, OnnxModels(cfg), stop).run()
    finally:
        await api.close()
    return 0


def main() -> int:
    from backend.ai.worker.config import Config, ConfigError

    try:
        cfg = Config.from_env()
    except ConfigError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return 2
    logging.basicConfig(
        level=getattr(logging, cfg.log_level, logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)  # its lines carry URLs
    limit_threads(cfg.threads)
    lower_priority()
    log = logging.getLogger("worker")
    log.info("worker starting; server %s, %d threads", cfg.server_url, cfg.threads)
    return asyncio.run(amain(cfg))


if __name__ == "__main__":
    sys.exit(main())
