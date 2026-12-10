from pathlib import Path
import yaml


ROOT = Path(__file__).parents[1]


def test_file_first_compose_needs_only_api_and_worker():
    config = yaml.safe_load((ROOT / 'compose.yaml').read_text())
    assert set(config['services']) == {'api', 'worker'}
    for name in ('api', 'worker'):
        service = config['services'][name]
        assert 'network_mode' not in service
        assert not any(dependency in {'browser', 'writer'} for dependency in service.get('depends_on', {}))
        assert service['volumes'] == ['app_data:/data']
        assert 'privileged' not in service
        assert service['user'] == '10001:10001'
    assert config['services']['api']['ports'] == ['${APP_BIND_IP:-127.0.0.1}:${APP_PORT:-8080}:8080']
    assert 'ports' not in config['services']['worker']
    assert config['volumes']['app_data']['name'] == '${APP_VOLUME_NAME:-worksheet-filler_app_data}'
    worker_image = (ROOT / 'services/worker/Dockerfile').read_text()
    assert 'libreoffice-writer' in worker_image and 'bubblewrap' in worker_image
    assert 'requirements.lock' in worker_image
    assert (ROOT / 'compose.legacy-browser.yaml').is_file()
