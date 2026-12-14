"""Conservative same-scope alias normalization and two-stage entity linking."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

ENTITY_TYPE_PRIORITY: dict[str, int] = {
    "FaultCode": 5,
    "Component": 4,
    "Symptom": 3,
    "RepairAction": 2,
    "EquipmentModel": 1,
}

MATCH_KIND_PRIORITY: dict[str, int] = {
    "exact": 3,
    "alias": 2,
    "lexical": 1,
}

# Explicit, auditable bilingual synonym groups for equipment troubleshooting.
# Aliases are ONLY matched within an already-filtered (knowledge_model, knowledge_version) scope
# and NEVER merge nodes across entity types, equipment models, or manual versions.
SYNONYM_GROUPS: tuple[tuple[str, ...], ...] = (
    ("filament sensor", "fsensor", "fil. sensor", "耗材传感器", "断料传感器"),
    ("finda", "FINDA传感器"),
    ("loadcell", "load cell", "称重传感器", "压力传感器"),
    ("heatbed", "heat bed", "热床"),
    ("hotend", "hot end", "热端"),
    ("heaterblock", "heater block", "加热块"),
    ("nozzle", "喷嘴"),
    ("extruder", "挤出机"),
    ("thermistor", "热敏电阻", "温度传感器"),
    ("heater", "加热器", "加热棒"),
    ("hepa filter", "hepa", "HEPA滤网", "HEPA 滤网"),
    ("chamber heater controller", "腔室加热控制器"),
    ("chamber heater", "chamber heating", "腔室加热", "腔室加热器"),
    ("chamber filtration fan", "腔室过滤风扇"),
    ("enclosure fan", "机箱风扇", "外罩风扇"),
    ("print fan", "打印风扇"),
    ("hotend fan", "热端风扇"),
    ("steel sheet", "钢板"),
    ("power panic", "断电续打", "断电保护"),
    ("pulley", "pulley motor", "滑轮", "送料轮"),
    ("selector", "selector motor", "选择器"),
    ("idler", "idler motor", "压轮", "惰轮"),
    ("tmc driver", "tmc", "TMC驱动", "TMC 驱动"),
    ("ptfe tube", "ptfe", "PTFE管", "PTFE 管"),
    ("belt tension", "皮带张力"),
    ("wiring", "connectors", "cable", "接线", "线束", "线缆", "连接器"),
    ("nextruder", "nextruder main-plate", "main-plate"),
    ("superpinda", "superpinda sensor"),
    ("xbuddy", "mmu board", "mmu主板", "MMU 主板"),
)

_TOKEN_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*|[\u4e00-\u9fff]{2,}")


@dataclass(frozen=True)
class LinkedSeed:
    """One linked graph seed with explicit match provenance for white-box telemetry."""

    node: dict[str, Any]
    match_kind: str
    matched_term: str
    score: float


def normalize_surface(text: str) -> str:
    """Normalize whitespace and separator punctuation without stripping meaningful codes."""
    collapsed = re.sub(r"[\s_\-]+", " ", text.strip().casefold())
    return collapsed


def matches_term(term: str, query: str) -> bool:
    """Match a term with ASCII identifier boundaries while allowing CJK substring matches."""
    cleaned = term.strip()
    if not cleaned:
        return False
    left = r"(?<![A-Za-z0-9_\-])" if cleaned[0].isascii() and cleaned[0].isalnum() else ""
    right = r"(?![A-Za-z0-9_\-])" if cleaned[-1].isascii() and cleaned[-1].isalnum() else ""
    return re.search(left + re.escape(cleaned) + right, query, re.IGNORECASE) is not None


def entity_aliases(node: dict[str, Any]) -> list[str]:
    """Derive deterministic same-scope aliases from a node's name, mentions, and synonyms."""
    name = str(node.get("name") or "").strip()
    if not name:
        return []
    aliases: list[str] = []
    seen: set[str] = {name.casefold()}

    def _add(candidate: str) -> None:
        item = candidate.strip()
        if not item or len(item) < 2 or len(item) > 64:
            return
        key = item.casefold()
        if key not in seen:
            seen.add(key)
            aliases.append(item)

    # 1. Explicit aliases persisted on the node payload (if present)
    for raw in node.get("aliases") or ():
        if isinstance(raw, str):
            _add(raw)

    # 2. Punctuation/whitespace normalized variant
    norm = normalize_surface(name)
    if norm != name.casefold():
        _add(norm)
    compact = re.sub(r"[\s\-_]+", "", name)
    if compact.casefold() != name.casefold() and len(compact) >= 4:
        _add(compact)

    # 3. Domain bilingual synonym expansion (conservative exact/normalized group match)
    for group in SYNONYM_GROUPS:
        norm_group = {normalize_surface(g) for g in group}
        if norm in norm_group or any(
            len(g) >= 4 and normalize_surface(g) in norm for g in group if g.isascii()
        ):
            for syn in group:
                _add(syn)

    # 4. Concise verbatim mention quotes from retained occurrences (never long sentences)
    for occ in node.get("occurrences") or ():
        for mention in occ.get("mentions") or ():
            quote = str(mention.get("quote") or "").strip()
            if 2 <= len(quote) <= 32 and "\n" not in quote:
                _add(quote)

    return aliases


def _lexical_candidates(query: str, nodes: dict[str, dict[str, Any]]) -> list[LinkedSeed]:
    """Score nodes by normalized token overlap only when exact/alias linking finds nothing."""
    q_tokens = set(_TOKEN_RE.findall(normalize_surface(query)))
    if not q_tokens:
        return []
    scored: list[LinkedSeed] = []
    for node in nodes.values():
        name = str(node.get("name") or "").strip()
        if not name:
            continue
        n_tokens = set(_TOKEN_RE.findall(normalize_surface(name)))
        if not n_tokens:
            continue
        overlap = q_tokens & n_tokens
        if not overlap:
            continue
        ratio = len(overlap) / len(n_tokens)
        has_distinctive = any(len(tok) >= 4 for tok in overlap)
        if ratio >= 0.5 and (len(overlap) >= 2 or has_distinctive):
            scored.append(
                LinkedSeed(
                    node=node,
                    match_kind="lexical",
                    matched_term=" ".join(sorted(overlap)),
                    score=round(ratio, 4),
                )
            )
    return scored


def link_entities(
    query: str,
    nodes: dict[str, dict[str, Any]],
    *,
    max_seeds: int = 2,
) -> tuple[list[LinkedSeed], list[dict[str, Any]]]:
    """Run two-stage linking (exact -> alias -> lexical fallback) with deterministic disambiguation."""
    candidates: list[LinkedSeed] = []
    matched_ids: set[str] = set()

    # Stage 1: Exact name boundary match
    for node in nodes.values():
        name = str(node.get("name") or "").strip()
        if name and matches_term(name, query):
            candidates.append(
                LinkedSeed(node=node, match_kind="exact", matched_term=name, score=1.0)
            )
            matched_ids.add(str(node["entity_id"]))

    # Stage 2: Conservative alias / bilingual synonym match
    for node in nodes.values():
        eid = str(node["entity_id"])
        if eid in matched_ids:
            continue
        for alias in entity_aliases(node):
            if matches_term(alias, query):
                candidates.append(
                    LinkedSeed(
                        node=node, match_kind="alias", matched_term=alias, score=0.9
                    )
                )
                matched_ids.add(eid)
                break

    # Stage 2b: Lexical token-overlap fallback when Stage 1+2 found no seeds
    if not candidates:
        candidates = _lexical_candidates(query, nodes)

    if not candidates:
        return [], []

    def _rank_key(seed: LinkedSeed) -> tuple[int, int, float, int, str]:
        return (
            -ENTITY_TYPE_PRIORITY.get(str(seed.node.get("type") or ""), 0),
            -MATCH_KIND_PRIORITY.get(seed.match_kind, 0),
            -seed.score,
            -len(seed.matched_term),
            str(seed.node["entity_id"]),
        )

    candidates.sort(key=_rank_key)

    # Deterministic disambiguation when multiple entity types share the same surface name
    by_surface: dict[str, list[LinkedSeed]] = {}
    for seed in candidates:
        key = str(seed.node.get("name") or "").casefold()
        by_surface.setdefault(key, []).append(seed)

    resolved: list[LinkedSeed] = []
    disambiguated: list[dict[str, Any]] = []
    seen_surface: set[str] = set()
    for seed in candidates:
        key = str(seed.node.get("name") or "").casefold()
        if key in seen_surface:
            continue
        seen_surface.add(key)
        group = by_surface[key]
        chosen = group[0]
        resolved.append(chosen)
        if len(group) > 1:
            disambiguated.append(
                {
                    "surface": chosen.node["name"],
                    "chosen_entity_id": chosen.node["entity_id"],
                    "chosen_type": chosen.node["type"],
                    "discarded": [
                        {"entity_id": item.node["entity_id"], "type": item.node["type"]}
                        for item in group[1:]
                    ],
                }
            )
        if len(resolved) >= max_seeds:
            break

    return resolved, disambiguated
