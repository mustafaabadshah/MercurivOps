from sqlalchemy import create_engine, inspect, text

from services import cloud_worker


def test_mage_worker_startup_upgrades_existing_operation_schema(tmp_path, monkeypatch):
    url = f"sqlite:///{tmp_path / 'previous.sqlite3'}"
    engine = create_engine(url)
    with engine.begin() as conn:
        conn.exec_driver_sql("CREATE TABLE mage_operations (id VARCHAR PRIMARY KEY)")
        conn.exec_driver_sql("INSERT INTO mage_operations (id) VALUES ('legacy-operation')")
    engine.dispose()
    started = []

    def verify_schema(application, worker_id, **options):
        assert worker_id == "mage-worker" and options["provider"] == "mage"
        with application.state.database() as db:
            assert "credential_version" in {col["name"] for col in inspect(db.get_bind()).get_columns("mage_operations")}
            rows = db.execute(text("SELECT id, credential_version FROM mage_operations")).all()
            assert rows == [("legacy-operation", None)]
        started.append(worker_id)

    monkeypatch.setattr(cloud_worker, "run_cloud_worker_loop", verify_schema)
    assert cloud_worker.main(["--database-url", url, "--provider", "mage", "--max-polls", "1"]) == 0
    assert started == ["mage-worker"]
