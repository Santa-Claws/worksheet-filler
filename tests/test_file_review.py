from worksheet_core.file_jobs import FileJobStore
from worksheet_core.file_operations import FileOperationHandler
from worksheet_core.worker import OperationRunner
from test_file_api import payload


def test_role_and_target_review_are_revision_checked(tmp_path):
    store = FileJobStore(tmp_path)
    job = store.create()
    entry = store.add_file(job['id'], 'worksheet.docx', payload(), 'unknown')
    store.set_role(job['id'], entry['id'], 'target')
    store.schedule(job['id'], 'analyze')
    runner = OperationRunner(store.queue, worker_id='review-worker', lease_seconds=30, handler=FileOperationHandler(store))
    runner.run_once()
    registry = store.registry(job['id'])
    target = registry['targets'][0]
    edited = store.classify(job['id'], target['target_id'], registry['revision'], 'reference_only')
    assert edited['revision'] == 2
    assert edited['counts']['reference_only'] == 1
    import pytest
    with pytest.raises(ValueError, match='REVISION_CONFLICT'):
        store.classify(job['id'], target['target_id'], 1, 'fillable')
    plan = store.revise(job['id'], 0, {registry['targets'][1]['target_id']: 'Definition'})
    store.approve(job['id'], 1, plan['digest'])
    store.classify(job['id'], target['target_id'], 2, 'fillable')
    assert store.get(job['id'])['approved_digest'] is None
    assert store.get(job['id'])['status'] == 'NEEDS_TARGET_REVIEW'
