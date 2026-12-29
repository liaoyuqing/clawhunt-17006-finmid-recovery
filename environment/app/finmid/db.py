"""Database and Redis helpers for the Finmid environment."""
import redis as redis_lib
import psycopg
from . import config

def connect(autocommit: bool = False):
    return psycopg.connect(config.pg_dsn(), autocommit=autocommit)

def redis_client():
    return redis_lib.Redis.from_url(config.redis_url(), decode_responses=True)
