import subprocess
import sys
from types import SimpleNamespace

import pytest
import torch
from torch import nn

from expkit.checks import (
    QuickCheckError,
    _finite_number,
    _train_id_digest,
    assert_can_overfit,
    assert_conditioning_used,
    assert_flag_off_identical,
    assert_flag_on_differs,
    assert_no_silent_defaults,
    assert_physical_scale_and_disjoint,
    assert_train_fit_provenance,
    compare_arms,
    stamp_train_fit,
)


def test_conditioning_guard_and_fit_provenance():
    assert_conditioning_used(1.0, [1.5, 1.6], cond_only_gain=1.0)
    with pytest.raises(ValueError, match="COND_IGNORED.*ligand"):
        assert_conditioning_used(1.0, [1.1, 1.2], cond_only_gain=1.0, feature_name="ligand")
    transform = stamp_train_fit(SimpleNamespace(), ["b", "a", "a"])
    assert_train_fit_provenance({"scale": transform}, ["a", "b"])
    with pytest.raises(ValueError, match="FIT_LEAK"):
        assert_train_fit_provenance({"scale": transform}, ["a", "c"])
    with pytest.raises(ValueError, match="FIT_UNSTAMPED"):
        assert_train_fit_provenance({"scale": SimpleNamespace()}, ["a"])


def _arm(values, *, trials=2, space="grid", selected_on="val", seed_start=0):
    return [
        {
            "seed": seed_start + index,
            "val_error": value,
            "tuning_trials": trials,
            "search_space_id": space,
            "selected_on": selected_on,
        }
        for index, value in enumerate(values)
    ]


@pytest.mark.parametrize(
    ("baseline", "candidate", "verdict"),
    [
        ([1.0, 1.1, 0.9], [0.5, 0.6, 0.4], "WIN"),
        ([0.5, 0.6, 0.4], [1.0, 1.1, 0.9], "LOSS"),
        ([1.0, 1.1, 0.9], [1.0, 1.1, 0.9], "NOISE"),
    ],
)
def test_compare_arms_verdicts(baseline, candidate, verdict):
    result = compare_arms(_arm(baseline), _arm(candidate))
    assert result["verdict"] == verdict


def test_compare_arms_rejects_lying_metadata():
    with pytest.raises(ValueError, match="UNDER_SEEDED"):
        compare_arms(_arm([1.0, 1.0]), _arm([1.0, 1.0]))
    with pytest.raises(ValueError, match="SELECTED_NOT_ON_VAL"):
        compare_arms(_arm([1.0, 1.0, 1.0], selected_on="train"), _arm([1.0, 1.0, 1.0]))
    with pytest.raises(ValueError, match="NUISANCE_CONFOUND"):
        compare_arms(_arm([1.0, 1.0, 1.0]), _arm([1.0, 1.0, 1.0], trials=3))


def test_compare_arms_rejects_zero_variance_and_seed_mismatch():
    with pytest.raises(ValueError, match="ZERO_VARIANCE"):
        compare_arms(_arm([1.0, 1.0, 1.0]), _arm([0.5, 0.6, 0.7]))
    with pytest.raises(ValueError, match="SEED_MISMATCH"):
        compare_arms(_arm([1.0, 1.1, 0.9]), _arm([0.5, 0.6, 0.7], seed_start=4))


def test_numeric_and_train_id_guards_reject_collisions_and_strings():
    with pytest.raises(ValueError):
        _finite_number("0.1", "value")
    with pytest.raises(ValueError):
        compare_arms(_arm(["0.1", 0.2, 0.3]), _arm([0.2, 0.3, 0.4]))
    assert _train_id_digest(["a\nb", "c"])[0] != _train_id_digest(["a", "b\nc"])[0]


def test_silent_default_guard_accepts_clean_source(tmp_path):
    (tmp_path / "clean.py").write_text('solvent = row.get("solvent")\n')
    assert_no_silent_defaults(tmp_path, {"solvent", "smd_solvent"})


@pytest.mark.parametrize(
    "source",
    ['row.get("smd_solvent", "TetraHydroFuran")', 'row.get("solvent") or "THF"'],
)
def test_silent_default_guard_rejects_fallbacks(tmp_path, source):
    (tmp_path / "bad.py").write_text(source + "\n")
    with pytest.raises(ValueError, match=r"bad.py:1"):
        assert_no_silent_defaults(tmp_path, {"solvent", "smd_solvent"})


def test_physical_scale_guard_passes_valid_disjoint_values():
    assert_physical_scale_and_disjoint(
        [-500.1, -501.2], min_value=-600, max_value=-500, forbidden_reference_values=[-88.44]
    )


def test_physical_scale_guard_rejects_out_of_range_and_copied_values():
    with pytest.raises(ValueError, match=r"index|values\[0\].*-88.44"):
        assert_physical_scale_and_disjoint([-88.44], max_value=-500.0)
    with pytest.raises(ValueError, match="forbidden reference"):
        assert_physical_scale_and_disjoint(
            [-88.44172367], forbidden_reference_values=[-88.44172367], label="dft_values"
        )


def make_batch():
    torch.manual_seed(4)
    inputs = torch.randn(32, 2)
    targets = inputs[:, :1] * 2 - inputs[:, 1:]
    return inputs, targets


class TinyModel(nn.Module):
    def __init__(self, extra=False):
        super().__init__()
        if extra:
            self.extra = nn.Linear(2, 1)
        self.linear = nn.Linear(2, 1)

    def forward(self, inputs):
        return self.linear(inputs)


def forward_and_loss(model, batch):
    inputs, targets = batch
    output = model(inputs)
    return output, nn.functional.mse_loss(output, targets)


def test_flag_off_matches_when_disabled_module_is_not_constructed():
    batch = make_batch()
    assert_flag_off_identical(
        lambda config: TinyModel(extra=config["enabled"]),
        forward_and_loss,
        batch,
        {"enabled": False},
        {"enabled": False},
    )


def test_flag_off_detects_disabled_parameterized_module_construction():
    batch = make_batch()
    with pytest.raises(QuickCheckError, match="output"):
        assert_flag_off_identical(
            lambda config: TinyModel(extra=config["enabled"]),
            forward_and_loss,
            batch,
            {"enabled": True},
            {"enabled": False},
        )


def test_flag_off_compares_dictionary_outputs():
    batch = make_batch()

    def dict_forward(model, data):
        output, loss = forward_and_loss(model, data)
        return {"prediction": output}, loss

    assert_flag_off_identical(lambda config: TinyModel(), dict_forward, batch, {}, {})


def test_can_overfit_small_batch():
    assert_can_overfit(
        lambda config: TinyModel(),
        forward_and_loss,
        make_batch(),
        {},
        loss_threshold=0.01,
        lr=0.05,
    )


def test_non_trainable_model_reports_initial_and_final_loss():
    model = TinyModel()
    for parameter in model.parameters():
        parameter.requires_grad = False
    with pytest.raises(QuickCheckError, match=r"first loss=.*last loss="):
        assert_can_overfit(lambda config: model, forward_and_loss, make_batch(), {}, 0.01)


def test_cli_import_does_not_import_torch():
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; import expkit.cli; assert 'torch' not in sys.modules",
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr


def test_flag_off_compares_nested_outputs_and_detects_nested_difference():
    batch = make_batch()

    def nested_forward(model, data):
        output, loss = forward_and_loss(model, data)
        nested = {"a": (output, {"b": output})}
        if model.extra_difference:
            nested["a"][1]["b"] = output + 1
        return nested, loss

    class NestedModel(TinyModel):
        def __init__(self, extra_difference=False):
            super().__init__()
            self.extra_difference = extra_difference

    assert_flag_off_identical(
        lambda config: NestedModel(config["different"]),
        nested_forward,
        batch,
        {"different": False},
        {"different": False},
    )
    with pytest.raises(QuickCheckError, match="differs"):
        assert_flag_off_identical(
            lambda config: NestedModel(config["different"]),
            nested_forward,
            batch,
            {"different": False},
            {"different": True},
        )


def test_flag_off_compares_python_float_losses():
    batch = make_batch()

    def float_loss_forward(model, data):
        output, loss = forward_and_loss(model, data)
        return output, loss.item()

    assert_flag_off_identical(lambda config: TinyModel(), float_loss_forward, batch, {}, {})


def test_flag_off_rejects_unsupported_string_outputs():
    batch = make_batch()

    def string_forward(model, data):
        output, loss = forward_and_loss(model, data)
        return {"label": "unsupported", "prediction": output}, loss

    with pytest.raises(QuickCheckError, match="unsupported"):
        assert_flag_off_identical(lambda config: TinyModel(), string_forward, batch, {}, {})


class GatedModel(TinyModel):
    def __init__(self, config):
        super().__init__()
        self.gate = nn.Parameter(torch.tensor(config["gate"]))
        self.wired = config.get("wired", True)

    def forward(self, inputs):
        output = super().forward(inputs)
        return output + self.gate if self.wired else output


def test_flag_on_differs_immediately_and_skips_step():
    def step(model, batch):
        pytest.fail("an immediate difference does not require an optimizer step")

    assert_flag_on_differs(
        GatedModel, forward_and_loss, make_batch(), {"gate": 0.0}, {"gate": 1.0}, step_fn=step
    )


def test_flag_on_differs_after_one_step_for_zero_initialized_gate():
    calls = []

    def step(model, batch):
        calls.append(model)
        optimizer = torch.optim.SGD([model.gate], lr=0.1)
        _, loss = forward_and_loss(model, batch)
        loss.backward()
        optimizer.step()

    assert_flag_on_differs(
        GatedModel, forward_and_loss, make_batch(), {"gate": 0.0}, {"gate": 0.0}, step_fn=step
    )
    assert len(calls) == 1
    assert calls[0].gate.item() != 0


@pytest.mark.parametrize("with_step", [False, True])
def test_flag_on_rejects_unwired_module(with_step):
    def step(model, batch):
        optimizer = torch.optim.SGD([model.gate], lr=0.1)
        _, loss = forward_and_loss(model, batch)
        loss.backward()
        optimizer.step()
        assert model.gate.grad is None

    with pytest.raises(ValueError) as failure:
        assert_flag_on_differs(
            GatedModel,
            forward_and_loss,
            make_batch(),
            {"gate": 0.0},
            {"gate": 1.0, "wired": False},
            step_fn=step if with_step else None,
        )
    assert str(failure.value) == (
        "flag=True produced output identical to flag=False baseline; "
        "verify the config flag is wired into forward() and new module parameters "
        "receive non-zero gradients in the optimizer"
    )


def test_flag_on_propagates_unsupported_output_error():
    def unsupported_forward(model, batch):
        return "unsupported", None

    with pytest.raises(QuickCheckError, match="unsupported"):
        assert_flag_on_differs(lambda _: TinyModel(), unsupported_forward, make_batch(), {}, {})


class DropoutModel(nn.Module):
    def __init__(self):
        super().__init__()
        self.dropout = nn.Dropout(0.5)
        self.linear = nn.Linear(2, 1)

    def forward(self, inputs):
        return self.linear(inputs) + self.dropout(torch.ones_like(self.linear(inputs)) * 0.1)


def test_can_overfit_with_dropout_in_fixed_seed():
    assert_can_overfit(
        lambda config: DropoutModel(),
        forward_and_loss,
        make_batch(),
        {},
        loss_threshold=0.005,
        steps=300,
        lr=0.03,
        seed=3,
    )


def test_discovery_and_bandaid_guards(tmp_path):
    from expkit.checks import (
        assert_no_bandaid_comments,
        discover_module_files,
        verify_discovered_modules,
    )

    (tmp_path / "mod_b.py").touch()
    (tmp_path / "mod_a.py").touch()
    assert [path.name for path in discover_module_files(tmp_path)] == ["mod_a.py", "mod_b.py"]
    assert verify_discovered_modules(tmp_path, {"a", "mod_b"}) == ["mod_a", "mod_b"]
    with pytest.raises(RuntimeError, match="mod_b.py"):
        verify_discovered_modules(tmp_path, {"a"})
    source = tmp_path / "sample.py"
    source.write_text('text = "# temporary hack"\nx = 1  # TEMPORARY HACK\n')
    with pytest.raises(ValueError, match=r"sample.py:2"):
        assert_no_bandaid_comments(source)
