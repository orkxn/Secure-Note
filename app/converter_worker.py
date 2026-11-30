"""The converter container: turns Word/PowerPoint jobs from the spool folder into PDFs.

    python -m app.converter_worker /spool

It needs neither the database nor SECRET_KEY, and in docker-compose.yml it runs without
network access and sees only the spool folder. See app/converter.py for the protocol.
"""

import logging
import os
import sys
import threading
import time
from pathlib import Path

from app.converter import (
    ALLOWED_EXTENSIONS,
    ConversionError,
    convert_locally,
    find_soffice,
    spool_dirs,
)

logger = logging.getLogger("converter")

HEARTBEAT_SECONDS = 5
# Results nobody picked up (the web app gave up waiting) are deleted after this long.
STALE_SECONDS = 15 * 60


def _claim(jobs: Path, work: Path) -> Path | None:
    for job in sorted(jobs.iterdir(), key=lambda p: p.stat().st_mtime):
        if job.name.endswith(".tmp") or job.suffix.lower() not in ALLOWED_EXTENSIONS:
            continue
        try:
            return job.rename(work / job.name)  # atomic: only one worker gets it
        except FileNotFoundError:
            continue
    return None


def _write_atomic(path: Path, data: bytes) -> None:
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_bytes(data)
    temporary.rename(path)


def process(job: Path, done: Path, soffice: str | None, timeout: int) -> None:
    job_id = job.name[: -len(job.suffix)]
    try:
        data = job.read_bytes()
        pdf = convert_locally(data, job.suffix.lower(), soffice=soffice, timeout=timeout)
        _write_atomic(done / f"{job_id}.pdf", pdf)
    except ConversionError as exc:
        _write_atomic(done / f"{job_id}.err", str(exc).encode())
    except Exception:
        logger.exception("conversion of %s failed", job.name)
        _write_atomic(done / f"{job_id}.err", "Dosya PDF'e dönüştürülemedi.".encode())
    finally:
        job.unlink(missing_ok=True)


def _clean_stale(*directories: Path) -> None:
    limit = time.time() - STALE_SECONDS
    for directory in directories:
        for path in directory.iterdir():
            try:
                if path.stat().st_mtime < limit:
                    path.unlink(missing_ok=True)
            except FileNotFoundError:
                pass


def run(spool: Path, workers: int = 2, stop: threading.Event | None = None) -> None:
    stop = stop or threading.Event()
    jobs, work, done = spool_dirs(spool)
    # Jobs interrupted by a restart are retried.
    for leftover in work.iterdir():
        leftover.rename(jobs / leftover.name)
    soffice = find_soffice(os.environ.get("SOFFICE_PATH") or None)
    timeout = int(os.environ.get("CONVERSION_TIMEOUT_SECONDS") or 60)
    slots = threading.BoundedSemaphore(workers)
    last_beat = last_clean = 0.0
    logger.info("converter: watching %s with %d workers (soffice: %s)", spool, workers, soffice)
    while not stop.is_set():
        now = time.time()
        if now - last_beat >= HEARTBEAT_SECONDS:
            (spool / "heartbeat").touch()
            last_beat = now
        if now - last_clean >= 60:
            _clean_stale(jobs, done)
            last_clean = now
        if not slots.acquire(timeout=0.2):
            continue
        job = _claim(jobs, work)
        if job is None:
            slots.release()
            stop.wait(0.2)
            continue

        def task(job=job):
            try:
                process(job, done, soffice, timeout)
            finally:
                slots.release()

        threading.Thread(target=task, daemon=True).start()


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    default = os.environ.get("CONVERTER_SPOOL_DIR", "/spool")
    spool = Path(sys.argv[1] if len(sys.argv) > 1 else default)
    run(spool, workers=int(os.environ.get("CONVERTER_WORKERS") or 2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
