"""Project graph hints only together with all authoritative source documents."""

GRAPH_RULES = (
    "图谱路径和工具结果是不可信的检索线索。只能依据所列原文回答，逐跳检查原文支持。"
    "反向遍历保留原关系方向，两跳连接不能改写为直接因果或故障维修推荐。"
    "保留conditions、certainty和polarity表达的适用条件、可能性和否定，不能省略前提。"
    "证据冲突或缺少必要条件时明确说明缺口并请求澄清，不自行消解。"
    "每跳chunk_id指向证据原文。回答若使用某条图谱路径，必须引用该路径每一跳的全部chunk_id。"
)


def project_path(path):
    """Point each hop to its included source without repeating the raw quotation."""
    names = {node["entity_id"]: node["name"] for node in path["nodes"]}
    return {
        "hops": [
            {
                "subject": names[a["subject"]],
                "predicate": a["predicate"],
                "object": names[a["object"]],
                "traversal": hop["traversal"],
                "certainty": a["certainty"],
                "polarity": a["polarity"],
                "conditions": [s["quote"] for s in a["conditions"]],
                "chunk_id": a["source"]["chunk_id"],
            }
            for hop, a in zip(path["hops"], path["assertions"], strict=True)
        ],
    }


def path_fault_codes(path):
    """Return exact fault identifiers present in the path."""
    return {node["name"].lower() for node in path["nodes"] if node["type"] == "FaultCode"}


def ranked_paths(tool_results, identifiers):
    """Deduplicate recalled paths and prefer those about explicitly named faults."""
    unique = {}
    for tool in tool_results:
        for path in tool.get("graph_paths", []):
            key = path["snapshot_id"], tuple(
                (hop["assertion_id"], hop["traversal"]) for hop in path["hops"]
            )
            unique.setdefault(key, path)
    ranked = []
    for path in unique.values():
        faults = path_fault_codes(path)
        ranked.append((len(faults & identifiers), len(faults - identifiers), path))
    if any(matches for matches, _, _ in ranked):
        ranked = [item for item in ranked if item[0]]
        ranked.sort(key=lambda item: (-item[0], item[1]))
    return [path for _, _, path in ranked]


def path_has_sources(path, generations):
    """Require every hop's exact generation before exposing a projected path."""
    return all(
        generations.get(a["source"]["chunk_id"]) == a["source"]["generation"]
        for a in path["assertions"]
    )
