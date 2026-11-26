"""Cover reviewed semantic failures and preserve legacy profile behavior."""

import json

import pytest

from retrieval_graph.contracts.knowledge_graph import (
    GraphProfile,
    GraphSource,
    validate_extraction,
)
from retrieval_graph.offline.graph_extraction import extraction_messages
from retrieval_graph.offline.structured_graph_extraction import decode_records


def source(text):
    return GraphSource(
        knowledge_base_id="a" * 32,
        version_id="b" * 32,
        manifest_hash="c" * 64,
        source_id="d" * 32,
        source_sha256="e" * 64,
        document_id="f" * 32,
        generation="1" * 32,
        chunk_id="2" * 32,
        chunk_hash="3" * 64,
        filename="catalog.txt",
        knowledge_model="MMU",
        knowledge_version="v1",
        text='- code: "E01"\n  title: "FAULT"\n  text: '
        + json.dumps(text)
        + "\n  action: [Retry]\n",
    )


def decode(text, *, components=(), symptoms=(), actions=(), semantic=True):
    original = source(text)
    raw = json.dumps(
        {
            "records": [
                {
                    "record_id": "r0",
                    "components": list(components),
                    "symptoms": list(symptoms),
                    "actions": list(actions),
                }
            ]
        }
    )
    result = decode_records(
        raw,
        original,
        include_short_text=True,
        reviewed_mmu=True,
        canonical_boundaries=True,
        semantic_boundaries=semantic,
    )
    return validate_extraction(result, original)


@pytest.mark.parametrize("verb", ["Check", "Verify", "Inspect"])
def test_inspection_if_object_retains_operation_and_target(verb):
    text = f"{verb} if the wiring is correct."
    result = decode(
        text,
        components=[{"quote": "wiring"}],
        actions=[
            {
                "quote": text[:-1],
                "conditions": ["if the wiring is correct"],
                "certainty": "conditional",
            }
        ],
    )
    names = {item["entity_id"]: item["name"] for item in result["entities"]}
    recommendation = next(
        item
        for item in result["assertions"]
        if item["predicate"] == "RECOMMENDS_ACTION" and names[item["object"]] != "Retry"
    )
    assert names[recommendation["object"]] == text[:-1]
    assert recommendation["conditions"] == []
    assert recommendation["certainty"] == "stated"
    assert any(
        item["predicate"] == "TARGETS" and names[item["object"]] == "wiring"
        for item in result["assertions"]
    )


def test_inspection_object_does_not_remove_an_independent_prefix_condition():
    result = decode(
        "If hot, Check if the wiring is correct.",
        components=[{"quote": "wiring"}],
        actions=[
            {
                "quote": "Check if the wiring is correct",
                "certainty": "conditional",
                "conditions": ["If hot", "if the wiring is correct"],
            }
        ],
    )
    action = next(
        item for item in result["assertions"] if item["predicate"] == "TARGETS"
    )
    assert [item["quote"] for item in action["conditions"]] == ["If hot"]
    assert action["certainty"] == "conditional"


def test_component_roles_split_compounds_and_remove_generic_nonparts():
    result = decode(
        "Short circuit on the Selector TMC driver. Check wiring. "
        "There might be an issue with the electronics, hardware or filament tool.",
        components=[
            {"quote": name}
            for name in (
                "Selector TMC driver",
                "electronics",
                "hardware",
                "filament tool",
            )
        ],
        actions=[{"quote": "Check wiring"}],
    )
    names = {item["name"] for item in result["entities"] if item["type"] == "Component"}
    assert names == {"Selector", "TMC driver", "wiring"}


@pytest.mark.parametrize(
    "text,fragment",
    [
        ("MMU detected a power-related issue.", "power-related issue"),
        ("MMU MCU detected a 5V undervoltage.", "5V undervoltage"),
        (
            "Cannot perform the action, filament is already loaded.",
            "filament is already loaded",
        ),
        ("TMC driver for the Idler motor is almost overheating.", "almost overheating"),
    ],
)
def test_state_phrase_keeps_subject_and_source_polarity(text, fragment):
    result = decode(text, symptoms=[{"quote": fragment, "certainty": "possible"}])
    symptom = next(item for item in result["entities"] if item["type"] == "Symptom")
    assertion = next(
        item for item in result["assertions"] if item["predicate"] == "HAS_SYMPTOM"
    )
    assert symptom["name"] == text[:-1]
    assert assertion["certainty"] == "stated"
    assert assertion["polarity"] == (
        "negative" if text.startswith("Cannot") else "positive"
    )


def test_uncertain_state_remains_possible():
    result = decode(
        "There might be an issue with the electronics.",
        symptoms=[
            {
                "quote": "There might be an issue with the electronics",
                "certainty": "possible",
            }
        ],
    )
    fact = next(
        item for item in result["assertions"] if item["predicate"] == "HAS_SYMPTOM"
    )
    assert fact["certainty"] == "possible"


@pytest.mark.parametrize("modal", ["could have", "is likely to have"])
def test_other_uncertainty_expressions_preserve_subject_and_modality(modal):
    text = f"MMU {modal} a power issue."
    result = decode(text, symptoms=[{"quote": "power issue", "certainty": "possible"}])
    name = next(
        item["name"] for item in result["entities"] if item["type"] == "Symptom"
    )
    fact = next(
        item for item in result["assertions"] if item["predicate"] == "HAS_SYMPTOM"
    )
    assert name == text[:-1]
    assert fact["certainty"] == "possible"


def test_inspection_if_object_with_omitted_introducer_is_still_an_object():
    result = decode(
        "Check if the wiring is correct.",
        components=[{"quote": "wiring"}],
        actions=[
            {
                "quote": "Check if the wiring is correct",
                "conditions": ["the wiring is correct"],
                "certainty": "conditional",
            }
        ],
    )
    assert any(
        item["name"] == "Check if the wiring is correct" for item in result["entities"]
    )
    assert any(
        item["predicate"] == "TARGETS" and not item["conditions"]
        for item in result["assertions"]
    )


@pytest.mark.parametrize(
    "tip",
    ["Check if the wiring is correct.", "If the sensor is blocked, reset the MMU."],
)
def test_tip_instruction_is_not_automatically_a_symptom(tip):
    result = decode("Remove filament.\\n\\nTip: " + tip)
    assert not any(item["type"] == "Symptom" for item in result["entities"])


def test_tip_state_uses_the_same_negative_polarity_rules():
    result = decode("Remove filament.\\n\\nTip: Filament is not loaded.")
    fact = next(
        item for item in result["assertions"] if item["predicate"] == "HAS_SYMPTOM"
    )
    assert fact["polarity"] == "negative"


def test_try_reset_is_a_stated_recommendation():
    result = decode(
        "Try resetting the MMU.",
        actions=[
            {
                "quote": "Try resetting the MMU",
                "menu_action": "Retry",
                "certainty": "possible",
            }
        ],
    )
    recommendation = next(
        item
        for item in result["assertions"]
        if item["predicate"] == "RECOMMENDS_ACTION"
    )
    assert recommendation["certainty"] == "stated"


def test_tip_state_is_preserved_even_when_it_was_not_selected():
    result = decode(
        "Remove filament.\\n\\nTip: Filament is automatically ejected when the end of the spool is reached."
    )
    names = {item["entity_id"]: item["name"] for item in result["entities"]}
    fact = next(
        item for item in result["assertions"] if item["predicate"] == "HAS_SYMPTOM"
    )
    assert (
        names[fact["object"]]
        == "Filament is automatically ejected when the end of the spool is reached"
    )
    assert [item["quote"] for item in fact["conditions"]] == [
        "when the end of the spool is reached"
    ]


def test_new_profile_versions_both_record_and_generic_guidance():
    old = GraphProfile(
        model="fixture", endpoint_hash="a" * 64, prompt_version="manual-extract-v8"
    )
    new = GraphProfile(
        model="fixture", endpoint_hash="a" * 64, prompt_version="manual-extract-v9"
    )
    record_source = source("Check if the wiring is correct.")
    legacy = extraction_messages(record_source, old)[0]["content"]
    messages = extraction_messages(record_source, new)[0]["content"]
    assert "宾语从句" in messages and "宾语从句" not in legacy
    generic = record_source.model_copy(
        update={
            "text": "AX-1 contains Fan. Stop AX-1 before inspect Fan.",
            "knowledge_model": "AX-1",
        }
    )
    rules = extraction_messages(generic, new)[0]["content"]
    assert (
        "inspect" in rules and "REQUIRES_ACTION" in rules and "EquipmentModel" in rules
    )
    assert "主体" in messages


def test_new_normalization_is_bound_to_v9():
    profile = GraphProfile(
        model="fixture",
        endpoint_hash="a" * 64,
        prompt_version="manual-extract-v9",
        normalization="reviewed-mmu-v2",
    )
    assert profile.prompt_version == "manual-extract-v9"
    with pytest.raises(ValueError):
        GraphProfile(
            model="fixture",
            endpoint_hash="a" * 64,
            prompt_version="manual-extract-v8",
            normalization="reviewed-mmu-v2",
        )


def test_generic_endpoint_guidance_uses_a_separate_revision():
    original = source("AX-1 contains Fan. Stop AX-1 before inspect Fan.").model_copy(
        update={
            "text": "AX-1 contains Fan. Stop AX-1 before inspect Fan.",
            "knowledge_model": "AX-1",
        }
    )
    profile = GraphProfile(
        model="fixture", endpoint_hash="a" * 64, prompt_version="manual-extract-v10"
    )
    message = extraction_messages(original, profile)[0]["content"]
    assert "stop AX-1" in message and "不生成TARGETS" in message
    assert "inspect Fan" in message and "逐条删除" in message


def test_past_reset_event_is_a_state_and_not_a_requested_reset_target():
    from retrieval_graph.offline.reviewed_record_policy import semantic_facts
    from retrieval_graph.offline.structured_graph_extraction import RecordFacts

    text = "TMC driver for the Pulley motor was restarted. Check the wiring and connectors."
    facts = RecordFacts.model_validate(
        dict(
            record_id="r0",
            components=[{"quote": "TMC driver"}, {"quote": "Pulley motor"}],
            symptoms=[],
            actions=[
                {
                    "quote": "TMC driver for the Pulley motor was restarted",
                    "menu_action": "Retry",
                    "targets": ["TMC driver", "Pulley motor"],
                }
            ],
        )
    )
    fixed = semantic_facts(facts, [text], event_states=True)
    assert fixed.actions == []
    assert fixed.symptoms[0].quote == "TMC driver for the Pulley motor was restarted"


def test_event_projection_preserves_remaining_dependency_indices():
    from retrieval_graph.offline.reviewed_record_policy import semantic_facts
    from retrieval_graph.offline.structured_graph_extraction import RecordFacts

    facts = RecordFacts.model_validate(
        dict(
            record_id="r0",
            components=[],
            symptoms=[],
            actions=[
                {"quote": "Driver was restarted"},
                {"quote": "stop"},
                {
                    "quote": "inspect",
                    "requires": [1],
                    "order_evidence": ["stop before inspect"],
                },
            ],
        )
    )
    fixed = semantic_facts(
        facts, ["Driver was restarted. stop before inspect."], event_states=True
    )
    assert fixed.actions[1].requires == [0]


def test_event_projection_rejects_an_event_used_as_a_prerequisite():
    from retrieval_graph.offline.reviewed_record_policy import semantic_facts
    from retrieval_graph.offline.structured_graph_extraction import RecordFacts

    facts = RecordFacts.model_validate(
        dict(
            record_id="r0",
            components=[],
            symptoms=[],
            actions=[
                {"quote": "Driver was restarted"},
                {"quote": "inspect", "requires": [0]},
            ],
        )
    )
    with pytest.raises(ValueError):
        semantic_facts(facts, ["Driver was restarted. inspect."], event_states=True)


@pytest.mark.parametrize(
    "order", ["stop AX-1 before inspect Fan", "inspect Fan after stop AX-1"]
)
def test_explicit_source_order_corrects_a_reversed_model_dependency(order):
    from retrieval_graph.offline.reviewed_record_policy import prerequisite_order

    value = {
        "entities": [
            {"key": "stop", "name": "stop AX-1"},
            {"key": "inspect", "name": "inspect Fan"},
        ],
        "assertions": [
            {
                "subject": "stop",
                "predicate": "REQUIRES_ACTION",
                "object": "inspect",
                "evidence": [{"quote": order}],
                "conditions": [{"quote": "If hot"}],
            }
        ],
    }
    fixed = prerequisite_order(value)
    relation = fixed["assertions"][0]
    assert relation["subject"] == "inspect" and relation["object"] == "stop"
    assert relation["conditions"] == [{"quote": "If hot"}]


def test_catalog_state_coverage_adds_an_omitted_uncertain_state_only():
    from retrieval_graph.offline.reviewed_record_policy import semantic_facts
    from retrieval_graph.offline.structured_graph_extraction import RecordFacts

    facts = RecordFacts.model_validate(
        dict(record_id="r0", components=[], symptoms=[], actions=[])
    )
    result = semantic_facts(
        facts,
        [
            "There might be an issue with the electronics. Sensor is an optical component. Check the wiring."
        ],
        state_coverage=True,
    )
    assert len(result.symptoms) == 1
    assert result.symptoms[0].quote == "There might be an issue with the electronics"
    assert result.symptoms[0].certainty == "possible"


@pytest.mark.parametrize(
    "evidence,expected",
    [
        ("If Fan is hot, stop AX-1.", 0),
        ("For E01, stop AX-1.", 1),
        ("If E01 occurs, stop AX-1.", 1),
        ("For this fault, stop AX-1.", 1),
    ],
)
def test_generic_recommendation_requires_explicit_fault_action_binding(
    evidence, expected
):
    from retrieval_graph.offline.reviewed_record_policy import (
        source_bound_recommendations,
    )

    proposal = dict(
        entities=[
            dict(key="fault", type="FaultCode", name="E01"),
            dict(key="action", type="RepairAction", name="stop AX-1"),
        ],
        assertions=[
            dict(
                subject="fault",
                predicate="RECOMMENDS_ACTION",
                object="action",
                evidence=[dict(quote=evidence)],
            )
        ],
    )
    result = source_bound_recommendations(proposal)
    assert len(result["assertions"]) == expected


def test_generic_referential_binding_requires_one_fault_scope():
    from retrieval_graph.offline.reviewed_record_policy import (
        source_bound_recommendations,
    )

    proposal = dict(
        entities=[
            dict(key="f1", type="FaultCode", name="E01"),
            dict(key="f2", type="FaultCode", name="E02"),
            dict(key="a", type="RepairAction", name="stop AX-1"),
        ],
        assertions=[
            dict(
                subject="f1",
                predicate="RECOMMENDS_ACTION",
                object="a",
                evidence=[dict(quote="For this fault, stop AX-1.")],
            )
        ],
    )
    assert source_bound_recommendations(proposal)["assertions"] == []


def test_explicit_conditions_canonicalize_stated_but_preserve_possible():
    from retrieval_graph.offline.reviewed_record_policy import conditional_assertions

    proposal = dict(
        assertions=[
            dict(certainty="stated", conditions=[dict(quote="If hot")]),
            dict(certainty="possible", conditions=[dict(quote="If hot")]),
            dict(certainty="stated", conditions=[]),
        ]
    )
    normalized = conditional_assertions(proposal)
    assert [item["certainty"] for item in normalized["assertions"]] == [
        "conditional",
        "possible",
        "stated",
    ]
