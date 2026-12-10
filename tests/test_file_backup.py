import pytest

from worksheet_core.file_jobs import FileJobStore
from test_file_api import payload


def test_offline_backup_restore_keeps_sources_metadata_and_rejects_overwrite(tmp_path):
    from worksheet_core.file_backup import backup, restore
    source, archive, restored = tmp_path / 'source', tmp_path / 'backup', tmp_path / 'restored'
    store = FileJobStore(source)
    job = store.create('Synthetic backup test')
    file = store.add_file(job['id'], 'worksheet.docx', payload(), 'target')
    backup(source, archive)
    restore(archive, restored)
    recovered = FileJobStore(restored)
    assert recovered.get(job['id'])['instructions'] == 'Synthetic backup test'
    assert recovered.source(job['id'], file['id']).read_bytes() == store.source(job['id'], file['id']).read_bytes()
    with pytest.raises(ValueError, match='DESTINATION_EXISTS'):
        restore(archive, restored)
    store.schedule(job['id'], 'analyze')
    with pytest.raises(ValueError, match='QUIESCE'):
        backup(source, tmp_path / 'unsafe-backup')


def test_restore_checks_old_sources_beyond_history_page_limit(tmp_path):
    import json
    import uuid
    from worksheet_core.file_backup import backup, restore
    source, archive = tmp_path / 'source', tmp_path / 'backup'
    store = FileJobStore(source)
    original = store.create('Oldest job must not escape source verification')
    file = store.add_file(original['id'], 'old.docx', payload(), 'target')
    with store.connect() as db:
        for _ in range(100):
            job = {**original, 'id': uuid.uuid4().hex, 'files': []}
            db.execute('INSERT INTO file_jobs VALUES (?,?)', (job['id'], json.dumps(job)))
    backup(source, archive)
    corrupted = archive / store.source(original['id'], file['id']).relative_to(source)
    corrupted.write_bytes(b'corrupted archived source')
    with pytest.raises(ValueError, match='SOURCE_CONFLICT'):
        restore(archive, tmp_path / 'restored')
