import importlib.util
from pathlib import Path
from types import SimpleNamespace


def test_worker_routes_file_stage_without_browser_calls():
    path = Path(__file__).parents[1] / 'services/worker/app/main.py'
    spec = importlib.util.spec_from_file_location('file_worker_test', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    calls = []
    dispatch = module.dispatch_handlers(lambda op: calls.append('legacy'), lambda op: calls.append('browser'),
                                        lambda op: calls.append('file'))
    dispatch(SimpleNamespace(kind='file_generate'))
    dispatch(SimpleNamespace(kind='analyze'))
    dispatch(SimpleNamespace(kind='browser_write'))
    assert calls == ['file', 'legacy', 'browser']
