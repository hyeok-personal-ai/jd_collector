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
