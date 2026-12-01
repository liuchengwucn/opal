"""Sandbox providers: DockerSandbox plus DirSandbox (fallback/tests).

Common contract: episode_root()/opal_src_root()/opal_root() return paths **as seen
by the driver** (container mount points under docker, real host paths under dir);
run() executes one command in the sandbox. extra_env entries are injected as
explicit key=value pairs; passthrough entries are inherited from the host
environment (docker uses the valueless `-e KEY` form so secrets never show up in
ps output).
"""
import os
import subprocess
import uuid
from dataclasses import dataclass
from pathlib import Path

TAIL = 4000


@dataclass
class SandboxResult:
    exit_code: int
    timed_out: bool
    output_tail: str


def _tail(*chunks: str | bytes | None) -> str:
    parts = []
    for c in chunks:
        if isinstance(c, bytes):
            c = c.decode("utf-8", errors="replace")
        if c:
            parts.append(c)
    return "\n".join(parts)[-TAIL:]


class DirSandbox:
    """No isolation, runs directly: for unit tests and machines without docker."""

    def __init__(self, episode_dir: Path, repo_root: Path):
        self.episode_dir = episode_dir
        self.repo_root = repo_root

    def episode_root(self) -> str:
        return str(self.episode_dir)

    def opal_src_root(self) -> str:
        return str(self.repo_root / "src")

    def opal_root(self) -> str:
        return str(self.repo_root)

    def run(self, cmd: list[str], extra_env: dict[str, str],
            timeout_sec: int) -> SandboxResult:
        env = {**os.environ, **extra_env}
        try:
            r = subprocess.run(cmd, env=env, capture_output=True, text=True,
                               timeout=timeout_sec,
                               cwd=str(self.episode_dir / "work"))
            return SandboxResult(r.returncode, False, _tail(r.stdout, r.stderr))
        except subprocess.TimeoutExpired as e:
            return SandboxResult(-1, True, _tail(e.stdout, e.stderr))


class DockerSandbox:
    """The whole agent runs inside the container; the host only sees mounted volumes."""

    def __init__(self, episode_dir: Path, repo_root: Path, image: str,
                 env_passthrough: list[str], elan_root: str = "",
                 memory_limit: str = ""):
        # docker -v needs absolute paths; a relative path is taken as a volume name
        # and fails
        self.episode_dir = episode_dir.resolve()
        self.repo_root = repo_root.resolve()
        self.image = image
        self.env_passthrough = env_passthrough
        self.elan_root = elan_root
        self.memory_limit = memory_limit
        self.container_name = f"opal-ep-{uuid.uuid4().hex[:12]}"

    def episode_root(self) -> str:
        return "/episode"

    def opal_src_root(self) -> str:
        return "/opt/opal/src"

    def opal_root(self) -> str:
        return "/opt/opal"

    def docker_cmd(self, cmd: list[str], extra_env: dict[str, str]) -> list[str]:
        """Pure assembly function, covered by unit tests.

        --user with the host uid: the container euid must match the owner of the
        materialized files, otherwise git's dubious-ownership check fails, and lake
        silently turns that git failure into "URL has changed" and deletes and
        re-clones the package. As non-root /root is not writable, so HOME points to
        /episode/home (created by prepare)."""
        out = ["docker", "run", "--rm", "--name", self.container_name,
               "--user", f"{os.getuid()}:{os.getgid()}",
               "-v", f"{self.episode_dir}:/episode",
               "-v", f"{self.repo_root / 'src'}:/opt/opal/src:ro",
               "-v", f"{self.repo_root / 'lean'}:/opt/opal/lean:ro",
               "-v", f"{self.repo_root / 'configs'}:/opt/opal/configs:ro",
               "-w", "/episode/work",
               "-e", "HOME=/episode/home"]
        if self.elan_root:
            # Persistent toolchain store (see HarnessConfig.elan_root): the agent's
            # lake build in work/ also needs the project toolchain in place
            out += ["-v", f"{self.elan_root}:/elan", "-e", "ELAN_HOME=/elan"]
        if self.memory_limit:
            # --memory-swap equal to --memory disables swap: a runaway process is
            # OOM-killed inside its cgroup instead of dragging the host into swap
            # thrashing (see HarnessConfig)
            out += ["--memory", self.memory_limit,
                    "--memory-swap", self.memory_limit]
        for k in self.env_passthrough:
            out += ["-e", k]                    # valueless: inherited from host, not in ps
        for k, v in sorted(extra_env.items()):
            out += ["-e", f"{k}={v}"]
        out.append(self.image)
        return out + list(cmd)

    def run(self, cmd: list[str], extra_env: dict[str, str],
            timeout_sec: int) -> SandboxResult:
        if self.elan_root:
            # Pre-create the host directory; otherwise docker creates the mount point
            # as root and elan inside the container cannot write to it
            Path(self.elan_root).mkdir(parents=True, exist_ok=True)
        full = self.docker_cmd(cmd, extra_env)
        try:
            r = subprocess.run(full, capture_output=True, text=True,
                               timeout=timeout_sec)
            return SandboxResult(r.returncode, False, _tail(r.stdout, r.stderr))
        except subprocess.TimeoutExpired as e:
            subprocess.run(["docker", "kill", self.container_name],
                           capture_output=True)
            return SandboxResult(-1, True, _tail(e.stdout, e.stderr))


def make_sandbox(provider: str, episode_dir: Path, repo_root: Path,
                 image: str, env_passthrough: list[str], elan_root: str = "",
                 memory_limit: str = ""):
    if provider == "docker":
        return DockerSandbox(episode_dir, repo_root, image, env_passthrough,
                             elan_root, memory_limit)
    if provider == "dir":
        return DirSandbox(episode_dir, repo_root)
    raise ValueError(f"unknown sandbox provider: {provider}")
