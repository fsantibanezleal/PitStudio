# ruff: noqa: E501
"""T-009-030 - FR-009-18, FR-009-22: each D-FINE variant is built with its own configuration, whatever was built before it in the process.

Job 9a (2026-12-05) built D-FINE-N, then D-FINE-S in one process and loaded the trained D-FINE-S checkpoint into a model whose decoder width
was the one of D-FINE-N (`size mismatch ... linear1.weight: checkpoint [1024, 256], current model [512, 256]`): the upstream YAML loader keeps
one process-wide module configuration that a first build leaves behind. Oracles (independent of the code under test): the decoder layer widths
and the class-head shapes of the real fine-tuned checkpoints of 2026-12-05 (`d-fine-n-S`: linear1 [512, 128], head [5, 128]; `d-fine-s-S` and
`d-fine-s-U`: linear1 [1024, 256], head [5, 256]).

Expected behaviour of `pitstudio_pipeline.perception.dfine.make_config(model, num_classes=5)`: the model of the variant has exactly the shapes
above for every build order, a state dict of a variant loads strictly into a model of that variant built after the other one, two configs
alive together keep their own shapes, and a variant name that is not N or S is refused.
Environment: the pinned upstream checkout at `PITSTUDIO_DFINE_CODE` (default `<PITSTUDIO_MODELS>/code/D-FINE`); torch on the CPU.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "pipeline" / "src"))  # pipeline lane package (uv `package = false`)

if "PITSTUDIO_DFINE_CODE" not in os.environ and "PITSTUDIO_MODELS" in os.environ:
    os.environ["PITSTUDIO_DFINE_CODE"] = str(Path(os.environ["PITSTUDIO_MODELS"]) / "code" / "D-FINE")

from pitstudio_pipeline.perception import dfine  # noqa: E402

# (decoder layer 0 linear1 shape, class head shape) of each variant at 5 classes
SHAPES = {"d-fine-n": ((512, 128), (5, 128)), "d-fine-s": ((1024, 256), (5, 256))}
KEYS = ("decoder.decoder.layers.0.linear1.weight", "decoder.enc_score_head.weight")


def _shapes(model: str) -> tuple[tuple[int, ...], tuple[int, ...]]:
    state = dfine.make_config(model, num_classes=5).model.state_dict()
    return tuple(state[KEYS[0]].shape), tuple(state[KEYS[1]].shape)


@pytest.mark.parametrize(
    "order",
    [("d-fine-s",), ("d-fine-n", "d-fine-s"), ("d-fine-s", "d-fine-n", "d-fine-s", "d-fine-n")],
)
def test_every_variant_has_its_own_shapes_in_every_build_order(order: tuple[str, ...]) -> None:
    for model in order:
        assert _shapes(model) == SHAPES[model], f"{model} built in the order {order}"


def test_a_state_dict_of_a_variant_loads_strictly_into_a_model_built_after_the_other_variant() -> None:
    _ = dfine.make_config("d-fine-n", num_classes=5).model  # the other variant first, as the job did
    reference = dfine.make_config("d-fine-s", num_classes=5).model.state_dict()
    assert tuple(reference[KEYS[0]].shape) == SHAPES["d-fine-s"][0]  # the oracle shape, not just self-consistency
    _ = dfine.make_config("d-fine-n", num_classes=5).model  # a build of the other variant in between
    other = dfine.make_config("d-fine-s", num_classes=5).model
    result = other.load_state_dict(reference, strict=True)
    assert not result.missing_keys
    assert not result.unexpected_keys
    assert dfine.infer_variant(reference) == ("d-fine-s", 5)


def test_the_two_configs_alive_together_keep_their_own_shapes() -> None:
    cfg_n, cfg_s = dfine.make_config("d-fine-n", num_classes=5), dfine.make_config("d-fine-s", num_classes=5)
    state_s, state_n = cfg_s.model.state_dict(), cfg_n.model.state_dict()
    assert tuple(state_s[KEYS[0]].shape) == SHAPES["d-fine-s"][0]
    assert tuple(state_n[KEYS[0]].shape) == SHAPES["d-fine-n"][0]


def test_an_unknown_variant_is_refused() -> None:
    with pytest.raises(ValueError, match="d-fine-m"):
        dfine.make_config("d-fine-m", num_classes=5)


def test_an_absent_checkpoint_is_reported_with_its_path_before_any_cuda_work(tmp_path: Path) -> None:
    from pitstudio_pipeline.perception import infer

    missing = tmp_path / "d-fine-s-S" / "checkpoint_epoch040.pth"
    for predict in (infer.predict_dfine, infer.predict_rfdetr):
        with pytest.raises(FileNotFoundError, match=r"checkpoint_epoch040.pth does not exist"):
            predict(missing, [], tmp_path)
