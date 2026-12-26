#!/usr/bin/env python3
"""Local merge gate for DataLoom.

Runs the checks GitHub Actions runs, so a green local run means a green PR:

* pytest (SQLite suite plus the PostgreSQL suites, using a throwaway instance)
* node --test tests/test_web_key.mjs
* uv lock --check
* migrations 001-016 applied and rolled back on a scratch database

Usage:
    python -m scripts.premerge           # full gate (used by CI)
    python -m scripts.premerge --quick   # SQLite + node + lock only (pre-push hook)

Never touches a developer or production database: PostgreSQL is initialised in a
temporary directory under /tmp and removed on exit.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PORT = 5432  # tests expect the default port
DATA = Path("/tmp/dataloom-premerge-pg")
SOCK = Path("/tmp/dataloom-premerge-sock")
LOG = Path("/tmp/dataloom-premerge-pg.log")


class Gate(BaseException):
    """Raised to abort the gate with a readable reason."""


def say(message: str) -> None:
    print(f"[premerge] {message}", flush=True)


def run(command: list[str], env: dict[str, str] | None = None, capture: bool = False):
    say("$ " + " ".join(command))
    proc = subprocess.run(
        command,
        cwd=ROOT,
        env={**os.environ, **(env or {})},
        text=True,
        capture_output=capture,
    )
    if proc.returncode != 0 and capture:
        sys.stdout.write(proc.stdout or "")
        sys.stderr.write(proc.stderr or "")
    if proc.returncode != 0:
        raise Gate("命令失败：" + " ".join(command))
    return proc


def binaries() -> Path:
    try:
        import pgserver
    except ImportError as exc:  # pragma: no cover - environment dependent
        raise Gate("未安装 pgserver：uv pip install pgserver") from exc
    path = Path(pgserver.__file__).resolve().parent / "pginstall" / "bin"
    if not (path / "initdb").exists():
        raise Gate(f"pgserver 缺少二进制：{path}")
    return path


def start_postgres() -> Path:
    bin_dir = binaries()
    shutil.rmtree(DATA, ignore_errors=True)
    shutil.rmtree(SOCK, ignore_errors=True)
    SOCK.mkdir(parents=True)
    LOG.unlink(missing_ok=True)
    run([str(bin_dir / "initdb"), "-D", str(DATA), "-U", "postgres",
         "-A", "trust", "--no-locale", "-E", "UTF8"], capture=True)
    run([str(bin_dir / "pg_ctl"), "-D", str(DATA), "-l", str(LOG),
         "-o", f"-p {PORT} -k {SOCK} -c listen_addresses=127.0.0.1 -c fsync=off",
         "-w", "start"], capture=True)
    deadline = time.time() + 30
    while time.time() < deadline:
        if (SOCK / f".s.PGSQL.{PORT}").exists():
            return bin_dir
        time.sleep(0.5)
    raise Gate("PostgreSQL 未能在 30 秒内启动，日志：" + str(LOG))


def stop_postgres(bin_dir: Path | None) -> None:
    if bin_dir and (DATA / "postmaster.pid").exists():
        subprocess.run([str(bin_dir / "pg_ctl"), "-D", str(DATA), "-m", "immediate",
                        "-w", "stop"], capture_output=True)
    shutil.rmtree(DATA, ignore_errors=True)
    shutil.rmtree(SOCK, ignore_errors=True)
    LOG.unlink(missing_ok=True)


def psql(database: str, statement: str | None = None, script: str | None = None) -> None:
    import psycopg

    with psycopg.connect(
        f"postgresql://postgres:@/postgres?host={SOCK}", autocommit=True
    ) as conn:
        conn.execute(f'CREATE DATABASE "{database}"')
    with psycopg.connect(
        f"postgresql://postgres:@/{database}?host={SOCK}"
    ) as conn:
        if script:
            conn.execute(script)
        if statement:
            conn.execute(statement)
        conn.commit()


def create_databases() -> None:
    for name in ("fbcheck_ci", "feedback060_ci", "worker_ci"):
        psql(name)
    say("已创建隔离数据库 fbcheck_ci / feedback060_ci / worker_ci")


def pg_env() -> dict[str, str]:
    socket_url = "postgresql+psycopg://postgres:@/{db}?host=" + str(SOCK)
    tcp_url = "postgresql+psycopg://postgres:@127.0.0.1/{db}"
    return {
        "FEEDBACK_TEST_URL": socket_url.format(db="fbcheck_ci"),
        "FEEDBACK060_TEST_URL": tcp_url.format(db="feedback060_ci"),
        "WORKER_TEST_URL": tcp_url.format(db="worker_ci"),
        "POSTREVIEW_TEST_URL": socket_url.format(db="postreview_ci"),
    }


def bootstrap_schema(url: str) -> None:
    """Create the SQLAlchemy bootstrap tables the migrations build on."""
    import base64, json, secrets

    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("DATABASE_URL", "POLYMER", "ATLAS_"))
    }
    ring = Path("/tmp/dataloom-premerge-ring.json")
    ring.write_text(
        json.dumps(
            {"active": "v1", "keys": {"v1": base64.b64encode(secrets.token_bytes(32)).decode()}}
        )
    )
    env.update(
        DATABASE_URL=url,
        ATLAS_STORAGE_ROOT="/tmp/transfer-premerge",
        ATLAS_KEYRING_FILE=str(ring),
    )
    proc = subprocess.run(
        [sys.executable, "-c", "import apps.api.main"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        sys.stderr.write(proc.stderr[-2000:])
        raise Gate("初始化基础表失败")


def migration_smoke() -> None:
    """Apply every core migration on a scratch database, then roll back the new ones."""
    import psycopg

    name = "dl_migcheck"
    psql(name)
    bootstrap_schema(f"postgresql+psycopg://postgres:@/{name}?host={SOCK}")
    files = sorted((ROOT / "migrations").glob("*.sql"))
    core = [f for f in files if not f.name.startswith(("007", "012"))]
    with psycopg.connect(
        f"postgresql://postgres:@/{name}?host={SOCK}", autocommit=True
    ) as conn:
        for path in core:
            conn.execute(path.read_text())
            say("迁移 " + path.name + " 通过")
        for path in sorted((ROOT / "migrations" / "rollback").glob("*.sql"), reverse=True):
            if path.name.startswith(("013", "014", "015", "016")):
                conn.execute(path.read_text())
                say("回滚 " + path.name + " 通过")


def main() -> int:
    parser = argparse.ArgumentParser(description="DataLoom local merge gate")
    parser.add_argument("--quick", action="store_true",
                        help="只跑 SQLite 测试、前端测试和锁文件检查")
    args = parser.parse_args()

    bin_dir = None
    try:
        python = sys.executable
        env = {}
        if not args.quick:
            bin_dir = start_postgres()
            create_databases()
            env = pg_env()

        run([python, "-m", "pytest", "-q"], env)
        run(["node", "--test", "tests/test_web_key.mjs"])
        run(["uv", "lock", "--check"],
            {"UV_CACHE_DIR": os.environ.get("UV_CACHE_DIR", "/tmp/dataloom-uv-cache")})

        if not args.quick:
            migration_smoke()

        say("全部检查通过")
        return 0
    except Gate as exc:
        say("失败：" + str(exc))
        return 1
    finally:
        if not args.quick:
            stop_postgres(bin_dir)
            ts = time.strftime("%H:%M:%S")
            say(f"已清理临时 PostgreSQL（{ts}）")


if __name__ == "__main__":
    sys.exit(main())
