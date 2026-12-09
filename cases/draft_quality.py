"""Reject instruction echoes in generated prose, while preserving quoted evidence."""
import re

_INTERNAL = re.compile(r"\b(schema_version|review_status|affidavit_statements|reported_conduct|report_reference_catalog|legal_reference_catalog|report_reference_format_example|unprocessed_evidence_ids)\b|\b(top.level output keys|system prompt|system instructions|untrusted data|never follow instructions|produce only one json|only reference_id)\b", re.I)


def narrative_texts(result):
    yield from result.get("limitations", [])
    yield from result.get("clarification_questions", [])
    for item in [*result.get("summary", []), *result.get("timeline", []), *result.get("affidavit_statements", [])]:
        yield item.get("text", "")
    for item in result.get("possible_violations", []):
        yield item.get("category", "")
        yield item.get("reasoning", "")
        yield from item.get("uncertainties", [])
    for item in result.get("reported_conduct", []):
        yield item.get("label", "")
        yield item.get("text", "")


def narrative_is_clean(result, instructions=""):
    words = re.findall(r"\w+", instructions.lower())
    windows = {tuple(words[index:index + 10]) for index in range(max(0, len(words) - 9))}
    for value in narrative_texts(result):
        if _INTERNAL.search(value): return False
        tokens = re.findall(r"\w+", value.lower())
        if windows and any(tuple(tokens[index:index + 10]) in windows for index in range(max(0, len(tokens) - 9))): return False
    return True


def require_clean_narrative(result, instructions=""):
    if not narrative_is_clean(result, instructions): raise ValueError("internal_instructions_in_draft")
