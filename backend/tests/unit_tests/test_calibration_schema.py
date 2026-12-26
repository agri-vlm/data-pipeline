import pytest

from src.calibration.schema import CalibrationSettings


def candidate(name: str, model: str | None = None, **settings) -> dict:
    return {
        "name": name,
        "model": model or f"openai:{name}",
        "settings": settings,
        "input_price": 1.0,
        "output_price": 2.0,
    }


def calibration_config(**overrides) -> dict:
    config = {
        "translators": [candidate("alpha")],
        "judges": [candidate("beta"), candidate("gamma"), candidate("delta")],
        "held_out_share": 0.2,
        "fold_count": 5,
        "seed": 7,
        "bootstrap_resamples": 100,
        "min_pass_votes_options": [2, 3],
        "baseline": {"translator": candidate("base"), "judges": [candidate("base")] * 3},
        "refinement_models": {
            "translator": candidate("alpha"),
            "judges": [candidate("beta"), candidate("gamma"), candidate("delta")],
        },
        "refinement_sample_size": 10,
        "thresholds": {
            "agreement_floor": 0.8,
            "recall_floor": 0.9,
            "missed_error_ceiling": 0.02,
            "human_share_ceiling": 0.1,
            "recall_margin": 0.05,
            "missed_error_margin": 0.01,
            "refinement_error_ceiling": 0.1,
        },
    }
    return config | overrides


def test_combinations_pair_each_translator_with_every_set_of_three_other_models():
    settings = CalibrationSettings.model_validate(
        calibration_config(
            translators=[candidate("alpha"), candidate("beta")],
            judges=[candidate(name) for name in ("alpha", "beta", "gamma", "delta")],
        )
    )

    combinations = settings.list_combinations()

    assert [combination.name for combination in combinations] == [
        "alpha_beta_delta_gamma",
        "beta_alpha_delta_gamma",
    ]
    assert combinations[0].translator.name == "alpha"
    assert [judge.name for judge in combinations[0].judges] == ["beta", "gamma", "delta"]


def test_combination_name_does_not_depend_on_the_order_of_judges():
    judges = [candidate("delta"), candidate("beta"), candidate("gamma")]

    settings = CalibrationSettings.model_validate(calibration_config(judges=judges))

    assert [combination.name for combination in settings.list_combinations()] == ["alpha_beta_delta_gamma"]


def test_two_settings_of_one_model_never_share_a_combination():
    judges = [
        candidate("beta-low", "openai:beta", thinking="low"),
        candidate("beta-high", "openai:beta", thinking="high"),
        candidate("alpha-judge", "openai:alpha"),
        candidate("gamma"),
        candidate("delta"),
    ]

    settings = CalibrationSettings.model_validate(calibration_config(judges=judges))

    assert [combination.name for combination in settings.list_combinations()] == [
        "alpha_beta-low_delta_gamma",
        "alpha_beta-high_delta_gamma",
    ]


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        pytest.param({"judges": [candidate("beta"), candidate("gamma")]}, "no combination", id="two_judges"),
        pytest.param({"translators": [candidate("beta")]}, "no combination", id="translator_judges_itself"),
        pytest.param({"translators": []}, "translators", id="no_translator"),
        pytest.param({"translators": [candidate("alpha"), candidate("alpha", "openai:other")]}, "alpha", id="name"),
        pytest.param({"translators": [candidate("beta", "openai:alpha")]}, "beta", id="name_across_lists"),
        pytest.param({"translators": [candidate("a_b")]}, "name", id="name_with_separator"),
        pytest.param({"translators": [candidate("alpha", "no-provider")]}, "model", id="model_without_provider"),
        pytest.param({"fold_count": 1}, "fold_count", id="one_fold"),
        pytest.param({"held_out_share": 1.0}, "held_out_share", id="nothing_left_to_tune"),
        pytest.param({"min_pass_votes_options": [1]}, "min_pass_votes_options", id="one_vote"),
        pytest.param({"min_pass_votes_options": []}, "min_pass_votes_options", id="no_vote_option"),
        pytest.param({"thresholds": {"agreement_floor": 0.8}}, "recall_floor", id="missing_threshold"),
        pytest.param({"unknown": 1}, "unknown", id="unknown_field"),
    ],
)
def test_invalid_calibration_settings_are_rejected(overrides, message):
    with pytest.raises(ValueError, match=message):
        CalibrationSettings.model_validate(calibration_config(**overrides))


def test_baseline_may_repeat_one_model_but_refinement_models_may_not():
    base = candidate("base")

    settings = CalibrationSettings.model_validate(calibration_config())

    assert settings.baseline.name == "base_base_base_base"
    with pytest.raises(ValueError, match="refinement_models"):
        CalibrationSettings.model_validate(
            calibration_config(refinement_models={"translator": base, "judges": [base] * 3})
        )


def test_one_name_cannot_define_two_candidates_across_sections():
    baseline = {"translator": candidate("alpha", "openai:other"), "judges": [candidate("base")] * 3}

    with pytest.raises(ValueError, match="alpha has two different definitions"):
        CalibrationSettings.model_validate(calibration_config(baseline=baseline))


def test_allow_same_model_keeps_every_set_of_three_judge_candidates():
    judges = [candidate("beta", "openai:one"), candidate("gamma", "openai:one"), candidate("delta", "openai:two")]
    refinement = {"translator": judges[0], "judges": judges}

    settings = CalibrationSettings.model_validate(
        calibration_config(
            translators=[candidate("alpha", "openai:one")],
            judges=judges,
            refinement_models=refinement,
            allow_same_model=True,
        )
    )

    assert [combination.name for combination in settings.list_combinations()] == ["alpha_beta_delta_gamma"]


def test_repeated_models_give_no_combination_by_default():
    judges = [candidate("one", "openai:one"), candidate("two", "openai:one"), candidate("three", "openai:two")]

    with pytest.raises(ValueError, match="no combination"):
        CalibrationSettings.model_validate(calibration_config(judges=judges))
