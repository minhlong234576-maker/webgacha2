"""Private-memory API, storage, CSRF, and owner-isolation regressions."""
from __future__ import annotations

import asyncio
import base64
import io
import os
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TESTS = Path(__file__).resolve().parent
TMP = Path(tempfile.mkdtemp(prefix="jvmemories_"))

# Force every database/media write into a disposable directory before importing app modules.
os.environ["GACHA_DB_PATH"] = str(TMP / "gacha.db")
os.environ["GACHA_FILE"] = str(TMP / "gacha.json")
os.environ["GACHA_MEMORIES_DIR"] = str(TMP / "media")
os.environ["SESSION_SECRET"] = "jellyvale-memory-tests-only-secret"
os.environ["SESSION_HTTPS_ONLY"] = "false"
os.environ["GACHA_DRY_RUN"] = "true"
os.environ["PIKA_API_KEY"] = ""
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(TESTS))

import fixture_catalog  # noqa: E402
fixture_catalog.write_fixture(TMP / "gacha.json")

from fastapi.testclient import TestClient  # noqa: E402
from qa_bot_lib import make_session_cookie  # noqa: E402
from app import main as web_main  # noqa: E402
from app import memories as memories_service, store as web_store  # noqa: E402

PNG_1PX = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)
CHECKS = 0


def check(name: str, condition: bool, detail: str = "") -> None:
    global CHECKS
    CHECKS += 1
    if not condition:
        raise AssertionError(f"FAIL: {name}: {detail}")
    print(f"PASS: {name}")


def login(client: TestClient, user: str, csrf: str = "memory-test-csrf") -> None:
    client.cookies.clear()
    client.cookies.set("jv_session", make_session_cookie(user, csrf))


async def exercise_chunked_body_limit() -> None:
    sent = []
    consumed = False

    async def downstream(scope, receive, send):
        await receive()
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    async def receive():
        nonlocal consumed
        if not consumed:
            consumed = True
            return {"type": "http.request", "body": b"123456789", "more_body": False}
        return {"type": "http.disconnect"}

    async def send(message):
        sent.append(message)

    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "method": "POST",
        "path": "/api/memories", "headers": [],
    }
    middleware = memories_service.MemoryUploadLimitMiddleware(downstream, max_bytes=8)
    await middleware(scope, receive, send)
    status = next(message["status"] for message in sent if message["type"] == "http.response.start")
    check("chunked body limit returns 413", status == 413, str(status))


def run() -> None:
    web_store.init()
    client = TestClient(web_main.app)
    try:
        # unauthenticated access never exposes private media endpoints
        response = client.get("/api/memories/1/media")
        check("unauthenticated media denied", response.status_code == 401, response.text[:120])
        response = client.post(
            "/api/memories", files={"file": ("x.png", PNG_1PX, "image/png")},
            data={"caption": "no session"},
        )
        check("unauthenticated upload denied", response.status_code == 401, response.text[:120])

        login(client, "MemoryOwner")
        # Missing CSRF token and cross-origin form are both rejected before storage.
        response = client.post(
            "/api/memories", files={"file": ("x.png", PNG_1PX, "image/png")},
            data={"caption": "missing token"},
        )
        check("upload requires CSRF", response.status_code == 403, response.text[:120])
        response = client.post(
            "/api/memories", files={"file": ("x.png", PNG_1PX, "image/png")},
            data={"caption": "cross origin", "csrf": "memory-test-csrf"},
            headers={"Origin": "https://attacker.example"},
        )
        check("cross-origin upload denied", response.status_code == 403, response.text[:120])

        # Actual signature, not the extension or declared MIME, controls storage type.
        response = client.post(
            "/api/memories",
            files={"file": ("../../holiday.svg", PNG_1PX, "text/html")},
            data={"caption": "<b>Chiều mưa</b>", "csrf": "memory-test-csrf"},
        )
        check("valid PNG upload accepted", response.status_code == 201, response.text[:160])
        memory = response.json()["memory"]
        memory_id = memory["id"]
        check("signature overrides client MIME", memory["media_type"] == "image/png")
        row = web_store.get_memory("MemoryOwner", memory_id)
        check("stored name is random and path-safe",
              bool(row and len(row["storage_name"].split(".")[0]) == 32
                   and row["storage_name"].endswith(".png")), str(row))
        db = sqlite3.connect(web_store.DB_PATH)
        try:
            blob_info = db.execute(
                "SELECT typeof(media_data), length(media_data) FROM memories WHERE id = ?",
                (memory_id,),
            ).fetchone()
        finally:
            db.close()
        check("media is stored in SQLite BLOB, not as a persistent file",
              bool(row and row["has_media_blob"] and blob_info == ("blob", len(PNG_1PX))
                   and not memories_service.media_path(row["storage_name"]).exists()),
              str(blob_info))

        media = client.get(memory["media_url"])
        check("owner can read original media bytes",
              media.status_code == 200 and media.content == PNG_1PX,
              f"{media.status_code}, {media.headers.get('content-type')}")
        check("media response is private and nosniff",
              media.headers.get("cache-control") == "private, no-store"
              and media.headers.get("x-content-type-options") == "nosniff")
        page = client.get("/memories")
        check("album page renders escaped caption and private card",
              page.status_code == 200 and "&lt;b&gt;Chiều mưa&lt;/b&gt;" in page.text
              and memory["media_url"] in page.text,
              f"status={page.status_code}")

        # Range support keeps video playback/seek efficient; media is still owner-checked.
        mp4 = b"\x00\x00\x00\x18ftypisom\x00\x00\x00\x00"
        response = client.post(
            "/api/memories", files={"file": ("clip.bin", mp4, "application/octet-stream")},
            data={"caption": "Đoạn phim", "csrf": "memory-test-csrf"},
        )
        check("MP4 signature accepted", response.status_code == 201, response.text[:120])
        video = response.json()["memory"]
        ranged = client.get(video["media_url"], headers={"Range": "bytes=0-3"})
        check("video byte-range supported", ranged.status_code == 206 and ranged.content == mp4[:4],
              f"{ranged.status_code}, {ranged.headers.get('content-range')}")
        unsatisfiable = client.get(video["media_url"], headers={"Range": "bytes=999-"})
        check("unsatisfiable byte-range returns 416",
              unsatisfiable.status_code == 416
              and unsatisfiable.headers.get("content-range") == f"bytes */{len(mp4)}")

        login(client, "AnotherPlayer")
        response = client.get(memory["media_url"])
        check("other account cannot read owner's media", response.status_code == 404, response.text[:120])
        response = client.post(
            f"/api/memories/{memory_id}/delete", data={"csrf": "memory-test-csrf"}
        )
        check("other account cannot delete owner's memory", response.status_code == 404,
              response.text[:120])

        login(client, "MemoryOwner")
        response = client.post(
            f"/api/memories/{memory_id}/delete", data={"csrf": "memory-test-csrf"}
        )
        check("owner can delete memory", response.status_code == 200, response.text[:120])
        check("deleted file no longer serves", client.get(memory["media_url"]).status_code == 404)
        check("another owner's memory remains", client.get(video["media_url"]).status_code == 200)

        # HTML form fallback remains usable without the client-side enhancement.
        response = client.post(
            "/api/memories", files={"file": ("fallback.png", PNG_1PX, "image/png")},
            data={"caption": "Lưu bằng form", "csrf": "memory-test-csrf"},
            headers={"Accept": "text/html"}, follow_redirects=False,
        )
        check("plain form upload redirects to album",
              response.status_code == 303 and response.headers.get("location") == "/memories?notice=saved",
              f"{response.status_code}, {response.headers.get('location')}")

        denied = client.post(
            "/api/memories", files={"file": ("bad.svg", b"<svg onload=alert(1)>", "image/png")},
            data={"caption": "bad", "csrf": "memory-test-csrf"},
        )
        check("unsupported SVG/HTML payload rejected", denied.status_code == 415, denied.text[:120])

        quota = web_store.create_memory(
            "QuotaTester", "a" * 32 + ".jpg", "image/jpeg", "image", "", 1,
            io.BytesIO(b"x"), max_count=0, max_total_bytes=100,
        )
        check("per-library item quota enforced transactionally", quota is None)

        # --- Chia sẻ kỷ niệm công khai ---------------------------------------
        login(client, "MemoryOwner")
        shared_upload = client.post(
            "/api/memories", files={"file": ("share.png", PNG_1PX, "image/png")},
            data={"caption": "Khoảnh khắc chung", "csrf": "memory-test-csrf"},
        )
        check("memory uploaded for sharing", shared_upload.status_code == 201, shared_upload.text[:120])
        shared_id = shared_upload.json()["memory"]["id"]

        private_media = client.get(f"/api/memories/{shared_id}/media")
        check("owner reads own private memory",
              private_media.status_code == 200 and private_media.content == PNG_1PX)

        login(client, "AnotherPlayer")
        response = client.get(f"/api/memories/{shared_id}/media")
        check("other account cannot read unshared memory", response.status_code == 404, response.text[:120])

        # Bật công khai bằng form HTML (không có JS) -> redirect về album.
        login(client, "MemoryOwner")
        response = client.post(
            f"/api/memories/{shared_id}/share", data={"csrf": "memory-test-csrf", "shared": "1"},
            headers={"Accept": "text/html"}, follow_redirects=False,
        )
        check("share toggle redirects to album",
              response.status_code == 303 and response.headers.get("location") == "/memories?notice=shared",
              f"{response.status_code}, {response.headers.get('location')}")
        check("memory marked as shared in DB",
              bool(web_store.get_shared_memory(shared_id)))

        login(client, "AnotherPlayer")
        response = client.get(f"/api/memories/{shared_id}/media")
        check("other account can read shared memory",
              response.status_code == 200 and response.content == PNG_1PX,
              f"{response.status_code}")
        shared_feed = client.get("/memories")
        check("shared feed shows another player's memory",
              shared_feed.status_code == 200
              and "Khoảnh khắc chung" in shared_feed.text
              and "MemoryOwner" in shared_feed.text,
              f"status={shared_feed.status_code}")

        # Người khác không tắt công khai kỷ niệm của người này.
        response = client.post(
            f"/api/memories/{shared_id}/share", data={"csrf": "memory-test-csrf", "shared": "0"}
        )
        check("other account cannot unshare owner's memory", response.status_code == 404, response.text[:120])

        # Tắt công khai -> media riêng tư trở lại.
        login(client, "MemoryOwner")
        response = client.post(
            f"/api/memories/{shared_id}/share", data={"csrf": "memory-test-csrf", "shared": "0"}
        )
        check("owner can unshare own memory",
              response.status_code == 200 and response.json()["is_shared"] is False, response.text[:120])
        login(client, "AnotherPlayer")
        response = client.get(f"/api/memories/{shared_id}/media")
        check("unshared memory is private again", response.status_code == 404, response.text[:120])

        # CSRF vẫn bắt buộc cho thao tác chia sẻ.
        login(client, "MemoryOwner")
        response = client.post(f"/api/memories/{shared_id}/share", data={"shared": "1"})
        check("share requires CSRF", response.status_code == 403, response.text[:120])

        # --- Like & bình luận (chỉ trên kỷ niệm công khai) ---------------------
        # Bật công khai lại để test like/bình luận.
        client.post(f"/api/memories/{shared_id}/share",
                    data={"csrf": "memory-test-csrf", "shared": "1"})

        # Không đăng nhập thì không like/bình luận được.
        client.cookies.clear()
        response = client.post(f"/api/memories/{shared_id}/like", data={"csrf": "memory-test-csrf"})
        check("like requires login", response.status_code == 401, response.text[:120])
        response = client.get(f"/api/memories/{shared_id}/comments")
        check("reading comments requires login", response.status_code == 401, response.text[:120])
        response = client.post(f"/api/memories/{shared_id}/comments",
                               data={"csrf": "memory-test-csrf", "body": "x"})
        check("posting comment requires login", response.status_code == 401, response.text[:120])

        login(client, "AnotherPlayer")
        response = client.post(f"/api/memories/{shared_id}/like",
                               data={"csrf": "memory-test-csrf"})
        check("like toggles on", response.status_code == 200
              and response.json()["liked"] is True
              and response.json()["count"] == 1, response.text[:120])
        response = client.post(f"/api/memories/{shared_id}/like",
                               data={"csrf": "memory-test-csrf"})
        check("like toggles off", response.status_code == 200
              and response.json()["liked"] is False
              and response.json()["count"] == 0, response.text[:120])

        # Bình luận rỗng / quá dài đều bị chặn.
        response = client.post(f"/api/memories/{shared_id}/comments",
                               data={"csrf": "memory-test-csrf", "body": "   "})
        check("empty comment rejected", response.status_code == 400, response.text[:120])
        response = client.post(f"/api/memories/{shared_id}/comments",
                               data={"csrf": "memory-test-csrf", "body": "x" * 501})
        check("oversized comment rejected", response.status_code == 400, response.text[:120])

        response = client.post(f"/api/memories/{shared_id}/comments",
                               data={"csrf": "memory-test-csrf", "body": "Khoảnh khắc đẹp quá!"})
        check("comment created", response.status_code == 201, response.text[:120])
        comment_id = response.json()["comment"]["id"]
        response = client.get(f"/api/memories/{shared_id}/comments")
        check("comment listed with author",
              response.status_code == 200
              and response.json()["comments"][0]["body"] == "Khoảnh khắc đẹp quá!"
              and response.json()["comments"][0]["player"] == "AnotherPlayer",
              response.text[:160])

        # Người khác không xoá được bình luận của người này.
        login(client, "MemoryOwner")
        response = client.post(f"/api/memories/comments/{comment_id}/delete",
                               data={"csrf": "memory-test-csrf"})
        check("other account cannot delete someone's comment", response.status_code == 404,
              response.text[:120])

        # Người viết xoá được bình luận của mình.
        login(client, "AnotherPlayer")
        response = client.post(f"/api/memories/comments/{comment_id}/delete",
                               data={"csrf": "memory-test-csrf"})
        check("author can delete own comment", response.status_code == 200, response.text[:120])
        response = client.get(f"/api/memories/{shared_id}/comments")
        check("deleted comment is gone",
              response.status_code == 200 and not response.json()["comments"],
              response.text[:120])

        # CSRF bắt buộc cho like và bình luận.
        response = client.post(f"/api/memories/{shared_id}/like", data={})
        check("like requires CSRF", response.status_code == 403, response.text[:120])
        response = client.post(f"/api/memories/{shared_id}/comments", data={"body": "x"})
        check("comment requires CSRF", response.status_code == 403, response.text[:120])

        # Kỷ niệm riêng tư không like/bình luận được.
        login(client, "MemoryOwner")
        private_id = web_store.run(lambda con: int(con.execute(
            "INSERT INTO memories (player, storage_name, mime_type, media_kind, caption, "
            "size_bytes, created_at, is_shared) VALUES (?, ?, ?, ?, ?, ?, ?, 0)",
            ("MemoryOwner", "c" * 32 + ".png", "image/png", "image", "rieng tu",
             len(PNG_1PX), web_store.now()),
        ).lastrowid))
        response = client.post(f"/api/memories/{private_id}/like", data={"csrf": "memory-test-csrf"})
        check("cannot like a private memory", response.status_code == 404, response.text[:120])
        response = client.post(f"/api/memories/{private_id}/comments",
                               data={"csrf": "memory-test-csrf", "body": "x"})
        check("cannot comment on a private memory", response.status_code == 404, response.text[:120])

        # Trang album hiển thị nút like + khung bình luận cho kỷ niệm công khai.
        login(client, "AnotherPlayer")
        page = client.get("/memories")
        check("shared card shows like button and comment box",
              page.status_code == 200
              and "data-like-memory" in page.text
              and "data-comment-form" in page.text
              and "data-comment-toggle" in page.text,
              f"status={page.status_code}")

        # Existing file-backed entries remain available until their owner deletes them.
        legacy_name = "b" * 32 + ".png"
        legacy_path = memories_service.media_path(legacy_name)
        legacy_path.parent.mkdir(parents=True, exist_ok=True)
        legacy_path.write_bytes(PNG_1PX)
        legacy_id = web_store.run(lambda con: int(con.execute(
            "INSERT INTO memories "
            "(player, storage_name, mime_type, media_kind, caption, size_bytes, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("LegacyOwner", legacy_name, "image/png", "image", "old", len(PNG_1PX), web_store.now()),
        ).lastrowid))
        login(client, "LegacyOwner")
        legacy_media = client.get(f"/api/memories/{legacy_id}/media")
        check("legacy file-backed media remains readable",
              legacy_media.status_code == 200 and legacy_media.content == PNG_1PX)
        legacy_delete = client.post(
            f"/api/memories/{legacy_id}/delete", data={"csrf": "memory-test-csrf"}
        )
        check("deleting legacy media also removes its old file",
              legacy_delete.status_code == 200 and not legacy_path.exists())

        # Upgrade a real pre-BLOB schema and verify existing metadata survives.
        old_db_path = TMP / "legacy-schema.db"
        old_db = sqlite3.connect(old_db_path)
        try:
            old_db.execute(
                "CREATE TABLE memories (id INTEGER PRIMARY KEY AUTOINCREMENT, player TEXT NOT NULL, "
                "storage_name TEXT NOT NULL UNIQUE, mime_type TEXT NOT NULL, media_kind TEXT NOT NULL, "
                "caption TEXT NOT NULL DEFAULT '', size_bytes INTEGER NOT NULL, created_at INTEGER NOT NULL)"
            )
            old_db.execute(
                "INSERT INTO memories (player, storage_name, mime_type, media_kind, caption, size_bytes, created_at) "
                "VALUES ('LegacyOwner', ?, 'image/png', 'image', 'keep me', ?, 1)",
                (legacy_name, len(PNG_1PX)),
            )
            old_db.execute("PRAGMA user_version = 2")
            old_db.commit()
            web_store._init(old_db)
            migrated = old_db.execute(
                "SELECT caption, media_data IS NULL FROM memories WHERE storage_name = ?",
                (legacy_name,),
            ).fetchone()
            shared_col = old_db.execute(
                "SELECT is_shared FROM memories WHERE storage_name = ?", (legacy_name,)
            ).fetchone()
            version = old_db.execute("PRAGMA user_version").fetchone()[0]
            check("legacy schema adds nullable BLOB column without losing media metadata",
                  migrated == ("keep me", 1) and version == 5, str((migrated, version)))
            check("legacy schema gains is_shared column defaulting to private",
                  shared_col == (0,), str(shared_col))
            legacy_tables = {
                row[0] for row in old_db.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            check("legacy schema gains like and comment tables",
                  {"memory_likes", "memory_comments"} <= legacy_tables,
                  str(sorted(legacy_tables)))
        finally:
            old_db.close()
    finally:
        client.close()

    asyncio.run(exercise_chunked_body_limit())
    print(f"\nAll {CHECKS} memory checks passed.")


try:
    run()
finally:
    web_store.close_all()
    shutil.rmtree(TMP, ignore_errors=True)
