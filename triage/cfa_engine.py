"""Private-library retrieval and generation through the team gateway. No AWS credentials."""
import hashlib
import json
import math
import re
from collections import defaultdict
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import HTTPRedirectHandler, Request, build_opener

from library.triage_sources import CatalogSource
from triage.engine import AssessmentEngine, BedrockAssessmentEngine, ModelUnavailable, ProviderConfigurationError

PREVIOUS_CFA_PROMPT_VERSIONS = ("natural-report-cfa-v8", "natural-report-cfa-v9")
CFA_PROMPT_VERSION = "natural-report-cfa-v10"
PASSAGES_PER_LIBRARY = 8
PRIMARY_SOURCE_TYPES = {"law", "statute", "legislation", "constitution", "judgment", "case law",
    "court decision", "treaty", "convention", "protocol"}
SHARED_LEGAL_TYPES = ("Treaty", "Convention", "Protocol", "Law", "Legislation", "Judgment", "Constitution")
REGIONAL_SCOPES = {"africa", "asia", "europe", "americas", "north america", "south america",
    "latin america", "caribbean", "oceania", "pacific", "middle east", "international", "global", "regional"}
ESCALATION_NOTE = "A lawyer should confirm the broader source's applicability and any escalation route."


def plain_label(value):
    return " ".join(value.split())[:200] if isinstance(value, str) else ""


def citation_role(source_type, jurisdiction, jurisdictions):
    if source_type.casefold() not in PRIMARY_SOURCE_TYPES or not jurisdiction:
        return "research"
    scope = jurisdiction.casefold()
    if any(scope in {case.casefold(), case.partition(" · ")[0].casefold()} for case in jurisdictions):
        return "applicable_candidate"
    if scope in REGIONAL_SCOPES:
        return "escalation_candidate"
    return "research"


def exact_legal_quote(passage, quote):
    if not isinstance(quote, str) or not 24 <= len(quote.strip()) <= 600:
        return None
    # The gateway preserves PDF layout spaces. Match the quoted words while
    # keeping the exact original characters in the persisted citation.
    pattern = r"\s+".join(re.escape(word) for word in quote.split())
    match = re.search(pattern, passage)
    return match.group() if match else None


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class CfaAssessmentEngine(AssessmentEngine):
    prompt_version = CFA_PROMPT_VERSION
    reference_instructions = (
        "Every summary, reported_conduct, timeline and affidavit_statements item must cite its report reference ID from report_reference_catalog. "
        "Every possible violation must cite report IDs and legal IDs from the two reference catalogs. "
        "Factual reference objects must contain only reference_id, for example {\"reference_id\":\"R1\"}. "
        "Legal references follow the LegalReference schema. "
        "Never write quote, item_id, passage, source_id or source_version in the output; the server resolves "
        "the selected IDs to immutable exact quotations. Never invent an ID or use a legal ID for a report reference. "
    )

    def __init__(self, settings, *, catalog_sources: dict[str, CatalogSource] | None = None):
        self.settings = settings
        self.catalog_sources = catalog_sources
        self.model_id = "cfa/" + settings.cfa_model_id
        self.passage_context = {}
        self.retrieval_coverage = None

    def _post(self, path, payload, timeout=60):
        request = Request(self.settings.cfa_base_url.rstrip("/") + path, data=json.dumps(payload, ensure_ascii=False).encode(),
            headers={"Authorization": "Bearer " + self.settings.cfa_api_key.get_secret_value().strip(),
                "Content-Type": "application/json", "Accept": "application/json"})
        try:
            with build_opener(NoRedirect()).open(request, timeout=timeout) as response:
                raw = response.read(1_000_001)
            if len(raw) > 1_000_000:
                raise ValueError("provider_response_too_large")
            try:
                return json.loads(raw)
            except (ValueError, UnicodeDecodeError):
                raise ValueError("invalid_provider_response") from None
        except HTTPError as error:
            code = error.code
            error.close()
            if code == 429 or code >= 500:
                raise ModelUnavailable from None
            raise ProviderConfigurationError from None
        except (URLError, TimeoutError, OSError):
            raise ModelUnavailable from None

    def retrieve(self, report, context):
        if context.library_id != self.settings.library_id or context.library_version != self.settings.library_version:
            raise ValueError("library_context_mismatch")
        # Standalone pilot tools can still use explicitly pinned passages. The case worker
        # supplies its catalogue so a paused file cannot enter through a second source list.
        pinned = self.settings.approved_cfa_passages if self.catalog_sources is None else []
        approved = {(item.file_id, item.passage_sha256): item for item in pinned
            if item.jurisdiction in context.jurisdictions and (not item.fictional or self.settings.allow_fictional_sources)}
        catalog = {key: source.indexed_labels for key, source in (self.catalog_sources or {}).items()}
        query = {"query": "\n".join(report.values())[:2000], "max_num_results": PASSAGES_PER_LIBRARY}
        references = list(dict.fromkeys([*catalog,
            *(f'{item.reference_id}:r{item.metadata_revision}' for item in approved.values() if item.reference_id)]))
        requests = []
        if any(not item.reference_id for item in approved.values()): requests.append(query)
        for offset in range(0, len(references), 10):
            conditions = [{'equals': {'key': 'reference_key', 'value': key}} for key in references[offset:offset+10]]
            requests.append({**query, 'filters': {'andAll': [
                {'equals': {'key': 'organization_key', 'value': self.settings.organization_key}},
                conditions[0] if len(conditions) == 1 else {'orAll': conditions}]}})
        self.passage_context = {}
        private, private_counts = self.search_library(self.settings.cfa_private_knowledge_base_id, requests,
            context, catalog=catalog, approved=approved)
        private_counts["catalog_documents"] = len(catalog)
        shared_store = self.settings.cfa_shared_knowledge_base_id
        shared, shared_counts = {}, {"status": "not_configured", "searches": 0, "returned_documents": 0,
            "returned_passages": 0, "reviewed_documents": 0, "reviewed_passages": 0}
        if shared_store:
            legal_query = {**query, "filters": {"orAll": [
                {"equals": {"key": "doc_type", "value": value}} for value in SHARED_LEGAL_TYPES
            ]}}
            try:
                shared, shared_counts = self.search_library(shared_store, [query], context,
                    legal_query=legal_query)
            except (ModelUnavailable, ProviderConfigurationError, ValueError):
                shared_counts.update(status="unavailable", searches=1)
        self.retrieval_coverage = {"private": private_counts, "shared": shared_counts}
        return {**private, **shared}

    def search_library(self, store, requests, context, *, catalog=None, approved=None, legal_query=None):
        shared = catalog is None
        path = f"/v1/vector_stores/{quote(store, safe='')}/search"
        candidates = {}
        returned = defaultdict(set)
        def search(request):
            result = self._post(path, request, timeout=20 if shared else 35)
            if not isinstance(result, dict) or not isinstance(result.get("data"), list):
                raise ValueError("invalid_retrieval_response")
            for hit in result["data"][:PASSAGES_PER_LIBRARY]:
                self.collect_passage(hit, store, context, catalog, approved, candidates, returned)
        for request in requests:
            search(request)
        legal_search_status = None
        if legal_query:
            try:
                search(legal_query)
                legal_search_status = "searched"
            except (ModelUnavailable, ProviderConfigurationError, ValueError):
                legal_search_status = "unavailable"
        ranked = sorted(candidates.items(), key=lambda pair: (-pair[1][0], pair[0]))
        # Reserve some room for legal authority even when research has higher similarity scores.
        authorities = [item for item in ranked if item[1][2]["citation_role"] != "research"]
        first_by_document = {}
        for item in [*authorities[:PASSAGES_PER_LIBRARY // 2], *ranked]:
            first_by_document.setdefault(item[1][2]["document_id"], item)
        preferred = dict([*first_by_document.values(), *ranked])
        selected = list(preferred.items())[:PASSAGES_PER_LIBRARY]
        self.passage_context.update({key: info for key, (_, _, info) in selected})
        return {key: text for key, (_, text, _) in selected}, {
            "status": "searched" if requests else "no_eligible_documents",
            "searches": len(requests) + int(legal_query is not None),
            **({"legal_search_status": legal_search_status} if legal_search_status else {}),
            "returned_documents": len(returned), "returned_passages": sum(map(len, returned.values())),
            "reviewed_documents": len({info["document_id"] for _, (_, _, info) in selected}),
            "reviewed_passages": len(selected),
        }

    def collect_passage(self, hit, store, context, catalog, approved, candidates, returned):
        shared = catalog is None
        if not isinstance(hit, dict) or not isinstance(hit.get("file_id"), str) or not hit["file_id"].strip() or not isinstance(hit.get("content"), list):
            return
        text = "\n".join(chunk["text"] for chunk in hit["content"] if isinstance(chunk, dict)
            and chunk.get("type") == "text" and isinstance(chunk.get("text"), str))
        if not text.strip() or len(text) > 20000:
            return
        digest = hashlib.sha256(text.encode()).hexdigest()
        attrs = hit.get("attributes")
        if not isinstance(attrs, dict):
            attrs = {}
        file_id = hit["file_id"]
        document_id = (
            plain_label(attrs.get("reference_key")) if not shared else ""
        ) or plain_label(attrs.get("x-amz-bedrock-kb-source-uri")) or plain_label(hit.get("filename")) or file_id
        returned[document_id].add(digest)
        if shared:
            title = plain_label(attrs.get("source_title")) or plain_label(hit.get("filename")) or "Shared document"
            version = plain_label(attrs.get("source_version")) or "unversioned"
            jurisdiction = plain_label(attrs.get("jurisdiction")) or plain_label(attrs.get("region"))
            source_type = plain_label(attrs.get("source_type")) or plain_label(attrs.get("doc_type"))
            page = attrs.get("x-amz-bedrock-kb-document-page-number")
            page_label = f", PDF p. {int(page)}" if type(page) in (int, float) and 0 < page < 1_000_000 and int(page) == page else ""
            title = f"{title} [Shared library{page_label}]"
        else:
            labels = self.source_labels(hit, digest, catalog, approved)
            if labels is None:
                return
            title, version = labels
            ref_key = attrs.get("reference_key")
            source = (self.catalog_sources or {}).get(ref_key) if isinstance(ref_key, str) else None
            jurisdiction = source.jurisdiction if source else approved[(file_id, digest)].jurisdiction
            source_type = source.source_type if source else "law"
        role = (citation_role(source_type, jurisdiction, context.jurisdictions)
            if context.jurisdiction_status == "confirmed" else "research")
        source_id = f"{title} (cfa://{store}/{file_id})"
        key = (source_id, f"{version}:{digest}")
        score = hit.get("score")
        score = score if type(score) in (int, float) and math.isfinite(score) else 0
        previous = candidates.get(key)
        if previous is None or score > previous[0]:
            candidates[key] = (score, text, {"library": "shared" if shared else "private",
                "document_id": document_id, "jurisdiction": jurisdiction, "source_type": source_type, "citation_role": role})

    def validate_generated(self, text, report, legal, snapshot, context, instructions):
        draft, legal = super().validate_generated(text, report, legal, snapshot, context, instructions)
        if self.retrieval_coverage is not None:
            cited = defaultdict(set)
            for violation in draft.possible_violations:
                for ref in violation.legal_references:
                    info = self.passage_context[(ref.source_id, ref.source_version)]
                    cited[info["library"]].add(info["document_id"])
            for library, counts in self.retrieval_coverage.items():
                counts["cited_documents"] = len(cited[library])
            if self.retrieval_coverage["shared"]["status"] == "unavailable":
                draft.limitations.append("The shared library could not be searched for this assessment.")
            elif self.retrieval_coverage["shared"].get("legal_search_status") == "unavailable":
                draft.limitations.append("The shared library was searched, but its additional search for legal instruments was unavailable.")
        return draft, legal

    def assess(self, snapshot):
        self.retrieval_coverage = None
        self.passage_context = {}
        return super().assess(snapshot)

    def should_retrieve(self, context):
        return super().should_retrieve(context) or bool(self.catalog_sources or self.settings.cfa_shared_knowledge_base_id)

    def source_labels(self, hit, digest, catalog, pinned):
        attributes = hit.get('attributes')
        if isinstance(attributes, dict):
            key = attributes.get('reference_key')
            expected = catalog.get(key) if isinstance(key, str) else None
            if expected and all(attributes.get(field) == value for field, value in expected.items()):
                return expected['source_title'], expected['source_version']
        source = pinned.get((hit['file_id'], digest))
        if not source:
            return None
        if source.reference_id:
            expected = source.reference_metadata or {
                'reference_key': f'{source.reference_id}:r{source.metadata_revision}',
                'organization_key': self.settings.organization_key, 'jurisdiction': source.jurisdiction,
                'source_version': source.source_version,
            }
            if not isinstance(attributes, dict) or any(attributes.get(key) != value for key, value in expected.items()):
                return None
        return source.title, source.source_version

    def generate(self, instructions, payload):
        # Let the model select references, rather than asking it to retype long quotes,
        # UUIDs and hashes. Only known typed IDs can resolve into the persisted contract.
        payload = dict(payload)
        report_refs = {f"R{index}": {"item_id": key, "quote": text}
            for index, (key, text) in enumerate(payload["report_text"].items(), 1)}
        legal_refs = {f"L{index}": {"source_id": item["source_id"], "source_version": item["source_version"], "passage": item["text"]}
            for index, item in enumerate(payload["legal_passages"], 1)}
        schema = json.loads(json.dumps(payload["schema"]))
        if feedback := payload.get("validation_feedback"):
            options = {phrase for event in feedback["rejected_timeline"] for phrase in event["source_time_options"]}
            schema["$defs"]["TimelineEvent"]["properties"]["reported_time"] = {
                "enum": [*sorted(options), None],
                "description": "Copy one exact source time phrase. Never combine phrases or infer dates.",
            }
        for name, references in [("ReportReference", report_refs), ("LegalReference", legal_refs)]:
            schema["$defs"][name] = {"type": "object", "additionalProperties": False,
                "properties": {"reference_id": {"type": "string", **({"enum": list(references)} if references else {})}},
                "required": ["reference_id"]}
        payload["schema"] = schema
        payload["report_reference_catalog"] = [{"reference_id": key, **value} for key, value in report_refs.items()]
        roles = {key: self.passage_context.get((value["source_id"], value["source_version"]), {})
            for key, value in legal_refs.items()}
        quote_required = bool(legal_refs and (self.catalog_sources is not None or self.settings.cfa_shared_knowledge_base_id))
        if quote_required:
            legal_schema = schema["$defs"]["LegalReference"]
            legal_schema["properties"]["quote"] = {"type": "string", "minLength": 24, "maxLength": 600}
            legal_schema["required"].append("quote")
            instructions += (
                " For legal references, use reference_id AND quote. "
                "Copy a short, continuous quote from the exact passage that states the rule or obligation your "
                "reasoning relies on. Do not stitch across paragraphs, insert an ellipsis, or quote the heading alone. "
                "Factual report references still use only reference_id."
            )
        payload["legal_reference_catalog"] = [{"reference_id": key, **value, **{
            field: metadata for field, metadata in roles[key].items() if field != "document_id"}}
            for key, value in legal_refs.items()]
        if any(roles.values()):
            instructions += (
                " Search results include a private library and, when configured, a separate shared library. "
                "Prefer directly relevant private and local authority. Consider relevant shared material even "
                "when private sources exist. For each proposed violation cite an exact passage setting out a relevant "
                "rule and explain how the reported facts may meet it. Research passages may supplement a citation "
                "but cannot support a violation by themselves. For escalation candidates, only suggest a plausible "
                "regional or international legal issue and explain what the lawyer should confirm about scope, "
                "applicability or escalation. A broader source does not establish a local offence. Cite the actual "
                "article or section only if visible in the supplied passage. If no passage supports a classification, "
                "leave it out and retain the reported conduct."
            )
        payload.pop("report_reference_format_example", None)
        result = self._post("/v1/chat/completions", {
            "model": self.settings.cfa_model_id, "max_tokens": 5000, "temperature": 0,
            "messages": [{"role": "system", "content": instructions},
                {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}],
        }, timeout=90)
        choices = result.get("choices") if isinstance(result, dict) else None
        choice = choices[0] if isinstance(choices, list) and choices else None
        if not isinstance(choice, dict) or choice.get("finish_reason") != "stop":
            raise ValueError("incomplete_model_response")
        message = choice.get("message")
        if not isinstance(message, dict) or not isinstance(message.get("content"), str):
            raise ValueError("invalid_model_response")
        text = message["content"].strip()
        if text.startswith("```json") and text.endswith("```"):
            text = text[7:-3].strip()
        try:
            draft = json.loads(text)
            def resolve(items, catalog):
                if not isinstance(items, list):
                    raise ValueError("invalid_reference_list")
                resolved = []
                for item in items:
                    if not isinstance(item, dict) or set(item) != {"reference_id"}:
                        raise ValueError("invalid_reference_shape")
                    key = item["reference_id"]
                    if not isinstance(key, str) or key not in catalog:
                        raise ValueError("unknown_reference_id")
                    resolved.append(catalog[key])
                return resolved
            for fact in [*draft.get("summary", []), *draft.get("timeline", []), *draft.get("affidavit_statements", []), *draft.get("reported_conduct", [])]:
                fact["references"] = resolve(fact.get("references"), report_refs)
            violations = []
            for violation in draft.get("possible_violations", []):
                violation["report_references"] = resolve(violation.get("report_references"), report_refs)
                references = violation.get("legal_references")
                if quote_required:
                    if not isinstance(references, list) or any(not isinstance(ref, dict) or
                        set(ref) != {"reference_id", "quote"} for ref in references):
                        raise ValueError("invalid_legal_reference_shape")
                    selected = resolve([{"reference_id": ref["reference_id"]} for ref in references], legal_refs)
                    verified = [(ref, {**source, "passage": exact_legal_quote(source["passage"], ref["quote"])})
                        for ref, source in zip(references, selected, strict=True)]
                    supporting = [(ref, source) for ref, source in verified if source["passage"]]
                    if not supporting:
                        continue
                    references, selected = zip(*supporting, strict=True)
                    violation["legal_references"] = list(selected)
                else:
                    violation["legal_references"] = resolve(references, legal_refs)
                citation_roles = {roles[ref["reference_id"]].get("citation_role") for ref in references}
                if citation_roles == {"research"}:
                    continue
                if "escalation_candidate" in citation_roles and ESCALATION_NOTE not in violation["uncertainties"]:
                    violation["uncertainties"].append(ESCALATION_NOTE)
                violations.append(violation)
            if "possible_violations" in draft:
                draft["possible_violations"] = violations
            return json.dumps(draft, ensure_ascii=False)
        except (TypeError, AttributeError, KeyError):
            raise ValueError("invalid_reference_output") from None


def create_assessment_engine(settings):
    return CfaAssessmentEngine(settings) if settings.provider == "cfa" else BedrockAssessmentEngine(settings)
