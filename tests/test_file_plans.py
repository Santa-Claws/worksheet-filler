import pytest


def target():
    return {'target_id': 't_known', 'file_id': 'f_known', 'source_sha256': 'a' * 64,
            'kind': 'marker', 'locator': {'path': [0], 'start': 0, 'end': 13},
            'precondition_digest': 'b' * 64, 'expected_before': '[Answer Here]',
            'classification': 'fillable', 'allowed_operations': ['replace_marker']}


def test_strict_plan_ids_actions_approval_and_manual_inputs():
    from worksheet_core.file_plans import build_plan, validate_plan, approval_digest
    registry = [target()]
    response = {'answers': [{'target_id': 't_known', 'text': 'Compression', 'evidence_refs': []}], 'unresolved': []}
    plan = build_plan(response, registry, revision=1, registry_revision=1, instructions='Use reference', provider_id='fake-test')
    validate_plan(plan, registry)
    assert plan['digest'] == approval_digest(plan)
    modified = {**plan, 'operations': [{**plan['operations'][0], 'text': 'Changed'}]}
    assert approval_digest(modified) != plan['digest']
    for bad in [
        {'answers': [{'target_id': 'invented', 'text': 'Bad'}]},
        {'answers': [{'target_id': 't_known', 'text': 'A'}, {'target_id': 't_known', 'text': 'B'}]},
        {'answers': [{'target_id': 't_known', 'text': 'A', 'shell': 'run'}]},
    ]:
        with pytest.raises(ValueError):
            build_plan(bad, registry, revision=1, registry_revision=1, instructions='', provider_id='fake-test')
    with pytest.raises(ValueError):
        build_plan(response, [{**target(), 'classification': 'requires_user_input'}], revision=1,
                   registry_revision=1, instructions='', provider_id='fake-test')
    partial = build_plan({'answers': []}, registry, revision=1, registry_revision=1, instructions='', provider_id='fake-test')
    assert partial['unresolved'][0]['target_id'] == 't_known'
