"""perf_instructions: user-space instruction count of a cold build of this repo under perf stat (Linux only).

Cold-build definition: delete <checkout>/.lake/build (this repo's artifacts),
keep .lake/packages and the build output inside it (the mathlib cache is not
rebuilt), then run lake build.
Parallelism is chosen by Lake itself and cannot be controlled from the CLI
(Lake 5.0.0 has no -j/--jobs option); instructions:u counts the whole process
tree (perf inherits by default) and is approximately insensitive to
parallelism; a calibration experiment is responsible for quantifying its
variance.
On a non-Linux host or without perf, measure_instructions raises StepError:
the full tier is an explicit request, so failing loudly beats silently
skipping.

Operational note: with perf_event_paranoid=4 every perf_event_open call is
rejected (including software counters), so the setting must be lowered or
access granted before calibrating; the code has no special case, the normal
StepError simply bubbles up.
"""
import platform
import shutil
from pathlib import Path

from opal.metrics.config import MetricsConfig
from opal.metrics.runner import StepError, _run


def perf_available() -> bool:
    return platform.system() == "Linux" and shutil.which("perf") is not None


def parse_perf_csv(text: str, event: str) -> int:
    """perf stat -x, line format: <value>,<unit>,<event>,<runtime>,<pct>,...
    Event names are matched by the prefix before the colon (the reported name of instructions:u may carry a modifier suffix)."""
    want = event.split(":")[0]
    for line in text.splitlines():
        parts = line.split(",")
        if len(parts) >= 3 and parts[2].strip().startswith(want):
            v = parts[0].strip()
            if not v.isdigit():
                raise StepError(f"perf count unavailable: {line!r}")
            return int(v)
    raise StepError(f"event {event} not found in perf output:\n{text[-2000:]}")


def measure_instructions(checkout: Path, cfg: MetricsConfig) -> int:
    if not perf_available():
        raise StepError("the full tier requires Linux + perf")
    build_dir = checkout / ".lake" / "build"
    if build_dir.exists():
        shutil.rmtree(build_dir)
    perf_out = checkout / ".opal-perf.txt"
    try:
        r = _run(["perf", "stat", "-x", ",", "-e", cfg.perf_events,
                  "-o", str(perf_out), "--", "lake", "build"],
                 checkout, cfg.project.build_timeout_sec)
        if not r.ok:
            raise StepError(f"perf cold build failed:\n{r.output[-3000:]}")
        text = perf_out.read_text(encoding="utf-8")
    finally:
        perf_out.unlink(missing_ok=True)
    return parse_perf_csv(text, cfg.perf_events)
