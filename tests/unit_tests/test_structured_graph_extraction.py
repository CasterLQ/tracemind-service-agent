"""Regress source-owned record identities and complete body fact construction."""

import json

import pytest

from retrieval_graph.contracts.knowledge_graph import (
    Extraction,
    GraphSource,
    validate_extraction,
)
from retrieval_graph.errors import AppError


def test_v6_messages_use_body_schema_and_generic_fallback(record_source):
    from retrieval_graph.contracts.knowledge_graph import GraphProfile
    from retrieval_graph.offline.graph_extraction import extraction_messages

    profile = GraphProfile(
        prompt_version="manual-extract-v6", model="fixture", endpoint_hash="a" * 64
    )
    messages = extraction_messages(record_source, profile)
    data = json.loads(messages[1]["content"])
    assert data["records"][0]["code"] == "E01"
    assert "knowledge_model" not in data
    assert data["schema"]["$defs"]["RecordFacts"]["properties"]["record_id"][
        "enum"
    ] == ["r0", "r1"]
    plain = record_source.model_copy(update={"text": "Fan stopped. Inspect the Fan."})
    assert extraction_messages(plain, profile) == extraction_messages(
        plain, profile.model_copy(update={"prompt_version": "manual-extract-v3"})
    )


def test_cli_routes_v6_profile_and_output_budget(monkeypatch, capsys):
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
            "manual-extract-v6",
            "--output-tokens",
            "4096",
        ],
    )
    command.main()
    assert (
        received["prompt_version"] == "manual-extract-v6"
        and received["output_tokens"] == 4096
    )
    assert json.loads(capsys.readouterr().out)["status"] == "completed"


@pytest.fixture
def record_source():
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
        knowledge_model="A1",
        knowledge_version="v1",
        text='- code: "E01"\n  title: "CHECK FAN"\n  text: "Fan stopped. Inspect the Fan if needed."\n  action: [Retry]\n\n- code: "E02"\n  title: "COIL ERROR"\n  text: "A1 reports Coil overheated. Cool the Coil."\n  action: [Reset]\n',
    )


def proposal():
    return {
        "records": [
            {
                "record_id": "r0",
                "symptoms": [{"quote": "Fan stopped"}],
                "components": [{"quote": "Fan"}],
                "actions": [
                    {
                        "quote": "Inspect the Fan",
                        "certainty": "conditional",
                        "conditions": ["if needed"],
                        "targets": ["Fan"],
                    }
                ],
            },
            {
                "record_id": "r1",
                "symptoms": [{"quote": "Coil overheated"}],
                "components": [{"quote": "Coil"}],
                "actions": [{"quote": "Cool the Coil", "targets": ["Coil"]}],
            },
        ]
    }


@pytest.mark.parametrize(
    "prefix",
    [
        'text: "Stop the machine."\n',
        "action: [Stop]\n",
        "Important instructions before the catalog.\n",
    ],
)
def test_partial_body_or_prose_prefix_uses_generic_path(record_source, prefix):
    from retrieval_graph.offline.structured_graph_extraction import parse_records

    assert (
        parse_records(
            record_source.model_copy(update={"text": prefix + record_source.text})
        )
        is None
    )


def test_repeated_menu_action_preserves_separate_conditions(record_source):
    from retrieval_graph.offline.structured_graph_extraction import decode_records

    source = record_source.model_copy(
        update={
            "text": '- code: "E01"\n  title: "HOT"\n  text: "If hot, reset the unit. If cold, reset the unit."\n  action: [Reset]\n'
        }
    )
    actions = [
        {
            "quote": "reset the unit",
            "menu_action": "Reset",
            "certainty": "conditional",
            "conditions": [condition],
        }
        for condition in ("If hot", "If cold")
    ]
    raw = {
        "records": [
            {"record_id": "r0", "symptoms": [], "components": [], "actions": actions}
        ]
    }
    result = validate_extraction(decode_records(json.dumps(raw), source), source)
    recommendations = [
        row for row in result["assertions"] if row["predicate"] == "RECOMMENDS_ACTION"
    ]
    assert len(recommendations) == 2
    assert {row["conditions"][0]["quote"] for row in recommendations} == {
        "If hot",
        "If cold",
    }


def test_action_dependency_preserves_conditions(record_source):
    from retrieval_graph.offline.structured_graph_extraction import decode_records

    source = record_source.model_copy(
        update={
            "text": '- code: "E01"\n  title: "HOT"\n  text: "If still hot, cool the Fan before reset the unit."\n  action: [Reset]\n'
        }
    )
    raw = {
        "records": [
            {
                "record_id": "r0",
                "symptoms": [],
                "components": [],
                "actions": [
                    {"quote": "cool the Fan"},
                    {
                        "quote": "reset the unit",
                        "menu_action": "Reset",
                        "certainty": "conditional",
                        "conditions": ["If still hot"],
                        "requires": [0],
                        "order_evidence": ["cool the Fan before reset the unit"],
                    },
                ],
            }
        ]
    }
    result = validate_extraction(decode_records(json.dumps(raw), source), source)
    dependency = next(
        row for row in result["assertions"] if row["predicate"] == "REQUIRES_ACTION"
    )
    assert (
        dependency["certainty"] == "conditional"
        and dependency["conditions"][0]["quote"] == "If still hot"
    )


def test_alternate_text_is_source_bound_in_v7(record_source):
    from retrieval_graph.contracts.knowledge_graph import GraphProfile
    from retrieval_graph.offline.graph_extraction import extraction_messages
    from retrieval_graph.offline.structured_graph_extraction import decode_records

    source = record_source.model_copy(
        update={
            "text": '- code: "E01"\n  title: "UPDATE"\n  text: "Update to compatible version."\n  text_short: "Update to version 3.0.1."\n  action: [Reset]\n'
        }
    )
    profile = GraphProfile(
        prompt_version="manual-extract-v7", model="fixture", endpoint_hash="a" * 64
    )
    data = json.loads(extraction_messages(source, profile)[1]["content"])
    assert data["records"][0]["text_short"] == "Update to version 3.0.1."
    raw = {
        "records": [
            {
                "record_id": "r0",
                "symptoms": [],
                "components": [],
                "actions": [{"quote": "Update to version 3.0.1"}],
            }
        ]
    }
    result = validate_extraction(
        decode_records(json.dumps(raw), source, include_short_text=True), source
    )
    assert any(row["name"] == "Update to version 3.0.1" for row in result["entities"])


def test_record_decoder_owns_codes_buttons_endpoints_and_conditional_actions(
    record_source,
):
    from retrieval_graph.offline.structured_graph_extraction import (
        decode_records,
        parse_records,
    )

    records = parse_records(record_source)
    assert [row.code for row in records] == ["E01", "E02"]
    result = validate_extraction(
        decode_records(json.dumps(proposal()), record_source), record_source
    )
    entities = {row["entity_id"]: row for row in result["entities"]}
    names = {row["name"] for row in entities.values()}
    assert {
        "E01",
        "E02",
        "Retry",
        "Reset",
        "Inspect the Fan",
        "Cool the Coil",
        "A1",
    } <= names
    assert "CHECK FAN" not in names
    recommendations = [
        row for row in result["assertions"] if row["predicate"] == "RECOMMENDS_ACTION"
    ]
    inspect = next(
        row
        for row in recommendations
        if entities[row["object"]]["name"] == "Inspect the Fan"
    )
    assert (
        inspect["certainty"] == "conditional"
        and inspect["conditions"][0]["quote"] == "if needed"
    )
    for row in result["assertions"]:
        if row["predicate"] == "TARGETS":
            assert entities[row["object"]]["type"] == "Component"
        for span in row["evidence"] + row["conditions"]:
            assert record_source.text[span["start"] : span["end"]] == span["quote"]


@pytest.mark.parametrize(
    "mutation",
    [
        "unknown_record",
        "missing_record",
        "invented_quote",
        "foreign_target",
        "foreign_menu",
        "blank_condition",
    ],
)
def test_record_decoder_rejects_untrusted_identities_and_names(record_source, mutation):
    from retrieval_graph.offline.structured_graph_extraction import decode_records

    value = proposal()
    if mutation == "unknown_record":
        value["records"][0]["record_id"] = "foreign"
    if mutation == "missing_record":
        value["records"].pop()
    if mutation == "invented_quote":
        value["records"][0]["actions"][0]["quote"] = "Check the Fan"
    if mutation == "foreign_target":
        value["records"][0]["actions"][0]["targets"] = ["A1"]
    if mutation == "foreign_menu":
        value["records"][0]["actions"][0]["menu_action"] = "Reset"
    if mutation == "blank_condition":
        value["records"][0]["actions"][0]["conditions"] = [" "]
    with pytest.raises(AppError) as error:
        decode_records(json.dumps(value), record_source)
    assert error.value.code == "GRAPH_OUTPUT_INVALID"


def test_typed_candidate_can_expand_beyond_raw_response_limit_with_schema_bounds(
    record_source,
):
    text = " ".join([f"E{index:02d} 部件{index:02d}" for index in range(16)]).ljust(
        512, "中"
    )
    source = record_source.model_copy(update={"text": text})
    span = {"start": 0, "end": 512, "quote": text}
    entities = []
    assertions = []
    for index in range(16):
        entities.extend(
            [
                {
                    "key": f"f{index}",
                    "type": "FaultCode",
                    "name": f"E{index:02d}",
                    "mentions": [span],
                },
                {
                    "key": f"c{index}",
                    "type": "Component",
                    "name": f"部件{index:02d}",
                    "mentions": [span],
                },
            ]
        )
        assertions.append(
            {
                "subject": f"f{index}",
                "predicate": "INVOLVES_COMPONENT",
                "object": f"c{index}",
                "evidence": [span],
            }
        )
    value = {"entities": entities, "assertions": assertions}
    raw = json.dumps(value, ensure_ascii=False)
    assert len(raw.encode()) > 64000
    with pytest.raises(AppError):
        validate_extraction(raw, source)
    result = validate_extraction(Extraction.model_validate(value), source)
    assert len(result["entities"]) == 32 and len(result["assertions"]) == 16
