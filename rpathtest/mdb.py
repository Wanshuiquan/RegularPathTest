"""MillenniumDB process management: import DB, start server, run MQL queries."""
from __future__ import annotations

import http.client
import shutil
import socket
import subprocess
import time
from pathlib import Path
from typing import Optional, Set, Tuple


class MdbError(Exception):
    pass


class MDB:
    """Wrapper around a MillenniumDB ``mdb`` executable for one database."""

    def __init__(self, exe: str, port: int = 7899, timeout_ms: int = 30000,
                 work_dir: Path = Path("/tmp/rpathtest_mdb"),
                 browser: bool = False):
        self.exe = exe
        self.port = port
        self.timeout_ms = timeout_ms
        self.work_dir = Path(work_dir)
        self.browser = browser
        self.work_dir.mkdir(parents=True, exist_ok=True)
        self._server: Optional[subprocess.Popen] = None
        self._db_dir: Optional[Path] = None

    # -- database lifecycle -------------------------------------------------
    def import_qm(self, graph_id: int, qm_text: str) -> Path:
        qm_file = self.work_dir / f"graph_{graph_id}.qm"
        db_dir = self.work_dir / f"db_{graph_id}"
        qm_file.write_text(qm_text, encoding="utf-8")
        if db_dir.exists():
            shutil.rmtree(db_dir)
        proc = subprocess.run(
            [self.exe, "import", str(qm_file), str(db_dir)],
            capture_output=True, text=True, timeout=300,
        )
        if proc.returncode != 0:
            raise MdbError(
                f"import failed (rc={proc.returncode}): {proc.stderr[-2000:]}")
        self._db_dir = db_dir
        return db_dir

    def start_server(self, wait: float = 4.0) -> None:
        if self._server is not None:
            return
        assert self._db_dir is not None
        log = open(self.work_dir / f"{self._db_dir.name}.log", "a+")
        cmd = [self.exe, "server", str(self._db_dir),
               "--timeout", str(self.timeout_ms),
               "--port", str(self.port),
               "--browser", "true" if self.browser else "false"]
        self._server = subprocess.Popen(cmd, stdout=log, stderr=log)
        self._wait_port(wait)

    def _wait_port(self, wait: float) -> None:
        deadline = time.time() + wait
        while time.time() < deadline:
            if self._server.poll() is not None:
                raise MdbError("server process exited during startup")
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.settimeout(0.3)
                if s.connect_ex(("127.0.0.1", self.port)) == 0:
                    return
            time.sleep(0.2)
        raise MdbError("server did not start in time")

    def stop_server(self) -> None:
        if self._server is not None:
            self._server.kill()
            self._server.wait(timeout=10)
            self._server = None

    # -- queries ------------------------------------------------------------
    def is_alive(self) -> bool:
        """True if the server process is still running."""
        if self._server is None:
            return False
        return self._server.poll() is None

    def run_query(self, query: str) -> Tuple[str, Set[Tuple[str, ...]]]:
        """POST an MQL query; return (status, set of result rows)."""
        try:
            conn = http.client.HTTPConnection("127.0.0.1", self.port,
                                              timeout=120)
            conn.request("POST", "/", headers={"Accept": "text/csv"},
                         body=query)
            resp = conn.getresponse()
            body = resp.read().decode("utf-8", errors="replace")
        except Exception as exc:  # noqa: BLE001 - network/HTTP failures
            raise MdbError(f"HTTP error: {exc}") from exc
        finally:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass

        if resp.status != 200:
            raise MdbError(f"query failed (HTTP {resp.status}): "
                           f"{body[:500]}")

        rows: Set[Tuple[str, ...]] = set()
        lines = body.splitlines()
        if not lines:
            return "ok", rows
        for line in lines[1:]:           # skip CSV header
            if line.strip():
                rows.add(tuple(cell.strip() for cell in line.split(",")))
        return "ok", rows

    def close(self) -> None:
        self.stop_server()
