"""Separate human feedback database. Frozen model and official evaluation are never mutated."""
from __future__ import annotations
import csv
import io
import sqlite3
from contextlib import contextmanager
from datetime import datetime,timezone
from pathlib import Path
from .storage_guard import ReviewStorageError, checked_review_path, owner_metadata

STATUSES=('미검토','검토 중','검토 완료')
ASSESSMENTS=('판정 보류','VT 의심','비VT 의심','확인 불가')
CONFIDENCES=('선택 안 함','낮음','보통','높음')


def utcnow():return datetime.now(timezone.utc).isoformat()

class ReviewRepository:
    def __init__(self,path:Path):
        self.path=checked_review_path(path)
        try:
            self.path.parent.mkdir(parents=True,exist_ok=True)
        except OSError as exc:
            raise ReviewStorageError('검토 기록 폴더를 만들 수 없습니다. 저장 위치와 권한을 확인해 주세요.') from exc
        with self._db() as db:
            db.execute('PRAGMA journal_mode=WAL')
            db.execute('''CREATE TABLE IF NOT EXISTS reviews(
              event TEXT PRIMARY KEY, record TEXT NOT NULL, status TEXT NOT NULL,
              assessment TEXT NOT NULL, confidence TEXT NOT NULL, note TEXT NOT NULL,
              retrain_candidate INTEGER NOT NULL DEFAULT 0,
              created_utc TEXT NOT NULL, updated_utc TEXT NOT NULL)''')
            db.execute('''CREATE TABLE IF NOT EXISTS review_history(
              id INTEGER PRIMARY KEY AUTOINCREMENT, event TEXT NOT NULL, changed_utc TEXT NOT NULL,
              status TEXT NOT NULL, assessment TEXT NOT NULL, confidence TEXT NOT NULL,
              note TEXT NOT NULL, retrain_candidate INTEGER NOT NULL DEFAULT 0)''')
            db.execute('CREATE TABLE IF NOT EXISTS review_metadata(key TEXT PRIMARY KEY,value TEXT NOT NULL)')
            db.executemany('INSERT OR IGNORE INTO review_metadata(key,value) VALUES(?,?)',owner_metadata().items())

    @contextmanager
    def _db(self):
        conn=None
        try:
            conn=sqlite3.connect(self.path,timeout=10)
            yield conn
            conn.commit()
        except Exception as exc:
            if conn is not None:
                try:
                    conn.rollback()
                except sqlite3.Error:
                    pass
            if isinstance(exc,(sqlite3.Error,OSError)):
                raise ReviewStorageError('검토 기록을 처리할 수 없습니다. DB 형식, 잠금 상태와 저장 권한을 확인해 주세요.') from exc
            raise
        finally:
            if conn is not None:
                conn.close()

    def save(self,event:str,record:str,status:str,assessment:str,confidence:str,note:str,retrain_candidate:bool=False)->dict:
        if status not in STATUSES:raise ValueError('검토 상태 오류')
        if assessment not in ASSESSMENTS:raise ValueError('검토 의견 오류')
        if confidence not in CONFIDENCES:raise ValueError('확신도 오류')
        # Match the target journal: a completed review needs an explicit assessment.
        if status=='검토 완료' and assessment==ASSESSMENTS[0]:
            raise ReviewStorageError('검토 완료로 저장하려면 검토 의견을 선택해 주세요. 판단이 어려우면 확인 불가를 선택해 주세요.')
        if note is None:
            note=''
        if not isinstance(note,str) or len(note)>3000:
            raise ReviewStorageError('메모는 3000자 이하의 문자열이어야 합니다')
        if any(not isinstance(value,str) or not value.strip() or len(value)>60 for value in (event,record)):
            raise ReviewStorageError('이벤트와 기록 ID는 비어 있지 않은 60자 이하 문자열이어야 합니다')
        now=utcnow()
        with self._db() as db:
            # Lock before checking the legacy event-only key, so another record cannot replace it.
            db.execute('BEGIN IMMEDIATE')
            prev=db.execute('SELECT created_utc,record FROM reviews WHERE event=?',(event,)).fetchone()
            if prev is not None and prev[1]!=record:
                raise ReviewStorageError('같은 이벤트 ID가 다른 기록에 연결되어 있습니다. 기존 검토 기록을 덮어쓰지 않습니다.')
            created=prev[0] if prev else now
            db.execute('''INSERT INTO reviews(event,record,status,assessment,confidence,note,retrain_candidate,created_utc,updated_utc) VALUES(?,?,?,?,?,?,?,?,?)
                        ON CONFLICT(event) DO UPDATE SET record=excluded.record,status=excluded.status,
                        assessment=excluded.assessment,confidence=excluded.confidence,note=excluded.note,
                        retrain_candidate=excluded.retrain_candidate,updated_utc=excluded.updated_utc''',
                       (event,record,status,assessment,confidence,note,int(retrain_candidate),created,now))
            db.execute('''INSERT INTO review_history(event,changed_utc,status,assessment,confidence,note,retrain_candidate)
                        VALUES(?,?,?,?,?,?,?)''',(event,now,status,assessment,confidence,note,int(retrain_candidate)))
            # Read our own write before commit; do not report a later read failure as a failed save.
            db.row_factory=sqlite3.Row
            saved=dict(db.execute('SELECT * FROM reviews WHERE event=? AND record=?',(event,record)).fetchone())
        return saved

    def get(self,event:str,record:str=None):
        """Scope to the current record when supplied; keep legacy event-only callers."""
        with self._db() as db:
            db.row_factory=sqlite3.Row
            if record is None:
                row=db.execute('SELECT * FROM reviews WHERE event=?',(event,)).fetchone()
            else:
                row=db.execute('SELECT * FROM reviews WHERE event=? AND record=?',(event,record)).fetchone()
            return dict(row) if row else None

    def all_reviews(self):
        with self._db() as db:
            db.row_factory=sqlite3.Row
            rows=db.execute('SELECT * FROM reviews ORDER BY updated_utc DESC').fetchall()
            return [dict(r) for r in rows]

    def history(self,event:str,record:str=None):
        """The legacy history has no record column; check its current review owner."""
        with self._db() as db:
            db.row_factory=sqlite3.Row
            if record is None:
                rows=db.execute('SELECT * FROM review_history WHERE event=? ORDER BY id DESC',(event,)).fetchall()
            else:
                rows=db.execute('''SELECT h.* FROM review_history AS h
                                   JOIN reviews AS r ON r.event=h.event
                                   WHERE h.event=? AND r.record=? ORDER BY h.id DESC''',(event,record)).fetchall()
            return [dict(r) for r in rows]

    def export_csv(self,only_candidates:bool=False)->bytes:
        rows=self.all_reviews()
        if only_candidates:rows=[r for r in rows if r['retrain_candidate']]
        fields=['event','record','status','assessment','confidence','note','retrain_candidate','created_utc','updated_utc']
        text=io.StringIO();writer=csv.DictWriter(text,fieldnames=fields);writer.writeheader();writer.writerows(rows)
        return ('\ufeff'+text.getvalue()).encode('utf-8')
