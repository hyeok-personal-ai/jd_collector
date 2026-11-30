from types import SimpleNamespace

import pytest

from app import storage_budget as budget


def test_budget_counts_workspace_and_external_runtime_once(tmp_path, monkeypatch):
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    (workspace / 'existing-backup.zip').write_bytes(b'x' * 60)
    runtime = tmp_path / 'runtime'
    runtime.mkdir()
    (runtime / 'recruit.db').write_bytes(b'x' * 20)
    monkeypatch.setenv('RADAR_STORAGE_ROOT', str(workspace))
    monkeypatch.setenv('RADAR_DATA_DIR', str(runtime))
    monkeypatch.setattr(budget, 'PROJECT_LIMIT', 100)
    monkeypatch.setattr(budget, 'DRIVE_RESERVE', 10)
    monkeypatch.setattr(budget.shutil, 'disk_usage', lambda _: SimpleNamespace(free=25))

    assert budget.require_capacity(15)['used_bytes'] == 80
    with pytest.raises(budget.StorageBudgetExceeded):
        budget.require_capacity(16)

    monkeypatch.setenv('RADAR_DATA_DIR', str(workspace))
    assert budget.storage_status()['used_bytes'] == 60


def test_access_log_keeps_failures_and_real_requests():
    from app.api import keep_access_record

    def request(method='GET', route='/api/health', status=200, client='127.0.0.1:43210'):
        return SimpleNamespace(args=(client, method, route, '1.1', status))

    assert not keep_access_record(request())
    assert keep_access_record(request(status=503))
    assert keep_access_record(request(route='/api/documents'))
    assert keep_access_record(request(method='POST'))
    assert keep_access_record(request(client='203.0.113.1:43210'))
    assert keep_access_record(SimpleNamespace(args=()))
