"""本地机位档案。照片由机位和拍摄日期索引，复核记录按两期照片追加保存。"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import uuid
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from tempfile import NamedTemporaryFile
from typing import BinaryIO
from urllib.parse import quote

SCHEMA = """
CREATE TABLE IF NOT EXISTS camera (
    id TEXT PRIMARY KEY,
    project TEXT NOT NULL,
    name TEXT NOT NULL,
    towers TEXT NOT NULL DEFAULT '{}',
    UNIQUE (project, name)
);
CREATE TABLE IF NOT EXISTS photo (
    id TEXT PRIMARY KEY,
    camera_id TEXT NOT NULL REFERENCES camera(id),
    captured TEXT NOT NULL,
    name TEXT NOT NULL,
    filename TEXT NOT NULL UNIQUE,
    digest TEXT NOT NULL,
    UNIQUE (camera_id, captured, digest)
);
CREATE INDEX IF NOT EXISTS photo_sequence ON photo(camera_id, captured);
CREATE TABLE IF NOT EXISTS comparison (
    job_id TEXT PRIMARY KEY,
    before_id TEXT NOT NULL REFERENCES photo(id),
    after_id TEXT NOT NULL REFERENCES photo(id)
);
CREATE INDEX IF NOT EXISTS comparison_pair ON comparison(before_id, after_id);
CREATE TABLE IF NOT EXISTS review (
    id INTEGER PRIMARY KEY,
    before_id TEXT NOT NULL REFERENCES photo(id),
    after_id TEXT NOT NULL REFERENCES photo(id),
    tower TEXT NOT NULL,
    before_count INTEGER,
    after_count INTEGER,
    note TEXT NOT NULL,
    source_job_id TEXT REFERENCES comparison(job_id),
    saved_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS review_pair ON review(before_id, after_id);
"""


def photo_name(name: str | None) -> str:
    return PurePosixPath((name or "照片.jpg").replace("\\", "/")).name or "照片.jpg"


def photo_suffix(name: str | None) -> str:
    suffix = Path(photo_name(name)).suffix.lower()
    if suffix in (".jpg", ".jpeg", ".png", ".webp", ".bmp", ".avif", ".gif", ".tif", ".tiff", ".heic"):
        return suffix
    return ".jpg"


def pair_name(before_id: str, after_id: str) -> str:
    return "pair_" + hashlib.sha256(f"{before_id}/{after_id}".encode()).hexdigest()[:24]


class Archive:
    def __init__(self, directory: Path):
        self.images = directory / "photos"
        self.images.mkdir(parents=True, exist_ok=True)
        self.database = directory / "archive.sqlite3"
        with self.connection() as db:
            db.executescript(SCHEMA)

    @contextmanager
    def connection(self):
        with closing(sqlite3.connect(self.database, timeout=15)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys = ON")
            yield db

    @staticmethod
    def _camera(row: sqlite3.Row) -> dict:
        return {**dict(row), "towers": json.loads(row["towers"])}

    @staticmethod
    def _photo(row: sqlite3.Row) -> dict:
        return {"id": row["id"], "camera_id": row["camera_id"], "date": row["captured"],
                "name": row["name"], "digest": row["digest"],
                "url": "/archive-photos/" + quote(row["filename"])}

    def cameras(self) -> list[dict]:
        with self.connection() as db:
            return [self._camera(row) for row in db.execute("""
                SELECT camera.*, COUNT(photo.id) AS photo_count FROM camera
                LEFT JOIN photo ON photo.camera_id = camera.id
                GROUP BY camera.id ORDER BY camera.project, camera.name
            """)]

    def camera(self, camera_id: str) -> dict | None:
        with self.connection() as db:
            row = db.execute("SELECT * FROM camera WHERE id = ?", (camera_id,)).fetchone()
        return self._camera(row) if row else None

    def add_camera(self, project: str, name: str) -> dict:
        with self.connection() as db:
            db.execute("INSERT INTO camera (id, project, name) VALUES (?, ?, ?) ON CONFLICT (project, name) DO NOTHING",
                       (uuid.uuid4().hex, project, name))
            row = db.execute("SELECT * FROM camera WHERE project = ? AND name = ?", (project, name)).fetchone()
        return self._camera(row)

    def save_template(self, camera_id: str, towers: dict) -> dict:
        with self.connection() as db:
            db.execute("UPDATE camera SET towers = ? WHERE id = ?", (json.dumps(towers, ensure_ascii=False), camera_id))
        return self.camera(camera_id)

    def add_photo(self, camera_id: str, captured: str, filename: str | None, stream: BinaryIO) -> dict:
        photo_id = uuid.uuid4().hex
        target = self.images / (photo_id + photo_suffix(filename))
        temporary = None
        copied = False
        try:
            digest = hashlib.sha256()
            with NamedTemporaryFile(dir=self.images.parent, prefix=".incoming-", delete=False) as output:
                temporary = Path(output.name)
                for block in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(block)
                    output.write(block)
                if output.tell() == 0:
                    raise ValueError("照片文件为空")
            with self.connection() as db:
                key = (camera_id, captured, digest.hexdigest())
                db.execute("""
                    INSERT INTO photo (id, camera_id, captured, name, filename, digest) VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT (camera_id, captured, digest) DO NOTHING
                """, (photo_id, camera_id, captured, photo_name(filename), target.name, key[2]))
                row = db.execute("SELECT * FROM photo WHERE camera_id = ? AND captured = ? AND digest = ?", key).fetchone()
                if row["id"] == photo_id:
                    os.replace(temporary, target)
                    copied = True
            return self._photo(row)
        except Exception:
            if copied:
                target.unlink(missing_ok=True)
            raise
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def photos(self, camera_id: str) -> list[dict]:
        with self.connection() as db:
            rows = db.execute("SELECT * FROM photo WHERE camera_id = ? ORDER BY captured, rowid", (camera_id,)).fetchall()
        return [self._photo(row) for row in rows]

    def photo(self, camera_id: str, photo_id: str) -> dict | None:
        with self.connection() as db:
            row = db.execute("SELECT * FROM photo WHERE camera_id = ? AND id = ?", (camera_id, photo_id)).fetchone()
        return self._photo(row) if row else None

    def photo_path(self, photo: dict) -> Path:
        return self.images / photo["url"].rsplit("/", 1)[1]

    def predecessor(self, camera_id: str, captured: str) -> dict | None:
        with self.connection() as db:
            row = db.execute("""
                SELECT * FROM photo WHERE camera_id = ? AND captured < ? ORDER BY captured DESC, rowid DESC LIMIT 1
            """, (camera_id, captured)).fetchone()
        return self._photo(row) if row else None

    def comparisons(self, camera_id: str) -> list[dict]:
        with self.connection() as db:
            return [dict(row) for row in db.execute("""
                SELECT comparison.* FROM comparison JOIN photo ON photo.id = comparison.after_id
                WHERE photo.camera_id = ? ORDER BY comparison.rowid DESC
            """, (camera_id,))]

    def remember_comparison(self, job_id: str, before_id: str, after_id: str) -> None:
        with self.connection() as db:
            db.execute("INSERT INTO comparison (job_id, before_id, after_id) VALUES (?, ?, ?)", (job_id, before_id, after_id))

    def reviews(self, camera_id: str) -> list[dict]:
        with self.connection() as db:
            return [dict(row) for row in db.execute("""
                SELECT review.* FROM review JOIN photo ON photo.id = review.after_id
                WHERE photo.camera_id = ? ORDER BY review.id DESC
            """, (camera_id,))]

    def add_review(self, before_id: str, after_id: str, tower: str, before_count: int | None,
                   after_count: int | None, note: str, source_job_id: str | None) -> dict:
        saved_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self.connection() as db:
            cursor = db.execute("""
                INSERT INTO review (before_id, after_id, tower, before_count, after_count, note, source_job_id, saved_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, (before_id, after_id, tower, before_count, after_count, note, source_job_id, saved_at))
            return dict(db.execute("SELECT * FROM review WHERE id = ?", (cursor.lastrowid,)).fetchone())
