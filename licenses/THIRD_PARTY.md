# Third-party components

This repository contains only original code and synthetic data. No third-party
source code or documents are copied into the repository. The task environment
installs the following runtime components from their official distribution
channels at image build time; they are not redistributed here.

| Component | Version | License | Source |
| --- | --- | --- | --- |
| PostgreSQL (Docker image postgres:16-alpine) | 16.x | PostgreSQL License | https://www.postgresql.org/about/licence/ |
| Redis (Docker image redis:7.2-alpine) | 7.2.x | BSD-3-Clause (Redis 7.2) | https://redis.io/legal/licenses/ |
| Python (Docker image python:3.11-slim) | 3.11 | PSF-2.0 and Debian licenses | https://docs.python.org/3/license.html |
| psycopg | 3.2.3 | LGPL-3.0-only | https://www.psycopg.org/psycopg3/docs/ |
| redis-py | 8.2.0 | MIT | https://github.com/redis/redis-py |
| FastAPI | 0.115.6 | MIT | https://github.com/fastapi/fastapi |
| uvicorn | 0.34.0 | BSD-3-Clause | https://github.com/encode/uvicorn |
| pydantic | 2.10.4 | MIT | https://github.com/pydantic/pydantic |
| httpx | 0.28.1 | BSD-3-Clause | https://github.com/encode/httpx |
| pytest | 8.3.4 | MIT | https://github.com/pytest-dev/pytest |
| Docker images | n/a | see image metadata | https://hub.docker.com/ |

License obligations (attribution, license text availability) remain with the
respective upstream projects. The benchmark data and this repository content
are original works released under the terms in the root LICENSE file.
