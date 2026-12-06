from __future__ import annotations

from pathlib import Path
import tomllib


REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
EXAMPLES_ROOT = REPOSITORY_ROOT / "examples"
RPACORE_REQUIREMENT = "rpacore>=0.4.0,<0.5.0"
REQUIREMENTS_FILES = (
    "acme_work_items/requirements.txt",
    "checkpoint_resume/requirements.txt",
    "database_reconciliation/requirements.txt",
    "excel_reorganization/requirements.txt",
    "file_inbox_processor/requirements.txt",
    "git_repo_health_monitor/requirements.txt",
    "json_event_log_processor/requirements.txt",
    "pdf_invoice_extraction/requirements.txt",
    "rest_api_batch/requirements.txt",
    "rpa_challenge/requirements.txt",
)


def _requirement_lines(path: Path) -> list[str]:
    return [
        line.strip()
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]


def test_all_examples_require_rpacore_v04() -> None:
    for relative_path in REQUIREMENTS_FILES:
        assert RPACORE_REQUIREMENT in _requirement_lines(
            EXAMPLES_ROOT / relative_path
        )


def test_package_metadata_matches_example_requirements() -> None:
    for relative_path in (
        "checkpoint_resume/pyproject.toml",
        "json_event_log_processor/pyproject.toml",
    ):
        metadata = tomllib.loads(
            (EXAMPLES_ROOT / relative_path).read_text(encoding="utf-8")
        )
        assert RPACORE_REQUIREMENT in metadata["project"]["dependencies"]

    setup_py = (EXAMPLES_ROOT / "windows_calculator/setup.py").read_text(
        encoding="utf-8"
    )
    assert f'"{RPACORE_REQUIREMENT}"' in setup_py


def test_reader_documentation_has_no_previous_core_constraint() -> None:
    reader_readmes = (
        REPOSITORY_ROOT / "README.md",
        *sorted(EXAMPLES_ROOT.glob("*/README.md")),
    )
    for readme in reader_readmes:
        text = readme.read_text(encoding="utf-8")
        assert "rpacore>=0.2.0,<0.3.0" not in text, readme
        assert "rpacore[keyring]>=0.2.0,<0.3.0" not in text, readme
        assert "rpacore>=0.3.0,<0.4.0" not in text, readme
        assert "rpacore[keyring]>=0.3.0,<0.4.0" not in text, readme
    for relative_path, required in (
        ("acme_work_items/README.md", "rpacore[keyring]>=0.4.0,<0.5.0"),
        ("checkpoint_resume/README.md", RPACORE_REQUIREMENT),
        ("json_event_log_processor/README.md", RPACORE_REQUIREMENT),
        ("windows_calculator/README.md", RPACORE_REQUIREMENT),
    ):
        readme = EXAMPLES_ROOT / relative_path
        assert required in readme.read_text(encoding="utf-8"), readme


def test_root_readme_delegates_compatibility_to_example_requirements() -> None:
    text = (REPOSITORY_ROOT / "README.md").read_text(encoding="utf-8")
    normalized = " ".join(text.split())
    assert "release range declared by each example's `requirements.txt`" in normalized
    assert "after it is published" not in text
    assert "unreleased" not in text.lower()
