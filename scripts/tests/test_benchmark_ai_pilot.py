import io
import json
import urllib.request
import uuid
from copy import deepcopy
from email.message import Message
from urllib.response import addinfourl

import pytest

from scripts import benchmark_ai_pilot as pilot


@pytest.fixture
def profile():
    profile = pilot._template()
    profile.update(
        commit="fixture", dataset="synthetic", hardware="fixture", configuration="test"
    )
    profile["cases"][0].update({key: str(uuid.uuid4()) for key in pilot.CASE_IDS})
    return profile


class FixtureClient:
    def __init__(self, case, *, provider=False):
        self.case = case
        self.provider = provider
        self.calls = []
        self.execution_ms = 100
        self.stream_events = None

    def stream(self, path, payload):
        self.calls.append((path, payload, 200))
        assert path == pilot.STREAM_PATH
        assert payload == {"message": self.case["query"], "context": {}}
        if self.stream_events is not None:
            return self.stream_events
        answer = {
            "answer": "ABC-100 rev B matches. [T1]",
            "intent": "TOOL_ASSISTED" if self.provider else "ENGINEERING_SEARCH",
            "references": [{"revision_id": self.case["current_revision_id"]}],
        }
        events = [("status", {"message": "Reading the question"}, 5)]
        if self.provider:
            events.append(("delta", {"text": "ABC-100"}, 900))
        return [*events, ("answer", answer, 1500 if self.provider else 40)]

    def request(self, path, payload, *, status):
        self.calls.append((path, payload, status))
        case = self.case
        comparison_path = f"/revision-comparisons/{case['comparison_id']}"
        if path in {"/ai/search", "/search"}:
            released = "refine_from" in payload
            revision_id = case[
                "released_revision_id" if released else "current_revision_id"
            ]
            request = {"entity_type": "part", "filters": {"cad_system": "FreeCAD"}}
            if released:
                assert payload["query"] == "Only released"
                assert payload["refine_from"] == request
            elif path == "/search":
                assert payload == request
            else:
                assert payload["query"] == case["query"]
            return {
                "trace": {
                    "parser": (
                        "direct"
                        if path == "/search"
                        else "llm"
                        if self.provider and not released
                        else "deterministic"
                    ),
                    "revision_scope": "released" if released else "current",
                    "duration_ms": self.execution_ms,
                },
                "interpretation": request,
                "results": [{"item_id": "fixture-item", "revision_id": revision_id}],
                "total": 1,
            }, 300
        if path == comparison_path:
            return {
                "id": case["comparison_id"],
                "from_revision_id": case["released_revision_id"],
                "to_revision_id": case["current_revision_id"],
                "from_snapshot_id": "released-snapshot",
                "to_snapshot_id": "working-snapshot",
                "domains": [
                    {"status": "COMPLETED", "changes": [{"change_key": "clearance_mm"}]}
                ],
            }, 50
        if path == comparison_path + "/explanations":
            assert status == 201 and payload == {
                "comparison_only": True,
                "level": "QUICK",
            }
            return {
                "id": "fixture-explanation",
                "comparison_id": case["comparison_id"],
                "mode": "AI" if self.provider else "DETERMINISTIC",
                "verified_change_keys": ["clearance_mm"],
            }, 350
        if path == "/ai/query":
            scope = payload["assembly_scope"]
            assert payload == {
                "question": case["query"],
                "assembly_scope": scope,
                "retain_for_feedback": False,
            }
            expected = case["assembly_impact"][scope]
            revision = case["current_revision_id"]

            def source(revision_id, label, kind):
                return {
                    "revision_id": revision_id,
                    "label": label,
                    "metadata": {"reference_type": kind},
                }

            return {
                "assembly_scope": scope,
                "assembly_impact_coverage": {
                    "status": expected["coverage"],
                    "retrieved_revisions": 1,
                    "checked_revisions": 1,
                },
                "answer": "Assembly usage checked. [T2]",
                "warnings": ["Usage traversal was limited."]
                if expected["coverage"] == "partial"
                else [],
                "conversation_id": None,
                "message_id": None,
                "feedback_available": False,
                "retained_until": None,
                "sources": [
                    source(revision, "T1", "SEARCH_RESULT"),
                    source(revision, "T2", "REVISION"),
                    *[
                        source(value, "T2", "ASSEMBLY")
                        for value in expected["assembly_revision_ids"]
                    ],
                ],
                "assembly_impact_matches": [
                    {
                        "revision_id": revision,
                        "usage": {
                            "evidence_id": "T2",
                            "assemblies": [
                                {"revision_id": value}
                                for value in expected["assembly_revision_ids"]
                            ],
                        },
                    }
                ],
            }, 670
        assert path == f"/engineering-changes/{case['change_id']}"
        return {
            "id": case["change_id"],
            "status": "IN_REVIEW",
            "can_release": True,
            "release_blocker": "Revision needs approval",
            "release_blocker_source": {"section": "revisions"},
            "revisions": [
                {
                    "comparison_id": case["comparison_id"],
                    "before_revision_id": case["released_revision_id"],
                    "after_revision_id": case["current_revision_id"],
                }
            ],
        }, 125


@pytest.mark.parametrize("provider", [True, False])
def test_benchmark_times_each_workflow_and_excludes_warmups(profile, provider):
    client = FixtureClient(profile["cases"][0], provider=provider)
    profile["chat_mode"] = "provider" if provider else "deterministic"
    report = pilot.benchmark(client, profile, iterations=20, warmups=2)
    assert report["complete"] is True
    assert len(client.calls) == 22 * len(pilot.OPERATIONS)
    assert all(row["samples"] == 20 for row in report["operations"].values())
    assert report["operations"]["structured_search"]["execution_p95_ms"] == 100
    assert report["operations"]["structured_search"]["request_p95_ms"] == 300
    assert report["operations"]["comparison_explanation"]["request_p95_ms"] == 350
    assert report["operations"]["comparison_explanation"]["reused_within_run"] == 20
    stream = report["operations"]["assistant_stream"]
    assert stream["first_text_p95_ms"] == (900 if provider else 40)
    assert stream["request_p95_ms"] == (1500 if provider else 40)
    assert stream["streamed_samples"] == (20 if provider else 0)
    assert all(row["status"] == "pass" for row in report["targets"].values())
    assert all(
        value not in json.dumps(report) for value in profile["cases"][0].values()
    )


def test_provider_fallback_cannot_qualify_as_provider_latency(profile):
    profile["chat_mode"] = "provider"
    client = FixtureClient(profile["cases"][0])
    report = pilot.benchmark(client, profile, iterations=1, warmups=0)
    assert report["complete"] is False
    operations = report["operations"]
    assert operations["assisted_search"]["errors"] == {"parser_mismatch": 1}
    assert operations["search_refinement"]["skipped"] == 1
    assert operations["comparison_explanation"]["errors"] == {
        "explanation_mode_mismatch": 1
    }
    assert operations["change_review"]["samples"] == 1
    assert report["targets"]["assisted_search_request"]["status"] == "pending"


def test_unlinked_change_fails_without_discarding_search_measurement(profile):
    class WrongChange(FixtureClient):
        def request(self, path, payload, *, status):
            response, elapsed = super().request(path, payload, status=status)
            if path.startswith("/engineering-changes/"):
                response["revisions"][0]["before_revision_id"] = "unexpected"
            return response, elapsed

    report = pilot.benchmark(
        WrongChange(profile["cases"][0]), profile, iterations=1, warmups=0
    )
    assert report["complete"] is False
    assert report["operations"]["change_review"]["errors"] == {
        "change_evidence_mismatch": 1
    }
    assert report["targets"]["structured_search_execution"]["status"] == "pass"


@pytest.fixture
def impact_profile(profile):
    profile["chat_mode"] = "provider"
    profile["cases"][0]["assembly_impact"] = {
        "current": {
            "assembly_revision_ids": [str(uuid.uuid4())],
            "coverage": "partial",
        },
        "released": {"assembly_revision_ids": [], "coverage": "complete"},
    }
    return profile


def test_benchmark_checks_both_assembly_scopes_without_retaining_queries(
    impact_profile,
):
    profile = pilot._validate_profile(impact_profile)
    case = profile["cases"][0]
    client = FixtureClient(case, provider=True)
    report = pilot.benchmark(client, profile, iterations=2, warmups=1)
    assert report["complete"] is True
    for scope in ["current", "released"]:
        assert report["operations"][f"assembly_impact_{scope}"] == {
            "samples": 2,
            "errors": {},
            "skipped": 0,
            "request_p95_ms": 670,
        }
    assert [
        payload["assembly_scope"]
        for path, payload, _ in client.calls
        if path == "/ai/query"
    ] == [
        "current",
        "released",
    ] * 3
    assert case["assembly_impact"]["current"]["assembly_revision_ids"][
        0
    ] not in json.dumps(report)


@pytest.mark.parametrize(
    "changes, expected_error",
    [
        ({"assembly_scope": "released"}, "assembly_scope_mismatch"),
        ({"conversation_id": "retained"}, "assembly_impact_retained"),
        ({"warnings": []}, "assembly_impact_coverage_mismatch"),
        ({"answer": "Uncited assembly usage."}, "assembly_impact_evidence_mismatch"),
        ({"sources": []}, "assembly_impact_evidence_mismatch"),
        ({"assembly_impact_matches": []}, "assembly_impact_evidence_mismatch"),
    ],
)
def test_invalid_impact_fails_qualification(impact_profile, changes, expected_error):
    class BadImpact(FixtureClient):
        def request(self, path, payload, *, status):
            response, elapsed = super().request(path, payload, status=status)
            if path == "/ai/query" and payload["assembly_scope"] == "current":
                response.update(changes)
            return response, elapsed

    client = BadImpact(impact_profile["cases"][0], provider=True)
    report = pilot.benchmark(client, impact_profile, iterations=1, warmups=0)
    assert report["complete"] is False
    assert report["operations"]["assembly_impact_current"]["errors"] == {
        expected_error: 1
    }
    assert report["operations"]["assembly_impact_released"]["samples"] == 1


def test_impact_counts_only_for_profile_cases_that_include_it(impact_profile):
    case = impact_profile["cases"][0]
    plain_case = deepcopy(case)
    plain_case.pop("assembly_impact")
    impact_profile["cases"].insert(0, plain_case)
    report = pilot.benchmark(
        FixtureClient(case, provider=True), impact_profile, iterations=3, warmups=2
    )
    assert report["complete"] is True
    assert report["operations"]["assembly_impact_current"]["samples"] == 1
    assert report["operations"]["assisted_search"]["samples"] == 3


def test_impact_template_is_opt_in_and_includes_both_scopes(capsys):
    assert pilot.main(["--template", "--assembly-impact"]) == 0
    template = json.loads(capsys.readouterr().out)
    assert template["chat_mode"] == "provider"
    assert set(template["cases"][0]["assembly_impact"]) == {"current", "released"}


def test_nearest_rank_p95_uses_the_ceiling_of_fractional_rank():
    assert pilot._p95(list(range(1, 21))) == 19
    assert pilot._p95(list(range(1, 20))) == 19
    assert pilot._p95([]) is None


def test_cli_reports_threshold_miss_with_strict_exit(
    profile, tmp_path, monkeypatch, capsys
):
    path = tmp_path / "profile.json"
    path.write_text(json.dumps(profile), encoding="utf-8-sig")
    client = FixtureClient(profile["cases"][0])
    client.execution_ms = 500
    monkeypatch.setenv("MODELRYX_PILOT_TOKEN", "fixture-bearer-token")
    monkeypatch.setattr(pilot, "Client", lambda *_: client)
    assert pilot.main([str(path), "--iterations", "1", "--require-targets"]) == 1
    output = capsys.readouterr().out
    assert "fixture-bearer-token" not in output
    report = json.loads(output)
    assert report["complete"] is True
    assert report["targets"]["structured_search_execution"]["status"] == "fail"


def test_transport_does_not_follow_redirect_or_surface_response_body(monkeypatch):
    urls = []

    class RedirectFixture(urllib.request.HTTPHandler):
        def http_open(self, request):
            urls.append(request.full_url)
            headers = Message()
            headers["Location"] = "http://other.invalid/"
            response = addinfourl(
                io.BytesIO(b"private fixture body"), headers, request.full_url, 302
            )
            response.msg = "Fixture redirect"
            return response

    def fixture_opener(handler):
        return base_opener(urllib.request.ProxyHandler({}), RedirectFixture(), handler)

    base_opener = urllib.request.build_opener
    monkeypatch.setattr(urllib.request, "build_opener", fixture_opener)
    client = pilot.Client("http://pilot.invalid/prefix", "fixture-token")
    with pytest.raises(pilot.ProbeError, match="^http_302$"):
        client.request("/engineering-changes/example")
    assert urls == ["http://pilot.invalid/prefix/api/v1/engineering-changes/example"]


def test_transport_uses_the_configured_api_prefix_and_bearer_header(monkeypatch):
    client = pilot.Client("https://pilot.invalid/prefix/", "fixture-token")

    def response(request, *, timeout):
        assert request.full_url == "https://pilot.invalid/prefix/api/v1/ai/search"
        assert request.get_method() == "POST"
        assert request.get_header("Authorization") == "Bearer fixture-token"
        assert json.loads(request.data) == {"query": "Find bracket"}
        assert timeout == 60
        return addinfourl(
            io.BytesIO(b'{"interpretation": {}}'), Message(), request.full_url, 200
        )

    monkeypatch.setattr(client.opener, "open", response)
    body, elapsed = client.request("/ai/search", {"query": "Find bracket"})
    assert body == {"interpretation": {}} and elapsed >= 0


@pytest.mark.parametrize(
    "events, expected_error",
    [
        ([("error", {"status": 503, "detail": "x"}, 10)], "stream_error_503"),
        ([("status", {"message": "Reading"}, 5)], "stream_incomplete"),
        (
            [("answer", {"answer": "Try asking", "intent": "GUIDANCE"}, 10)],
            "stream_evidence_mismatch",
        ),
        (
            [("answer", {"answer": "No match.", "intent": "ENGINEERING_SEARCH"}, 10)],
            "stream_evidence_mismatch",
        ),
    ],
)
def test_streamed_answer_must_finish_with_cited_evidence(
    profile, events, expected_error
):
    client = FixtureClient(profile["cases"][0])
    client.stream_events = events
    report = pilot.benchmark(client, profile, iterations=1, warmups=0)
    assert report["complete"] is False
    assert report["operations"]["assistant_stream"]["errors"] == {expected_error: 1}
    assert report["targets"]["assistant_first_text"]["status"] == "pending"
    assert report["targets"]["assisted_search_request"]["status"] == "pass"


def test_slow_first_text_fails_the_streaming_target(profile):
    client = FixtureClient(profile["cases"][0], provider=True)
    profile["chat_mode"] = "provider"
    client.stream_events = [
        ("delta", {"text": "Slow"}, 2500),
        (
            "answer",
            {
                "answer": "Slow [T1]",
                "intent": "TOOL_ASSISTED",
                "references": [{"revision_id": profile["cases"][0]["current_revision_id"]}],
            },
            4000,
        ),
    ]
    report = pilot.benchmark(client, profile, iterations=1, warmups=0)
    assert report["complete"] is True
    assert report["targets"]["assistant_first_text"]["status"] == "fail"


def test_stream_transport_times_each_server_event(monkeypatch):
    client = pilot.Client("https://pilot.invalid/", "fixture-token")
    body = (
        b": keep-alive\n\n"
        b"event: status\ndata: {\"message\":\"Reading\"}\n\n"
        b"event: delta\ndata: {\"text\":\"AB\"}\n\n"
        b"event: answer\ndata: {\"answer\":\"AB [T1]\"}\n\n"
    )

    def response(request, *, timeout):
        assert request.full_url == "https://pilot.invalid/api/v1" + pilot.STREAM_PATH
        assert request.get_header("Accept") == "text/event-stream"
        assert timeout == 120
        return addinfourl(io.BytesIO(body), Message(), request.full_url, 200)

    monkeypatch.setattr(client.opener, "open", response)
    events = client.stream(pilot.STREAM_PATH, {"message": "AB", "context": {}})
    assert [name for name, _, _ in events] == ["status", "delta", "answer"]
    assert events[2][1] == {"answer": "AB [T1]"}
    assert events[0][2] <= events[1][2] <= events[2][2]
