import httpx
import pytest

from foundation.v3.mage_engineering import MageAdapter, MageApiError, MageIdentity

IDENTITY = MageIdentity(api_server="https://mage.example.test", api_key_ref="mage-key-ref")


def adapter_with(responder):
    return MageAdapter(lambda _id, _identity: "fixture-api-key", transport=httpx.MockTransport(responder))


def test_mage_list_pipelines_reads_verified_contract():
    def responder(request):
        assert request.url.path == "/api/pipelines"
        assert request.url.params["api_key"] == "fixture-api-key"
        return httpx.Response(200, json={"pipelines": [
            {"uuid": "p1", "name": "orders_etl", "type": "python", "blocks": [{}, {}]},
        ]})

    pipelines = adapter_with(responder).list_pipelines("c", IDENTITY)
    assert len(pipelines) == 1 and pipelines[0].name == "orders_etl" and pipelines[0].block_count == 2


def test_mage_rejects_error_inside_http_200():
    def responder(request):
        return httpx.Response(200, json={"error": {"code": 404, "message": "Email/username and/or password invalid.",
                                                   "type": "record_not_found"}, "status": 200})

    with pytest.raises(MageApiError, match="Mage API error 404"):
        adapter_with(responder).list_pipelines("c", IDENTITY)


def test_mage_rejects_malformed_response():
    def responder(request):
        return httpx.Response(200, content=b"not json", headers={"content-type": "text/plain"})

    with pytest.raises(MageApiError, match="malformed"):
        adapter_with(responder).list_pipelines("c", IDENTITY)


def test_mage_inspect_rejects_invalid_identifier():
    with pytest.raises(ValueError, match="Invalid Mage pipeline"):
        adapter_with(lambda r: httpx.Response(200, json={})).inspect_pipeline("c", IDENTITY, "../../etc/passwd")


def test_mage_trigger_uses_verified_endpoint():
    seen = {}

    def responder(request):
        seen["method"] = request.method
        seen["path"] = request.url.path
        assert request.url.params["api_key"] == "fixture-api-key"
        return httpx.Response(200, json={"pipeline_run": {"id": 42, "status": "queued"}})

    result = adapter_with(responder).trigger_pipeline_run("c", IDENTITY, "9", "trigger-token", variables={"env": "staging"})
    assert seen["method"] == "POST"
    assert seen["path"] == "/api/pipeline_schedules/9/pipeline_runs/trigger-token"
    assert result.accepted is True and result.pipeline_run_id == "42"


def test_mage_runs_reads_filtered_by_pipeline():
    def responder(request):
        assert request.url.path == "/api/pipeline_runs"
        assert request.url.params["pipeline_uuid"] == "p1"
        return httpx.Response(200, json={"pipeline_runs": [{"id": 1, "status": "success"}, {"id": 2, "status": "failed"}]})

    runs = adapter_with(responder).pipeline_runs("c", IDENTITY, "p1")
    assert [r.status for r in runs] == ["success", "failed"]


def test_mage_trigger_rejects_invalid_schedule():
    with pytest.raises(ValueError, match="Invalid Mage schedule"):
        adapter_with(lambda r: httpx.Response(200, json={})).trigger_pipeline_run("c", IDENTITY, "not-a-number", "tok")
