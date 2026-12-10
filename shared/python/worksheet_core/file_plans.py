"""Strict, source-bound model proposals. Approval covers canonical immutable data."""
from __future__ import annotations

import time
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, StrictStr

from .file_jobs import digest


class Answer(BaseModel):
    model_config = ConfigDict(extra='forbid')
    target_id: StrictStr
    text: StrictStr = Field(min_length=1, max_length=12000)
    evidence_refs: list[StrictStr] = Field(default_factory=list, max_length=30)


class Unresolved(BaseModel):
    model_config = ConfigDict(extra='forbid')
    target_id: StrictStr
    reason: StrictStr = Field(default='No supported answer was proposed.', max_length=2000)


class Proposal(BaseModel):
    model_config = ConfigDict(extra='forbid')
    answers: list[Answer] = Field(default_factory=list, max_length=2000)
    unresolved: list[Unresolved] = Field(default_factory=list, max_length=2000)


class Edit(BaseModel):
    model_config = ConfigDict(extra='forbid')
    operation_id: StrictStr
    target_id: StrictStr
    file_id: StrictStr
    action: Literal['replace_marker', 'fill_empty_cell', 'fill_empty_paragraph', 'replace_blank', 'fill_form_field', 'overlay_region']
    text: StrictStr = Field(min_length=1, max_length=12000)
    evidence_refs: list[StrictStr] = Field(default_factory=list)
    depends_on: list[StrictStr] = Field(default_factory=list)


class Plan(BaseModel):
    model_config = ConfigDict(extra='forbid')
    schema_version: Literal[1]
    revision: int = Field(ge=1)
    registry_revision: int = Field(ge=1)
    instructions_sha256: StrictStr
    source_hashes: dict[StrictStr, StrictStr]
    provider_id: StrictStr
    created_at: float
    operations: list[Edit]
    unresolved: list[Unresolved]
    digest: StrictStr


def approval_digest(plan: dict) -> str:
    return digest({k: v for k, v in plan.items() if k != 'digest'})


def validate_plan(plan: dict, targets: list[dict], evidence_ids: set[str] | None = None):
    parsed = Plan.model_validate(plan)
    known = {t['target_id']: t for t in targets}
    if len(known) != len(targets):
        raise ValueError('DUPLICATE_TARGET_REGISTRY')
    if plan['digest'] != approval_digest(plan):
        raise ValueError('PLAN_DIGEST_MISMATCH')
    if plan['source_hashes'] != {t['file_id']: t['source_sha256'] for t in targets}:
        raise ValueError('SOURCE_CONFLICT')
    seen = set()
    locators = set()
    for operation in parsed.operations:
        t = known.get(operation.target_id)
        if t is None or operation.target_id in seen:
            raise ValueError('UNKNOWN_OR_DUPLICATE_TARGET')
        if t['classification'] != 'fillable' or operation.action not in t['allowed_operations'] or t['file_id'] != operation.file_id:
            raise ValueError('UNSUPPORTED_TARGET')
        locator = (t['file_id'], digest(t['locator']))
        if locator in locators:
            raise ValueError('OVERLAPPING_TARGET')
        locators.add(locator)
        seen.add(operation.target_id)
        if operation.depends_on:
            # Dependency calculations are not inferred by a freeform model.
            raise ValueError('DEPENDENCY_PLAN_REQUIRES_CALCULATION_SUPPORT')
        if evidence_ids is not None and not set(operation.evidence_refs) <= evidence_ids:
            raise ValueError('UNKNOWN_EVIDENCE')
        if '\\frac' in operation.text or '$$' in operation.text or '\\begin{' in operation.text:
            raise ValueError('UNRENDERED_LATEX_UNSUPPORTED_USE_UNICODE_MATH')
    for unresolved in parsed.unresolved:
        if unresolved.target_id not in known or unresolved.target_id in seen:
            raise ValueError('UNKNOWN_OR_DUPLICATE_TARGET')
        seen.add(unresolved.target_id)
    if seen != set(known):
        raise ValueError('INCOMPLETE_PLAN_COVERAGE')


def build_plan(response: dict, targets: list[dict], *, revision: int, registry_revision: int,
               instructions: str, provider_id: str, evidence_ids: set[str] | None = None) -> dict:
    proposal = Proposal.model_validate(response)
    known = {t['target_id']: t for t in targets}
    operations = []
    unresolved = [u.model_dump() for u in proposal.unresolved]
    supplied = [a.target_id for a in proposal.answers] + [u.target_id for u in proposal.unresolved]
    if len(set(supplied)) != len(supplied) or not set(supplied) <= set(known):
        raise ValueError('UNKNOWN_OR_DUPLICATE_TARGET')
    for answer in proposal.answers:
        t = known[answer.target_id]
        if t['classification'] != 'fillable' or not t['allowed_operations']:
            raise ValueError('UNSUPPORTED_TARGET')
        operations.append({'operation_id': 'op_' + digest([revision, answer.target_id])[:24],
                           'target_id': answer.target_id, 'file_id': t['file_id'],
                           'action': t['allowed_operations'][0], 'text': answer.text,
                           'evidence_refs': answer.evidence_refs, 'depends_on': []})
    for t in targets:
        if t['target_id'] not in supplied:
            unresolved.append({'target_id': t['target_id'], 'reason': t.get('reason') or
                               ('User evidence or target review required.' if t['classification'] != 'fillable' else 'No supported answer was proposed.')})
    plan = {'schema_version': 1, 'revision': revision, 'registry_revision': registry_revision,
            'instructions_sha256': digest(instructions),
            'source_hashes': {t['file_id']: t['source_sha256'] for t in targets},
            'provider_id': provider_id, 'created_at': time.time(), 'operations': operations,
            'unresolved': unresolved}
    plan['digest'] = approval_digest(plan)
    validate_plan(plan, targets, evidence_ids)
    return plan
