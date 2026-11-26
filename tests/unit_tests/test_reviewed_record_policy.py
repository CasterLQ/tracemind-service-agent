"""Regress the MMU role and qualification rules explicitly confirmed by human review."""

import json
import pytest

from retrieval_graph.contracts.knowledge_graph import GraphSource, validate_extraction


def test_reviewed_normalization_requires_the_versioned_policy_profile():
    from pydantic import ValidationError
    from retrieval_graph.contracts.knowledge_graph import GraphProfile

    profile = GraphProfile(
        model="fixture",
        endpoint_hash="a" * 64,
        prompt_version="manual-extract-v8",
        normalization="reviewed-mmu-v1",
    )
    assert profile.normalization == "reviewed-mmu-v1"
    with pytest.raises(ValidationError):
        GraphProfile(
            model="fixture",
            endpoint_hash="a" * 64,
            prompt_version="manual-extract-v3",
            normalization="reviewed-mmu-v1",
        )


def test_cli_passes_reviewed_normalization(monkeypatch, capsys):
    import sys
    from scripts import extract_knowledge_graph as command

    received = {}

    async def extract(settings, **options):
        received.update(options)
        return {"status": "completed", "actual_http": 0}

    monkeypatch.setattr(command, "extract", extract)
    monkeypatch.setattr(command, "Settings", lambda: object())
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "extract",
            "--live",
            "--confirm-scope",
            "--actor",
            "alice",
            "--knowledge-base",
            "a" * 32,
            "--version",
            "b" * 32,
            "--output",
            "private-evidence/test",
            "--prompt-version",
            "manual-extract-v8",
            "--normalization",
            "reviewed-mmu-v1",
        ],
    )
    command.main()
    assert received["normalization"] == "reviewed-mmu-v1"
    assert json.loads(capsys.readouterr().out)["status"] == "completed"


def source(text, model="MMU"):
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
        knowledge_model=model,
        knowledge_version="v1",
        text='- code: "E01"\n  title: "FAULT"\n  text: '
        + json.dumps(text)
        + "\n  action: [Retry]\n",
    )


def decode(record_source, components, actions, symptoms, canonical_boundaries=False):
    from retrieval_graph.offline.structured_graph_extraction import decode_records

    raw = {
        "records": [
            {
                "record_id": "r0",
                "components": components,
                "actions": actions,
                "symptoms": symptoms,
            }
        ]
    }
    return validate_extraction(
        decode_records(
            json.dumps(raw),
            record_source,
            include_short_text=True,
            reviewed_mmu=True,
            canonical_boundaries=canonical_boundaries,
        ),
        record_source,
    )


def test_mmu_material_and_device_role_projection_removes_invalid_targets():
    result = decode(
        source("MMU failed. Ensure filament can move."),
        [{"quote": "MMU"}, {"quote": "filament"}],
        [{"quote": "Ensure filament can move", "targets": ["filament"]}],
        [{"quote": "MMU failed"}],
    )
    assert not any(item["type"] == "Component" for item in result["entities"])
    assert not any(
        item["predicate"] in {"INVOLVES_COMPONENT", "TARGETS"}
        for item in result["assertions"]
    )


def test_generic_sensor_alias_and_inspection_only_wiring_are_source_bound():
    result = decode(
        source("Filament sensor failed. Check that sensor works. Check the wiring."),
        [{"quote": "Filament sensor"}, {"quote": "sensor"}],
        [
            {"quote": "Check that sensor works", "targets": ["sensor"]},
            {"quote": "Check the wiring"},
        ],
        [{"quote": "Filament sensor failed"}],
    )
    entities = {item["entity_id"]: item for item in result["entities"]}
    components = [
        item["name"] for item in entities.values() if item["type"] == "Component"
    ]
    assert components == ["Filament sensor", "wiring"]
    wiring = next(
        item
        for item in result["assertions"]
        if item["predicate"] == "INVOLVES_COMPONENT"
        and entities[item["object"]]["name"] == "wiring"
    )
    assert wiring["certainty"] == "possible"
    assert any(
        item["predicate"] == "TARGETS" and entities[item["object"]]["name"] == "wiring"
        for item in result["assertions"]
    )


def test_action_name_excludes_prefix_and_suffix_conditions():
    result = decode(
        source(
            "If the issue persists contact support. Refine the sensor calibration, if needed."
        ),
        [{"quote": "sensor"}],
        [
            {
                "quote": "If the issue persists contact support",
                "certainty": "conditional",
                "conditions": ["If the issue persists"],
            },
            {
                "quote": "Refine the sensor calibration, if needed",
                "certainty": "conditional",
                "conditions": ["if needed"],
                "targets": ["sensor"],
            },
        ],
        [],
    )
    names = {item["name"] for item in result["entities"]}
    assert {"contact support", "Refine the sensor calibration"} <= names
    assert "If the issue persists contact support" not in names
    conditional = [
        item for item in result["assertions"] if item["certainty"] == "conditional"
    ]
    assert len(conditional) >= 2 and all(item["conditions"] for item in conditional)


def test_condition_only_component_is_not_inferred_as_an_action_target():
    result = decode(
        source("Check the wiring if the sensor fails."),
        [{"quote": "wiring"}, {"quote": "sensor"}],
        [
            {
                "quote": "Check the wiring if the sensor fails",
                "conditions": ["if the sensor fails"],
                "targets": ["wiring"],
            }
        ],
        [],
        canonical_boundaries=True,
    )
    names = {item["entity_id"]: item["name"] for item in result["entities"]}
    targets = {
        names[item["object"]]
        for item in result["assertions"]
        if item["predicate"] == "TARGETS"
    }
    assert targets == {"wiring"}


def test_temporal_condition_stays_with_its_own_coordinated_action():
    result = decode(
        source("MMU failed. Check the wiring, and when the MMU board is hot, cool it."),
        [{"quote": "wiring"}, {"quote": "MMU board"}],
        [
            {"quote": "Check the wiring"},
            {"quote": "cool it", "conditions": ["when the MMU board is hot"]},
        ],
        [{"quote": "MMU failed"}],
        canonical_boundaries=True,
    )
    names = {item["entity_id"]: item["name"] for item in result["entities"]}
    check = next(
        item
        for item in result["assertions"]
        if item["predicate"] == "RECOMMENDS_ACTION"
        and names[item["object"]] == "Check the wiring"
    )
    assert check["conditions"] == []


def test_symptom_alias_preserves_which_device_owns_each_version():
    primary = "MMU FW version 3 is incompatible with printer FW version 4"
    short = "MMU FW version 4 is incompatible with printer FW version 3"
    record_source = source(primary + ".")
    record_source = record_source.model_copy(
        update={
            "text": record_source.text.replace(
                "  action:", "  text_short: " + json.dumps(short + ".") + "\n  action:"
            )
        }
    )
    result = decode(record_source, [], [], [{"quote": primary}, {"quote": short}])
    assert len([item for item in result["entities"] if item["type"] == "Symptom"]) == 2


def test_reviewed_material_rule_is_scoped_to_mmu():
    result = decode(
        source("Filament failed. Inspect filament.", model="Lamp"),
        [{"quote": "filament"}],
        [{"quote": "Inspect filament", "targets": ["filament"]}],
        [{"quote": "Filament failed"}],
    )
    assert any(
        item["type"] == "Component" and item["name"] == "filament"
        for item in result["entities"]
    )


def test_glossary_completion_is_limited_to_action_objects_and_alias_anchors():
    result = decode(
        source("MMU sensor failed while loading to extruder. Check the wiring."),
        [{"quote": "sensor"}],
        [{"quote": "Check the wiring"}],
        [{"quote": "sensor failed while loading to extruder"}],
    )
    components = {
        item["name"] for item in result["entities"] if item["type"] == "Component"
    }
    assert components == {"sensor", "wiring"}


def test_known_device_target_does_not_require_a_duplicate_component_hint():
    result = decode(
        source("MMU failed. reset MMU."),
        [],
        [{"quote": "reset MMU", "targets": ["MMU"]}],
        [{"quote": "MMU failed"}],
    )
    assert not any(item["predicate"] == "TARGETS" for item in result["assertions"])


def test_excluded_component_still_requires_an_exact_source_occurrence():
    from retrieval_graph.errors import AppError

    with pytest.raises(AppError):
        decode(
            source("MMU failed."),
            [{"quote": "filament"}],
            [],
            [{"quote": "MMU failed"}],
        )


@pytest.mark.parametrize(
    "short,expected",
    [
        ("MMU FW version is incompatible with printer FW", 1),
        ("MMU FW version is not incompatible with printer FW", 2),
        ("MMU FW version 3.0.1 is incompatible with printer FW", 2),
    ],
)
def test_symptom_alias_keeps_negation_and_version_differences(short, expected):
    primary = "The MMU firmware version is incompatible with the printer's FW"
    record_source = source(primary + ".")
    record_source = record_source.model_copy(
        update={
            "text": record_source.text.replace(
                "  action:", "  text_short: " + json.dumps(short + ".") + "\n  action:"
            )
        }
    )
    result = decode(record_source, [], [], [{"quote": primary}, {"quote": short}])
    assert (
        len([item for item in result["entities"] if item["type"] == "Symptom"])
        == expected
    )


def test_boundary_normalization_retains_while_and_expands_if_from_source():
    result = decode(
        source(
            "Filament sensor failed while unloading filament. If the issue persists contact support."
        ),
        [{"quote": "Filament sensor"}],
        [
            {
                "quote": "If the issue persists contact support",
                "certainty": "conditional",
                "conditions": ["the issue persists"],
            }
        ],
        [{"quote": "Filament sensor failed while unloading filament."}],
        canonical_boundaries=True,
    )
    names = {item["entity_id"]: item["name"] for item in result["entities"]}
    symptom = next(
        item for item in result["assertions"] if item["predicate"] == "HAS_SYMPTOM"
    )
    assert [item["quote"] for item in symptom["conditions"]] == [
        "while unloading filament"
    ]
    action = next(
        item
        for item in result["assertions"]
        if item["predicate"] == "RECOMMENDS_ACTION" and names[item["object"]] != "Retry"
    )
    assert names[action["object"]] == "contact support"
    assert action["conditions"][0]["quote"] == "If the issue persists"


def test_coordinated_inspection_fragments_use_the_same_source_sentence():
    result = decode(
        source(
            "Pulley motor stalled. Ensure the pulley can move and check the wiring."
        ),
        [{"quote": "Pulley motor"}, {"quote": "pulley"}],
        [
            {"quote": "Ensure the pulley can move", "targets": ["pulley"]},
            {"quote": "check the wiring"},
        ],
        [{"quote": "Pulley motor stalled."}],
        canonical_boundaries=True,
    )
    names = {
        item["name"] for item in result["entities"] if item["type"] == "RepairAction"
    }
    assert names == {"Retry", "Ensure the pulley can move and check the wiring."}


def test_normalized_dependency_keeps_the_same_source_condition_as_recommendation():
    result = decode(
        source("MMU failed. If hot, cool the Fan before reset the unit."),
        [{"quote": "Fan"}],
        [
            {"quote": "cool the Fan"},
            {
                "quote": "reset the unit",
                "certainty": "conditional",
                "conditions": ["hot"],
                "requires": [0],
                "order_evidence": ["cool the Fan before reset the unit"],
            },
        ],
        [{"quote": "MMU failed"}],
        canonical_boundaries=True,
    )
    dependency = next(
        item for item in result["assertions"] if item["predicate"] == "REQUIRES_ACTION"
    )
    assert dependency["conditions"][0]["quote"] == "If hot"


@pytest.mark.anyio
async def test_reviewed_normalization_checks_source_scope_before_claim(runtime):
    from hashlib import sha256
    from retrieval_graph.contracts.knowledge_graph import GraphProfile
    from retrieval_graph.errors import AppError
    from retrieval_graph.offline.graph_extraction import (
        GraphExtractor,
        ExtractionBudget,
    )

    profile = GraphProfile(
        model=runtime.settings.chat_model,
        endpoint_hash=sha256(runtime.settings.chat_base_url.encode()).hexdigest(),
        prompt_version="manual-extract-v8",
        normalization="reviewed-mmu-v1",
        chat_thinking=runtime.settings.chat_thinking,
        json_mode=runtime.settings.chat_json_mode,
    )

    class Store:
        async def detail(self, actor, unit_id):
            return {
                "status": "pending",
                "profile": profile.model_dump(),
                "source": source("Lamp failed.", model="Lamp").model_dump(),
            }

        async def claim(self, actor, unit_id):
            raise AssertionError("Wrong-scope policy must stop before claiming or HTTP")

    with pytest.raises(AppError) as error:
        await GraphExtractor(
            Store(), object(), runtime.settings, ExtractionBudget()
        ).run("alice", "unit")
    assert error.value.code == "GRAPH_PROFILE_MISMATCH"
