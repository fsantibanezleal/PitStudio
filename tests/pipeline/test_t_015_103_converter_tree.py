# ruff: noqa: E501
"""T-015-103: the converter tree unpacked from the pinned llama.cpp source archive.

Requirements: FR-015-56.

Spec: specs/015-vlm/spec.md FR-015-56 ("The converter tree unpacked from the pinned llama.cpp source archive shall hold `convert_hf_to_gguf.py` with the
`gguf-py` and `conversion` packages it imports, every member shall stay inside the target folder, and an archive without the converter or without its `conversion`
package shall be refused"). Cause: build b11381 moved the model classes of the converter into `conversion/`; the real conversion of 2026-12-01 failed with
`ModuleNotFoundError: No module named 'conversion'` because only `gguf-py` had been unpacked.

Oracle: a hand-made archive with a known member list: the converter, two files of `gguf-py/gguf`, two files of `conversion/`, and files that must not be unpacked
(`tools/`, a second converter script); hostile archives with a member that leaves the target and with a missing package.

Expected API of the implementation (`pitstudio_pipeline.reason.jobs`): `unpack_converter(archive: Path, dest: Path) -> Path` unpacks into `dest` the file
`convert_hf_to_gguf.py` and every file under `gguf-py/` and `conversion/` of the archive's single top folder, keeps the relative layout, overwrites nothing that
already holds the same bytes (idempotent), and returns `dest / "convert_hf_to_gguf.py"`. `runtime.PinError` for a member that leaves `dest`, for an archive without
the converter once and for an archive without a `conversion/__init__.py`.
"""

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest
from pitstudio_pipeline.reason import jobs, runtime

TOP = "llama.cpp-b11381"
FILES = {
    "convert_hf_to_gguf.py": b"import gguf\nimport conversion\n",
    "convert_lora_to_gguf.py": b"# another script\n",
    "gguf-py/gguf/__init__.py": b"# gguf\n",
    "gguf-py/gguf/constants.py": b"X = 1\n",
    "conversion/__init__.py": b"# conversion\n",
    "conversion/qwen.py": b"Y = 2\n",
    "tools/mtmd/x.py": b"# not needed\n",
}


def _zip(path: Path, files: dict[str, bytes], extra: dict[str, bytes] | None = None) -> Path:
    with zipfile.ZipFile(path, "w") as z:
        for name, data in {**files, **(extra or {})}.items():
            z.writestr(f"{TOP}/{name}" if not name.startswith("..") else name, data)
    return path


@pytest.mark.req("FR-015-56")
def test_the_converter_and_both_packages_are_unpacked_and_nothing_else(tmp_path: Path) -> None:
    out = jobs.unpack_converter(_zip(tmp_path / "src.zip", FILES), tmp_path / "tree")
    assert out == tmp_path / "tree" / "convert_hf_to_gguf.py"
    found = sorted(p.relative_to(tmp_path / "tree").as_posix() for p in (tmp_path / "tree").rglob("*") if p.is_file())
    assert found == [
        "conversion/__init__.py",
        "conversion/qwen.py",
        "convert_hf_to_gguf.py",
        "gguf-py/gguf/__init__.py",
        "gguf-py/gguf/constants.py",
    ]
    assert (tmp_path / "tree" / "conversion" / "qwen.py").read_bytes() == b"Y = 2\n"


@pytest.mark.req("FR-015-56")
def test_a_second_unpack_changes_nothing_and_completes_an_older_tree(tmp_path: Path) -> None:
    archive = _zip(tmp_path / "src.zip", FILES)
    tree = tmp_path / "tree"
    (tree / "gguf-py" / "gguf").mkdir(parents=True)
    (tree / "convert_hf_to_gguf.py").write_bytes(
        FILES["convert_hf_to_gguf.py"]
    )  # the tree of the failed run: no conversion package
    jobs.unpack_converter(archive, tree)
    assert (tree / "conversion" / "__init__.py").is_file()
    before = {p: p.read_bytes() for p in tree.rglob("*") if p.is_file()}
    jobs.unpack_converter(archive, tree)
    assert {p: p.read_bytes() for p in tree.rglob("*") if p.is_file()} == before


@pytest.mark.req("FR-015-56")
def test_a_member_that_leaves_the_target_is_refused(tmp_path: Path) -> None:
    archive = _zip(tmp_path / "src.zip", FILES, {f"{TOP}/conversion/../../evil.py": b"x"})
    with pytest.raises(runtime.PinError, match="leaves"):
        jobs.unpack_converter(archive, tmp_path / "tree")
    assert not (tmp_path / "evil.py").exists()


@pytest.mark.req("FR-015-56")
@pytest.mark.parametrize("missing", ["convert_hf_to_gguf.py", "conversion/__init__.py", "gguf-py/gguf/__init__.py"])
def test_an_archive_without_the_converter_or_a_package_is_refused(tmp_path: Path, missing: str) -> None:
    files = {k: v for k, v in FILES.items() if k != missing}
    with pytest.raises(runtime.PinError, match=r"converter|conversion|gguf"):
        jobs.unpack_converter(_zip(tmp_path / "src.zip", files), tmp_path / "tree")
