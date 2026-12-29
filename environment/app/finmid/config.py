"""Runtime configuration read from environment variables."""
import os

DEFAULT_PG_DSN = "postgresql://finmid:finmid_local_dev@postgres:5432/finmid"
DEFAULT_REDIS_URL = "redis://redis:6379/0"
DEFAULT_REPORT_PATH = "/app/output/recovery_report.json"
DEFAULT_ACTOR = "recovery-agent"
LEASE_TTL_SECONDS = int(os.environ.get("FINMID_LEASE_TTL_SECONDS", "900"))

def pg_dsn() -> str:
    return os.environ.get("FINMID_PG_DSN", os.environ.get("DATABASE_URL", DEFAULT_PG_DSN))

def redis_url() -> str:
    return os.environ.get("FINMID_REDIS_URL", DEFAULT_REDIS_URL)

def report_path() -> str:
    return os.environ.get("FINMID_REPORT_PATH", DEFAULT_REPORT_PATH)

def actor() -> str:
    return os.environ.get("FINMID_ACTOR", DEFAULT_ACTOR)
