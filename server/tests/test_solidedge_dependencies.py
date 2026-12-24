import pytest

from modelryx.services.processing import external_output_filename, validate_dependency_output
from modelryx.services.worker_output_policy import preferred_worker_outputs


def report():
    return {
        "contract_version": "1.0",
        "root_logical_path": "sheet.dft",
        "files": [
            {"logical_path": "sheet.dft", "is_root": True},
            {"logical_path": "models/item.par", "is_root": False},
        ],
        "document_links": [
            {"parent_logical_path": "sheet.dft", "child_logical_path": "models/item.par"}
        ],
        "references": [],
        "missing_references": [],
        "duplicate_filenames": [],
        "isolated_reopen_validated": True,
        "summary": {
            "file_count": 2,
            "document_link_count": 1,
            "resolved_reference_count": 0,
            "missing_reference_count": 0,
            "duplicate_filename_count": 0,
        },
    }


def test_dependency_artifact():
    profile = {"preferredOutputs": {"drawing": ["drawing-pdf", "dependency-report"]}}
    assert "dependency-report" in preferred_worker_outputs("drawing", False, profile=profile)
    assert external_output_filename("dependency-report", "solidedge", 0) == "dependency-report.json"
    validate_dependency_output(report())


def test_invalid_dependency_artifacts():
    data = report()
    data["summary"]["file_count"] = 3
    with pytest.raises(RuntimeError):
        validate_dependency_output(data)
    data = report()
    data["document_links"][0]["child_logical_path"] = "absent.par"
    with pytest.raises(RuntimeError):
        validate_dependency_output(data)
    data = report()
    data["files"][1]["logical_path"] = "../secret.par"
    with pytest.raises(RuntimeError):
        validate_dependency_output(data)
    data = report()
    data["missing_references"].append({"reference": "absent.par"})
    data["summary"]["missing_reference_count"] = 1
    with pytest.raises(RuntimeError):
        validate_dependency_output(data)
