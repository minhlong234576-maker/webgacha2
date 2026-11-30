from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import random
import time
from dataclasses import dataclass
from typing import Any

from fastapi import HTTPException

from . import bank, store
from .errors import MoneyError
from .gacha import is_dry_run

log = logging.getLogger("jellyvale.roulette")

# Cấu trúc 15 ô chuẩn CSGOEmpire:
# 7 ô Village (Làng) - Hệ số x2 (Tương đương Terrorist/T-coin vàng)
# 7 ô Pillager (Kẻ cướp) - Hệ số x2 (Tương đương Counter-Terrorist/CT-coin đen)
# 1 ô Steve (Đặc biệt) - Hệ số x14 (Tương đương Empire Bonus Dice xanh)
#
# Thứ tự 15 slot được xếp so le hoàn hảo:
# [Steve, Pillager, Village, Pillager, Village, Pillager, Village, Pillager, Village, Pillager, Village, Pillager, Village, Pillager, Village]
# Trong đó Steve ở index 0, sau đó xen kẽ Pillager và Village.

SIDE_VILLAGE = "village"
SIDE_PILLAGER = "pillager"
SIDE_STEVE = "steve"

MULTIPLIERS = {
    SIDE_VILLAGE: 2,
    SIDE_PILLAGER: 2,
    SIDE_STEVE: 14,
}

SIDE_META = {
    SIDE_VILLAGE: {
        "id": "village",
        "name": "Ngôi Làng",
        "multiplier": 2,
        "color": "#10b981",
        # `text_color` la mau CHU tren nen bang `--surface-raised`.
        # `color` (Tailwind 500) chi dat 2.3:1 tren nen sang -> chu "2x"
        # khong doc duoc. Gia tri nay toi hon, dat WCAG AA (>= 4.5:1).
        "text_color": "#047857",
        "text_color_dark": "#34d399",
        "bg": "rgba(16, 185, 129, 0.15)",
        "icon": "/static/items/coin_village.svg",
    },
    SIDE_PILLAGER: {
        "id": "pillager",
        "name": "Pillager",
        "multiplier": 2,
        "color": "#ef4444",
        "text_color": "#b91c1c",
        "text_color_dark": "#f87171",
        "bg": "rgba(239, 68, 68, 0.15)",
        "icon": "/static/items/coin_pillager.svg",
    },
    SIDE_STEVE: {
        "id": "steve",
        "name": "Steve Đặc Biệt",
        "multiplier": 14,
        "color": "#06b6d4",
        "text_color": "#0e7490",
        "text_color_dark": "#22d3ee",
        "bg": "rgba(6, 182, 212, 0.2)",
        "icon": "/static/items/coin_steve.svg",
    },
}

# 15 vị trí bánh xe (0-14):
# Index 0: Steve (14x)
# Index 1, 3, 5, 7, 9, 11, 13: Pillager (2x) (7 ô)
# Index 2, 4, 6, 8, 10, 12, 14: Village (2x) (7 ô)
WHEEL_SLOTS = [
    {"slot": 0, "side": SIDE_STEVE, **SIDE_META[SIDE_STEVE]},
    {"slot": 1, "side": SIDE_PILLAGER, **SIDE_META[SIDE_PILLAGER]},
    {"slot": 2, "side": SIDE_VILLAGE, **SIDE_META[SIDE_VILLAGE]},
    {"slot": 3, "side": SIDE_PILLAGER, **SIDE_META[SIDE_PILLAGER]},
    {"slot": 4, "side": SIDE_VILLAGE, **SIDE_META[SIDE_VILLAGE]},
    {"slot": 5, "side": SIDE_PILLAGER, **SIDE_META[SIDE_PILLAGER]},
    {"slot": 6, "side": SIDE_VILLAGE, **SIDE_META[SIDE_VILLAGE]},
    {"slot": 7, "side": SIDE_PILLAGER, **SIDE_META[SIDE_PILLAGER]},
    {"slot": 8, "side": SIDE_VILLAGE, **SIDE_META[SIDE_VILLAGE]},
    {"slot": 9, "side": SIDE_PILLAGER, **SIDE_META[SIDE_PILLAGER]},
    {"slot": 10, "side": SIDE_VILLAGE, **SIDE_META[SIDE_VILLAGE]},
    {"slot": 11, "side": SIDE_PILLAGER, **SIDE_META[SIDE_PILLAGER]},
    {"slot": 12, "side": SIDE_VILLAGE, **SIDE_META[SIDE_VILLAGE]},
    {"slot": 13, "side": SIDE_PILLAGER, **SIDE_META[SIDE_PILLAGER]},
    {"slot": 14, "side": SIDE_VILLAGE, **SIDE_META[SIDE_VILLAGE]},
]

STATUS_BETTING = "BETTING"
STATUS_ROLLING = "ROLLING"
STATUS_SETTLED = "SETTLED"

BETTING_SECONDS = 50.0  # 50s nhận cược + 6s quay + 4s trả thưởng = tròn chu kỳ 60s
ROLLING_SECONDS = 6.0   # 6s hiệu ứng dải roulette xoay trượt
SETTLED_SECONDS = 4.0   # 4s hiển thị kết quả và thưởng

# Thời lượng chuẩn của từng pha (dùng cho vòng lặp và test). Pha có thể bị
# kéo dài thực tế — `total_phase_time` trong `get_state()` luôn trả về
# thời lượng THỰC (mốc kết thúc - mốc bắt đầu) nên client không bị lệch.
PHASE_DURATION = {
    STATUS_BETTING: BETTING_SECONDS,
    STATUS_ROLLING: ROLLING_SECONDS,
    STATUS_SETTLED: SETTLED_SECONDS,
}

class RouletteManager:
    def __init__(self):
        self.round_id = 1
        self.status = STATUS_BETTING
        self.phase_start_time = time.time()
        self.phase_end_time = self.phase_start_time + BETTING_SECONDS

        # Moc thoi gian MONOTONIC cua pha hien tai. Dung `time.monotonic()`
        # de do dem khong bi anh huong khi dong ho may nguoi choi doi (DST,
        # doi gio thu cong) hoac server doi ngay giay he thong.
        self._phase_mono_start = time.monotonic()
        self._phase_mono_end = self._phase_mono_start + BETTING_SECONDS

        # Bets hiện tại: { "village": [...], "steve": [...], "pillager": [...] }
        self.bets: dict[str, list[dict]] = {
            SIDE_VILLAGE: [],
            SIDE_STEVE: [],
            SIDE_PILLAGER: [],
        }

        # Outcome của vòng quay hiện tại
        self.winning_slot = 0
        self.winning_side = SIDE_STEVE
        self.server_seed = hashlib.sha256(f"seed_{time.time()}".encode()).hexdigest()
        self.hash_commit = hashlib.sha256(self.server_seed.encode()).hexdigest()
        
        # Lịch sử 100 vòng gần nhất
        self.history: list[dict] = []

        # Tra thuong Coin that cua vong vua ket toan, chay NE BEN (task nen)
        # de khong lam pha SETTLED va dong ho cua client bi treo.
        # `[(ten_nguoi_choi, so_tien_cuoc)]` + multiplier cua vong do.
        self._pending_payouts: list[tuple[str, int]] = []
        self._pending_multiplier: float = 1.0
        self._payout_task: asyncio.Task | None = None
        self._init_mock_history()
        self._task: asyncio.Task | None = None
        self._lock = asyncio.Lock()

    def _init_mock_history(self):
        """Khởi tạo một số kết quả lịch sử ban đầu cho đẹp mắt."""
        for i in range(25):
            slot_idx = random.choices(
                [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14],
                weights=[1, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2],
                k=1
            )[0]
            slot_info = WHEEL_SLOTS[slot_idx]
            self.history.append({
                "round_id": i + 1,
                "slot": slot_idx,
                "side": slot_info["side"],
                "color": slot_info["color"],
                "text_color": slot_info["text_color"],
                "text_color_dark": slot_info["text_color_dark"],
                "icon": slot_info["icon"],
                "multiplier": slot_info["multiplier"],
            })
        self.round_id = 26

    def start_loop(self):
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run_loop())

    def begin_phase(self, status: str, duration: float) -> None:
        """Bat dau pha moi: dat moc thoi gian epoch (cho client) va monotonic.

        `phase_start_time` / `phase_end_time` la epoch giay theo dong ho server
        — client dung chung mot moc de dong bo dong ho cua may nguoi choi.
        `_phase_mono_start` / `_phase_mono_end` la moc monotonic phuc vu viec
        dem ben trong server (khong bao gio bi "nhay" khi he thong doi gio).

        Luon set CA HAI moc cung luc — `time_left()` doc monotonic, client doc
        epoch. Neu chi set mot moc, hai ben se lech nhau.
        """
        now = time.time()
        self.status = status
        self.phase_start_time = now
        self.phase_end_time = now + duration
        mono = time.monotonic()
        self._phase_mono_start = mono
        self._phase_mono_end = mono + duration

    def time_left(self) -> float:
        """So giay con lai cua pha hien tai (>= 0), do bang dong ho monotonic."""
        return max(0.0, self._phase_mono_end - time.monotonic())

    def extend_phase(self, seconds: float) -> None:
        """Keo dai moc het cua pha hien tai (phai > 0).

        Dung khi pha hien tai con viec chua xong chay lau hon du kien — vi du
        tra thuong Coin that qua PikaMC co the mat 10-20s. Keo dai ca moc epoch
        (`phase_end_time`) va moc monotonic (`_phase_mono_end`) cung mot luong
        de dong ho cua client va dem noi bo luon khop nhau.
        """
        if seconds <= 0:
            return
        self.phase_end_time += seconds
        self._phase_mono_end += seconds

    def _start_payout(self) -> None:
        """Tra thuong Coin that cho nguoi choi thang, chay NE BEN trong.

        `bank.give()` goi PikaMC console — moi lenh can vai giay, ca loai co
        the mat 10-20s. Neu tra thuong chay TRONG pha SETTLED (keo du pha da
        "het"), dong ho cua client dinh o "0.0s" suot 10-20s va vong moi bat
        dau muon — nguoi choi thay web bị treo.

        Giai phap: tra thuong chay SONG SONG voi vong quay (task nen), pha
        SETTLED giu nguyen 4s nên dong ho luon chay deu. Danh sach nguoi thang
        va so tien được CHOT LAI luc ket toan nen khong bao gio cong nham
        sang vong sau.
        """
        pending = self._pending_payouts
        if not pending:
            return
        self._pending_payouts = []
        task = asyncio.create_task(self._pay_pending(pending, self._pending_multiplier))
        # Giu reference de task khong bi GC — khong giu thì asyncio có thể
        # hủy task chưa xong khi không còn ai tham chiếu.
        self._payout_task = task

    async def _pay_pending(self, pending: list[tuple[str, int]], multiplier: float) -> None:
        """Cộng Coin in-game cho danh sách nguoi choi thang (ngoài khoá).

        `multiplier` truyen vao co dinh theo vong — doc tu `self` se bi sai
        neu vong sau da ket toan va ghi de gia tri.

        Mỗi lỗi được nuốt và ghi log: không thể hoàn tác vòng quay đã quay,
        người chơi có thể báo admin.
        """
        for player, amount in pending:
            payout = int(amount * multiplier)
            if payout <= 0:
                continue
            try:
                await bank.give(player, payout)
            except (MoneyError, HTTPException) as exc:
                log.warning("Roulette payout lỗi cho %s: %s", player, exc)

    async def _run_loop(self):
        log.info("Khởi động vòng lặp Roulette CSGOEmpire...")
        while True:
            try:
                # 1. PHA CƯỢC (BETTING)
                async with self._lock:
                    self.begin_phase(STATUS_BETTING, BETTING_SECONDS)
                    self.bets = {SIDE_VILLAGE: [], SIDE_STEVE: [], SIDE_PILLAGER: []}
                    self.server_seed = hashlib.sha256(f"seed_{self.round_id}_{time.time()}".encode()).hexdigest()
                    self.hash_commit = hashlib.sha256(self.server_seed.encode()).hexdigest()
                    # Quyết định trước slot thắng bằng xác suất chuẩn
                    self.winning_slot = random.randint(0, 14)
                    self.winning_side = WHEEL_SLOTS[self.winning_slot]["side"]

                # Trong lúc đếm ngược, Bot ngẫu nhiên đặt cược
                await self._bot_betting_phase()

                # 2. PHA QUAY (ROLLING)
                async with self._lock:
                    self.begin_phase(STATUS_ROLLING, ROLLING_SECONDS)

                await asyncio.sleep(ROLLING_SECONDS)

                # 3. PHA KẾT TOÁN (SETTLED)
                #
                # Pha SETTLED giu nguyen 4s nên dong ho cua client chay deu.
                # Tra thuong Coin that (goi PikaMC, co the 10-20s) chay NE
                # BEN trong task nen -> khong block vong quay, khong lam dong
                # ho dinh o "0.0s".
                async with self._lock:
                    self.begin_phase(STATUS_SETTLED, SETTLED_SECONDS)
                    self._settle_payouts()
                    # Lưu vào lịch sử
                    win_info = WHEEL_SLOTS[self.winning_slot]
                    self.history.append({
                        "round_id": self.round_id,
                        "slot": self.winning_slot,
                        "side": self.winning_side,
                        "color": win_info["color"],
                        "text_color": win_info["text_color"],
                        "text_color_dark": win_info["text_color_dark"],
                        "icon": win_info["icon"],
                        "multiplier": win_info["multiplier"],
                    })
                    if len(self.history) > 100:
                        self.history.pop(0)
                    self.round_id += 1

                # Tra thuong Coin that cho nguoi choi thang — chay NE BEN (task
                # nen) de khong treo vong quay va khong lam dong ho client
                # dinh o "0.0s".
                self._start_payout()

                # Cho het pha SETTLED (dung 4s nhu thiet ke).
                remaining = self.time_left()
                if remaining > 0:
                    await asyncio.sleep(remaining)

            except asyncio.CancelledError:
                break
            except Exception as e:
                log.exception(f"Lỗi trong roulette loop: {e}")
                await asyncio.sleep(2)

    async def _bot_betting_phase(self):
        """Mô phỏng các bot JellyVale vào đặt cược sôi động trong 15s."""
        total_steps = 15
        bot_pool = list(store.BOT_NAMES)

        # Lich bot dat cuoc theo moc thoi gian cua PHA (monotonic), khong phai
        # "sleep step_duration x 15 lan". Neu viec trong server bi treo (vi du
        # ham `_start_payout` goi PikaMC lau), 15 lan sleep se cong don
        # thanh mot khoang lon hon 50s -> pha BETTING bi keo dai, dong ho cua
        # client lech. Moc cuoi cung la `self._phase_mono_end` nen luon dung
        # 50s du co bi treo hay khong.
        step_duration = BETTING_SECONDS / total_steps
        for step in range(total_steps):
            target = self._phase_mono_start + step_duration * (step + 1)
            delay = target - time.monotonic()
            if delay > 0:
                await asyncio.sleep(delay)
            if self.status != STATUS_BETTING:
                break
            if time.monotonic() >= self._phase_mono_end:
                break

            # 60% cơ hội có 1-2 bot cược ở mỗi nhịp
            if random.random() < 0.65:
                bot_name = random.choice(bot_pool)
                # Đảm bảo bot có tiền
                store.ensure_wallet(bot_name, seed=500_000, is_bot=True)

                # Chọn phe (Village 46%, Pillager 46%, Steve 8%)
                target_side = random.choices(
                    [SIDE_VILLAGE, SIDE_PILLAGER, SIDE_STEVE],
                    weights=[46, 46, 8],
                    k=1
                )[0]

                # Số tiền cược ngẫu nhiên phù hợp
                bet_amounts = [1000, 2000, 5000, 10000, 20000, 50000]
                bet_amount = random.choice(bet_amounts)

                async with self._lock:
                    try:
                        self.place_bet(bot_name, target_side, bet_amount, is_bot=True)
                    except Exception:
                        pass

    def place_bet(self, player: str, side: str, amount: int, is_bot: bool = False) -> dict:
        if self.status != STATUS_BETTING:
            raise ValueError("Đã hết thời gian đặt cược, hãy chờ vòng tiếp theo!")
        if side not in (SIDE_VILLAGE, SIDE_PILLAGER, SIDE_STEVE):
            raise ValueError("Cửa cược không hợp lệ.")
        if amount < 100:
            raise ValueError("Mức cược tối thiểu là 100 Coin.")
        if amount > 10_000_000:
            raise ValueError("Mức cược tối đa là 10.000.000 Coin.")

        # Trừ tiền
        balance = store.get_balance(player)
        if balance < amount:
            raise ValueError(f"Không đủ Coin. Bạn chỉ còn {balance:,} Coin.")
        
        store.debit(player, amount, "roulette_bet", f"Cược Roulette {side}")

        bet_entry = {
            "player": player,
            "side": side,
            "amount": amount,
            "is_bot": is_bot,
            "timestamp": time.time(),
        }
        self.bets[side].append(bet_entry)
        return {
            "player": player,
            "side": side,
            "amount": amount,
            "balance": store.get_balance(player),
        }

    def _settle_payouts(self):
        """Trả thưởng cho những người cược trúng cửa thắng.

        Chỉ ghi sổ ví web. Việc cộng Coin in-game thật do `app.bank` đảm nhiệm
        (xem `_start_payout`) vì hàm này chạy đồng bộ trong vòng quay.

        Đồng thời CHOT LAI danh sách người thắng + số tiền vào
        `_pending_payouts` để task nền cộng Coin thật cho đúng vòng này
        (không đụng vào `self.bets` của vong sau — vong sau đã reset bets).
        """
        winning_bets = self.bets.get(self.winning_side, [])
        multiplier = MULTIPLIERS[self.winning_side]

        for b in winning_bets:
            payout = b["amount"] * multiplier
            store.credit(b["player"], payout, "roulette_win", f"Thắng Roulette x{multiplier}")

        # Chốt danh sách người chơi THẬT (bot không có ví in-game).
        self._pending_multiplier = multiplier
        self._pending_payouts = [
            (b["player"], b["amount"])
            for b in winning_bets
            if not b.get("is_bot") and b["amount"] > 0
        ]

    def get_state(self, current_player: str | None = None) -> dict[str, Any]:
        """Trả về toàn bộ trạng thái hiện tại phục vụ client polling hoặc render."""
        now = time.time()
        time_left = self.time_left()

        # Tính tổng cược từng bên
        totals = {}
        for s in (SIDE_VILLAGE, SIDE_STEVE, SIDE_PILLAGER):
            side_bets = self.bets.get(s, [])
            totals[s] = {
                "count": len(side_bets),
                "total_amount": sum(b["amount"] for b in side_bets),
                "bets": side_bets[-20:],  # 20 cược mới nhất của mỗi bên
            }

        my_bets = []
        if current_player:
            for s in (SIDE_VILLAGE, SIDE_STEVE, SIDE_PILLAGER):
                for b in self.bets.get(s, []):
                    if b["player"].lower() == current_player.lower():
                        my_bets.append(b)

        return {
            "round_id": self.round_id,
            "status": self.status,
            "time_left": round(time_left, 1),
            # Moc thoi gian ket thuc pha (epoch giay, dong ho server) + gioi
            # server tai thoi diem goi. Client dung cap de dem nguoi tao, khong
            # phai phai doi may chay co dem khong dung nhip voi server.
            "phase_start_time": self.phase_start_time,
            "phase_end_time": self.phase_end_time,
            "server_time": now,
            # Thoi luong THUC cua pha = moc ket thuc - moc bat dau. Dung
            # `PHASE_DURATION` co dinh se sai khi pha bi keo dai (vi du luc
            # tra thuong Coin that qua PikaMC lau hon du kien) -> thanh tien do
            # o client se hien sai.
            "total_phase_time": max(0.0, self.phase_end_time - self.phase_start_time),
            "hash_commit": self.hash_commit,
            "winning_slot": self.winning_slot if self.status in (STATUS_ROLLING, STATUS_SETTLED) else None,
            "winning_side": self.winning_side if self.status in (STATUS_ROLLING, STATUS_SETTLED) else None,
            "wheel_slots": WHEEL_SLOTS,
            "totals": totals,
            "my_bets": my_bets,
            "recent_history": self.history[-15:],
        }

# Global singleton
roulette_manager = RouletteManager()
