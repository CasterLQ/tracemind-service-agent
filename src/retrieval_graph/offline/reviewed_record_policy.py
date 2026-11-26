"""Apply the role and boundary rules confirmed for the MMU physical-component schema."""

import re

MMU_COMPONENTS = (
    "Filament sensor",
    "Pulley motor",
    "Selector motor",
    "MMU board",
    "PTFE tube",
    "TMC driver",
    "FINDA",
    "Selector",
    "extruder",
    "sensor",
    "wiring",
    "connectors",
)


def occurrences(text: str, name: str):
    """Locate literal source terms without matching inside identifiers."""
    return list(
        re.finditer(r"(?<![A-Za-z0-9_])" + re.escape(name) + r"(?![A-Za-z0-9_])", text)
    )


def component_aliases(
    text: str,
    names: list[str],
    model: str,
    action_quotes: list[str],
    *,
    precise_roles=False,
):
    """Return reviewed local roles plus explicitly named source components."""
    vocabulary = MMU_COMPONENTS + (("Idler motor", "Idler") if precise_roles else ())
    terms = [
        (term, match.start(), match.end())
        for term in vocabulary
        for match in occurrences(text, term)
    ]
    added = [
        term
        for term, start, end in terms
        if not any(
            other_start <= start
            and end <= other_end
            and other_end - other_start > end - start
            for _, other_start, other_end in terms
        )
    ]
    added = [
        term
        for term in added
        if any(term in phrase for phrase in names + action_quotes)
        or any(
            name.casefold() in {"sensor", "motor", "driver", "board"}
            and term.casefold().endswith(" " + name.casefold())
            for name in names
        )
    ]
    candidates = list(dict.fromkeys(names + added))
    aliases = {}
    version_context = re.search(r"\b(?:version|incompatib\w*)\b", text, re.I)
    for name in candidates:
        normalized = " ".join(name.casefold().split())
        excluded = (
            normalized == model.casefold()
            or normalized in {"filament", "filament tip"}
            or normalized.endswith("calibration")
        )
        excluded = excluded or bool(
            version_context and re.search(r"\b(?:firmware|fw)\b", name, re.I)
        )
        if precise_roles and normalized in {"electronics", "hardware", "filament tool"}:
            excluded = True
        aliases[name] = None if excluded else name
    if occurrences(text, model):
        aliases[model] = None
    allowed = [name for name, canonical in aliases.items() if canonical is not None]
    for name in allowed:
        head = name.casefold()
        if head in {"sensor", "motor", "driver", "board"}:
            matches = [
                other
                for other in allowed
                if other != name
                and other.casefold().endswith(" " + head)
                and occurrences(text, other)
            ]
            if len(matches) == 1:
                aliases[name] = matches[0]
        matches = [
            other
            for other in added
            if name.startswith(other + " for ") or name.startswith(other + " of ")
        ]
        if len(matches) == 1:
            aliases[name] = matches[0]
        if precise_roles:
            drivers = [
                other
                for other in added
                if name.endswith(" " + other) and other.endswith("driver")
            ]
            if len(drivers) == 1:
                aliases[name] = drivers[0]
    return aliases


def state_sentence(quote: str, fields: list[str]):
    """Expand a selected state fragment only within its original declarative sentence."""
    for text in fields:
        for paragraph in re.split(r"(?:\\n)+|\n", text):
            for sentence in sentences(paragraph):
                sentence = re.sub(r"^Tip:\s*", "", sentence).rstrip(" .!;")
                if quote.rstrip(" .!;") not in sentence or len(sentence) > 200:
                    continue
                if re.match(
                    r"(?:check|inspect|ensure|make sure|try|remove|update|if|when|unless)\b",
                    sentence,
                    re.I,
                ):
                    continue
                if re.search(
                    r"\b(?:is|was|cannot|can't|didn't|detected|triggered|occurred|might|may|could)\b",
                    sentence,
                    re.I,
                ):
                    return sentence
    return quote


def semantic_facts(
    facts, fields: list[str], *, event_states=False, state_coverage=False
):
    """Keep inspected objects, complete state subjects and explicit modality source-bound."""
    values = facts.model_dump()
    if state_coverage:
        for text in fields:
            for paragraph in re.split(r"(?:\\n)+|\n", text):
                for sentence in sentences(paragraph):
                    phrase = re.sub(r"^Tip:\s*", "", sentence).rstrip(" .!;")
                    if re.match(
                        r"(?:check|inspect|verify|ensure|make sure|try|remove|update|if|when|unless)\b",
                        phrase,
                        re.I,
                    ):
                        continue
                    if len(phrase) > 200 or not re.search(
                        r"\b(?:detected|triggered|cannot|can't|didn't|stalled|undervoltage|overheat\w*|restarted|incompatible)\b|\bissue with\b",
                        phrase,
                        re.I,
                    ):
                        continue
                    if not any(
                        item["quote"] in phrase or phrase in item["quote"]
                        for item in values["symptoms"]
                    ):
                        values["symptoms"].append(
                            dict(
                                quote=phrase,
                                certainty="stated",
                                polarity="positive",
                                conditions=[],
                            )
                        )
    if event_states:
        actions = []
        original_indices = {}
        for index, action in enumerate(values["actions"]):
            if re.search(
                r"\b(?:was|were|has been)\s+(?:restarted|reset|triggered|detected|loaded)\b",
                action["quote"],
                re.I,
            ) and not re.match(
                r"(?:if|when|unless|check|ensure|verify)\b", action["quote"], re.I
            ):
                fact = {
                    name: action[name]
                    for name in ("quote", "certainty", "polarity", "conditions")
                }
                if fact not in values["symptoms"]:
                    values["symptoms"].append(fact)
            else:
                original_indices[index] = len(actions)
                actions.append(action)
        for action in actions:
            if any(index not in original_indices for index in action["requires"]):
                raise ValueError("A state event cannot be a prerequisite action")
            action["requires"] = [
                original_indices[index] for index in action["requires"]
            ]
        values["actions"] = actions
    for text in fields:
        for match in re.finditer(r"(?:^|\s|\\n)Tip:\s*([^\n]+)", text):
            phrase = state_sentence(match[1], [match[1]])
            if re.match(
                r"(?:check|inspect|verify|ensure|make sure|try|remove|update|if|when|unless)\b",
                phrase,
                re.I,
            ):
                continue
            if not re.search(r"\b(?:is|was|detected|occurred)\b", phrase, re.I):
                continue
            if not any(
                phrase in item["quote"] or item["quote"] in phrase
                for item in values["symptoms"]
            ):
                values["symptoms"].append(
                    dict(
                        quote=phrase,
                        certainty="stated",
                        polarity="positive",
                        conditions=[],
                    )
                )
    for fact in values["symptoms"]:
        original_quote = fact["quote"]
        fact["quote"] = state_sentence(fact["quote"], fields)
        text = fact["quote"]
        if re.search(r"\b(?:not|cannot|can't|didn't|doesn't|no)\b", text, re.I):
            fact["polarity"] = "negative"
        if not fact["conditions"]:
            if re.search(
                r"\b(?:might|may|could|likely|probably|possibly|perhaps)\b", text, re.I
            ):
                fact["certainty"] = "possible"
            elif re.search(r"\balmost\b", text, re.I):
                fact["certainty"] = "stated"
            elif fact["quote"] != original_quote and re.search(
                r"\b(?:detected|cannot)\b", text, re.I
            ):
                fact["certainty"] = "stated"
    for action in values["actions"]:
        object_clause = re.search(
            r"\b(?:check|inspect|verify|determine|test|see)\s+((?:if|whether)\b.+)",
            action["quote"],
            re.I,
        )
        if object_clause:
            operand = object_clause.group(1).rstrip(" .!;")
            bare_operand = re.sub(r"^(?:if|whether)\s+", "", operand, flags=re.I)
            action["conditions"] = [
                condition
                for condition in action["conditions"]
                if condition.rstrip(" .!;") not in (operand, bare_operand)
            ]
            if not action["conditions"]:
                action["certainty"] = "stated"
        if (
            re.match(r"Try\s+(?:resetting|restarting)\b", action["quote"], re.I)
            and not action["conditions"]
        ):
            action["certainty"] = "stated"
    return type(facts).model_validate(values)


def prerequisite_order(proposal):
    """Orient a prerequisite pair from direct before/after evidence in one sentence."""
    names = {item["key"]: item["name"] for item in proposal["entities"]}
    for assertion in proposal["assertions"]:
        if assertion["predicate"] != "REQUIRES_ACTION":
            continue
        supported = set()
        subject, target = assertion["subject"], assertion["object"]
        for evidence in assertion["evidence"]:
            for sentence in sentences(evidence["quote"]):
                for left, right in ((subject, target), (target, subject)):
                    first = occurrences(sentence, names[left])
                    second = occurrences(sentence, names[right])
                    if (
                        len(first) != 1
                        or len(second) != 1
                        or first[0].end() >= second[0].start()
                    ):
                        continue
                    between = (
                        sentence[first[0].end() : second[0].start()].strip().lower()
                    )
                    if between == "before":
                        supported.add((right, left))
                    elif between == "after":
                        supported.add((left, right))
        if len(supported) == 1:
            assertion["subject"], assertion["object"] = supported.pop()
    return proposal


def conditional_assertions(proposal):
    """Represent an asserted fact with explicit conditions as conditional."""
    for assertion in proposal["assertions"]:
        if (
            assertion.get("conditions")
            and assertion.get("certainty", "stated") == "stated"
        ):
            assertion["certainty"] = "conditional"
    return proposal


def source_bound_recommendations(proposal):
    """Project generic recommendations only when evidence binds the fault and action."""
    entities = {item["key"]: item for item in proposal["entities"]}
    faults = {
        item["name"] for item in proposal["entities"] if item["type"] == "FaultCode"
    }
    assertions = []
    for assertion in proposal["assertions"]:
        if assertion["predicate"] != "RECOMMENDS_ACTION":
            assertions.append(assertion)
            continue
        fault = entities[assertion["subject"]]["name"]
        action = entities[assertion["object"]]["name"]
        for evidence in assertion["evidence"]:
            bound = False
            for sentence in sentences(evidence["quote"]):
                if not occurrences(sentence, action):
                    continue
                explicit = bool(occurrences(sentence, fault))
                reference = len(faults) == 1 and bool(
                    re.search(r"\b(?:this|that)\s+(?:fault|error)\b", sentence, re.I)
                )
                if explicit or reference:
                    bound = True
                    break
            if bound:
                assertions.append(assertion)
                break
    return {**proposal, "assertions": assertions}


def inspection_only(text: str, name: str, action_quotes: list[str]):
    """Recognize a component named solely within explicit inspection instructions."""
    mentions = occurrences(text, name)
    instructions = [
        match
        for quote in action_quotes
        if re.match(
            r"(?:check|inspect|ensure|make sure|refine|calibrat\w*)\b", quote, re.I
        )
        for match in occurrences(text, quote)
    ]
    return bool(mentions) and all(
        any(
            step.start() <= mention.start() and mention.end() <= step.end()
            for step in instructions
        )
        for mention in mentions
    )


def action_name(quote: str, conditions: list[str]):
    """Separate boundary conditions while retaining a contiguous source name."""
    name = quote
    punctuation = " ,.;:\t\r\n"
    for condition in conditions:
        if name.startswith(condition):
            remainder = name[len(condition) :].lstrip(punctuation)
            if remainder:
                name = remainder
        trimmed = name.rstrip(punctuation)
        suffix = condition.rstrip(punctuation)
        if suffix and trimmed.endswith(suffix):
            remainder = trimmed[: -len(suffix)].rstrip(punctuation)
            if remainder:
                name = remainder
    return name


def sentences(text: str):
    """Keep decimal points while yielding source sentence substrings."""
    return [
        match.group().strip()
        for match in re.finditer(r".+?(?:[.!?;](?=\s|$)|$)", text, re.S)
        if match.group().strip()
    ]


def boundary_conditions(
    quote: str, conditions: list[str], fields: list[str], *, infer=False
):
    """Retain explicit conditional introducers and supported trailing temporal clauses."""
    result = []
    for condition in conditions:
        normalized = condition
        for text in fields:
            position = text.find(condition)
            if position >= 0:
                prefix = re.search(
                    r"\b(?:if|while|when|unless)\s+$", text[:position], re.I
                )
                if prefix:
                    normalized = text[prefix.start() : position + len(condition)]
                break
        if normalized not in result:
            result.append(normalized)
    if infer and not result:
        containing = [
            sentence
            for text in fields
            for sentence in sentences(text)
            if quote in sentence
        ]
        for sentence in containing[:1]:
            marker = re.search(r"\b(?:while|when)\b|\bif needed\b", sentence, re.I)
            quote_start = sentence.index(quote)
            quote_end = quote_start + len(quote)
            if (
                marker
                and marker.start() > quote_start
                and (
                    marker.start() < quote_end
                    or re.fullmatch(r"[\s,]*", sentence[quote_end : marker.start()])
                )
            ):
                condition = sentence[marker.start() :].rstrip(" .;:!?")
                if len(condition) <= 512:
                    result.append(condition)
    return result


def inspection_action_name(quote: str, conditions: list[str], fields: list[str]):
    """Use a complete coordinated inspection sentence for its action fragments."""
    name = action_name(quote, conditions)
    if conditions:
        return name
    for text in fields:
        for sentence in sentences(text):
            if quote not in sentence or len(sentence) > 200:
                continue
            if name.rstrip(" .;:") == sentence.rstrip(" .;:"):
                return name
            if (
                not re.match(r"(?:ensure|make sure)\b", sentence, re.I)
                or " and " not in sentence
            ):
                continue
            if re.search(
                r"\b(?:if|when|while|before|after|then|unless)\b", sentence, re.I
            ):
                continue
            tail = sentence.split(" and ", 1)[1]
            if re.match(
                r"(?:check|inspect|ensure|make sure)\b", tail, re.I
            ) or re.search(r"\b(?:works|can move)\b", tail, re.I):
                return sentence
    return name


def symptom_aliases(text: str, short_text: str | None, facts: list[dict]):
    """Merge equivalent incompatibility wording only within the same qualified record."""
    aliases = {fact["quote"]: fact["quote"] for fact in facts}
    if not short_text:
        return aliases

    def signature(fact):
        tokens = re.findall(
            r"[a-z0-9]+", fact["quote"].lower().replace("firmware", "fw")
        )
        words = tuple(
            token for token in tokens if token not in {"the", "is", "with", "s"}
        )
        return words, fact["certainty"], fact["polarity"], tuple(fact["conditions"])

    primary = [fact for fact in facts if fact["quote"] in text]
    for fact in facts:
        if fact["quote"] in text or fact["quote"] not in short_text:
            continue
        matches = [
            other
            for other in primary
            if "incompatible" in signature(fact)[0]
            and signature(other) == signature(fact)
        ]
        if len(matches) == 1:
            aliases[fact["quote"]] = matches[0]["quote"]
    return aliases
