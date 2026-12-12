# Prerequisites and configuration

Existing MERCURIVOPS_DATABASE selects the SQLAlchemy URL. MERCURIVOPS_TEST_POSTGRES selects the disposable integration database. Inspect presence only and keep URLs out of logs and version control.

Prepared MERCURIVOPS_PERSISTENCE_MODE accepts development, test or production through foundation.persistence. It has not yet been integrated into API startup. Setting it currently does not establish production persistence. The continuation must enforce explicit PostgreSQL configuration, compatible Alembic revision, scoped saver availability and bounded readiness checks before allowing production startup. Never fall back to local state.

Dependency proposal is requirements-persistence.txt. Alembic 1.20.1 declares SQLAlchemy >=2.0 and additional Mako/typing dependencies. Saver requirements are recorded in report 02. Install only in the authorized project environment, check resolver changes and pip check, then test against installed SDK versions. [Alembic metadata](https://pypi.org/pypi/alembic/json)

Required owner actions are permission for project dependency installation and an authorized disposable PostgreSQL environment. Docker Desktop is installed but stopped. Starting it and determining whether a PostgreSQL image must be downloaded is a separate environment decision. A private test URL is an alternative. No database should be published beyond loopback/private networking.

No production vendors, regions or costs are selected.
