"""Bound disk growth from space-intensive local operations."""
import os
import shutil
import sqlite3
import stat
from contextlib import closing
from pathlib import Path

from .control import data_dir

PROJECT_LIMIT = 15_000_000_000
DRIVE_RESERVE = 256_000_000
APP_ROOT = Path(__file__).resolve().parents[1]


def budget_root():
    configured = os.getenv('RADAR_STORAGE_ROOT')
    if configured:
        return Path(configured).resolve()
    workspace = APP_ROOT.parent
    if (workspace / 'sites' / 'recruit-radar-web' / 'bridge').is_dir():
        return workspace
    return APP_ROOT


class StorageBudgetExceeded(RuntimeError):
    pass


def tree_bytes(path):
    """Measure file lengths without following symlinks or Windows junctions."""
    total = 0
    pending = [path]
    while pending:
        try:
            with os.scandir(pending.pop()) as entries:
                for entry in entries:
                    try:
                        info = entry.stat(follow_symlinks=False)
                    except FileNotFoundError:
                        continue
                    if (stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0)
                            & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0)):
                        continue
                    if stat.S_ISDIR(info.st_mode):
                        pending.append(entry.path)
                    elif stat.S_ISREG(info.st_mode):
                        total += info.st_size
        except FileNotFoundError:
            continue
    return total


def storage_status():
    runtime = data_dir()
    root = budget_root()
    used = tree_bytes(root)
    if not runtime.is_relative_to(root):
        used += tree_bytes(runtime)
    free = min(shutil.disk_usage(root).free, shutil.disk_usage(runtime).free)
    return {'used_bytes': used, 'limit_bytes': PROJECT_LIMIT, 'drive_free_bytes': free,
            'available_bytes': max(0, min(PROJECT_LIMIT - used, free - DRIVE_RESERVE))}


def document_storage():
    path = data_dir() / 'experience.sqlite3'
    if not path.is_file():
        return {'document_bytes': 0, 'document_reclaimable_bytes': 0}
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as db:
        page_size = db.execute('PRAGMA page_size').fetchone()[0]
        free_pages = db.execute('PRAGMA freelist_count').fetchone()[0]
    return {'document_bytes': path.stat().st_size, 'document_reclaimable_bytes': page_size * free_pages}


def require_capacity(additional_bytes):
    status = storage_status()
    if additional_bytes > status['available_bytes']:
        raise StorageBudgetExceeded('저장 공간이 부족합니다. 사용량과 남은 용량을 확인하세요.')
    return status
