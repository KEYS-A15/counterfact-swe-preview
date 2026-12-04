import csv
import tomllib
from pathlib import Path

from scripts.build_bugsinpy_pilot import info, requirements


def test_bugsinpy_metadata_and_requirements_are_normalized(tmp_path: Path) -> None:
    (tmp_path / "bug.info").write_text(
        'python_version="3.8.3"\nfixed_commit_id ="abc123"\n', encoding="utf-8"
    )
    (tmp_path / "requirements.txt").write_text(
        "coverage==5\npytest-cov==2\npytest==5.2.1\nfastapi==0.55.1\nrequests-async==0.5\nh11==0.9\n"
        "pywin32==227\n-e git+https://example.test/repo#egg=repo\npkg-resources==0.0.0\n",
        encoding="utf-16",
    )
    (tmp_path / "setup.sh").write_text("pip install helper\npip install -e .[test]\n", encoding="utf-8")

    assert info(tmp_path / "bug.info") == {"python_version": "3.8.3", "fixed_commit_id": "abc123"}
    assert requirements(tmp_path, "six", "fastapi") == [
        "pytest-cov==2", "pytest==5.4.3", "helper", "six",
    ]


def test_bugsinpy_requirements_use_a_python_compatible_pytest(tmp_path: Path) -> None:
    (tmp_path / "requirements.txt").write_text("pywin32\n", encoding="utf-8")
    (tmp_path / "setup.sh").write_text("pip install unittest\n", encoding="utf-8")

    assert requirements(tmp_path, python="3.7") == ["pytest==5.4.3"]


def test_bugsinpy_25_is_unique_and_preserves_the_pilot() -> None:
    root = Path(__file__).resolve().parents[1] / "benchmarks"

    def selected(name: str) -> set[tuple[str, str]]:
        with (root / name / "selection.csv").open(encoding="utf-8", newline="") as handle:
            return {(row["project"], row["bug_id"]) for row in csv.DictReader(handle)}

    pilot = selected("bugsinpy-pilot")
    expanded = selected("bugsinpy-25")
    manifest = tomllib.loads((root / "bugsinpy-25" / "all.toml").read_text(encoding="utf-8"))

    assert len(pilot) == 10
    assert len(expanded) == 25
    assert pilot < expanded
    assert len(manifest["cases"]) == 25
    assert all((root / "bugsinpy-25" / case["diff"]).stat().st_size for case in manifest["cases"])
    assert all(
        "pytest-testmon==1.3.1" in case["test_command"]
        for case in manifest["cases"]
        if tuple(map(int, case["test_command"][3].split("."))) < (3, 8)
    )
    assert all(case["test_command"][3] == "3.8" for case in manifest["cases"])
    black = [case for case in manifest["cases"] if case["id"].startswith("bugsinpy-black-")]
    assert all("::BlackTestCase::" in case["test_command"][-1] for case in black)
    httpie_1 = next(case for case in manifest["cases"] if case["id"] == "bugsinpy-httpie-1")
    assert "pytest-testmon==0.9.19" in httpie_1["test_command"]
    cookiecutter = [
        case for case in manifest["cases"] if case["id"].startswith("bugsinpy-cookiecutter-")
    ]
    assert all("addopts=" in case["test_command"] for case in cookiecutter)
