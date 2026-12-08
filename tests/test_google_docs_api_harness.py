import pytest

from scripts.google_docs_api_e2e import reviewed_fixture_answers, contextual_drafts_match


def test_fixture_generation_checks_contextual_facts_and_two_line_label():
    assert contextual_drafts_match(['Trial A grew 4 cm more.', 'Café ✓\n水', '3 cm'])
    assert not contextual_drafts_match(['Trial B grew 7 cm more.', 'Café ✓\n水', '3 cm'])
    assert not contextual_drafts_match(['Trial A grew 4 cm more.', '水\n水', '3 cm'])


def test_live_api_fixture_review_requires_owned_prepared_matching_document():
    manifest = {'created_by_suite': True, 'status': 'prepared', 'documentId': 'suite-doc',
                'entries': [{'answer': 'Expected from context'}]}
    job = {'target_document_id': 'suite-doc', 'analysis': {'analysis': {'answer_slots': [
        {'slot_id': 'one', 'placeholder': '[Answer Here]'}]}}}
    assert reviewed_fixture_answers(job, manifest) == {'one': 'Expected from context'}
    job['target_document_id'] = 'foreign-doc'
    with pytest.raises(ValueError, match='target'):
        reviewed_fixture_answers(job, manifest)
    job['target_document_id'] = 'suite-doc'
    manifest['created_by_suite'] = False
    with pytest.raises(ValueError, match='suite'):
        reviewed_fixture_answers(job, manifest)
