"""Records written at the same moment stay one chain, and a later break in it is never excused."""
from concurrent.futures import ThreadPoolExecutor

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from foundation import audit_log
from foundation.audit_log import audit_chain_lock, record_audit, verify_audit_chain
from foundation.store import AuditEvent


def _log(tmp_path):
    engine = create_engine(f"sqlite:///{(tmp_path / 'log.sqlite3').as_posix()}", connect_args={"timeout": 30})
    AuditEvent.__table__.create(engine)
    return sessionmaker(engine)


def _fork(factory):
    """Two records linked to the same one, as two tools at once used to write them."""
    with factory() as first, factory() as second:
        record_audit(first, "w", "a", "orchestrator.tool", "one", "allowed", "")
        record_audit(second, "w", "a", "orchestrator.tool", "two", "allowed", "")
        first.commit()
        second.commit()


def test_tools_that_run_side_by_side_write_one_chain(tmp_path):
    factory = _log(tmp_path)

    def tool(number):
        with audit_chain_lock, factory.begin() as writer:
            record_audit(writer, "w", "a", "orchestrator.tool", str(number), "allowed", "")

    with ThreadPoolExecutor(8) as pool:
        list(pool.map(tool, range(24)))
    with factory() as db:
        found = verify_audit_chain(db, "w")
    assert (found["valid"], found["checked"], found["known_gaps"]) == (True, 24, 0)


def test_an_old_fork_is_a_known_gap_and_a_new_one_or_a_missing_record_is_not(tmp_path, monkeypatch):
    factory = _log(tmp_path)
    monkeypatch.setattr(audit_log.time, "time", lambda: audit_log.FORKS_FIXED_AT - 10)
    _fork(factory)
    with factory() as db:
        found = verify_audit_chain(db, "w")
        assert (found["valid"], found["known_gaps"]) == (True, 1)
    monkeypatch.setattr(audit_log.time, "time", lambda: audit_log.FORKS_FIXED_AT + 10)
    _fork(factory)
    with factory() as db:
        assert verify_audit_chain(db, "w")["valid"] is False
        for row in db.query(AuditEvent).filter(AuditEvent.recorded_at > audit_log.FORKS_FIXED_AT):
            db.delete(row)
        db.flush()
        assert verify_audit_chain(db, "w")["valid"] is True
        db.delete(db.query(AuditEvent).order_by(AuditEvent.id.desc()).first())
        record_audit(db, "w", "a", "orchestrator.tool", "three", "allowed", "")
        db.flush()
        db.delete(db.query(AuditEvent).order_by(AuditEvent.id).first())
        db.flush()
        assert verify_audit_chain(db, "w")["valid"] is False
