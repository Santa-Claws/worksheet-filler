import io
import zipfile

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from worksheet_core.file_jobs import validate_upload
from test_file_api import payload


def test_unsafe_archive_entries_macros_and_oversize_are_rejected(monkeypatch):
    source = payload()
    for name in ('../escape.xml', 'word/vbaProject.bin', '/absolute.xml', 'word/embeddings/embedded.bin'):
        stream = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(source)) as original, zipfile.ZipFile(stream, 'w') as archive:
            for member in original.namelist():
                archive.writestr(member, original.read(member))
            archive.writestr(name, 'untrusted')
        with pytest.raises(ValueError):
            validate_upload('source.docx', stream.getvalue(), 'target')
    monkeypatch.setenv('MAX_UPLOAD_BYTES', '10')
    with pytest.raises(ValueError, match='UPLOAD_LIMIT'):
        validate_upload('source.docx', source, 'target')


def test_secure_cookie_opt_in_and_login_throttle(tmp_path, monkeypatch):
    monkeypatch.setenv('APP_SECURE_COOKIES', 'true')
    with TestClient(create_app(data_dir=tmp_path, admin_password='testing-password')) as client:
        response = client.post('/login', data={'password': 'testing-password'}, follow_redirects=False)
        assert 'Secure' in response.headers['set-cookie']
        for _ in range(10):
            assert client.post('/login', data={'password': 'wrong'}).status_code == 401
        assert client.post('/login', data={'password': 'wrong'}).status_code == 429
