from __future__ import annotations

import os
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Iterable

from .config import ROOT

# Cho phep tro sang DB tam (server test / test song song) qua env
# `GACHA_DB_PATH`. Mac dinh van la `data/gacha.db` cua du an.
DB_PATH = Path(os.getenv("GACHA_DB_PATH") or (ROOT / "data" / "gacha.db"))
_lock = threading.RLock()
_initialized_paths: set[str] = set()
_all_connections: list[sqlite3.Connection] = []
_conn_gen = 0

# Kết nối theo từng thread. sqlite3 không cho dùng chung connection giữa
# các thread, nên mỗi thread giữ connection riêng và dùng lại — thay vì mở
# connection mới cho mọi truy vấn.
_local = threading.local()

BOT_NAMES = (
    "JellyBot",
    "ValeBot",
    "SlimeAI",
    "HoneyBot",
    "NightOwl",
    "ForgeBot",
    "GolemAI",
    "BeeKeeper",
)

# Số dòng drop giữ lại cho dải "live drop". Bảng này chỉ để hiển thị nên
# giữ ít là đủ — và cắt bằng id chứ không phải created_at (id tăng đơn điệu
# nên việc cắt luôn đúng, không phụ thuộc đồng hồ).
DROPS_KEEP = 200


def _connect() -> sqlite3.Connection:
    """Connection thread-local với autocommit (`isolation_level=None`) + `BEGIN IMMEDIATE`.

    - Mở connection ở chế độ autocommit để mọi giao dịch ghi chủ động dùng
      `BEGIN IMMEDIATE` (tránh upgrade deadlock `DEFERRED` -> write).
    - Schema/migration + `ANALYZE` chỉ chạy 1 lần cho mỗi `DB_PATH` thay vì lặp
      lại trên từng thread.
    """
    db_key = str(DB_PATH)
    con = getattr(_local, "con", None)
    if (
        con is not None
        and getattr(_local, "path", None) == db_key
        and getattr(_local, "gen", -1) == _conn_gen
    ):
        return con

    with _lock:
        con = getattr(_local, "con", None)
        if (
            con is not None
            and getattr(_local, "path", None) == db_key
            and getattr(_local, "gen", -1) == _conn_gen
        ):
            return con
        if con is not None:
            try:
                con.close()
            except sqlite3.Error:
                pass
            if con in _all_connections:
                _all_connections.remove(con)

        DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(
            DB_PATH,
            timeout=30,
            check_same_thread=False,
            isolation_level=None,
        )
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA journal_mode=WAL")
        # NORMAL nhanh hơn FULL: WAL chỉ mất dữ liệu khi máy mất điện, không
        # mất khi app crash — đủ an toàn cho ví tiền trong game.
        con.execute("PRAGMA synchronous=NORMAL")
        con.execute("PRAGMA foreign_keys=ON")
        con.execute("PRAGMA busy_timeout=30000")
        con.execute("PRAGMA cache_size=-16000")  # 16 MB page cache
        con.execute("PRAGMA temp_store=MEMORY")

        if db_key not in _initialized_paths:
            _init(con)
            _initialized_paths.add(db_key)

        _all_connections.append(con)
        _local.con = con
        _local.path = db_key
        _local.gen = _conn_gen
        return con


def _init(con: sqlite3.Connection) -> None:
    con.executescript(
        """
        CREATE TABLE IF NOT EXISTS pulls (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            player TEXT NOT NULL,
            cost INTEGER NOT NULL,
            prize_id TEXT NOT NULL,
            prize_name TEXT NOT NULL,
            rarity TEXT NOT NULL,
            prize_coin INTEGER NOT NULL,
            created_at INTEGER NOT NULL,
            case_id TEXT NOT NULL DEFAULT '',
            dry_run INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS wallets (
            player TEXT PRIMARY KEY,
            balance INTEGER NOT NULL DEFAULT 0,
            is_bot INTEGER NOT NULL DEFAULT 0,
            created_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS inventory (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            player TEXT NOT NULL,
            item_id TEXT NOT NULL,
            name TEXT NOT NULL,
            rarity TEXT NOT NULL,
            value INTEGER NOT NULL,
            image TEXT NOT NULL,
            color TEXT NOT NULL,
            source TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'held',
            case_id TEXT NOT NULL DEFAULT '',
            created_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS drops (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            player TEXT NOT NULL,
            is_bot INTEGER NOT NULL DEFAULT 0,
            item_id TEXT NOT NULL,
            name TEXT NOT NULL,
            rarity TEXT NOT NULL,
            value INTEGER NOT NULL,
            image TEXT NOT NULL,
            color TEXT NOT NULL,
            case_id TEXT NOT NULL DEFAULT '',
            created_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS battles (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            host TEXT NOT NULL,
            case_id TEXT NOT NULL,
            rounds INTEGER NOT NULL DEFAULT 1,
            slots INTEGER NOT NULL,
            mode TEXT NOT NULL DEFAULT 'STANDARD',
            status TEXT NOT NULL,
            winner TEXT,
            created_at INTEGER NOT NULL,
            started_at INTEGER,
            finished_at INTEGER,
            entry_price INTEGER NOT NULL DEFAULT 0,
            lines TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS battle_players (
            battle_id INTEGER NOT NULL,
            player TEXT NOT NULL,
            is_bot INTEGER NOT NULL DEFAULT 0,
            slot INTEGER NOT NULL,
            total INTEGER NOT NULL DEFAULT 0,
            paid INTEGER NOT NULL,
            PRIMARY KEY (battle_id, player)
        );
        CREATE TABLE IF NOT EXISTS battle_drops (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            battle_id INTEGER NOT NULL,
            player TEXT NOT NULL,
            round INTEGER NOT NULL,
            item_id TEXT NOT NULL,
            name TEXT NOT NULL,
            rarity TEXT NOT NULL,
            value INTEGER NOT NULL,
            image TEXT NOT NULL,
            color TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS upgrades (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            player TEXT NOT NULL,
            stake_name TEXT NOT NULL,
            stake_value INTEGER NOT NULL,
            target_name TEXT NOT NULL,
            target_value INTEGER NOT NULL,
            chance REAL NOT NULL,
            roll REAL NOT NULL,
            won INTEGER NOT NULL,
            created_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS bonus (
            player TEXT PRIMARY KEY,
            last_claim INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS tx (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            player TEXT NOT NULL,
            kind TEXT NOT NULL,
            amount INTEGER NOT NULL,
            note TEXT NOT NULL DEFAULT '',
            created_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS memories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            player TEXT NOT NULL,
            storage_name TEXT NOT NULL UNIQUE,
            mime_type TEXT NOT NULL,
            media_kind TEXT NOT NULL,
            caption TEXT NOT NULL DEFAULT '',
            size_bytes INTEGER NOT NULL,
            created_at INTEGER NOT NULL,
            is_shared INTEGER NOT NULL DEFAULT 0,
            media_data BLOB
        );
        CREATE INDEX IF NOT EXISTS idx_memories_player_date
            ON memories(player, created_at DESC, id DESC);
        CREATE TABLE IF NOT EXISTS memory_likes (
            memory_id INTEGER NOT NULL,
            player TEXT NOT NULL,
            created_at INTEGER NOT NULL,
            PRIMARY KEY (memory_id, player)
        );
        CREATE INDEX IF NOT EXISTS idx_memory_likes_memory ON memory_likes(memory_id);
        CREATE TABLE IF NOT EXISTS memory_comments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            memory_id INTEGER NOT NULL,
            player TEXT NOT NULL,
            body TEXT NOT NULL,
            created_at INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_memory_comments_memory ON memory_comments(memory_id, id);
        CREATE INDEX IF NOT EXISTS idx_pulls_rarity_paid ON pulls(rarity, prize_coin);
        CREATE INDEX IF NOT EXISTS idx_pulls_player_cost ON pulls(player, cost);
        CREATE INDEX IF NOT EXISTS idx_inv_player_val ON inventory(player, status, value DESC, id DESC);
        CREATE INDEX IF NOT EXISTS idx_inv_status ON inventory(status);
        CREATE INDEX IF NOT EXISTS idx_battles_status ON battles(status, id DESC);
        CREATE INDEX IF NOT EXISTS idx_battle_players_battle ON battle_players(battle_id, slot);
        CREATE INDEX IF NOT EXISTS idx_battle_drops_battle ON battle_drops(battle_id, round, id);
        CREATE INDEX IF NOT EXISTS idx_tx_player ON tx(player, id DESC);
        DROP INDEX IF EXISTS idx_pulls_recent;
        DROP INDEX IF EXISTS idx_drops_recent;
        DROP INDEX IF EXISTS idx_pulls_player;
        DROP INDEX IF EXISTS idx_pulls_player_count;
        DROP INDEX IF EXISTS idx_pulls_rarity;
        DROP INDEX IF EXISTS idx_inv_player;
        DROP INDEX IF EXISTS idx_drops_created;
        DROP INDEX IF EXISTS idx_tx_created;
        DROP INDEX IF EXISTS idx_upgrades_player;
        """
    )
    user_ver = con.execute("PRAGMA user_version").fetchone()[0]
    if user_ver < 2:
        cols = {row[1] for row in con.execute("PRAGMA table_info(pulls)")}
        if "case_id" not in cols:
            con.execute("ALTER TABLE pulls ADD COLUMN case_id TEXT NOT NULL DEFAULT ''")
        if "dry_run" not in cols:
            con.execute("ALTER TABLE pulls ADD COLUMN dry_run INTEGER NOT NULL DEFAULT 0")
        # Battle multi-rương (chuẩn web gốc): mỗi trận là 1 playlist các line
        # [{case_id, count}], giá ghế = tổng giá mọi vòng, thứ tự vòng giữ nguyên.
        bcols = {row[1] for row in con.execute("PRAGMA table_info(battles)")}
        if "entry_price" not in bcols:
            con.execute("ALTER TABLE battles ADD COLUMN entry_price INTEGER NOT NULL DEFAULT 0")
        if "lines" not in bcols:
            con.execute("ALTER TABLE battles ADD COLUMN lines TEXT NOT NULL DEFAULT ''")
        dcols = {row[1] for row in con.execute("PRAGMA table_info(battle_drops)")}
        if "case_id" not in dcols:
            con.execute("ALTER TABLE battle_drops ADD COLUMN case_id TEXT NOT NULL DEFAULT ''")

        # Bảng `contracts` đã bị gỡ khỏi tính năng Hợp đồng — xóa đi cho sạch.
        con.execute("DROP TABLE IF EXISTS contracts")
        con.execute("PRAGMA user_version = 2")

    if user_ver < 3:
        memory_cols = {row[1] for row in con.execute("PRAGMA table_info(memories)")}
        if "media_data" not in memory_cols:
            con.execute("ALTER TABLE memories ADD COLUMN media_data BLOB")
        con.execute("PRAGMA user_version = 3")

    if user_ver < 4:
        memory_cols = {row[1] for row in con.execute("PRAGMA table_info(memories)")}
        if "is_shared" not in memory_cols:
            con.execute("ALTER TABLE memories ADD COLUMN is_shared INTEGER NOT NULL DEFAULT 0")
        con.execute(
            "CREATE INDEX IF NOT EXISTS idx_memories_shared_date "
            "ON memories(is_shared, created_at DESC, id DESC)"
        )
        con.execute("PRAGMA user_version = 4")

    if user_ver < 5:
        con.executescript(
            """
            CREATE TABLE IF NOT EXISTS memory_likes (
                memory_id INTEGER NOT NULL,
                player TEXT NOT NULL,
                created_at INTEGER NOT NULL,
                PRIMARY KEY (memory_id, player)
            );
            CREATE INDEX IF NOT EXISTS idx_memory_likes_memory ON memory_likes(memory_id);
            CREATE TABLE IF NOT EXISTS memory_comments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                memory_id INTEGER NOT NULL,
                player TEXT NOT NULL,
                body TEXT NOT NULL,
                created_at INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_memory_comments_memory ON memory_comments(memory_id, id);
            """
        )
        con.execute("PRAGMA user_version = 5")

    has_stat1 = con.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='sqlite_stat1'"
    ).fetchone()
    if not has_stat1:
        con.execute("ANALYZE")


def init() -> None:
    with _lock:
        _initialized_paths.discard(str(DB_PATH))
        con = _connect()
        if str(DB_PATH) not in _initialized_paths:
            _init(con)
            _initialized_paths.add(str(DB_PATH))


def run(fn):
    with _lock:
        con = _connect()
        con.execute("BEGIN IMMEDIATE")
        try:
            result = fn(con)
            con.execute("COMMIT")
            return result
        except Exception:
            if con.in_transaction:
                con.execute("ROLLBACK")
            raise


def run_read(fn):
    """Chạy truy vấn chỉ đọc không giữ `_lock` ghi (tận dụng WAL đọc song song)."""
    con = _connect()
    return fn(con)


def close_all() -> None:
    """Chạy `PRAGMA optimize`, checkpoint WAL và đóng toàn bộ kết nối khi tắt app."""
    global _conn_gen
    with _lock:
        conns = list(_all_connections)
        _all_connections.clear()
        _initialized_paths.clear()
        _conn_gen += 1
        for idx, con in enumerate(conns):
            try:
                con.execute("PRAGMA optimize")
                if idx == len(conns) - 1:
                    con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except sqlite3.Error:
                pass
            try:
                con.close()
            except sqlite3.Error:
                pass


def now() -> int:
    return int(time.time())


def row_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    return dict(row) if row is not None else None


def rows(items: Iterable[sqlite3.Row]) -> list[dict[str, Any]]:
    return [dict(item) for item in items]


def create_memory(
    player: str,
    storage_name: str,
    mime_type: str,
    media_kind: str,
    caption: str,
    size_bytes: int,
    media_source: Any,
    *,
    max_count: int,
    max_total_bytes: int,
) -> dict[str, Any] | None:
    """Atomically enforce quota and stream the media into a SQLite BLOB."""
    size_bytes = int(size_bytes)

    def inner(con: sqlite3.Connection) -> dict[str, Any] | None:
        usage = con.execute(
            "SELECT COUNT(*) AS item_count, COALESCE(SUM(size_bytes), 0) AS total_bytes "
            "FROM memories WHERE player = ?", (player,)
        ).fetchone()
        if (int(usage["item_count"]) >= max_count
                or int(usage["total_bytes"]) + size_bytes > max_total_bytes):
            return None
        cur = con.execute(
            "INSERT INTO memories "
            "(player, storage_name, mime_type, media_kind, caption, size_bytes, created_at, media_data) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, zeroblob(?))",
            (player, storage_name, mime_type, media_kind, caption, size_bytes, now(), size_bytes),
        )
        memory_id = int(cur.lastrowid)
        media_source.seek(0)
        written = 0
        with con.blobopen("memories", "media_data", memory_id, readonly=False) as blob:
            while True:
                chunk = media_source.read(64 * 1024)
                if not chunk:
                    break
                written += len(chunk)
                if written > size_bytes:
                    raise ValueError("memory upload exceeded validated size")
                blob.write(chunk)
        if written != size_bytes:
            raise ValueError("memory upload did not match validated size")
        return row_dict(con.execute(
            "SELECT id, player, storage_name, mime_type, media_kind, caption, size_bytes, "
            "created_at, media_data IS NOT NULL AS has_media_blob "
            "FROM memories WHERE id = ?", (memory_id,)
        ).fetchone())

    return run(inner)


_MEMORY_METADATA_COLUMNS = (
    "id, player, storage_name, mime_type, media_kind, caption, size_bytes, created_at, "
    "is_shared, media_data IS NOT NULL AS has_media_blob"
)


def list_memories(player: str, limit: int = 250) -> list[dict[str, Any]]:
    limit = max(1, min(250, int(limit)))
    return run_read(lambda con: rows(con.execute(
        f"SELECT {_MEMORY_METADATA_COLUMNS} FROM memories WHERE player = ? "
        "ORDER BY created_at DESC, id DESC LIMIT ?", (player, limit)
    )))


def list_shared_memories(limit: int = 60) -> list[dict[str, Any]]:
    """Kỷ niệm đã công khai của mọi người, mới nhất trước."""
    limit = max(1, min(250, int(limit)))
    return run_read(lambda con: rows(con.execute(
        f"SELECT {_MEMORY_METADATA_COLUMNS} FROM memories WHERE is_shared = 1 "
        "ORDER BY created_at DESC, id DESC LIMIT ?", (limit,)
    )))


def get_shared_memory(memory_id: int) -> dict[str, Any] | None:
    """Kỷ niệm công khai theo id — dùng để xem media của người khác."""
    return run_read(lambda con: row_dict(con.execute(
        f"SELECT {_MEMORY_METADATA_COLUMNS} FROM memories WHERE id = ? AND is_shared = 1",
        (int(memory_id),)
    ).fetchone()))


def set_memory_shared(player: str, memory_id: int, is_shared: bool) -> dict[str, Any] | None:
    """Bật/tắt công khai cho một kỷ niệm của chính người chơi đó."""
    def inner(con: sqlite3.Connection) -> dict[str, Any] | None:
        row = row_dict(con.execute(
            f"SELECT {_MEMORY_METADATA_COLUMNS} FROM memories WHERE id = ? AND player = ?",
            (int(memory_id), player)
        ).fetchone())
        if row is None:
            return None
        con.execute(
            "UPDATE memories SET is_shared = ? WHERE id = ? AND player = ?",
            (1 if is_shared else 0, int(memory_id), player),
        )
        row["is_shared"] = 1 if is_shared else 0
        return row

    return run(inner)


# --- Like & bình luận cho kỷ niệm công khai -----------------------------------

def memory_like_counts(memory_ids: list[int]) -> dict[int, int]:
    """Đếm like cho nhiều kỷ niệm trong 1 truy vấn (tránh N+1)."""
    if not memory_ids:
        return {}
    placeholders = ",".join("?" * len(memory_ids))
    return run_read(lambda con: {
        int(row["memory_id"]): int(row["n"])
        for row in con.execute(
            f"SELECT memory_id, COUNT(*) AS n FROM memory_likes "
            f"WHERE memory_id IN ({placeholders}) GROUP BY memory_id",
            [int(pk) for pk in memory_ids],
        )
    })


def toggle_memory_like(player: str, memory_id: int) -> bool | None:
    """Bật/tắt like. Trả True nếu đang thích, False nếu đã bỏ, None nếu kỷ niệm không tồn tại."""
    def inner(con: sqlite3.Connection) -> bool | None:
        exists = con.execute(
            "SELECT 1 FROM memories WHERE id = ? AND is_shared = 1", (int(memory_id),)
        ).fetchone()
        if exists is None:
            return None
        liked = con.execute(
            "SELECT 1 FROM memory_likes WHERE memory_id = ? AND player = ?",
            (int(memory_id), player),
        ).fetchone()
        if liked:
            con.execute(
                "DELETE FROM memory_likes WHERE memory_id = ? AND player = ?",
                (int(memory_id), player),
            )
            return False
        con.execute(
            "INSERT INTO memory_likes (memory_id, player, created_at) VALUES (?, ?, ?)",
            (int(memory_id), player, now()),
        )
        return True

    return run(inner)


def has_liked_memory(player: str, memory_id: int) -> bool:
    return run_read(lambda con: con.execute(
        "SELECT 1 FROM memory_likes WHERE memory_id = ? AND player = ?",
        (int(memory_id), player),
    ).fetchone() is not None)


def liked_memory_ids(player: str, memory_ids: list[int]) -> set[int]:
    """Tập id kỷ niệm mà người này đã like (1 truy vấn cho nhiều id)."""
    if not memory_ids:
        return set()
    placeholders = ",".join("?" * len(memory_ids))
    return {
        int(row["memory_id"])
        for row in run_read(lambda con: rows(con.execute(
            f"SELECT memory_id FROM memory_likes WHERE player = ? "
            f"AND memory_id IN ({placeholders})",
            [player] + [int(pk) for pk in memory_ids],
        )))
    }


def add_memory_comment(player: str, memory_id: int, body: str) -> dict[str, Any] | None:
    """Thêm bình luận cho một kỷ niệm. Trả None nếu kỷ niệm không tồn tại."""
    def inner(con: sqlite3.Connection) -> dict[str, Any] | None:
        exists = con.execute(
            "SELECT 1 FROM memories WHERE id = ? AND is_shared = 1", (int(memory_id),)
        ).fetchone()
        if exists is None:
            return None
        cur = con.execute(
            "INSERT INTO memory_comments (memory_id, player, body, created_at) VALUES (?, ?, ?, ?)",
            (int(memory_id), player, body, now()),
        )
        return row_dict(con.execute(
            "SELECT id, memory_id, player, body, created_at FROM memory_comments WHERE id = ?",
            (int(cur.lastrowid),),
        ).fetchone())

    return run(inner)


def list_memory_comments(memory_id: int, limit: int = 50) -> list[dict[str, Any]]:
    limit = max(1, min(200, int(limit)))
    return run_read(lambda con: rows(con.execute(
        "SELECT id, memory_id, player, body, created_at FROM memory_comments "
        "WHERE memory_id = ? ORDER BY id ASC LIMIT ?", (int(memory_id), limit)
    )))


def memory_comments_by_memory(memory_ids: list[int]) -> dict[int, list[dict[str, Any]]]:
    """Bình luận của nhiều kỷ niệm trong 1 truy vấn (tránh N+1)."""
    if not memory_ids:
        return {}
    placeholders = ",".join("?" * len(memory_ids))
    grouped: dict[int, list[dict[str, Any]]] = {int(pk): [] for pk in memory_ids}
    for row in run_read(lambda con: rows(con.execute(
        f"SELECT id, memory_id, player, body, created_at FROM memory_comments "
        f"WHERE memory_id IN ({placeholders}) ORDER BY id ASC",
        [int(pk) for pk in memory_ids],
    ))):
        grouped.setdefault(int(row["memory_id"]), []).append(row)
    return grouped


def delete_memory_comment(player: str, comment_id: int) -> bool:
    """Xoá bình luận của chính người viết."""
    def inner(con: sqlite3.Connection) -> bool:
        cur = con.execute(
            "DELETE FROM memory_comments WHERE id = ? AND player = ?",
            (int(comment_id), player),
        )
        return cur.rowcount > 0

    return run(inner)


def get_memory(player: str, memory_id: int) -> dict[str, Any] | None:
    return run_read(lambda con: row_dict(con.execute(
        f"SELECT {_MEMORY_METADATA_COLUMNS} FROM memories WHERE id = ? AND player = ?",
        (int(memory_id), player)
    ).fetchone()))


def open_memory_blob(memory_id: int) -> tuple[sqlite3.Connection, sqlite3.Blob]:
    """Open a stable read snapshot for streaming one media BLOB."""
    con = sqlite3.connect(
        str(DB_PATH), timeout=30, check_same_thread=False, isolation_level=None
    )
    try:
        con.execute("PRAGMA query_only=ON")
        con.execute("BEGIN")
        exists = con.execute(
            "SELECT 1 FROM memories WHERE id = ? AND media_data IS NOT NULL", (int(memory_id),)
        ).fetchone()
        if exists is None:
            raise LookupError("memory blob not found")
        blob = con.blobopen("memories", "media_data", int(memory_id), readonly=True)
        return con, blob
    except Exception:
        if con.in_transaction:
            con.rollback()
        con.close()
        raise


def delete_memory(player: str, memory_id: int) -> dict[str, Any] | None:
    def inner(con: sqlite3.Connection) -> dict[str, Any] | None:
        row = con.execute(
            f"SELECT {_MEMORY_METADATA_COLUMNS} FROM memories WHERE id = ? AND player = ?",
            (int(memory_id), player)
        ).fetchone()
        if row is None:
            return None
        con.execute("DELETE FROM memories WHERE id = ? AND player = ?", (int(memory_id), player))
        return dict(row)

    return run(inner)


def ensure_wallet(player: str, seed: int = 0, is_bot: bool = False) -> int:
    def inner(con: sqlite3.Connection) -> int:
        row = con.execute("SELECT balance FROM wallets WHERE player = ?", (player,)).fetchone()
        if row:
            return int(row["balance"])
        con.execute(
            "INSERT INTO wallets (player, balance, is_bot, created_at) VALUES (?, ?, ?, ?)",
            (player, max(0, int(seed)), 1 if is_bot else 0, now()),
        )
        if seed:
            con.execute(
                "INSERT INTO tx (player, kind, amount, note, created_at) VALUES (?, ?, ?, ?, ?)",
                (player, "seed", int(seed), "nạp ví web", now()),
            )
        return max(0, int(seed))

    return run(inner)


def set_wallet(player: str, balance: int) -> int:
    """Đặt số dư ví (không ghi lịch sử giao dịch).

    Dùng ở chế độ tiền thật: Coin in-game là nguồn sự thật, ví web chỉ là bản sao
    nên cần đặt thẳng theo số dư server thay vì cộng dồn.
    """

    def inner(con: sqlite3.Connection) -> int:
        amount = max(0, int(balance))
        row = con.execute("SELECT balance FROM wallets WHERE player = ?", (player,)).fetchone()
        if row:
            con.execute("UPDATE wallets SET balance = ? WHERE player = ?", (amount, player))
        else:
            con.execute(
                "INSERT INTO wallets (player, balance, is_bot, created_at) VALUES (?, ?, 0, ?)",
                (player, amount, now()),
            )
        return amount

    return run(inner)


def get_balance(player: str) -> int:
    def inner(con: sqlite3.Connection) -> int:
        row = con.execute("SELECT balance FROM wallets WHERE player = ?", (player,)).fetchone()
        return int(row["balance"]) if row else 0

    return run_read(inner)


def credit(player: str, amount: int, kind: str, note: str = "") -> int:
    amount = int(amount)
    if amount <= 0:
        return get_balance(player)

    def inner(con: sqlite3.Connection) -> int:
        # `cursor.rowcount` là số dòng của LỆNH NÀY. `con.total_changes` là
        # tổng luỹ kế của cả connection — dùng nó sẽ cho kết quả sai khi
        # connection được dùng lại (xem `store._connect`).
        cur = con.execute(
            "UPDATE wallets SET balance = balance + ? WHERE player = ?",
            (amount, player),
        )
        if cur.rowcount == 0:
            con.execute(
                "INSERT INTO wallets (player, balance, is_bot, created_at) VALUES (?, ?, 0, ?)",
                (player, amount, now()),
            )
        con.execute(
            "INSERT INTO tx (player, kind, amount, note, created_at) VALUES (?, ?, ?, ?, ?)",
            (player, kind, amount, note, now()),
        )
        row = con.execute("SELECT balance FROM wallets WHERE player = ?", (player,)).fetchone()
        return int(row["balance"]) if row else 0

    return run(inner)


def debit(player: str, amount: int, kind: str, note: str = "") -> int:
    amount = int(amount)
    if amount <= 0:
        return get_balance(player)

    def inner(con: sqlite3.Connection) -> int:
        # Trừ trong MỘT câu lệnh có điều kiện. Đọc số dư rồi mới trừ là
        # check-then-write: hai request song song có thể cùng thấy đủ tiền và
        # cùng trừ, làm số dư âm.
        cur = con.execute(
            "UPDATE wallets SET balance = balance - ? "
            "WHERE player = ? AND balance >= ?",
            (amount, player, amount),
        )
        if cur.rowcount == 0:
            # Không có dòng ví, hoặc số dư không đủ.
            raise ValueError("Không đủ Coin.")
        con.execute(
            "INSERT INTO tx (player, kind, amount, note, created_at) VALUES (?, ?, ?, ?, ?)",
            (player, kind, -amount, note, now()),
        )
        row = con.execute("SELECT balance FROM wallets WHERE player = ?", (player,)).fetchone()
        return int(row["balance"]) if row else 0

    return run(inner)


def add_inventory(player: str, item, source: str, case_id: str = "") -> int:
    public = item.as_public() if hasattr(item, "as_public") else item

    def inner(con: sqlite3.Connection) -> int:
        cur = con.execute(
            """
            INSERT INTO inventory (
                player, item_id, name, rarity, value, image, color, source, status, case_id, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'held', ?, ?)
            """,
            (
                player,
                public["id"],
                public["name"],
                public["rarity"],
                int(public["coin"]),
                public["image"],
                public["color"],
                source,
                case_id,
                now(),
            ),
        )
        return int(cur.lastrowid)

    return run(inner)


def get_inventory_item(item_pk: int) -> dict[str, Any] | None:
    return run_read(
        lambda con: row_dict(
            con.execute("SELECT * FROM inventory WHERE id = ?", (item_pk,)).fetchone()
        )
    )


def get_inventory_items(item_pks: list[int]) -> dict[int, dict[str, Any]]:
    """Lấy nhiều món đồ trong 1 truy vấn, trả về dict {id: row}.

    Dùng thay cho vòng lặp `get_inventory_item` — mỗi món một query, nên bán
    20 món là 20 lần đọc DB (N+1).
    """
    if not item_pks:
        return {}
    placeholders = ",".join("?" * len(item_pks))
    return run_read(
        lambda con: {
            row["id"]: dict(row)
            for row in con.execute(
                f"SELECT * FROM inventory WHERE id IN ({placeholders})", list(item_pks)
            )
        }
    )


def list_inventory(player: str, status: str = "held") -> list[dict[str, Any]]:
    return run_read(
        lambda con: rows(
            con.execute(
                """
                SELECT * FROM inventory
                WHERE player = ? AND status = ?
                ORDER BY value DESC, id DESC
                """,
                (player, status),
            )
        )
    )


def set_inventory_status(item_pks: list[int], status: str) -> None:
    if not item_pks:
        return

    def inner(con: sqlite3.Connection) -> None:
        con.executemany(
            "UPDATE inventory SET status = ? WHERE id = ?",
            [(status, pk) for pk in item_pks],
        )

    run(inner)


def claim_inventory_status(
    player: str, item_pks: list[int], new_status: str
) -> list[dict[str, Any]]:
    """Chiếm nguyên tử các món đồ đang `held` sang `new_status` trong một transaction.

    Loại bỏ ID trùng lặp để tránh đếm 2 lần; kiểm tra sở hữu và trạng thái
    `held` với CAS (`WHERE id = ? AND player = ? AND status = 'held'`), nếu có
    bất kỳ món nào không hợp lệ thì rollback toàn bộ transaction.
    """
    unique = list(dict.fromkeys(int(pk) for pk in item_pks))
    if not unique:
        return []

    def inner(con: sqlite3.Connection) -> list[dict[str, Any]]:
        placeholders = ",".join("?" * len(unique))
        fetched = {
            row["id"]: dict(row)
            for row in con.execute(
                f"SELECT * FROM inventory WHERE id IN ({placeholders})", unique
            )
        }
        claimed: list[dict[str, Any]] = []
        for pk in unique:
            row = fetched.get(pk)
            if not row or row["player"] != player:
                raise ValueError("Không phải đồ của bạn.")
            if row["status"] != "held":
                raise ValueError(f"{row['name']} không còn trong túi.")
            cur = con.execute(
                "UPDATE inventory SET status = ? WHERE id = ? AND player = ? AND status = 'held'",
                (new_status, pk, player),
            )
            if cur.rowcount != 1:
                raise ValueError(f"{row['name']} không còn trong túi.")
            row["status"] = new_status
            claimed.append(row)
        return claimed

    return run(inner)


def commit_upgrade(
    player: str,
    item_pks: list[int],
    target_public: dict[str, Any],
    won: bool,
) -> tuple[dict[int, dict[str, Any]], int | None]:
    """Commit 1 lần nâng cấp trong MỘT transaction duy nhất.

    Việc gộp "chiếm món cược" + "thêm món đích" vào cùng một transaction là
    bắt buộc: nếu tách ra 2 lệnh riêng thì khi app crash giữa chừng, người
    chơi mất món cược mà không nhận được món đích.

    Trả về `(claimed, reward_id)`:
    - `claimed`: dict {id: row} của các món cược đã chiếm (status='upgraded').
    - `reward_id`: id món đích mới tạo, hoặc `None` nếu thua.

    Nếu bất kỳ món nào không còn `held` (đã bán, đã rút, hoặc bị request
    song song chiếm trước) thì HỦY TOÀN BỘ — không món nào bị đụng tới.

    Vì sao cần CAS:
    - `do_upgrade` cũ đọc trạng thái `held` rồi mới `UPDATE` ở một lệnh
      KHÁC → 2 request song song cùng dùng 1 món đều thấy `held` và đều
      "thắng", tức là 1 món biến thành 2 món đích (clone item).
    - Với 2 món lên 1 món, chỉ cần 1 trong 2 món đã bị dùng thì cả lượt
      phải hủy, nếu không người chơi mất 1 món mà không đổi được gì.

    Dùng `UPDATE ... WHERE id = ? AND status = 'held'` và kiểm tra
    `rowcount` — đây là CAS ở tầng SQL nên an toàn kể cả khi chạy nhiều
    process/worker (không chỉ dựa vào `_lock` trong process).
    """
    if not item_pks:
        return {}, None

    claimed: dict[int, dict[str, Any]] = {}
    reward_id: int | None = None

    def inner(con: sqlite3.Connection) -> None:
        nonlocal reward_id
        # 1) Chiếm từng món cược (CAS).
        for pk in item_pks:
            row = row_dict(
                con.execute("SELECT * FROM inventory WHERE id = ?", (pk,)).fetchone()
            )
            if not row or row["player"] != player or row["status"] != "held":
                raise _UpgradeClaimFailed(
                    f"{row['name'] if row else 'Món này'} không còn trong túi."
                )
            cur = con.execute(
                "UPDATE inventory SET status = 'upgraded' WHERE id = ? AND status = 'held'",
                (pk,),
            )
            if cur.rowcount != 1:
                # Request khác vừa chiếm món này trước (race).
                raise _UpgradeClaimFailed("Món này vừa được dùng, hãy thử lại.")
            claimed[pk] = dict(row)

        # 2) Thêm món đích (nếu thắng) + ghi lịch sử drop — cùng transaction.
        if won:
            cur = con.execute(
                """
                INSERT INTO inventory (
                    player, item_id, name, rarity, value, image, color, source, status, case_id, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'held', ?, ?)
                """,
                (
                    player,
                    target_public["id"],
                    target_public["name"],
                    target_public["rarity"],
                    int(target_public["coin"]),
                    target_public["image"],
                    target_public["color"],
                    "upgrade",
                    "",
                    now(),
                ),
            )
            reward_id = int(cur.lastrowid)
            con.execute(
                """
                INSERT INTO drops (
                    player, is_bot, item_id, name, rarity, value, image, color, case_id, created_at
                ) VALUES (?, 0, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    player,
                    target_public["id"],
                    target_public["name"],
                    target_public["rarity"],
                    int(target_public["coin"]),
                    target_public["image"],
                    target_public["color"],
                    "upgrade",
                    now(),
                ),
            )

    run(inner)
    return claimed, reward_id


class _UpgradeClaimFailed(Exception):
    """Nội bộ: chiếm món đồ thất bại -> rollback toàn bộ transaction."""


def record_drop(player: str, item, case_id: str, is_bot: bool = False) -> None:
    public = item.as_public() if hasattr(item, "as_public") else item

    def inner(con: sqlite3.Connection) -> None:
        con.execute(
            """
            INSERT INTO drops (
                player, is_bot, item_id, name, rarity, value, image, color, case_id, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                player,
                1 if is_bot else 0,
                public["id"],
                public["name"],
                public["rarity"],
                int(public["coin"]),
                public["image"],
                public["color"],
                case_id,
                now(),
            ),
        )
        # Cắt thẳng theo mốc id thứ DROPS_KEEP bằng index PK thay vì COUNT(*) + NOT IN.
        con.execute(
            "DELETE FROM drops WHERE id < COALESCE((SELECT id FROM drops ORDER BY id DESC LIMIT 1 OFFSET ?), 0)",
            (DROPS_KEEP - 1,),
        )

    run(inner)


def recent_drops(limit: int = 30) -> list[dict[str, Any]]:
    return run_read(
        lambda con: rows(
            con.execute(
                "SELECT * FROM drops ORDER BY id DESC LIMIT ?",
                (limit,),
            )
        )
    )


def record_pull(player: str, cost: int, prize, case_id: str = "", dry: bool = False) -> None:
    public = prize.as_public() if hasattr(prize, "as_public") else prize

    def inner(con: sqlite3.Connection) -> None:
        con.execute(
            """
            INSERT INTO pulls (
                player, cost, prize_id, prize_name, rarity, prize_coin,
                created_at, case_id, dry_run
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                player,
                cost,
                public["id"],
                public["name"],
                public["rarity"],
                int(public["coin"]),
                now(),
                case_id,
                1 if dry else 0,
            ),
        )

    run(inner)


def record_upgrade(player: str, stake: dict, target: dict, chance: float, roll: float, won: bool) -> None:
    run(
        lambda con: con.execute(
            """
            INSERT INTO upgrades (
                player, stake_name, stake_value, target_name, target_value,
                chance, roll, won, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                player,
                stake["name"],
                int(stake["coin"]),
                target["name"],
                int(target["coin"]),
                chance,
                roll,
                1 if won else 0,
                now(),
            ),
        )
    )


def last_bonus(player: str) -> int:
    def inner(con: sqlite3.Connection) -> int:
        row = con.execute("SELECT last_claim FROM bonus WHERE player = ?", (player,)).fetchone()
        return int(row["last_claim"]) if row else 0

    return run_read(inner)


def set_bonus(player: str) -> None:
    stamp = now()

    def inner(con: sqlite3.Connection) -> None:
        con.execute(
            "INSERT INTO bonus (player, last_claim) VALUES (?, ?) ON CONFLICT(player) DO UPDATE SET last_claim = ?",
            (player, stamp, stamp),
        )

    run(inner)


def create_battle(host: str, case_id: str, rounds: int, slots: int, mode: str, paid: int, host_is_bot: bool, lines: str = "", entry_price: int = 0) -> int:
    """Tạo phòng battle. Chuẩn web gốc: lưu thêm playlist `lines` (JSON) + `entry_price`.

    - Trận cũ (1 rương): lines rỗng -> tự suy ra [{case_id, count: rounds}].
    - Trận mới (multi-rương): truyền lines JSON + entry_price (giá 1 ghế).
    """
    import json as _json

    if not lines:
        try:
            lines = _json.dumps([{"case_id": case_id, "count": int(rounds)}], ensure_ascii=False)
        except Exception:
            lines = ""
    if not entry_price:
        entry_price = int(paid)
    def inner(con: sqlite3.Connection) -> int:
        cur = con.execute(
            """
            INSERT INTO battles (host, case_id, rounds, slots, mode, status, created_at, entry_price, lines)
            VALUES (?, ?, ?, ?, ?, 'WAITING', ?, ?, ?)
            """,
            (host, case_id, rounds, slots, mode, now(), int(entry_price), lines),
        )
        battle_id = int(cur.lastrowid)
        con.execute(
            """
            INSERT INTO battle_players (battle_id, player, is_bot, slot, total, paid)
            VALUES (?, ?, ?, 0, 0, ?)
            """,
            (battle_id, host, 1 if host_is_bot else 0, paid),
        )
        return battle_id

    return run(inner)


def get_battle(battle_id: int) -> dict[str, Any] | None:
    def inner(con: sqlite3.Connection) -> dict[str, Any] | None:
        battle = row_dict(con.execute("SELECT * FROM battles WHERE id = ?", (battle_id,)).fetchone())
        if not battle:
            return None
        battle["players"] = rows(
            con.execute(
                "SELECT * FROM battle_players WHERE battle_id = ? ORDER BY slot",
                (battle_id,),
            )
        )
        battle["drops"] = rows(
            con.execute(
                "SELECT * FROM battle_drops WHERE battle_id = ? ORDER BY round, id",
                (battle_id,),
            )
        )
        return battle

    return run_read(inner)


def list_battles() -> dict[str, list[dict[str, Any]]]:
    def inner(con: sqlite3.Connection) -> dict[str, list[dict[str, Any]]]:
        open_rows = rows(
            con.execute(
                """
                SELECT b.*, COUNT(p.player) AS seated
                FROM battles b
                JOIN battle_players p ON p.battle_id = b.id
                WHERE b.status IN ('WAITING', 'RUNNING')
                GROUP BY b.id
                ORDER BY b.id DESC
                LIMIT 40
                """
            )
        )
        finished = rows(
            con.execute(
                """
                SELECT b.*, COUNT(p.player) AS seated
                FROM battles b
                JOIN battle_players p ON p.battle_id = b.id
                WHERE b.status = 'FINISHED'
                GROUP BY b.id
                ORDER BY b.id DESC
                LIMIT 12
                """
            )
        )
        ids = [row["id"] for row in open_rows + finished]
        players_by: dict[int, list] = {}
        if ids:
            placeholders = ",".join("?" * len(ids))
            for player in con.execute(
                f"SELECT * FROM battle_players WHERE battle_id IN ({placeholders}) ORDER BY battle_id, slot",
                ids,
            ):
                players_by.setdefault(player["battle_id"], []).append(dict(player))
        for row in open_rows + finished:
            row["players"] = players_by.get(row["id"], [])
        return {"open": open_rows, "finished": finished}

    return run_read(inner)


def join_battle(battle_id: int, player: str, is_bot: bool, paid: int) -> dict[str, Any]:
    def inner(con: sqlite3.Connection) -> dict[str, Any]:
        battle = row_dict(con.execute("SELECT * FROM battles WHERE id = ?", (battle_id,)).fetchone())
        if not battle:
            raise ValueError("Không có trận này.")
        if battle["status"] != "WAITING":
            raise ValueError("Trận đã bắt đầu.")
        existing = con.execute(
            "SELECT player FROM battle_players WHERE battle_id = ? AND player = ?",
            (battle_id, player),
        ).fetchone()
        if existing:
            raise ValueError("Bạn đã ngồi trận này.")
        seated = con.execute(
            "SELECT COUNT(*) AS n FROM battle_players WHERE battle_id = ?",
            (battle_id,),
        ).fetchone()["n"]
        if seated >= battle["slots"]:
            raise ValueError("Hết chỗ.")
        con.execute(
            """
            INSERT INTO battle_players (battle_id, player, is_bot, slot, total, paid)
            VALUES (?, ?, ?, ?, 0, ?)
            """,
            (battle_id, player, 1 if is_bot else 0, seated, paid),
        )
        battle["seated"] = seated + 1
        return battle

    return run(inner)


def set_battle_status(battle_id: int, status: str, **extra) -> None:
    fields = ["status = ?"]
    values: list[Any] = [status]
    if "winner" in extra:
        fields.append("winner = ?")
        values.append(extra["winner"])
    if "started_at" in extra:
        fields.append("started_at = ?")
        values.append(extra["started_at"])
    if "finished_at" in extra:
        fields.append("finished_at = ?")
        values.append(extra["finished_at"])
    values.append(battle_id)

    def inner(con: sqlite3.Connection) -> None:
        con.execute(f"UPDATE battles SET {', '.join(fields)} WHERE id = ?", values)

    run(inner)


# --- Fix kẹt RUNNING + race khi Start (vấn đề 1) ---------------------------
# Trước đây: check WAITING rồi mới set RUNNING bằng 2 query riêng nên 2
# request Start cùng lúc đều lọt qua (roll + thưởng 2 lần). Nếu crash giữa
# RUNNING -> FINISHED thì phòng kẹt RUNNING vĩnh viễn.
STALE_RUNNING_SECONDS = 90


def try_claim_battle_start(battle_id: int) -> dict[str, Any]:
    """Giành quyền quay 1 cách nguyên tử (compare-and-swap).

    Trả về {"claimed": bool, "battle": dict|None, "reason": str}.
    - WAITING -> chuyển sang RUNNING trong CÙNG 1 transaction rồi trả battle.
    - RUNNING còn mới -> claimed=False (trận đang quay, không roll lại).
    - RUNNING quá hạn STALE_RUNNING_SECONDS -> coi như crash, reset về
      WAITING rồi giành quyền luôn để trận không kẹt vĩnh viễn.
    - FINISHED/CANCELLED -> claimed=False.
    """

    def inner(con: sqlite3.Connection) -> dict[str, Any]:
        battle = row_dict(con.execute("SELECT * FROM battles WHERE id = ?", (battle_id,)).fetchone())
        if not battle:
            return {"claimed": False, "battle": None, "reason": "missing"}
        status = battle["status"]
        if status == "WAITING":
            cur = con.execute(
                "UPDATE battles SET status = 'RUNNING', started_at = ? WHERE id = ? AND status = 'WAITING'",
                (now(), battle_id),
            )
            # rowcount == 1 mới là người thắng race. _lock đã serialize thread
            # trong cùng process, còn điều kiện WHERE giữ an toàn khi chạy
            # nhiều worker/process.
            if cur.rowcount != 1:
                return {"claimed": False, "battle": None, "reason": "race-lost"}
            full = row_dict(con.execute("SELECT * FROM battles WHERE id = ?", (battle_id,)).fetchone())
            assert full is not None
            full["players"] = rows(
                con.execute("SELECT * FROM battle_players WHERE battle_id = ? ORDER BY slot", (battle_id,))
            )
            full["drops"] = rows(
                con.execute("SELECT * FROM battle_drops WHERE battle_id = ? ORDER BY round, id", (battle_id,))
            )
            return {"claimed": True, "battle": full, "reason": ""}
        if status == "RUNNING":
            started = int(battle.get("started_at") or 0)
            if started and (now() - started) < STALE_RUNNING_SECONDS:
                return {"claimed": False, "battle": None, "reason": "running"}
            # Crash giữa chừng: chưa có kết quả FINISHED nên reset an toàn.
            con.execute("UPDATE battles SET status = 'WAITING', started_at = NULL WHERE id = ?", (battle_id,))
            con.execute(
                "UPDATE battles SET status = 'RUNNING', started_at = ? WHERE id = ? AND status = 'WAITING'",
                (now(), battle_id),
            )
            full = row_dict(con.execute("SELECT * FROM battles WHERE id = ?", (battle_id,)).fetchone())
            assert full is not None
            full["players"] = rows(
                con.execute("SELECT * FROM battle_players WHERE battle_id = ? ORDER BY slot", (battle_id,))
            )
            full["drops"] = rows(
                con.execute("SELECT * FROM battle_drops WHERE battle_id = ? ORDER BY round, id", (battle_id,))
            )
            return {"claimed": True, "battle": full, "reason": "recovered"}
        return {"claimed": False, "battle": None, "reason": "finished"}

    return run(inner)


def reset_battle_to_waiting(battle_id: int) -> None:
    """Trả phòng về WAITING khi roll/settle lỗi giữa chừng (chống kẹt)."""

    def inner(con: sqlite3.Connection) -> None:
        con.execute("UPDATE battles SET status = 'WAITING', started_at = NULL WHERE id = ? AND status = 'RUNNING'", (battle_id,))

    run(inner)


def stale_running_battles(limit: int = 20) -> list[dict[str, Any]]:
    """Phòng kẹt ở RUNNING quá hạn (crash giữa lúc quay) để vòng nền dọn."""

    def inner(con: sqlite3.Connection) -> list[dict[str, Any]]:
        cutoff = now() - STALE_RUNNING_SECONDS
        return rows(
            con.execute(
                "SELECT * FROM battles WHERE status = 'RUNNING' AND COALESCE(started_at, 0) < ? ORDER BY id ASC LIMIT ?",
                (cutoff, limit),
            )
        )

    return run_read(inner)


def leave_battle_player(battle_id: int, player: str) -> dict[str, Any]:
    """Rời phòng khi còn WAITING. Trả về tiền ghế đã trả để caller hoàn.

    - Host out -> chuyển host cho người còn lại (slot nhỏ nhất).
    - Người cuối cùng out -> xóa phòng cho gọn lobby.
    """

    def inner(con: sqlite3.Connection) -> dict[str, Any]:
        battle = row_dict(con.execute("SELECT * FROM battles WHERE id = ?", (battle_id,)).fetchone())
        if not battle:
            raise ValueError("Không có trận này.")
        if battle["status"] != "WAITING":
            raise ValueError("Trận đã bắt đầu, không thể rời.")
        row = con.execute(
            "SELECT * FROM battle_players WHERE battle_id = ? AND player = ?",
            (battle_id, player),
        ).fetchone()
        if not row:
            raise ValueError("Bạn không ở trong phòng này.")
        paid = int(row["paid"])
        con.execute("DELETE FROM battle_players WHERE battle_id = ? AND player = ?", (battle_id, player))
        rest = rows(con.execute("SELECT * FROM battle_players WHERE battle_id = ? ORDER BY slot", (battle_id,)))
        if not rest:
            con.execute("DELETE FROM battles WHERE id = ?", (battle_id,))
            return {"paid": paid, "battle_deleted": True, "new_host": None}
        # Dồn slot cho gọn + chuyển host nếu cần.
        for idx, member in enumerate(rest):
            con.execute(
                "UPDATE battle_players SET slot = ? WHERE battle_id = ? AND player = ?",
                (idx, battle_id, member["player"]),
            )
        new_host = battle["host"]
        if battle["host"] == player:
            new_host = rest[0]["player"]
            con.execute("UPDATE battles SET host = ? WHERE id = ?", (new_host, battle_id))
        return {"paid": paid, "battle_deleted": False, "new_host": new_host}

    return run(inner)


def cancel_battle_room(battle_id: int, host: str) -> list[dict[str, Any]]:
    """Host hủy phòng WAITING. Trả về danh sách người cần hoàn tiền."""

    def inner(con: sqlite3.Connection) -> list[dict[str, Any]]:
        battle = row_dict(con.execute("SELECT * FROM battles WHERE id = ?", (battle_id,)).fetchone())
        if not battle:
            raise ValueError("Không có trận này.")
        if battle["status"] != "WAITING":
            raise ValueError("Trận đã bắt đầu, không thể hủy.")
        if battle["host"] != host:
            raise ValueError("Chỉ chủ phòng mới được hủy.")
        members = rows(con.execute("SELECT player, paid, is_bot FROM battle_players WHERE battle_id = ?", (battle_id,)))
        con.execute("UPDATE battles SET status = 'CANCELLED', finished_at = ? WHERE id = ?", (now(), battle_id))
        return members

    return run(inner)


def update_battle_config(
    battle_id: int, host: str, case_id: str, rounds: int, slots: int, mode: str, new_paid: int,
    lines: str = "", entry_price: int = 0,
) -> dict[str, Any]:
    """Host đổi rương / vòng / ghế / chế độ khi phòng còn WAITING và chưa full."""
    import json as _json

    if not lines:
        try:
            lines = _json.dumps([{"case_id": case_id, "count": int(rounds)}], ensure_ascii=False)
        except Exception:
            lines = ""
    if not entry_price:
        entry_price = int(new_paid)

    def inner(con: sqlite3.Connection) -> dict[str, Any]:
        battle = row_dict(con.execute("SELECT * FROM battles WHERE id = ?", (battle_id,)).fetchone())
        if not battle:
            raise ValueError("Không có trận này.")
        if battle["status"] != "WAITING":
            raise ValueError("Trận đã bắt đầu, không đổi được cấu hình.")
        if battle["host"] != host:
            raise ValueError("Chỉ chủ phòng mới đổi được cấu hình.")
        seated = con.execute(
            "SELECT COUNT(*) AS n FROM battle_players WHERE battle_id = ?", (battle_id,)
        ).fetchone()["n"]
        if slots < seated:
            raise ValueError(f"Đang có {seated} người, không giảm ghế xuống {slots} được.")
        old_paid_rows = rows(con.execute("SELECT player, paid FROM battle_players WHERE battle_id = ?", (battle_id,)))
        con.execute(
            "UPDATE battles SET case_id = ?, rounds = ?, slots = ?, mode = ?, lines = ?, entry_price = ? WHERE id = ?",
            (case_id, rounds, slots, mode, lines, int(entry_price), battle_id),
        )
        con.execute("UPDATE battle_players SET paid = ? WHERE battle_id = ?", (new_paid, battle_id))
        return {"old": old_paid_rows, "new_paid": new_paid}

    return run(inner)


def save_battle_result(battle_id: int, totals: dict[str, int], drops: list[dict[str, Any]], winner: str) -> None:
    stamp = now()

    def inner(con: sqlite3.Connection) -> None:
        for player, total in totals.items():
            con.execute(
                "UPDATE battle_players SET total = ? WHERE battle_id = ? AND player = ?",
                (total, battle_id, player),
            )
        con.executemany(
            """
            INSERT INTO battle_drops (
                battle_id, player, round, item_id, name, rarity, value, image, color, case_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    battle_id,
                    drop["player"],
                    drop["round"],
                    drop["id"],
                    drop["name"],
                    drop["rarity"],
                    drop["value"],
                    drop["image"],
                    drop["color"],
                    drop.get("case_id") or "",
                )
                for drop in drops
            ],
        )
        con.execute(
            "UPDATE battles SET status = 'FINISHED', winner = ?, started_at = COALESCE(started_at, ?), finished_at = ? WHERE id = ?",
            (winner, stamp, stamp, battle_id),
        )

    run(inner)


def waiting_battles() -> list[dict[str, Any]]:
    def inner(con: sqlite3.Connection) -> list[dict[str, Any]]:
        return rows(
            con.execute(
                """
                SELECT b.*, COUNT(p.player) AS seated
                FROM battles b
                JOIN battle_players p ON p.battle_id = b.id
                WHERE b.status = 'WAITING'
                GROUP BY b.id
                ORDER BY b.id ASC
                """
            )
        )

    return run_read(inner)


def battle_player_names(battle_id: int) -> set[str]:
    def inner(con: sqlite3.Connection) -> set[str]:
        return {
            row["player"]
            for row in con.execute(
                "SELECT player FROM battle_players WHERE battle_id = ?",
                (battle_id,),
            )
        }

    return run_read(inner)


def recent_tx(player: str, limit: int = 20) -> list[dict[str, Any]]:
    return run_read(
        lambda con: rows(
            con.execute(
                "SELECT * FROM tx WHERE player = ? ORDER BY id DESC LIMIT ?",
                (player, limit),
            )
        )
    )


def stats() -> dict[str, Any]:
    def inner(con: sqlite3.Connection) -> dict[str, Any]:
        total = con.execute(
            """
            SELECT COUNT(*) AS n,
                   COALESCE(SUM(cost),0) AS spent,
                   COALESCE(SUM(prize_coin),0) AS paid
            FROM pulls
            """
        ).fetchone()
        by_rarity = rows(
            con.execute(
                """
                SELECT rarity, COUNT(*) AS n, COALESCE(SUM(prize_coin),0) AS paid
                FROM pulls GROUP BY rarity ORDER BY n DESC
                """
            )
        )
        recent = rows(
            con.execute(
                """
                SELECT player, cost, prize_name, rarity, prize_coin, created_at, case_id, dry_run
                FROM pulls ORDER BY id DESC LIMIT 40
                """
            )
        )
        top = rows(
            con.execute(
                """
                SELECT player, COUNT(*) AS n, COALESCE(SUM(cost),0) AS spent
                FROM pulls GROUP BY player ORDER BY n DESC LIMIT 15
                """
            )
        )
        battles_n = con.execute("SELECT COUNT(*) AS n FROM battles WHERE status = 'FINISHED'").fetchone()["n"]
        sells = con.execute("SELECT COUNT(*) AS n FROM inventory WHERE status = 'sold'").fetchone()["n"]
        held = con.execute("SELECT COUNT(*) AS n FROM inventory WHERE status = 'held'").fetchone()["n"]
        upgrades = con.execute(
            "SELECT COUNT(*) AS n, COALESCE(SUM(won),0) AS wins FROM upgrades"
        ).fetchone()
        users_n = con.execute("SELECT COUNT(*) AS n FROM wallets WHERE is_bot = 0").fetchone()["n"]
        return {
            "pulls": total["n"],
            "spent": total["spent"],
            "paid": total["paid"],
            "net": total["spent"] - total["paid"],
            "by_rarity": by_rarity,
            "recent": recent,
            "top": top,
            "battles": battles_n,
            "sells": sells,
            "held": held,
            "upgrades": upgrades["n"],
            "upgrade_wins": upgrades["wins"],
            "users": users_n,
        }

    return run_read(inner)
