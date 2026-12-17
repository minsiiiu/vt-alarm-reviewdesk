"""Preflight the legacy feedback DB before SQLite can create tables or WAL files.

Adapted from the target Review Desk storage guard. This preserves the baseline
review schema; it does not convert feedback to the target calculation journal.
"""
from __future__ import annotations

import os
from pathlib import Path
import sqlite3

APP_ROOT = Path(__file__).resolve().parents[1]
OWNER = 'vtac_review_feedback'
STORAGE_VERSION = '1.0.0'
EXPECTED_COLUMNS = {
    'reviews': {
        'event', 'record', 'status', 'assessment', 'confidence', 'note',
        'retrain_candidate', 'created_utc', 'updated_utc',
    },
    'review_history': {
        'id', 'event', 'changed_utc', 'status', 'assessment', 'confidence',
        'note', 'retrain_candidate',
    },
}


class ReviewStorageError(ValueError):
    """A feedback input, ownership, location or transaction could not be accepted."""


def owner_metadata():
    return {
        'app_owner': OWNER,
        'storage_version': STORAGE_VERSION,
        'owner_code_root': str(APP_ROOT),
    }


def checked_review_path(path):
    if path is None or (isinstance(path, str) and not path.strip()):
        raise ReviewStorageError('검토 DB 저장 경로가 비어 있습니다.')
    try:
        target = Path(path).expanduser().resolve()
        protected = [(APP_ROOT / 'data').resolve()]
        if os.environ.get('VTAC_DATA_ROOT'):
            protected.append(Path(os.environ['VTAC_DATA_ROOT']).expanduser().resolve())
        if any(target == root or root in target.parents for root in protected):
            raise ReviewStorageError('원본 데이터 폴더에는 검토 DB를 저장할 수 없습니다.')
        # Check sidecars even when the main DB is missing. Do not let SQLite
        # create/open a file beside unverified WAL or rollback recovery state.
        sidecars = [Path(str(target) + suffix) for suffix in ('-wal', '-shm', '-journal')]
        if any(sidecar.exists() or sidecar.is_symlink() for sidecar in sidecars):
            raise ReviewStorageError('검토 DB의 WAL/SHM 또는 rollback journal 보조 파일이 남아 있어 안전하게 확인할 수 없습니다. 보조 파일을 자동 복구·삭제하지 않습니다. 사용 중인 연결을 종료하고 기존 DB를 별도로 확인하거나 새 DB 경로를 선택해 주세요.')
        if not target.exists():
            return target
        if not target.is_file() or target.stat().st_size == 0:
            raise ReviewStorageError('기존 저장 위치가 비어 있는 파일 또는 DB가 아닌 경로입니다. 새 DB 경로를 선택해 주세요.')
        _check_existing_database(target)
        return target
    except ReviewStorageError:
        raise
    except (OSError, ValueError, TypeError, RuntimeError) as exc:
        raise ReviewStorageError('검토 DB의 저장 위치와 형식을 확인하지 못했습니다.') from exc


def _check_existing_database(path):
    db = None
    try:
        # URI encoding handles Korean, spaces, # and ? in Windows/POSIX paths.
        # immutable=1 prevents recovery/sidecar writes during this preflight.
        # WAL/SHM and rollback journals are rejected before inspecting the main file.
        db = sqlite3.connect(path.as_uri() + '?mode=ro&immutable=1', uri=True, timeout=10)
        db.execute('PRAGMA query_only=ON')
        tables = {
            row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
            if not row[0].startswith('sqlite_')
        }
        legacy = set(EXPECTED_COLUMNS)
        if tables not in (legacy, legacy | {'review_metadata'}):
            raise ReviewStorageError('기존 파일은 이 앱의 검토 DB가 아닙니다. 다른 DB에 테이블을 추가하지 않습니다.')
        for table, columns in EXPECTED_COLUMNS.items():
            info = list(db.execute('PRAGMA table_info(' + table + ')'))
            if {row[1] for row in info} != columns:
                raise ReviewStorageError('기존 검토 DB의 열 구성이 현재 앱과 다릅니다.')
            primary_key = 'event' if table == 'reviews' else 'id'
            if [row[1] for row in info if row[5]] != [primary_key]:
                raise ReviewStorageError('기존 검토 DB의 기본키 구성이 현재 앱과 다릅니다.')
        if 'review_metadata' in tables:
            info = list(db.execute('PRAGMA table_info(review_metadata)'))
            if {row[1] for row in info} != {'key', 'value'} or [row[1] for row in info if row[5]] != ['key']:
                raise ReviewStorageError('기존 검토 DB의 소유 정보 또는 기본키 구성이 올바르지 않습니다.')
            rows = list(db.execute('SELECT key,value FROM review_metadata'))
            metadata = dict(rows)
            if len(metadata) != len(rows):
                raise ReviewStorageError('기존 검토 DB의 소유 정보에 중복 키가 있습니다.')
            if any(metadata.get(key) != value for key, value in owner_metadata().items()):
                raise ReviewStorageError('다른 앱·코드 위치·버전이 소유한 검토 DB에는 연결하지 않습니다.')
        # Unmarked legacy databases are adopted only after the exact table,
        # column and primary-key checks. No feedback rows are rewritten.
    except ReviewStorageError:
        raise
    except (sqlite3.Error, OSError, ValueError, TypeError) as exc:
        raise ReviewStorageError('기존 검토 DB를 읽기 전용으로 확인하지 못했습니다.') from exc
    finally:
        if db is not None:
            db.close()
