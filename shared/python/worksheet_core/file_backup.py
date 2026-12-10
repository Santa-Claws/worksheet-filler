"""Offline backup/restore. Stop API and worker; archive secrets separately."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil
import sqlite3

from .file_jobs import FileJobStore


def backup(source: Path, destination: Path):
    source, destination = Path(source).resolve(), Path(destination).resolve()
    if destination.exists():
        raise ValueError('DESTINATION_EXISTS')
    if destination.is_relative_to(source) or not (source / 'worksheet.db').is_file():
        raise ValueError('INVALID_BACKUP_PATH')
    # Do not initialize or migrate the source during backup.
    db = sqlite3.connect((source / 'worksheet.db').as_uri() + '?mode=ro', uri=True)
    try:
        if db.execute("SELECT count(*) FROM operations WHERE status IN ('queued','running')").fetchone()[0]:
            raise ValueError('QUIESCE_AND_DRAIN_OPERATIONS_BEFORE_BACKUP')
        destination.mkdir(parents=True, mode=0o700)
        target = sqlite3.connect(destination / 'worksheet.db')
        try:
            db.backup(target)
        finally:
            target.close()
        (destination / 'worksheet.db').chmod(0o600)
        if (source / 'jobs').exists():
            shutil.copytree(source / 'jobs', destination / 'jobs', ignore=shutil.ignore_patterns('staging', '.render-*'))
        if (source / 'settings.json').is_file():
            shutil.copy2(source / 'settings.json', destination / 'settings.json')
        (destination / 'backup.json').write_text(json.dumps({'schema_version': 1, 'mode': 'offline', 'secrets_included': False}))
        (destination / 'backup.json').chmod(0o600)
    except Exception:
        if destination.exists():
            shutil.rmtree(destination)
        raise
    finally:
        db.close()
    return {'status': 'backed_up', 'destination': str(destination)}


def restore(source: Path, destination: Path):
    source, destination = Path(source).resolve(), Path(destination).resolve()
    if destination.exists():
        raise ValueError('DESTINATION_EXISTS')
    if not (source / 'backup.json').is_file() or not (source / 'worksheet.db').is_file() or destination.is_relative_to(source):
        raise ValueError('INVALID_BACKUP')
    db = sqlite3.connect((source / 'worksheet.db').as_uri() + '?mode=ro', uri=True)
    try:
        if db.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
            raise ValueError('DATABASE_INTEGRITY_FAILED')
    finally:
        db.close()
    shutil.copytree(source, destination)
    destination.chmod(0o700)
    store = FileJobStore(destination)
    with store.connect() as db:
        jobs = [json.loads(row['metadata_json']) for row in db.execute('SELECT metadata_json FROM file_jobs')]
    for job in jobs:
        store.check_sources(job)
    return {'status': 'restored', 'destination': str(destination)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['backup', 'restore'])
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--destination', type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps({'backup': backup, 'restore': restore}[args.action](args.source, args.destination)))


if __name__ == '__main__':
    main()
