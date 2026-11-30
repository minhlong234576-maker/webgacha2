"""Test roulette payout path với tiền thật (mock console)."""
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent

import asyncio, os, sys, tempfile, shutil, time
os.environ['GACHA_DRY_RUN'] = 'false'
sys.path.insert(0, str(ROOT))

# Dùng DB tạm để KHÔNG đụng vào ví thật.
TMP = tempfile.mkdtemp(prefix='jvroulette_')
shutil.copy(ROOT / 'data' / 'gacha.db', os.path.join(TMP, 'gacha.db'))

# Danh muc mau cho test — KHONG doc `gacha.json` that (admin co the xoa het
# san pham / ca ruong, neu vay test se khong co gi de mo ruong).
sys.path.insert(0, str(ROOT / "tests"))
import fixture_catalog  # noqa: E402

fixture_catalog.use_fixture(Path(TMP))


import app.pika as pika
import app.roulette as roulette
from app import store
store.DB_PATH = Path(TMP) / 'gacha.db'

FAKE = {'trez1724': 100_000.0}
CALLS = []


async def fake_sqlite_query(file_path, query, rows=5):
    low = query.lower()
    for name, bal in FAKE.items():
        if name.lower() in low and 'money' in low:
            return [{'name': name, 'money': bal}]
    return []


async def fake_send_command(cmd):
    CALLS.append(cmd)
    parts = cmd.split()
    if len(parts) >= 4 and parts[0] == 'eco':
        verb, who, amt = parts[1], parts[2], float(parts[3])
        cur = FAKE.get(who, 0.0)
        FAKE[who] = cur + amt if verb == 'give' else max(0.0, cur - amt)


pika.sqlite_query = fake_sqlite_query
pika.send_command = fake_send_command

FAILS = []


def check(name, cond, detail=''):
    print(('  PASS ' if cond else '  FAIL ') + name + (f'   {detail}' if detail else ''))
    if not cond:
        FAILS.append(name)


async def main():
    mgr = roulette.roulette_manager

    print('=== Roulette: cược thắng phải cộng Coin in-game ===')
    FAKE['trez1724'] = 100_000.0
    CALLS.clear()

    # Ép vòng quay đang BETTING và phe thắng = village
    mgr.status = roulette.STATUS_BETTING
    mgr.winning_side = roulette.SIDE_VILLAGE
    mgr.bets = {roulette.SIDE_VILLAGE: [], roulette.SIDE_STEVE: [], roulette.SIDE_PILLAGER: []}

    store.run(lambda c: c.execute(
        "INSERT OR IGNORE INTO wallets (player, balance, is_bot, created_at) VALUES ('trez1724', 0, 0, 0)"))
    store.set_wallet('trez1724', 100_000)

    mgr.place_bet('trez1724', roulette.SIDE_VILLAGE, 1000, is_bot=False)
    # Thêm 1 bot cược để chắc chắn nhánh bot được bỏ qua
    mgr.bets[roulette.SIDE_VILLAGE].append(
        {'player': 'JellyBot', 'side': roulette.SIDE_VILLAGE, 'amount': 5000,
         'is_bot': True, 'timestamp': 0})

    before = FAKE['trez1724']
    mgr._settle_payouts()
    mgr._start_payout()
    if mgr._payout_task:
        await mgr._payout_task
    after = FAKE['trez1724']

    check('người chơi được trả x2 (1000 -> +2000)', abs((after - before) - 2000) < 1,
          f'{before} -> {after}')
    check('bot KHÔNG được trả Coin thật',
          len([c for c in CALLS if 'JellyBot' in c]) == 0, CALLS)
    check('chỉ 1 lệnh give cho người chơi',
          len([c for c in CALLS if 'trez1724' in c]) == 1, CALLS)

    print()
    print('=== Roulette: cược thua không được trả ===')
    FAKE['trez1724'] = 100_000.0
    CALLS.clear()
    mgr.status = roulette.STATUS_BETTING
    mgr.winning_side = roulette.SIDE_STEVE
    mgr.bets = {roulette.SIDE_VILLAGE: [], roulette.SIDE_STEVE: [], roulette.SIDE_PILLAGER: []}
    mgr.place_bet('trez1724', roulette.SIDE_VILLAGE, 1000, is_bot=False)
    before = FAKE['trez1724']
    mgr._settle_payouts()
    mgr._start_payout()
    if mgr._payout_task:
        await mgr._payout_task
    check('không cộng Coin thật khi thua', FAKE['trez1724'] == before, f'{FAKE["trez1724"]}')
    check('không gửi lệnh give', len(CALLS) == 0, CALLS)

    print()
    print('=== Roulette: dữ liệu đếm ngược ===')
    mgr.status = roulette.STATUS_BETTING
    mgr.begin_phase(roulette.STATUS_BETTING, roulette.BETTING_SECONDS)
    st = mgr.get_state(None)

    check('state có phase_end_time (mốc đồng hồ server)',
          'phase_end_time' in st and st['phase_end_time'] > 0, st.get('phase_end_time'))
    check('state có phase_start_time (mốc bắt đầu pha)',
          'phase_start_time' in st and st['phase_start_time'] > 0, st.get('phase_start_time'))
    check('state có server_time (đồng bộ lệch đồng hồ)',
          'server_time' in st and st['server_time'] > 0, st.get('server_time'))
    check('time_left khớp phase_end_time - server_time',
          abs(st['time_left'] - (st['phase_end_time'] - st['server_time'])) < 0.2,
          f"{st['time_left']} vs {st['phase_end_time'] - st['server_time']:.2f}")
    check('total_phase_time = BETTING_SECONDS khi đang BETTING',
          st['total_phase_time'] == roulette.BETTING_SECONDS, st['total_phase_time'])

    mgr.begin_phase(roulette.STATUS_ROLLING, roulette.ROLLING_SECONDS)
    st = mgr.get_state(None)
    check('total_phase_time = ROLLING_SECONDS khi đang ROLLING',
          st['total_phase_time'] == roulette.ROLLING_SECONDS, st['total_phase_time'])

    mgr.begin_phase(roulette.STATUS_SETTLED, roulette.SETTLED_SECONDS)
    st = mgr.get_state(None)
    check('total_phase_time = SETTLED_SECONDS khi đang SETTLED',
          st['total_phase_time'] == roulette.SETTLED_SECONDS, st['total_phase_time'])

    # Pha bị kéo dài (trả thưởng Coin thật qua PikaMC chậm) -> thời lượng
    # thực phải phản ánh đúng, không dùng số liệu cố định.
    mgr.begin_phase(roulette.STATUS_SETTLED, roulette.SETTLED_SECONDS)
    mgr.extend_phase(6.0)
    st = mgr.get_state(None)
    check('total_phase_time phản ánh pha kéo dài',
          abs(st['total_phase_time'] - (roulette.SETTLED_SECONDS + 6.0)) < 0.01,
          st['total_phase_time'])
    check('phase_end_time cũng được kéo dài theo',
          abs((st['phase_end_time'] - st['phase_start_time']) - st['total_phase_time']) < 0.01,
          f"{st['phase_end_time'] - st['phase_start_time']} vs {st['total_phase_time']}")

    print()
    print('=== Roulette: đếm ngược không trôi (monotonic) ===')
    mgr.begin_phase(roulette.STATUS_BETTING, roulette.BETTING_SECONDS)
    st1 = mgr.get_state(None)
    time.sleep(0.6)
    st2 = mgr.get_state(None)
    drift = (st1['time_left'] - st2['time_left']) - 0.6
    check('time_left giảm đúng theo thời gian thực (drift < 0.15s)',
          abs(drift) < 0.15, f'drift={drift:.3f}s')

    check('phase_start_time + total_phase_time = phase_end_time',
          abs((st1['phase_start_time'] + st1['total_phase_time']) - st1['phase_end_time']) < 0.01,
          f"{st1['phase_start_time']} + {st1['total_phase_time']} vs {st1['phase_end_time']}")

    check('time_left không âm khi pha đã qua',
          mgr.time_left() >= 0.0, mgr.time_left())

    print()
    print('=== Roulette: đặt cược bị chặn ngoài pha BETTING ===')
    mgr.begin_phase(roulette.STATUS_ROLLING, roulette.ROLLING_SECONDS)
    try:
        mgr.place_bet('trez1724', roulette.SIDE_VILLAGE, 100, is_bot=False)
        check('đặt cược ngoài pha BETTING bị từ chối', False, 'không ném lỗi')
    except ValueError:
        check('đặt cược ngoài pha BETTING bị từ chối', True)

    print()
    print('=== Roulette: trả thưởng chạy NỀN, không chặn vòng quay ===')
    FAKE['trez1724'] = 100_000.0
    CALLS.clear()
    mgr.status = roulette.STATUS_BETTING
    mgr.winning_side = roulette.SIDE_VILLAGE
    mgr.bets = {roulette.SIDE_VILLAGE: [], roulette.SIDE_STEVE: [], roulette.SIDE_PILLAGER: []}
    mgr.place_bet('trez1724', roulette.SIDE_VILLAGE, 1000, is_bot=False)
    mgr.bets[roulette.SIDE_VILLAGE].append(
        {'player': 'JellyBot', 'side': roulette.SIDE_VILLAGE, 'amount': 5000,
         'is_bot': True, 'timestamp': 0})

    before = FAKE['trez1724']
    mgr._settle_payouts()
    check('_settle_payouts chốt danh sách người thắng (chỉ người thật)',
          mgr._pending_payouts == [('trez1724', 1000)], mgr._pending_payouts)
    check('multiplier được chốt theo vòng',
          mgr._pending_multiplier == roulette.MULTIPLIERS[roulette.SIDE_VILLAGE],
          mgr._pending_multiplier)

    # Pha SETTLED phải giữ nguyên 4s -> trả thưởng chạy nền, không kéo dài.
    mgr.begin_phase(roulette.STATUS_SETTLED, roulette.SETTLED_SECONDS)
    mgr._start_payout()
    check('trả thưởng chạy nền (task tồn tại)', mgr._payout_task is not None)
    check('pha SETTLED KHÔNG bị kéo dài',
          abs(mgr.time_left() - roulette.SETTLED_SECONDS) < 0.2, f'{mgr.time_left():.2f}s')
    if mgr._payout_task:
        await mgr._payout_task
    after = FAKE['trez1724']
    check('người chơi được trả x2 qua luồng nền',
          abs((after - before) - 2000) < 1, f'{before} -> {after}')
    check('bot KHÔNG được trả trong luồng nền',
          len([c for c in CALLS if 'JellyBot' in c]) == 0, CALLS)

    print()
    print('=== Roulette: danh sách pending không dính sang vòng sau ===')
    mgr.status = roulette.STATUS_BETTING
    mgr.winning_side = roulette.SIDE_STEVE
    mgr.bets = {roulette.SIDE_VILLAGE: [], roulette.SIDE_STEVE: [], roulette.SIDE_PILLAGER: []}
    mgr.place_bet('trez1724', roulette.SIDE_VILLAGE, 1000, is_bot=False)
    mgr._settle_payouts()
    check('pending của vòng mới không chứa người thua',
          mgr._pending_payouts == [], mgr._pending_payouts)
    mgr._start_payout()
    check('không còn task trả thưởng cũ', mgr._payout_task is None or mgr._payout_task.done())

    print()
    if FAILS:
        print(f'!!! {len(FAILS)} FAIL: {FAILS}')
    else:
        print('>>> ROULETTE TEST PASS')


asyncio.run(main())
shutil.rmtree(TMP, ignore_errors=True)
sys.exit(1 if FAILS else 0)
