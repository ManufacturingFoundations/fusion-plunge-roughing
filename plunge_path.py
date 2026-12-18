# 2Dポケットの投稿経路から、プランジ点と逃げ線を作る。
# 長さの入力は mm。Fusion へ渡すときだけ cm にする。

import csv
import math
import time

import i18n

TOOL_D = 25.0
TOOL_R = TOOL_D / 2.0
PITCH = 0.15 * TOOL_D
EDGE = 0.25 * TOOL_D
PREDRILL_D = 26.0
PREDRILL_R = PREDRILL_D / 2.0
LENGTH = 1.0
ANGLE = math.radians(60.0)
LATERAL = LENGTH * math.cos(ANGLE)
VERTICAL = LENGTH * math.sin(ANGLE)
ALLOW = 0.3
# 直前点への後方退避で残る2円のくびれと、全周サンプルの差。未切削壁の許容ではない。
CUSP_SLACK = 0.02
DEDUP = 0.5 * PITCH
AIR = 0.5
JOIN = 0.001
# ダンプは 0.0001 mm。先端角から出した肩が、切削の底よりわずかに浅く出ることがある。
HOLE_Z_TOL = 0.01
SECTOR = 30
SECTOR_STEP = 2

TRACE_FEED_MM = 2.0
TRACE_RETRACT_MM = 5.0
TRACE_CLEARANCE_MM = 10.0
TRACE_RAPID_LIFT = 10000.0
PLUNGE_FEED = 300.0
RETRACT_FEED = 1000.0
OPERATION_NAME = '2D - Plunge (pocket)'
ADAPTIVE_TRACE_NAME = '3D - Plunge (adaptive)'
ADAPTIVE2D_TRACE_NAME = '2D - Plunge (adaptive)'
PARALLEL_TRACE_NAME = '3D - Plunge (parallel)'
SPIRAL_TRACE_NAME = '3D - Plunge (spiral)'
MORPHED_TRACE_NAME = '3D - Plunge (morphed_spiral)'
RADIAL_TRACE_NAME = '3D - Plunge (radial)'
SLOT_TRACE_NAME = '2D - Plunge (slot)'
TRACE_TRACE_NAME = '3D - Plunge (trace)'
# 放射状は中心で線が重なる。半ピッチで間引くと頂点側が落ちて食い込みが残るので、ほぼ同じ点だけ落とす。
RADIAL_DEDUP = 0.2
# 残り厚さがこれ以下なら、浅いプランジ円でも削り済みにする。ダイアログには出さない。
BITE_HEIGHT_TOL = 1.0
# 食い込みの基準は前進ステップ量にこの倍率を掛けた幅。ダイアログには出さない。仮の既定。
BITE_LIMIT_RATIO = 1.2
BITE_LIMIT_RATIOS = (1.0, 1.2, 1.5)
_BITE_RING = tuple((math.cos(math.radians(step)), math.sin(math.radians(step))) for step in range(0, 360, 2))
# シャンクは全周が当たる。2°刻みなら、くびれの山（約84°）を取りこぼさない。
_SHOULDER_RING = tuple((math.cos(math.radians(step)), math.sin(math.radians(step))) for step in range(0, 360, 2))
POCKET_STRATEGY = 'pocket2d'
CONTOUR_STRATEGY = 'contour2d'
# 全点の食い込みは検証用。通常の変換では計算しない。
DEBUG_ENGAGEMENT = False
_debug_engagement = DEBUG_ENGAGEMENT
_pending_generations = []
_compute_handler = None
_compute_ids = []


class PathSettings:
    # 下穴径を渡さないときは工具径とみなす。
    def __init__(self, tool_d, pitch, length, angle_deg, predrill_d=None, allow=None, air=None,
                 finish_pitch=1.0, finish_yaw=135.0, finish_all=False, finish_mode=False,
                 extend_start=False):
        self.tool_d = float(tool_d)
        self.tool_r = self.tool_d / 2.0
        self.pitch = float(pitch)
        self.edge = 0.25 * self.tool_d
        self.predrill_r = (self.tool_d if predrill_d is None else float(predrill_d)) / 2.0
        self.length = float(length)
        self.angle_deg = float(angle_deg)
        self.angle = math.radians(self.angle_deg)
        self.lateral = self.length * math.cos(self.angle)
        self.vertical = self.length * math.sin(self.angle)
        self.allow = ALLOW if allow is None else float(allow)
        self.dedup = 0.5 * self.pitch
        self.air = AIR if air is None else float(air)
        self.finish_pitch = float(finish_pitch)
        self.finish_yaw = float(finish_yaw)
        self.finish_all = bool(finish_all)
        self.finish_mode = bool(finish_mode)
        # 切り始めを、進行と逆の接線方向へ素材の外まで延ばす。OFF のときは点を足さない。
        self.extend_start = bool(extend_start)
        # (x, y, 半径, 上Z, 肩Z)。選んだプレドリルが無いときは空。
        self.holes = ()
        # プレドリル径が工具以上のとき、各チェーンの最初の逃げが穴に入るか見る。
        self.hole_retract = False


DEFAULT_SETTINGS = PathSettings(TOOL_D, PITCH, LENGTH, 60.0, predrill_d=PREDRILL_D)
_current = DEFAULT_SETTINGS
_progress_path = None


def _cfg():
    return _current


def _user_error(key, **names):
    error = RuntimeError(i18n.t(key, **names))
    error.i18n_key = key
    return error


def _note_reason(name):
    # 判定に使う理由の文字列はそのまま。メモに出すときだけ訳す。
    return {
        '向きが取れない': i18n.t('extend_no_direction'),
        '上限まで延ばしても工具が抜けない': i18n.t('extend_not_clear'),
        'モデルに干渉': i18n.t('extend_model'),
        '治具に干渉': i18n.t('extend_fixture'),
    }.get(name, name)


def _progress(text):
    if not _progress_path:
        return
    with open(_progress_path, 'a', encoding='utf-8') as handle:
        handle.write(text + '\n')
        handle.flush()


def load_moves(path):
    moves = []
    with open(path, encoding='utf-8') as handle:
        rows = csv.DictReader(line for line in handle if not line.startswith('#'))
        for row in rows:
            item = {'type': row['type'], 'movement': row['movement'], 'dir': row['dir']}
            for key in ('x0', 'y0', 'z0', 'x1', 'y1', 'z1', 'cx', 'cy', 'cz', 'radius'):
                item[key] = float(row[key]) if row[key] else None
            moves.append(item)
    return moves


def arc_sweep(move):
    radius = move['radius']
    a0 = math.atan2(move['y0'] - move['cy'], move['x0'] - move['cx'])
    a1 = math.atan2(move['y1'] - move['cy'], move['x1'] - move['cx'])
    sweep = a1 - a0
    if move['dir'] == 'CCW':
        while sweep <= 1.0e-12:
            sweep += math.tau
    else:
        while sweep >= -1.0e-12:
            sweep -= math.tau
    return a0, sweep, abs(sweep) * radius


def move_length(move):
    if move['type'] == 'arc':
        return arc_sweep(move)[2]
    return math.hypot(move['x1'] - move['x0'], move['y1'] - move['y0'])


def point_on(move, distance):
    if move['type'] != 'arc':
        length = move_length(move)
        if length < 1.0e-12:
            return move['x0'], move['y0'], (0.0, 0.0)
        ratio = min(1.0, max(0.0, distance / length))
        x = move['x0'] + (move['x1'] - move['x0']) * ratio
        y = move['y0'] + (move['y1'] - move['y0']) * ratio
        return x, y, ((move['x1'] - move['x0']) / length, (move['y1'] - move['y0']) / length)
    a0, sweep, length = arc_sweep(move)
    angle = a0 if length < 1.0e-12 else a0 + sweep * (min(distance, length) / length)
    x = move['cx'] + move['radius'] * math.cos(angle)
    y = move['cy'] + move['radius'] * math.sin(angle)
    if sweep >= 0.0:
        tangent = (-math.sin(angle), math.cos(angle))
    else:
        tangent = (math.sin(angle), -math.cos(angle))
    return x, y, tangent


def point_at(chain, distance):
    remaining = distance
    for move in chain:
        length = move_length(move)
        if remaining <= length + 1.0e-9:
            x, y, tangent = point_on(move, max(0.0, remaining))
            return x, y, tangent, move['movement']
        remaining -= length
    x, y, tangent = point_on(chain[-1], move_length(chain[-1]))
    return x, y, tangent, chain[-1]['movement']


def final_z_of(moves):
    cutting = [
        move for move in moves
        if move['movement'] in ('cutting', 'finish_cutting')
        and move['type'] in ('linear', 'arc')
        and abs(move['z0'] - move['z1']) <= JOIN
    ]
    if not cutting:
        raise _user_error('no_final_cutting')
    return min(move['z0'] for move in cutting)


def horizontal_at_final(move, final_z):
    # 早送りと、Z が変わる移動だけを外す。種類は問わない。
    if move['type'] == 'rapid' or move['movement'] == 'rapid':
        return False
    if abs(move['z0'] - move['z1']) > JOIN:
        return False
    if abs(move['z0'] - final_z) > JOIN:
        return False
    return True


def build_chains(moves, final_z):
    other = {}
    included_moves = {}
    chains = []
    current = []
    for move in moves:
        if is_lead_move(move) or not horizontal_at_final(move, final_z):
            if current:
                chains.append(current)
                current = []
            continue
        if move['type'] not in ('linear', 'arc'):
            other[move['type']] = other.get(move['type'], 0) + 1
            if current:
                chains.append(current)
                current = []
            continue
        included_moves[move['movement']] = included_moves.get(move['movement'], 0) + 1
        if current:
            previous = current[-1]
            gap = math.sqrt(
                (move['x0'] - previous['x1']) ** 2
                + (move['y0'] - previous['y1']) ** 2
                + (move['z0'] - previous['z1']) ** 2
            )
            if gap > JOIN:
                chains.append(current)
                current = []
        current.append(move)
    if current:
        chains.append(current)
    return chains, included_moves, other


def sample_chains(chains):
    pitches = []
    sampled = []
    for chain_index, chain in enumerate(chains):
        length = sum(move_length(move) for move in chain)
        if length < 1.0e-9:
            x, y, tangent, movement = point_at(chain, 0.0)
            sampled.append((chain_index, x, y, tangent[0], tangent[1], movement))
            continue
        intervals = max(1, int(math.ceil(length / _cfg().pitch - 1.0e-9)))
        actual = length / intervals
        pitches.append(actual)
        for step in range(intervals + 1):
            x, y, tangent, movement = point_at(chain, min(length, actual * step))
            sampled.append((chain_index, x, y, tangent[0], tangent[1], movement))
    return sampled, pitches


def is_lead_move(move):
    return move['movement'] in ('lead_in', 'lead_out')


def move_role(move, final_z, finish_all):
    # リードイン・リードアウトは変換しない。link_transition と cutting は残す。
    if is_lead_move(move):
        return None
    if not horizontal_at_final(move, final_z):
        return None
    if move['type'] not in ('linear', 'arc'):
        return 'other'
    if finish_all or move['movement'] == 'finish_cutting':
        return 'finish'
    return 'rough'


def _endpoint_gap(previous, move):
    return math.sqrt(
        (move['x0'] - previous[0]) ** 2
        + (move['y0'] - previous[1]) ** 2
        + (move['z0'] - previous[2]) ** 2
    )


def build_role_chains(moves, final_z, finish_all=False):
    # 仕上げの移動は粗取りのチェーンから切り離す。リードは鎖を切る。
    other = {}
    included_moves = {}
    excluded_leads = {'lead_in': 0, 'lead_out': 0, 'horizontal_lead_in': 0, 'horizontal_lead_out': 0}
    chains = []
    current = []
    current_role = None
    current_break = False
    lead_end = None

    def close_chain():
        nonlocal current, current_role, current_break
        if current:
            chains.append({'role': current_role, 'moves': current, 'lead_break': current_break})
        current = []
        current_role = None
        current_break = False

    for move in moves:
        if is_lead_move(move):
            excluded_leads[move['movement']] += 1
            horizontal = horizontal_at_final(move, final_z) and move['type'] in ('linear', 'arc')
            if horizontal:
                excluded_leads['horizontal_' + move['movement']] += 1
                lead_end = (move['x1'], move['y1'], move['z1'])
            else:
                lead_end = None
            close_chain()
            continue
        role = move_role(move, final_z, finish_all)
        if role == 'other':
            other[move['type']] = other.get(move['type'], 0) + 1
        if role not in ('rough', 'finish'):
            lead_end = None
            close_chain()
            continue
        included_moves[move['movement']] = included_moves.get(move['movement'], 0) + 1
        if current:
            previous = current[-1]
            gap = _endpoint_gap((previous['x1'], previous['y1'], previous['z1']), move)
            if gap > JOIN or role != current_role:
                close_chain()
            else:
                current.append(move)
                lead_end = None
                continue
        current_break = bool(lead_end is not None and _endpoint_gap(lead_end, move) <= JOIN)
        lead_end = None
        current = [move]
        current_role = role
    close_chain()
    rough = [chain for chain in chains if chain['role'] == 'rough']
    finish = [chain for chain in chains if chain['role'] == 'finish']
    return rough + finish, included_moves, other, excluded_leads


def sample_role_chains(chains):
    pitches = {'rough': [], 'finish': []}
    sampled = []
    for chain_index, chain in enumerate(chains):
        moves = chain['moves']
        role = chain['role']
        pitch = _cfg().finish_pitch if role == 'finish' and _cfg().finish_mode else _cfg().pitch
        length = sum(move_length(move) for move in moves)
        if length < 1.0e-9:
            x, y, tangent, movement = point_at(moves, 0.0)
            sampled.append((chain_index, x, y, tangent[0], tangent[1], movement, role))
            continue
        intervals = max(1, int(math.ceil(length / pitch - 1.0e-9)))
        actual = length / intervals
        pitches[role].append(actual)
        for step in range(intervals + 1):
            x, y, tangent, movement = point_at(moves, min(length, actual * step))
            sampled.append((chain_index, x, y, tangent[0], tangent[1], movement, role))
    return sampled, pitches


def rotate_direction(tx, ty, degrees):
    angle = math.radians(degrees)
    cosine = math.cos(angle)
    sine = math.sin(angle)
    return (tx * cosine - ty * sine, tx * sine + ty * cosine)


class Grid:
    def __init__(self, cell):
        self.cell = cell
        self.bins = {}

    def add(self, item):
        key = (math.floor(item[0] / self.cell), math.floor(item[1] / self.cell))
        self.bins.setdefault(key, []).append(item)

    def near(self, x, y, reach):
        span = int(math.ceil(reach / self.cell))
        ix = math.floor(x / self.cell)
        iy = math.floor(y / self.cell)
        bins = self.bins
        get = bins.get
        empty = ()
        found = []
        for dx in range(-span, span + 1):
            cx = ix + dx
            for dy in range(-span, span + 1):
                bucket = get((cx, iy + dy), empty)
                if bucket:
                    found.extend(bucket)
        return found


def outside_distance(x, y, box):
    x0, x1, y0, y1 = box
    dx = 0.0 if x0 <= x <= x1 else (x0 - x if x < x0 else x - x1)
    dy = 0.0 if y0 <= y <= y1 else (y0 - y if y < y0 else y - y1)
    return math.hypot(dx, dy)


def stock_depth(x, y, box):
    x0, x1, y0, y1 = box
    if x < x0 or x > x1 or y < y0 or y > y1:
        return None
    return min(x - x0, x1 - x, y - y0, y1 - y)


def hole_gap(x, y, z):
    # 穴の円柱の外までの距離。中なら 0。その高さに穴が無ければ None。
    holes = getattr(_cfg(), 'holes', ())
    if not holes or z is None:
        return None
    best = None
    for hx, hy, radius, z_top, z_bottom in holes:
        if z < z_bottom - HOLE_Z_TOL or z > z_top + HOLE_Z_TOL:
            continue
        gap = math.hypot(x - hx, y - hy) - radius
        if gap <= 0.0:
            return 0.0
        if best is None or gap < best:
            best = gap
    return best


def radial_overlap(x, y, box, z=None):
    outside = outside_distance(x, y, box)
    if outside <= 0.0:
        overlap = _cfg().tool_d
    else:
        overlap = max(0.0, _cfg().tool_r - outside)
    if z is None:
        return overlap
    for hx, hy, radius, z_top, z_bottom in getattr(_cfg(), 'holes', ()):
        if z < z_bottom - HOLE_Z_TOL or z > z_top + HOLE_Z_TOL:
            continue
        inside = radius - math.hypot(x - hx, y - hy)
        if inside >= _cfg().tool_r:
            return 0.0
        if inside > 0.0:
            overlap = min(overlap, _cfg().tool_r - inside)
    return overlap


def _remain(item, z):
    # 今の底より浅い分。Z が無い円は全深さまで削ったとみなす。
    if z is None or len(item) < 4:
        return 0.0
    return max(0.0, item[3] - z)


def _disk_clears(item, z, tol=None):
    # z を渡したときだけ高さを見る。残り厚さがしきい値以下なら削り済み。
    if z is None or len(item) < 4:
        return True
    limit = BITE_HEIGHT_TOL if tol is None else tol
    return _remain(item, z) <= limit + 1.0e-9


def _excess_from_gap(gap, depth):
    if depth is None:
        return 0.0
    if gap is not None and gap <= 0.0:
        return 0.0
    if gap is None or gap > depth:
        return depth
    return gap


def gap_to_disks(x, y, grid, z=None, tol=None):
    best = None
    reach = max(40.0, _cfg().tool_d)
    hypot = math.hypot
    for item in grid.near(x, y, reach):
        if not _disk_clears(item, z, tol):
            continue
        gap = hypot(x - item[0], y - item[1]) - item[2]
        if gap <= 0.0:
            return gap
        if best is None or gap < best:
            best = gap
    return best


def material_excess(x, y, grid, box, z=None, tol=None, hole_z=None):
    gap = gap_to_disks(x, y, grid, z, tol)
    opened = hole_gap(x, y, z if hole_z is None else hole_z)
    if opened is not None and (gap is None or opened < gap):
        gap = opened
    return _excess_from_gap(gap, stock_depth(x, y, box))


def bite_at(x, y, grid, box, z=None):
    worst = 0.0
    radius = _cfg().tool_r
    for c, s in _BITE_RING:
        excess = material_excess(x + radius * c, y + radius * s, grid, box, z)
        if excess > worst:
            worst = excess
    return worst


def _clearing_gap(x, y, grid, z, reach):
    # 探索半径の中で一番近い、残り厚さがしきい値以内の円。覆っていればすぐ返す。
    best = None
    cover = None
    limit = BITE_HEIGHT_TOL + 1.0e-9
    hypot = math.hypot
    for item in grid.near(x, y, reach):
        gap = hypot(x - item[0], y - item[1]) - item[2]
        if gap <= 0.0:
            thick = _remain(item, z)
            if cover is None or thick < cover:
                cover = thick
            if thick <= limit:
                return 0.0, cover
            continue
        if _remain(item, z) <= limit and (best is None or gap < best):
            best = gap
    return best, cover


def bite_axes(x, y, tx, ty, grid, box, z=None, hint=None):
    # 残り厚さがしきい値を超える部分の幅。円周は 2°。直前の円で覆える所は格子を見ない。
    length = math.hypot(tx, ty)
    if length < 1.0e-9:
        ux, uy = 0.0, 1.0
    else:
        ux, uy = tx / length, ty / length
    worst = 0.0
    lateral = 0.0
    forward = 0.0
    thick_max = None
    uncovered = False
    cfg = _cfg()
    radius = cfg.tool_r
    near_reach = max(radius * 2.0, cfg.tool_d)
    hint_ok = hint is not None and _disk_clears(hint, z)
    hint0 = hint1 = hint2 = 0.0
    if hint_ok:
        hint0, hint1, hint2 = hint[0], hint[1], hint[2]
    hypot = math.hypot
    height_tol = BITE_HEIGHT_TOL + 1.0e-9
    for c, s in _BITE_RING:
        sx = x + radius * c
        sy = y + radius * s
        if hint_ok and hypot(sx - hint0, sy - hint1) <= hint2:
            excess = 0.0
        else:
            depth = stock_depth(sx, sy, box)
            gap, cover = _clearing_gap(sx, sy, grid, z, near_reach)
            if gap is None and depth is not None and depth > near_reach - radius:
                gap, cover = _clearing_gap(sx, sy, grid, z, depth + radius)
            opened = hole_gap(sx, sy, z)
            if opened is not None and (gap is None or opened < gap):
                gap = opened
                if opened <= 0.0:
                    cover = 0.0
            excess = _excess_from_gap(gap, depth)
            if excess > 1.0e-6:
                if cover is None or cover > height_tol:
                    if cover is None:
                        uncovered = True
                    elif thick_max is None or cover > thick_max:
                        thick_max = cover
        if excess > worst:
            worst = excess
        if abs(c * ux + s * uy) >= 0.70710678118:
            if excess > forward:
                forward = excess
        elif excess > lateral:
            lateral = excess
    nearest, _cover = _clearing_gap(x, y, grid, z, near_reach)
    if uncovered:
        thick_max = None
    return worst, lateral, forward, nearest, thick_max, uncovered


def circle_excess(cx, cy, ux, uy, grid, box, center_only=False, hole_z=None):
    # 逃げ方向の前後 30°。中心だけ見るときは、その方向の中心・半径の半分・外周。
    # hole_z は穴判定用。既削円の高さ判定には同じ Z を z= でも渡す（浅い既削を深い逃げ先と誤認しない）。
    worst = material_excess(cx, cy, grid, box, z=hole_z, hole_z=hole_z)
    base = math.atan2(uy, ux)
    angles = (0,) if center_only else range(-SECTOR, SECTOR + 1, SECTOR_STEP)
    tool_r = _cfg().tool_r
    for fraction in (0.5, 1.0):
        radius = tool_r * fraction
        for step in angles:
            angle = base + math.radians(step)
            excess = material_excess(
                cx + radius * math.cos(angle),
                cy + radius * math.sin(angle),
                grid,
                box,
                z=hole_z,
                hole_z=hole_z,
            )
            if excess > worst:
                worst = excess
    return worst


def sweep_excess(x, y, ux, uy, grid, box, center_only=False, hole_z=None):
    lateral = _cfg().lateral
    steps = max(1, int(math.ceil(lateral / 0.2)))
    worst = 0.0
    for step in range(steps + 1):
        ratio = step / steps
        excess = circle_excess(
            x + lateral * ux * ratio, y + lateral * uy * ratio, ux, uy, grid, box, center_only, hole_z,
        )
        if excess > worst:
            worst = excess
    return worst


def sweep_excess_checked(x, y, ux, uy, grid, box, hole_z=None):
    # 中心線が許容を超えていれば不合格（扇は不要）。
    # 中心が許容内でも、工具外周の扇は必ず見る（穴の中心だけクリアな未切削向きを通さない）。
    allow = _cfg().allow + 1.0e-6
    center = sweep_excess(x, y, ux, uy, grid, box, center_only=True, hole_z=hole_z)
    if center > allow:
        return center
    return sweep_excess(x, y, ux, uy, grid, box, center_only=False, hole_z=hole_z)


def _cleared_gap(px, py, z, grid, extra):
    # この Z まで届いている既削円と、今プランジした円。浅い円は開けたことにしない。
    best = None
    if extra is not None:
        gap = math.hypot(px - extra[0], py - extra[1]) - extra[2]
        if gap <= 0.0:
            return 0.0
        best = gap
    # 外周のすぐ外だけ見れば足りる。遠い円はくびれも壁も判定を変えない。
    reach = max(_cfg().tool_r, _cfg().predrill_r) + 4.0
    for item in grid.near(px, py, reach):
        if not _disk_clears(item, z, HOLE_Z_TOL):
            continue
        gap = math.hypot(px - item[0], py - item[1]) - item[2]
        if gap <= 0.0:
            return 0.0
        if best is None or gap < best:
            best = gap
    opened = hole_gap(px, py, z)
    if opened is not None and (best is None or opened < best):
        if opened <= 0.0:
            return 0.0
        best = opened
    return best


def shoulder_excess(x, y, ux, uy, grid, box, z, own, stop=None):
    # 逃げのあいだ、工具の全周が未切削ストックへ出る量。扇の前後30°は見ない。
    # シャンクは切れないので、外周が未切削に触れた分をそのまま返す。
    lateral = _cfg().lateral
    radius = _cfg().tool_r
    steps = max(1, int(math.ceil(lateral / 0.2)))
    worst = 0.0
    for step in range(steps + 1):
        ratio = step / steps
        cx = x + lateral * ux * ratio
        cy = y + lateral * uy * ratio
        points = [(cx, cy)]
        for cosine, sine in _SHOULDER_RING:
            points.append((cx + radius * cosine, cy + radius * sine))
        for px, py in points:
            gap = _cleared_gap(px, py, z, grid, own)
            excess = _excess_from_gap(gap, stock_depth(px, py, box))
            if excess > worst:
                worst = excess
                if stop is not None and worst > stop:
                    return worst
    return worst


def _pair_cusp(step):
    # 同じ半径の直前円へ、逃げ長さだけ真っ直ぐ戻したときの側方のくびれ。
    # この分は連続パスの残し代で、未切削壁への突っ込みとは別。
    lateral = _cfg().lateral
    radius = _cfg().tool_r
    if step < 1.0e-9 or lateral < 1.0e-9:
        return 0.0
    steps = max(1, int(math.ceil(lateral / 0.2)))
    worst = 0.0
    for step_index in range(steps + 1):
        dist = lateral * (step_index / steps)
        for cosine, sine in _SHOULDER_RING:
            px = dist + radius * cosine
            py = radius * sine
            gap_own = math.hypot(px, py) - radius
            gap_prev = math.hypot(px - step, py) - radius
            gap = gap_own if gap_own < gap_prev else gap_prev
            if gap > worst:
                worst = gap
    return worst


def unit(dx, dy):
    length = math.hypot(dx, dy)
    if length < 1.0e-9:
        return None
    return (dx / length, dy / length)


def same_direction(left, right):
    return abs(left[0] - right[0]) <= 1.0e-6 and abs(left[1] - right[1]) <= 1.0e-6


def _retract_nearby():
    return max(2.0 * _cfg().pitch, _cfg().tool_d)


def retract_direction(x, y, tx, ty, previous, predrill):
    # 置いた直前の点へ。遠すぎる前点は同一チェーンでも既削の連続とみなさない。
    # チェーンの最初は下穴中心、それも無ければ接線の逆。
    nearby = _retract_nearby()
    if previous is not None:
        distance = math.hypot(previous[0] - x, previous[1] - y)
        if distance <= nearby + 1.0e-6:
            direction = unit(previous[0] - x, previous[1] - y)
            if direction is not None:
                return direction
    nearest = None
    nearest_distance = None
    for hx, hy in predrill:
        direction = unit(hx - x, hy - y)
        if direction is None:
            continue
        distance = math.hypot(hx - x, hy - y)
        if nearest_distance is None or distance < nearest_distance:
            nearest = direction
            nearest_distance = distance
    if nearest is not None:
        return nearest
    direction = unit(-tx, -ty)
    if direction is not None:
        return direction
    return (0.0, -1.0)


def retract_has_anchor(x, y, z, previous, predrill, disks):
    # 近傍に「この Z まで削った既削」か下穴か直前点があれば、そこへ横逃げしてよい。
    nearby = _retract_nearby()
    if previous is not None and math.hypot(previous[0] - x, previous[1] - y) <= nearby + 1.0e-6:
        return True
    for hx, hy in predrill:
        if math.hypot(hx - x, hy - y) <= nearby + 1.0e-6:
            return True
    if disks is None:
        return False
    for item in disks.near(x, y, nearby + _cfg().tool_r):
        if not _disk_clears(item, z):
            continue
        if math.hypot(x - item[0], y - item[1]) - item[2] <= nearby + 1.0e-6:
            return True
    return False


def retract_clears_stock(x, y, ux, uy, box, z=None):
    # 逃げ先で工具円が素材に触れない（完全に外）なら空気側への逃げ。
    end_x = x + _cfg().lateral * ux
    end_y = y + _cfg().lateral * uy
    return radial_overlap(end_x, end_y, box, z) <= 1.0e-9


def predrill_size_warning(drill_diameter, tool_diameter):
    if drill_diameter is None or tool_diameter is None:
        return ''
    if float(drill_diameter) + 1.0e-6 < float(tool_diameter):
        return i18n.t(
            'predrill_small',
            pred='{:.2f}'.format(float(drill_diameter)),
            tool='{:.2f}'.format(float(tool_diameter)),
        )
    return ''


def hole_under_tool(x, y, z, holes):
    # 工具中心が穴の円の中にある、この高さの穴。複数あるときは半径の大きい方。
    found = None
    for hx, hy, radius, z_top, z_bottom in holes:
        if z < z_bottom - HOLE_Z_TOL or z > z_top + HOLE_Z_TOL:
            continue
        if math.hypot(x - hx, y - hy) > radius + 1.0e-6:
            continue
        if found is None or radius > found[2]:
            found = (hx, hy, radius, z_top, z_bottom)
    return found


def retract_fits_hole(x, y, direction, hole, tool_r, lateral):
    # 逃げたあとの工具円が、穴の円に収まるか。
    px = x + direction[0] * lateral
    py = y + direction[1] * lateral
    return math.hypot(px - hole[0], py - hole[1]) + tool_r <= hole[2] + 1.0e-6


def first_retract_blocked(x, y, z, tx, ty, predrill_points):
    # プレドリル径が工具以上のときだけ。最初の1点が穴の中で、指定の逃げが穴に入らなければ真上。
    if not getattr(_cfg(), 'hole_retract', False):
        return False
    hole = hole_under_tool(x, y, z, getattr(_cfg(), 'holes', ()))
    if hole is None:
        return False
    direction = retract_direction(x, y, tx, ty, None, predrill_points)
    return not retract_fits_hole(x, y, direction, hole, _cfg().tool_r, _cfg().lateral)


def unique_predrill(moves):
    holes = []
    for move in moves:
        if move['movement'] != 'predrill':
            continue
        point = (move['x1'], move['y1'])
        if all(math.hypot(point[0] - hx, point[1] - hy) > JOIN for hx, hy in holes):
            holes.append(point)
    return holes


def analyze_moves(moves, box, settings=None, debug_engagement=None, extend_hit=None):
    global _current, _debug_engagement
    previous = _current
    previous_debug = _debug_engagement
    if settings is not None:
        _current = settings
    if debug_engagement is not None:
        _debug_engagement = bool(debug_engagement)
    try:
        return _analyze_core(moves, box, extend_hit)
    finally:
        _current = previous
        _debug_engagement = previous_debug


def adaptive_horizontal(move):
    # 水平な cutting と link_transition だけ。リード、早送り、Z が変わる移動は外す。
    if is_lead_move(move):
        return False
    if move['movement'] not in ('cutting', 'link_transition'):
        return False
    if move['type'] not in ('linear', 'arc'):
        return False
    if abs(move['z0'] - move['z1']) > JOIN:
        return False
    if move['type'] == 'arc' and move['cz'] is not None and abs(move['cz'] - move['z0']) > 0.05:
        return False
    return True


def surface_cutting(move):
    # 面に沿う切削。早送り、リード、リンク、進入のプランジは入れない。Z の変化は残す。
    return move['movement'] in ('cutting', 'finish_cutting') and move['type'] in ('linear', 'arc')


def surface_span(move):
    # 直線は XY 投影、円弧は弧長（ヘリカルなら高さも含む）。面沿いの既存経路用。
    if move['type'] == 'arc':
        _angle, sweep, arc_length = arc_sweep(move)
        dz = (move['z1'] or 0.0) - (move['z0'] or 0.0)
        return math.hypot(arc_length, dz)
    return math.hypot(move['x1'] - move['x0'], move['y1'] - move['y0'])


def follow_span(move):
    # トレース元工程。直線も円弧も、曲線に沿った3D長さで割る。
    if move['type'] == 'arc':
        return surface_span(move)
    dx = move['x1'] - move['x0']
    dy = move['y1'] - move['y0']
    dz = (move['z1'] or 0.0) - (move['z0'] or 0.0)
    return math.hypot(math.hypot(dx, dy), dz)


def point_on_surface(move, distance):
    if move['type'] != 'arc':
        span = surface_span(move)
        if span < 1.0e-12:
            return move['x0'], move['y0'], move['z0'], (0.0, -1.0)
        ratio = min(1.0, max(0.0, distance / span))
        x = move['x0'] + (move['x1'] - move['x0']) * ratio
        y = move['y0'] + (move['y1'] - move['y0']) * ratio
        z = move['z0'] + (move['z1'] - move['z0']) * ratio
        return x, y, z, ((move['x1'] - move['x0']) / span, (move['y1'] - move['y0']) / span)
    angle0, sweep, arc_length = arc_sweep(move)
    dz = (move['z1'] or 0.0) - (move['z0'] or 0.0)
    span = math.hypot(arc_length, dz)
    fraction = 0.0 if span < 1.0e-12 else min(1.0, max(0.0, distance / span))
    angle = angle0 + sweep * fraction
    x = move['cx'] + move['radius'] * math.cos(angle)
    y = move['cy'] + move['radius'] * math.sin(angle)
    z = move['z0'] + (move['z1'] - move['z0']) * fraction
    if sweep >= 0.0:
        tangent = (-math.sin(angle), math.cos(angle))
    else:
        tangent = (math.sin(angle), -math.cos(angle))
    return x, y, z, tangent


def point_on_follow(move, distance):
    # 比率は 3D 長さ。接線は退避に使う XY。ほぼ垂直なら接線は使わない。
    if move['type'] == 'arc':
        return point_on_surface(move, distance)
    span = follow_span(move)
    if span < 1.0e-12:
        return move['x0'], move['y0'], move['z0'], (0.0, -1.0)
    ratio = min(1.0, max(0.0, distance / span))
    x = move['x0'] + (move['x1'] - move['x0']) * ratio
    y = move['y0'] + (move['y1'] - move['y0']) * ratio
    z = move['z0'] + ((move['z1'] or 0.0) - (move['z0'] or 0.0)) * ratio
    tangent = unit(move['x1'] - move['x0'], move['y1'] - move['y0']) or (0.0, -1.0)
    return x, y, z, tangent


def point_at_follow(chain, distance):
    remaining = distance
    for move in chain:
        span = follow_span(move)
        if span < 1.0e-9:
            continue
        if remaining <= span + 1.0e-9:
            x, y, z, tangent = point_on_follow(move, max(0.0, remaining))
            return x, y, z, tangent, move['movement']
        remaining -= span
    x, y, z, tangent = point_on_follow(chain[-1], follow_span(chain[-1]))
    return x, y, z, tangent, chain[-1]['movement']


def point_at_surface(chain, distance):
    remaining = distance
    for move in chain:
        span = surface_span(move)
        if span < 1.0e-9:
            continue
        if remaining <= span + 1.0e-9:
            x, y, z, tangent = point_on_surface(move, max(0.0, remaining))
            return x, y, z, tangent, move['movement']
        remaining -= span
    x, y, z, tangent = point_on_surface(chain[-1], surface_span(chain[-1]))
    return x, y, z, tangent, chain[-1]['movement']


def _deepest_vertex(chain):
    best = None
    for move in chain:
        for x, y, z in ((move['x0'], move['y0'], move['z0']), (move['x1'], move['y1'], move['z1'])):
            if best is None or z < best[2]:
                best = (x, y, z)
    return best


def build_surface_chains(moves):
    chains = []
    current = []
    for move in moves:
        if not surface_cutting(move):
            if current:
                chains.append(current)
                current = []
            continue
        if current:
            previous = current[-1]
            gap = _endpoint_gap((previous['x1'], previous['y1'], previous['z1']), move)
            if gap > JOIN:
                chains.append(current)
                current = []
        current.append(move)
    if current:
        chains.append(current)
    return chains


def build_adaptive_chains(moves):
    chains = []
    current = []
    for move in moves:
        if not adaptive_horizontal(move):
            if current:
                chains.append(current)
                current = []
            continue
        if current:
            previous = current[-1]
            gap = _endpoint_gap((previous['x1'], previous['y1'], previous['z1']), move)
            if gap > JOIN or abs(move['z0'] - previous['z1']) > JOIN:
                chains.append(current)
                current = []
        current.append(move)
    if current:
        chains.append(current)
    return chains


def _dedup_follow(sampled, limit):
    # 経路順を残す。XY が近くても Z が違えば別の点。深い方へ潰さない。
    seen = Grid(limit if limit > 0 else 1.0)
    kept = []
    for item in sampled:
        x, y, z = item[1], item[2], item[3]
        close = False
        for px, py, pz, *_rest in seen.near(x, y, limit):
            if math.hypot(math.hypot(x - px, y - py), z - pz) < limit - 1.0e-9:
                close = True
                break
        if close:
            continue
        seen.add((x, y, z))
        kept.append(item)
    return kept


def _stack_deepest(sampled, limit):
    # Z が小さい方を深いとみなす。同じ深さは経路順の先を残す。
    order = sorted(range(len(sampled)), key=lambda index: (sampled[index][3], sampled[index][7]))
    kept_index = []
    seen = Grid(limit if limit > 0 else 1.0)
    for index in order:
        item = sampled[index]
        x, y = item[1], item[2]
        if any(math.hypot(x - px, y - py) < limit - 1.0e-9 for px, py, *_rest in seen.near(x, y, limit)):
            continue
        seen.add((x, y))
        kept_index.append(index)
    kept_index.sort()
    return [sampled[index] for index in kept_index]


def _start_lead(x, y, z, tx, ty, box, collide):
    # 最初の切削の逆向きへ、前進ステップ量ごとに直線で置く。工具が素材から抜けるか、上限まで。
    length = math.hypot(tx, ty)
    overlap = radial_overlap(x, y, box, z)
    if length < 1.0e-9:
        if overlap > 1.0e-9:
            return [], '向きが取れない'
        return [], None
    if overlap <= 1.0e-9:
        return [], None
    ux, uy = -tx / length, -ty / length
    cap = _cfg().tool_d + _cfg().pitch
    distance = _cfg().pitch
    points = []
    while distance <= cap + 1.0e-6:
        px = x + ux * distance
        py = y + uy * distance
        if collide is not None:
            reason = collide(px, py, z)
            if reason:
                return list(reversed(points)), reason
        points.append((px, py))
        if radial_overlap(px, py, box, z) <= 1.0e-9:
            return list(reversed(points)), None
        distance += _cfg().pitch
    if points and radial_overlap(points[-1][0], points[-1][1], box, z) > 1.0e-9:
        return list(reversed(points)), '上限まで延ばしても工具が抜けない'
    return list(reversed(points)), None


def _lead_mark(x, y, z):
    return (round(x, 3), round(y, 3), round(z, 3))


def _insert_start_leads(sampled, box, collide, z_of, adapt):
    # まとまりの先頭に、外側から順に延長点を置く。OFF のときは呼ばない。
    rebuilt = []
    marks = set()
    stopped = {}
    chains = 0
    added = 0
    index = 0
    order = 0
    while index < len(sampled):
        chain_index = sampled[index][0]
        block = []
        while index < len(sampled) and sampled[index][0] == chain_index:
            block.append(sampled[index])
            index += 1
        start = block[0]
        if adapt:
            _chain, x, y, _z, tx, ty, movement, _order = start
        else:
            _chain, x, y, tx, ty, movement, role = start
        z = z_of(start)
        points, reason = _start_lead(x, y, z, tx, ty, box, collide)
        if reason:
            stopped[reason] = stopped.get(reason, 0) + 1
        if points:
            chains += 1
            added += len(points)
            for px, py in points:
                marks.add(_lead_mark(px, py, z))
                if adapt:
                    rebuilt.append((chain_index, px, py, z, tx, ty, movement, order))
                else:
                    rebuilt.append((chain_index, px, py, tx, ty, movement, role))
                order += 1
        for item in block:
            if adapt:
                rebuilt.append((item[0], item[1], item[2], item[3], item[4], item[5], item[6], order))
                order += 1
            else:
                rebuilt.append(item)
    return rebuilt, {'chains': chains, 'points': added, 'stopped': stopped, 'kept': 0, 'air': 0}, marks


def _pick_shoulder_retract(x, y, z, tx, ty, previous, predrill, disks, box, own, model_hit=None):
    # 2D も 3D も同じ。全周が既削・自点・下穴の中に収まる方向だけ横退避。
    # 直前点へ戻る連続パスだけ、前進の 1.25 倍までに切ったくびれ + 0.02 mm。それ以外は 0.02 mm。
    anchored = retract_has_anchor(x, y, z, previous, predrill, disks)
    primary = retract_direction(x, y, tx, ty, previous, predrill)
    step_prev = None if previous is None else math.hypot(previous[0] - x, previous[1] - y)
    continuous = step_prev is not None and step_prev <= _retract_nearby() + 1.0e-6
    pitch = _cfg().pitch
    cusp_limit = CUSP_SLACK
    if continuous:
        capped = step_prev if step_prev <= pitch * 1.25 + 1.0e-9 else pitch * 1.25
        cusp_limit = _pair_cusp(capped) + CUSP_SLACK
    angles = [0]
    for step in range(SECTOR_STEP, SECTOR + 1, SECTOR_STEP):
        angles.append(step)
        angles.append(-step)
    chosen = None
    best_excess = None
    primary_model = False
    sweep_sec = 0.0
    model_sec = 0.0
    for angle_index, angle in enumerate(angles):
        direction = primary if angle == 0 else rotate_direction(primary[0], primary[1], angle)
        length = math.hypot(direction[0], direction[1])
        if length < 1.0e-9:
            continue
        direction = (direction[0] / length, direction[1] / length)
        if not anchored and not retract_clears_stock(x, y, direction[0], direction[1], box, z):
            continue
        toward_prev = False
        if continuous and angle == 0 and step_prev > 1.0e-9:
            toward_prev = (
                direction[0] * (previous[0] - x) + direction[1] * (previous[1] - y)
            ) >= step_prev * 0.98
        limit = cusp_limit if toward_prev else CUSP_SLACK
        sweep_started = time.perf_counter()
        excess = shoulder_excess(
            x, y, direction[0], direction[1], disks, box, z, own, limit,
        )
        sweep_sec += time.perf_counter() - sweep_started
        if best_excess is None or excess < best_excess:
            best_excess = excess
        blocked = False
        if model_hit is not None and (angle_index == 0 or excess <= limit):
            model_started = time.perf_counter()
            blocked = bool(model_hit(x, y, z, direction[0], direction[1]))
            model_sec += time.perf_counter() - model_started
        if angle_index == 0:
            primary_model = blocked
        if excess <= limit and not blocked:
            chosen = (direction, excess, angle)
            break
    return chosen, best_excess, primary_model, sweep_sec, model_sec


def analyze_adaptive_moves(moves, box, settings=None, model_hit=None, surface=False, full_bite=False, extend_hit=None, follow=False):
    global _current
    previous = _current
    if settings is not None:
        _current = settings
    try:
        return _analyze_adaptive(moves, box, model_hit, surface, full_bite, extend_hit, follow)
    finally:
        _current = previous


def _analyze_adaptive(moves, box, model_hit, surface=False, full_bite=False, extend_hit=None, follow=False):
    started = time.perf_counter()
    if follow:
        surface = True
    chains = build_surface_chains(moves) if surface else build_adaptive_chains(moves)
    sampled = []
    pitches = []
    path_index = 0
    for chain_index, chain in enumerate(chains):
        if follow:
            length = sum(follow_span(move) for move in chain)
        elif surface:
            length = sum(surface_span(move) for move in chain)
        else:
            length = sum(move_length(move) for move in chain)
        if length < 1.0e-9:
            if follow:
                move = chain[0]
                x, y, z = move['x0'], move['y0'], move['z0']
                tangent = (0.0, -1.0)
                movement = move['movement']
            elif surface:
                x, y, z = _deepest_vertex(chain)
                tangent = (0.0, -1.0)
                movement = chain[0]['movement']
            else:
                x, y, tangent, movement = point_at(chain, 0.0)
                z = chain[0]['z0']
            sampled.append((chain_index, x, y, z, tangent[0], tangent[1], movement, path_index))
            path_index += 1
            continue
        intervals = max(1, int(math.ceil(length / _cfg().pitch - 1.0e-9)))
        actual = length / intervals
        pitches.append(actual)
        for step in range(intervals + 1):
            distance = min(length, actual * step)
            if follow:
                x, y, z, tangent, movement = point_at_follow(chain, distance)
            elif surface:
                x, y, z, tangent, movement = point_at_surface(chain, distance)
            else:
                x, y, tangent, movement = point_at(chain, distance)
                z = chain[0]['z0']
            sampled.append((chain_index, x, y, z, tangent[0], tangent[1], movement, path_index))
            path_index += 1
    extend_stats = {'chains': 0, 'points': 0, 'stopped': {}, 'kept': 0, 'air': 0}
    extend_marks = set()
    if _cfg().extend_start:
        sampled, extend_stats, extend_marks = _insert_start_leads(
            sampled, box, extend_hit, lambda item: item[3], True,
        )
    before = {}
    for item in sampled:
        key = round(item[3], 4)
        before[key] = before.get(key, 0) + 1
    limit = _cfg().dedup
    if follow:
        stacked = _dedup_follow(sampled, limit)
    else:
        stacked = _stack_deepest(sampled, limit)
    stacked_removed = len(sampled) - len(stacked)
    after = {}
    for item in stacked:
        key = round(item[3], 4)
        after[key] = after.get(key, 0) + 1
    final = []
    air = 0
    air_inside = 0
    for item in stacked:
        if radial_overlap(item[1], item[2], box, item[3]) < _cfg().air - 1.0e-9:
            air += 1
            if _lead_mark(item[1], item[2], item[3]) in extend_marks:
                extend_stats['air'] += 1
            if hole_gap(item[1], item[2], item[3]) == 0.0:
                air_inside += 1
            continue
        if _lead_mark(item[1], item[2], item[3]) in extend_marks:
            extend_stats['kept'] += 1
        final.append(item)
    sample_sec = time.perf_counter() - started
    predrill = unique_predrill(moves)
    disks = Grid(15.0)
    bite_disks = Grid(5.0) if full_bite else None
    for hx, hy in predrill:
        hole = (hx, hy, _cfg().predrill_r)
        disks.add(hole)
        if bite_disks is not None:
            bite_disks.add(hole)
    no_pred = []
    no_retract = []
    segments = []
    previous_kept = {}
    bite_max = None
    max_excess = None
    bite_sec = 0.0
    sweep_sec = 0.0
    model_sec = 0.0
    hole_up = 0
    first_up = 0
    model_turned = 0
    straight_up = 0
    model_straight = 0
    straight_levels = {}
    same_retract = 0
    turned = 0
    downhill = 0
    downhill_straight = 0
    bite_over = 0
    bite_all_max = None
    bite_top = []
    bite_ratios = {
        ratio: {'over': 0, 'starts': 0, 'mid': 0, 'max': 0.0}
        for ratio in BITE_LIMIT_RATIOS
    }
    near_y0 = 0
    near_y0_over = 0
    near_y0_max = 0.0
    cfg = _cfg()
    tool_r = cfg.tool_r
    pitch = cfg.pitch
    edge = cfg.edge
    length_cfg = cfg.length
    lateral_cfg = cfg.lateral
    vertical_cfg = cfg.vertical
    predrill_r = cfg.predrill_r
    for item in final:
        chain_index, x, y, z, tx, ty, _movement, _order = item
        previous = previous_kept.get(chain_index)
        came_down = previous is not None and previous[2] > z + 0.01
        if came_down:
            downhill += 1
        amount = None
        lateral = None
        forward = None
        nearest_gap = None
        thick = None
        uncovered = False
        if full_bite or _debug_engagement or previous is None:
            bite_started = time.perf_counter()
            if full_bite:
                hint = None
                if previous is not None:
                    hint = (previous[0], previous[1], tool_r, previous[2])
                amount, lateral, forward, nearest_gap, thick, uncovered = bite_axes(
                    x, y, tx, ty, bite_disks, box, z, hint,
                )
            else:
                amount = bite_at(x, y, disks, box)
            bite_sec += time.perf_counter() - bite_started
        if previous is None:
            over = amount > edge + 1.0e-6
            no_pred.append((x, y, amount, over))
        if amount is not None and (not full_bite or previous is None) and (bite_max is None or amount > bite_max[2]):
            bite_max = (x, y, amount)
        if full_bite and amount is not None:
            limit = pitch * BITE_LIMIT_RATIO
            over_all = amount > limit + 1.0e-6
            if over_all:
                bite_over += 1
            if bite_all_max is None or amount > bite_all_max[3]:
                bite_all_max = (x, y, z, amount)
            if abs(y) <= 16.0:
                near_y0 += 1
                if amount > near_y0_max:
                    near_y0_max = amount
                if over_all:
                    near_y0_over += 1
            started_here = previous is None
            extended_here = _lead_mark(x, y, z) in extend_marks
            for ratio, stat in bite_ratios.items():
                if amount > stat['max']:
                    stat['max'] = amount
                if amount > pitch * ratio + 1.0e-6:
                    stat['over'] += 1
                    if started_here:
                        stat['starts'] += 1
                    else:
                        stat['mid'] += 1
            bite_top.append((
                amount, x, y, z, started_here, nearest_gap, lateral, forward,
                thick, uncovered, came_down, extended_here,
            ))
        # 逃げ判定のあいだは「今のプランジ円」を入れない。
        # 入れると横逃げが短いとき未切削側でもはみ出しが許容内になり、未切削側へ逃げてしまう。
        # 3D は常に Z 付き。浅い既削円を深い逃げ先の根拠にしない。
        disk = (x, y, tool_r, z)
        forced_up = previous is None and first_retract_blocked(x, y, z, tx, ty, predrill)
        if forced_up:
            end = (x, y, z + length_cfg)
            excess = 0.0
            straight = True
            straight_up += 1
            hole_up += 1
            first_up += 1
            level_key = round(z, 4)
            straight_levels[level_key] = straight_levels.get(level_key, 0) + 1
        else:
            # 近傍に既削・下穴・直前点が無いときは、素材外への逃げだけ許す。
            chosen, best_excess, primary_model, sweep_dt, model_dt = _pick_shoulder_retract(
                x, y, z, tx, ty, previous, predrill, disks, box, disk, model_hit,
            )
            sweep_sec += sweep_dt
            model_sec += model_dt
            if chosen is None:
                end = (x, y, z + length_cfg)
                excess = 0.0 if best_excess is None else best_excess
                straight = True
                straight_up += 1
                level_key = round(z, 4)
                straight_levels[level_key] = straight_levels.get(level_key, 0) + 1
                if primary_model:
                    model_straight += 1
                if came_down:
                    downhill_straight += 1
                inside_hole = any(
                    math.hypot(x - hx, y - hy) <= predrill_r + 1.0e-6
                    for hx, hy in predrill
                )
                if inside_hole:
                    hole_up += 1
                else:
                    no_retract.append((x, y, excess))
            else:
                direction, excess, angle = chosen
                if angle == 0:
                    same_retract += 1
                else:
                    turned += 1
                if angle != 0 and primary_model:
                    model_turned += 1
                end = (
                    x + lateral_cfg * direction[0],
                    y + lateral_cfg * direction[1],
                    z + vertical_cfg,
                )
                straight = False
        disks.add(disk)
        if bite_disks is not None:
            bite_disks.add(disk)
        if max_excess is None or excess > max_excess[2]:
            max_excess = (x, y, excess)
        segments.append((x, y, z, end[0], end[1], end[2], straight, 'rough'))
        previous_kept[chain_index] = (x, y, z)
    max_out = None
    for x, y, excess in no_retract:
        if max_out is None or excess > max_out[2]:
            max_out = (x, y, excess)
    return {
        'final_z': min((item[3] for item in final), default=None),
        'chains': len(chains),
        'sampled': len(sampled),
        'dedup': stacked_removed,
        'air': air,
        'air_inside': air_inside,
        'points': len(final),
        'movement': {},
        'included_moves': {},
        'excluded_leads': {},
        'lead_breaks': [],
        'other_geometry': {},
        'pitch_min': None if not pitches else min(pitches),
        'pitch_max': None if not pitches else max(pitches),
        'finish_pitch_min': None,
        'finish_pitch_max': None,
        'rough_points': len(final),
        'finish_points': 0,
        'finish_no_retract': 0,
        'finish_up': 0,
        'hole_up': hole_up,
        'first_up': first_up,
        'first_finish': None,
        'stage_sample': sample_sec,
        'nearest': None,
        'no_pred': no_pred,
        'edge_over': sum(1 for _x, _y, _amount, over in no_pred if over),
        'bite_max': bite_max,
        'no_retract': no_retract,
        'max_out': max_out,
        'max_excess': max_excess,
        'sweep_sec': sweep_sec,
        'bite_sec': bite_sec,
        'model_sec': model_sec,
        'predrill': predrill,
        'segments': segments,
        'level_before': before,
        'level_after': after,
        'stacked_removed': stacked_removed,
        'model_turned': model_turned,
        'straight_up': straight_up,
        'model_straight': model_straight,
        'straight_levels': straight_levels,
        'same_retract': same_retract,
        'turned': turned,
        'downhill': downhill,
        'downhill_straight': downhill_straight,
        'bite_over': bite_over,
        'bite_all_max': bite_all_max,
        'bite_top': sorted(bite_top, key=lambda row: row[0], reverse=True)[:5],
        'bite_cloud': [(row[0], row[1], row[2], row[3], row[4], row[11]) for row in bite_top],
        'bite_ratios': bite_ratios,
        'near_y0': near_y0,
        'near_y0_over': near_y0_over,
        'near_y0_max': near_y0_max,
        'extend_chains': extend_stats['chains'],
        'extend_points': extend_stats['points'],
        'extend_kept': extend_stats['kept'],
        'extend_air': extend_stats['air'],
        'extend_stopped': extend_stats['stopped'],
    }


def _analyze_core(moves, box, extend_hit=None):
    started = time.perf_counter()
    final_z = final_z_of(moves)
    chains, included_moves, other, excluded_leads = build_role_chains(moves, final_z, _cfg().finish_all)
    sampled, pitches = sample_role_chains(chains)
    extend_stats = {'chains': 0, 'points': 0, 'stopped': {}, 'kept': 0, 'air': 0}
    extend_marks = set()
    if _cfg().extend_start:
        sampled, extend_stats, extend_marks = _insert_start_leads(
            sampled, box, extend_hit, lambda _item: final_z, False,
        )
    rough_limit = _cfg().dedup
    finish_limit = 0.5 * _cfg().finish_pitch
    cell = min(value for value in (rough_limit, finish_limit) if value > 0.0)
    kept = []
    dedup = 0
    seen = Grid(cell)
    for item in sampled:
        _chain, x, y = item[0], item[1], item[2]
        role = item[6]
        limit = finish_limit if role == 'finish' and _cfg().finish_mode else rough_limit
        if any(math.hypot(x - px, y - py) < limit - 1.0e-9 for px, py, *_rest in seen.near(x, y, limit)):
            dedup += 1
            continue
        kept.append(item)
        seen.add((x, y))
    final = []
    air = 0
    air_inside = 0
    for item in kept:
        if radial_overlap(item[1], item[2], box, final_z) < _cfg().air - 1.0e-9:
            air += 1
            if _lead_mark(item[1], item[2], final_z) in extend_marks:
                extend_stats['air'] += 1
            if hole_gap(item[1], item[2], final_z) == 0.0:
                air_inside += 1
            continue
        if _lead_mark(item[1], item[2], final_z) in extend_marks:
            extend_stats['kept'] += 1
        final.append(item)
    sample_sec = time.perf_counter() - started
    predrill = unique_predrill(moves)
    disks = Grid(15.0)
    # 下穴は直径と肩の深さまで。肩より深いフロアでは、工具径の円を全深さの既削にしない。
    holes = getattr(_cfg(), 'holes', ())
    for hx, hy in predrill:
        matched = None
        for hole in holes:
            if math.hypot(hx - hole[0], hy - hole[1]) <= JOIN:
                matched = hole
                break
        if matched is None:
            disks.add((hx, hy, _cfg().predrill_r))
    movement_counts = {}
    no_pred = []
    lead_breaks = []
    no_retract = []
    segments = []
    nearest = None
    previous_kept = {}
    bite_max = None
    max_excess = None
    bite_sec = 0.0
    sweep_sec = 0.0
    rough_points = 0
    finish_points = 0
    finish_no_retract = 0
    finish_up = 0
    hole_up = 0
    first_up = 0
    first_finish = None
    row_direction = (0.0, -1.0)
    for item in final:
        chain_index, x, y, tx, ty, movement, role = item
        movement_counts[movement] = movement_counts.get(movement, 0) + 1
        if role == 'finish':
            finish_points += 1
            if first_finish is None:
                first_finish = (x, y, tx, ty)
        else:
            rough_points += 1
        previous = previous_kept.get(chain_index)
        if chain_index in previous_kept:
            distance = math.hypot(x - previous[0], y - previous[1])
            if nearest is None or distance < nearest:
                nearest = distance
        amount = None
        if _debug_engagement or previous is None:
            started = time.perf_counter()
            amount = bite_at(x, y, disks, box, final_z)
            bite_sec += time.perf_counter() - started
        if previous is None:
            over = amount > _cfg().edge + 1.0e-6
            no_pred.append((x, y, amount, over))
            if chains[chain_index].get('lead_break'):
                lead_breaks.append((x, y, amount, over))
        if amount is not None and (bite_max is None or amount > bite_max[2]):
            bite_max = (x, y, amount)
        # 逃げ判定のあいだは今の円を入れない（3D 側と同じ）。
        forced_up = (
            previous is None
            and not (role == 'finish' and _cfg().finish_mode)
            and first_retract_blocked(x, y, final_z, tx, ty, predrill)
        )
        if forced_up:
            end = (x, y, final_z + _cfg().length)
            excess = 0.0
            straight = True
            hole_up += 1
            first_up += 1
        else:
            own = (x, y, _cfg().tool_r, final_z)
            if role == 'finish' and _cfg().finish_mode:
                direction = rotate_direction(tx, ty, _cfg().finish_yaw)
                length = math.hypot(direction[0], direction[1])
                direction = (direction[0] / length, direction[1] / length) if length > 1.0e-9 else row_direction
                started = time.perf_counter()
                excess = shoulder_excess(
                    x, y, direction[0], direction[1], disks, box, final_z, own, CUSP_SLACK,
                )
                sweep_sec += time.perf_counter() - started
                best_excess = excess
                chosen = (direction, excess, 0) if excess <= CUSP_SLACK + 1.0e-6 else None
            else:
                chosen, best_excess, _primary_model, sweep_dt, _model_dt = _pick_shoulder_retract(
                    x, y, final_z, tx, ty, previous, predrill, disks, box, own, None,
                )
                sweep_sec += sweep_dt
            if chosen is None:
                end = (x, y, final_z + _cfg().length)
                excess = 0.0 if best_excess is None else best_excess
                straight = True
                inside_hole = any(
                    math.hypot(x - hx, y - hy) <= _cfg().predrill_r + 1.0e-6
                    for hx, hy in predrill
                )
                if inside_hole:
                    hole_up += 1
                elif role == 'finish' and _cfg().finish_mode:
                    finish_up += 1
                    finish_no_retract += 1
                else:
                    no_retract.append((x, y, excess))
            else:
                direction, excess, _angle = chosen
                end = (
                    x + _cfg().lateral * direction[0],
                    y + _cfg().lateral * direction[1],
                    final_z + _cfg().vertical,
                )
                straight = False
        disks.add((x, y, _cfg().tool_r, final_z))
        if max_excess is None or excess > max_excess[2]:
            max_excess = (x, y, excess)
        segments.append((x, y, final_z, end[0], end[1], end[2], straight, role))
        previous_kept[chain_index] = (x, y)
    max_out = None
    for x, y, excess in no_retract:
        if max_out is None or excess > max_out[2]:
            max_out = (x, y, excess)
    return {
        'final_z': final_z,
        'chains': len(chains),
        'sampled': len(sampled),
        'dedup': dedup,
        'air': air,
        'air_inside': air_inside,
        'points': len(final),
        'movement': movement_counts,
        'included_moves': included_moves,
        'excluded_leads': excluded_leads,
        'lead_breaks': lead_breaks,
        'other_geometry': other,
        'pitch_min': None if not pitches['rough'] else min(pitches['rough']),
        'pitch_max': None if not pitches['rough'] else max(pitches['rough']),
        'finish_pitch_min': None if not pitches['finish'] else min(pitches['finish']),
        'finish_pitch_max': None if not pitches['finish'] else max(pitches['finish']),
        'rough_points': rough_points,
        'finish_points': finish_points,
        'finish_no_retract': finish_no_retract,
        'finish_up': finish_up,
        'hole_up': hole_up,
        'first_up': first_up,
        'first_finish': first_finish,
        'stage_sample': sample_sec,
        'nearest': nearest,
        'no_pred': no_pred,
        'edge_over': sum(1 for _x, _y, _amount, over in no_pred if over),
        'bite_max': bite_max,
        'no_retract': no_retract,
        'max_out': max_out,
        'max_excess': max_excess,
        'sweep_sec': sweep_sec,
        'bite_sec': bite_sec,
        'predrill': predrill,
        'segments': segments,
        'extend_chains': extend_stats['chains'],
        'extend_points': extend_stats['points'],
        'extend_kept': extend_stats['kept'],
        'extend_air': extend_stats['air'],
        'extend_stopped': extend_stats['stopped'],
    }


def format_report(label, result):
    lines = ['[{}]'.format(label)]
    lines.append('チェーン {}、プランジ点 {}'.format(result['chains'], result['points']))
    if result['movement']:
        parts = ['{} {}'.format(name, result['movement'][name]) for name in sorted(result['movement'])]
        lines.append('内訳: ' + '、'.join(parts))
    else:
        lines.append('内訳: なし')
    lines.append('重複で除外 {}、空振りで除外 {}'.format(result['dedup'], result['air']))
    if result['pitch_min'] is None:
        lines.append('実ピッチ: なし')
    else:
        lines.append('実ピッチ {:.3f}〜{:.3f} mm、隣接点の最短 {:.3f} mm'.format(
            result['pitch_min'], result['pitch_max'], result['nearest'] if result['nearest'] is not None else float('nan'),
        ))
    lines.append('先行点なし {}、有効長超え {}'.format(len(result['no_pred']), result['edge_over']))
    for x, y, amount, over in result['no_pred']:
        lines.append('  食い込み {:.3f}, {:.3f}  {:.2f} mm{}'.format(
            x, y, amount, ' 超え' if over else '',
        ))
    if result['bite_max'] is None:
        lines.append('全点の食い込み最大: なし')
    else:
        x, y, amount = result['bite_max']
        lines.append('全点の食い込み最大 {:.2f} mm（{:.3f}, {:.3f}）'.format(amount, x, y))
    lines.append('逃げなし {}'.format(len(result['no_retract'])))
    if result['max_excess'] is None:
        lines.append('最大はみ出し: なし')
    else:
        x, y, excess = result['max_excess']
        lines.append('最大はみ出し {:.3f} mm（{:.3f}, {:.3f}）'.format(excess, x, y))
    for x, y, excess in result['no_retract']:
        lines.append('  逃げなし {:.3f}, {:.3f}  {:.3f} mm'.format(x, y, excess))
    if result['other_geometry']:
        parts = ['{} {}'.format(name, result['other_geometry'][name]) for name in sorted(result['other_geometry'])]
        lines.append('直線・円弧以外: ' + '、'.join(parts))
    else:
        lines.append('直線・円弧以外: なし')
    lines.append('はみ出し判定 {:.2f} 秒、食い込み計算 {:.2f} 秒'.format(result['sweep_sec'], result['bite_sec']))
    lines.append('最終Z {:.3f}、下穴 {}'.format(
        result['final_z'],
        'なし' if not result['predrill'] else '、'.join('{:.3f},{:.3f}'.format(x, y) for x, y in result['predrill']),
    ))
    return '\n'.join(lines)


def _mm_to_cm(units, millimeters):
    return units.convert(millimeters, 'mm', 'cm')


def _set_choice(parameters, name, value):
    import adsk.cam
    adsk.cam.ChoiceParameterValue.cast(parameters.itemByName(name).value).value = value


def _set_length_mm(parameters, units, name, millimeters):
    import adsk.cam
    adsk.cam.FloatParameterValue.cast(parameters.itemByName(name).value).value = _mm_to_cm(units, millimeters)


def _set_feed(parameters, name, mm_per_min):
    import adsk.cam
    adsk.cam.FloatParameterValue.cast(parameters.itemByName(name).value).value = mm_per_min


def _set_trace_heights(parameters, units):
    _set_choice(parameters, 'feedHeight_mode', 'from stock top')
    _set_length_mm(parameters, units, 'feedHeight_offset', TRACE_FEED_MM)
    _set_choice(parameters, 'retractHeight_mode', 'from stock top')
    _set_length_mm(parameters, units, 'retractHeight_offset', TRACE_RETRACT_MM)
    _set_choice(parameters, 'clearanceHeight_mode', 'from retract height')
    _set_length_mm(parameters, units, 'clearanceHeight_offset', TRACE_CLEARANCE_MM)


def _model_bodies(setup):
    import adsk.fusion
    models = setup.models
    bodies = []
    for index in range(models.count):
        item = models.item(index)
        body = adsk.fusion.BRepBody.cast(item)
        if body is not None:
            bodies.append(body)
            continue
        occurrence = adsk.fusion.Occurrence.cast(item)
        if occurrence is None:
            continue
        pending = [occurrence]
        while pending:
            current = pending.pop()
            for body_index in range(current.bRepBodies.count):
                bodies.append(current.bRepBodies.item(body_index))
            for child_index in range(current.childOccurrences.count):
                pending.append(current.childOccurrences.item(child_index))
    return bodies


def _body_token(body):
    native = body.nativeObject if body.nativeObject else body
    return native.entityToken


def make_extend_hit(design, setup, units):
    # 延長点がモデルの中、または治具から工具半径以内なら、その理由を返す。
    import adsk.core
    targets = []
    models = setup.models
    for index in range(models.count):
        targets.append(('モデルに干渉', models.item(index)))
    fixture_count = 0
    fixtures = getattr(setup, 'fixtures', None)
    if fixtures is not None:
        try:
            fixture_count = fixtures.count
            for index in range(fixture_count):
                targets.append(('治具に干渉', fixtures.item(index)))
        except Exception as error:
            _progress('fixtures_fail {}'.format(error))
    matrix = setup.workCoordinateSystem
    measure = adsk.core.Application.get().measureManager
    stats = {'models': models.count, 'fixtures': fixture_count, 'checks': 0, 'hits': 0, 'error': ''}

    def hit(x, y, z):
        stats['checks'] += 1
        point = wcs_mm_to_model_cm(units, x, y, z, matrix)
        geometry = adsk.core.Point3D.create(point[0], point[1], point[2])
        tool_cm = _cfg().tool_r / 10.0
        for reason, target in targets:
            try:
                gap = measure.measureMinimumDistance(geometry, target).value
            except Exception as error:
                if not stats['error']:
                    stats['error'] = str(error)
                stats['hits'] += 1
                return reason
            if gap is None:
                continue
            limit = tool_cm if reason == '治具に干渉' else 1.0e-4
            if gap <= limit:
                stats['hits'] += 1
                return reason
        return None

    hit.stats = stats
    return hit


def _wcs_to_model_cm_xform(units, matrix):
    # Point3D.transformBy と同じ行優先 4x4。mm→cm は convert(1) を1回だけ使う。
    arr = matrix.asArray()
    a00, a01, a02, a03 = arr[0], arr[1], arr[2], arr[3]
    a10, a11, a12, a13 = arr[4], arr[5], arr[6], arr[7]
    a20, a21, a22, a23 = arr[8], arr[9], arr[10], arr[11]
    factor = units.convert(1.0, 'mm', 'cm')

    def xform(x_mm, y_mm, z_mm):
        return (
            (a00 * x_mm + a01 * y_mm + a02 * z_mm + a03) * factor,
            (a10 * x_mm + a11 * y_mm + a12 * z_mm + a13) * factor,
            (a20 * x_mm + a21 * y_mm + a22 * z_mm + a23) * factor,
        )

    return xform


def _point_aabb_gap(px, py, pz, box_min, box_max):
    dx = 0.0 if box_min[0] <= px <= box_max[0] else (
        box_min[0] - px if px < box_min[0] else px - box_max[0]
    )
    dy = 0.0 if box_min[1] <= py <= box_max[1] else (
        box_min[1] - py if py < box_min[1] else py - box_max[1]
    )
    dz = 0.0 if box_min[2] <= pz <= box_max[2] else (
        box_min[2] - pz if pz < box_min[2] else pz - box_max[2]
    )
    return math.sqrt(dx * dx + dy * dy + dz * dz)


def make_model_hit(design, setup, units):
    # 逃げ線（工具中心の短い斜め）がモデルに触れるか。点の内外判定は、このモデルでは外側を内側と返すので使わない。
    import adsk.core
    targets = []
    models = setup.models
    for index in range(models.count):
        targets.append(models.item(index))
    matrix = setup.workCoordinateSystem
    xform = _wcs_to_model_cm_xform(units, matrix)
    measure = adsk.core.Application.get().measureManager
    create_point = adsk.core.Point3D.create
    create_line = adsk.core.Line3D.create
    stats = {
        'bodies': len(_model_bodies(setup)),
        'rays': 0,
        'hits': 0,
        'near': 0,
        'bb_skip': 0,
        'error': '',
    }
    if not targets:
        stats['error'] = 'モデルがありません'

        def _empty(_x, _y, _z, _ux, _uy):
            return False

        _empty.stats = stats
        return _empty
    boxes = []
    for target in targets:
        try:
            bounds = target.boundingBox
            boxes.append((
                (bounds.minPoint.x, bounds.minPoint.y, bounds.minPoint.z),
                (bounds.maxPoint.x, bounds.maxPoint.y, bounds.maxPoint.z),
            ))
        except Exception:
            boxes.append(None)
    clearance = {}

    def gap_of(geometry):
        best = None
        for target in targets:
            try:
                value = measure.measureMinimumDistance(geometry, target).value
            except Exception as error:
                if not stats['error']:
                    stats['error'] = str(error)
                continue
            if best is None or value < best:
                best = value
        return best

    def blocks(x, y, z, ux, uy):
        stats['rays'] += 1
        cfg = _cfg()
        lateral = cfg.lateral
        vertical = cfg.vertical
        far_cm = lateral / 10.0 + 0.002
        start = xform(x, y, z)
        key = (round(x, 3), round(y, 3), round(z, 3))
        if key not in clearance:
            # 全ターゲットの BB から十分遠ければ measure を省略。判定結果は同じ。
            far = True
            for box in boxes:
                if box is None:
                    far = False
                    break
                if _point_aabb_gap(start[0], start[1], start[2], box[0], box[1]) <= far_cm:
                    far = False
                    break
            if far:
                clearance[key] = far_cm + 1.0
                stats['bb_skip'] += 1
            else:
                clearance[key] = gap_of(create_point(start[0], start[1], start[2]))
            if len(clearance) % 400 == 0:
                _progress('model_clearance {}'.format(len(clearance)))
        gap = clearance[key]
        if gap is None or gap > far_cm:
            return False
        stats['near'] += 1
        # 始点は加工面に接する。その接触だけでは干渉にしない。
        # 後退方向へ、床から 0.02 mm 浮くか線分の 2% の長い方だけ進めた点から終点を測る。
        # 捨てるのは線分の 20% まで。壁や島に入る残りは残す。
        span = math.hypot(lateral, vertical)
        if span < 1.0e-6:
            return False
        sin_theta = vertical / span
        if sin_theta > 1.0e-6:
            along = 0.02 / sin_theta
        else:
            along = span * 0.02
        if along < span * 0.02:
            along = span * 0.02
        if along > span * 0.20:
            along = span * 0.20
        frac = along / span
        moved = xform(
            x + lateral * ux * frac,
            y + lateral * uy * frac,
            z + vertical * frac,
        )
        end = xform(x + lateral * ux, y + lateral * uy, z + vertical)
        line = create_line(
            create_point(moved[0], moved[1], moved[2]),
            create_point(end[0], end[1], end[2]),
        )
        line_gap = gap_of(line)
        if line_gap is not None and line_gap <= 1.0e-4:
            stats['hits'] += 1
            return True
        return False

    blocks.stats = stats
    return blocks


def wcs_mm_to_model_cm(units, x_mm, y_mm, z_mm, matrix):
    # ダンプは WCS の mm。workCoordinateSystem の並進も mm なので、そのまま掛けてから cm にする。
    return _wcs_to_model_cm_xform(units, matrix)(x_mm, y_mm, z_mm)


def _configure_trace(parameters, units):
    import adsk.cam
    _set_choice(parameters, 'compensation', 'center')
    adsk.cam.FloatParameterValue.cast(parameters.itemByName('axialOffset').value).value = 0.0
    adsk.cam.BooleanParameterValue.cast(parameters.itemByName('preserveOrder').value).value = True
    adsk.cam.BooleanParameterValue.cast(parameters.itemByName('bothWays').value).value = False
    adsk.cam.BooleanParameterValue.cast(parameters.itemByName('keepToolDown').value).value = False
    adsk.cam.BooleanParameterValue.cast(parameters.itemByName('doLeadIn').value).value = False
    adsk.cam.BooleanParameterValue.cast(parameters.itemByName('doLeadOut').value).value = False
    _set_choice(parameters, 'retractionPolicy', 'full')
    _set_trace_heights(parameters, units)
    adsk.cam.BooleanParameterValue.cast(parameters.itemByName('useZFeed').value).value = True


def _bind_curves(parameters, lines):
    import adsk.cam
    curves = adsk.cam.CadContours2dParameterValue.cast(parameters.itemByName('curves').value)
    selections = curves.getCurveSelections()
    selections.clear()
    select_started = time.perf_counter()
    for line in lines:
        chain = selections.createNewChainSelection()
        chain.inputGeometry = [line]
        chain.isOpen = True
        chain.isReverted = False
    select_sec = time.perf_counter() - select_started
    started = time.perf_counter()
    curves.applyCurveSelections(selections)
    apply_sec = time.perf_counter() - started
    _progress('bind_apply select {:.3f} apply {:.3f} {}'.format(select_sec, apply_sec, len(lines)))
    bound = adsk.cam.CadContours2dParameterValue.cast(parameters.itemByName('curves').value)
    return bound.getCurveSelections().count


def _tool_param(tool, name):
    parameter = tool.parameters.itemByName(name)
    if parameter is None:
        return None
    value = parameter.value
    try:
        if hasattr(value, 'value'):
            return float(value.value)
        return float(value)
    except (TypeError, ValueError, AttributeError):
        return None


def document_tool(cam, tool):
    # 読み取り用。ライブラリ内の既存工具を返す。
    # operation.tool も library.item() もコピーで、どちらを代入しても
    # documentToolLibrary に別スロットが増える。新規工程へ渡すときは代入しない。
    if tool is None or cam is None:
        return tool
    library = cam.documentToolLibrary
    if library is None or library.count < 1:
        return tool
    want_desc = tool.description or ''
    want_d = _tool_param(tool, 'tool_diameter')
    want_r = _tool_param(tool, 'tool_cornerRadius')
    want_n = _tool_param(tool, 'tool_number')

    def matches(item, check_r=True, check_n=True):
        if (item.description or '') != want_desc:
            return False
        if want_d is not None:
            got = _tool_param(item, 'tool_diameter')
            if got is None or abs(got - want_d) > 1.0e-9:
                return False
        if check_r and want_r is not None:
            got = _tool_param(item, 'tool_cornerRadius')
            if got is not None and abs(got - want_r) > 1.0e-9:
                return False
        if check_n and want_n is not None:
            got = _tool_param(item, 'tool_number')
            if got is not None and abs(got - want_n) > 1.0e-9:
                return False
        return True

    for index in range(library.count):
        item = library.item(index)
        if matches(item):
            return item
    for index in range(library.count):
        item = library.item(index)
        if matches(item, check_r=False, check_n=False):
            return item
    if want_d is not None:
        for index in range(library.count):
            item = library.item(index)
            got = _tool_param(item, 'tool_diameter')
            if got is not None and abs(got - want_d) <= 1.0e-9:
                return item
    return tool


def _copy_spindle(operation, source):
    # 空のトレースは回転数が既定のまま残る。元工程の値を工程パラメータへ写す。工具定義は変えない。
    for name in ('tool_spindleSpeed', 'tool_rampSpindleSpeed'):
        try:
            _set_feed(operation.parameters, name, parameter_number(source, name))
        except Exception:
            pass


def _apply_tool_feeds(operation, units, plunge_feed, retract_feed, lift_feed, source):
    # 送りは工程パラメータだけ変える。operation.tool へ代入するとライブラリが増える。
    _configure_trace(operation.parameters, units)
    _set_feed(operation.parameters, 'tool_feedExit', lift_feed)
    _set_feed(operation.parameters, 'tool_feedPlunge', plunge_feed)
    _set_feed(operation.parameters, 'tool_feedCutting', retract_feed)
    _copy_spindle(operation, source)


def _source_tool_xml(cam, source):
    # 元工程のテンプレートに入っている工具定義。guid がドキュメント工具と同じ。
    xml = cam.generateTemplateXML(source)
    start = xml.find('<tool ')
    end = xml.find('</tool>')
    if start < 0 or end < 0:
        raise RuntimeError('元工程の工具定義を取り出せません')
    return xml[start:end + len('</tool>')]


def _library_tool_of(cam, source):
    library = getattr(cam, 'documentToolLibrary', None)
    if library is None or source is None:
        return None
    for index in range(library.count):
        item = library.item(index)
        try:
            users = list(library.operationsByTool(item))
        except Exception:
            continue
        for operation in users:
            if getattr(operation, 'operationId', None) == source.operationId:
                return item
    return None


def _xml_number(value):
    number = float(value)
    if abs(number - round(number)) < 1.0e-9:
        return str(int(round(number)))
    return '{:.6f}'.format(number).rstrip('0').rstrip('.')


def _align_tool_xml(cam, source, tool_xml):
    # フラットはテンプレートに tip-diameter が無く、取り込みで 0 になる。
    # ライブラリ側が径のままだと別スロットになる。ブルノーズの XML は触らない。
    if 'type="flat end mill"' not in tool_xml or 'tip-diameter=' in tool_xml:
        return tool_xml
    item = _library_tool_of(cam, source)
    if item is None:
        return tool_xml
    try:
        import json
        tip = (json.loads(item.toJson()).get('geometry') or {}).get('tip-diameter')
    except Exception:
        return tool_xml
    if tip is None or abs(float(tip)) < 1.0e-9:
        return tool_xml
    body = tool_xml.find('<body ')
    if body < 0:
        return tool_xml
    return tool_xml[:body + 6] + 'tip-diameter="{}" '.format(_xml_number(tip)) + tool_xml[body + 6:]


def _template_owner(parent):
    if hasattr(parent, 'createFromTemplateXML'):
        return parent
    setup = getattr(parent, 'parentSetup', None)
    if setup is not None and hasattr(setup, 'createFromTemplateXML'):
        return setup
    raise RuntimeError('テンプレートからトレースを作れません')


def _new_trace(parent, units, display_name, cam, source):
    # 工具の代入はライブラリを増やす。元工程の工具 XML を載せたトレースとして作ると、同じスロットを共有する。
    import adsk.cam
    tool_xml = _align_tool_xml(cam, source, _source_tool_xml(cam, source))
    shell_input = parent.operations.createInput('trace')
    shell_input.displayName = display_name
    shell_input.generationMode = adsk.cam.AutomaticGenerationModes.SkipGeneration
    _configure_trace(shell_input.parameters, units)
    started = time.perf_counter()
    shell = parent.operations.add(shell_input)
    try:
        trace_xml = cam.generateTemplateXML(shell)
    finally:
        shell.deleteMe()
    tag = trace_xml.find('<template ')
    tag_end = trace_xml.find('>', tag)
    if tag < 0 or tag_end < 0:
        raise RuntimeError('トレースのテンプレートを取り出せません')
    injected = trace_xml[:tag_end + 1] + tool_xml + trace_xml[tag_end + 1:]
    made = _template_owner(parent).createFromTemplateXML(injected)
    if not made:
        raise RuntimeError('トレースを作成できません')
    operation = made[0]
    if operation.name != display_name:
        operation.name = display_name
    try:
        operation.generationMode = adsk.cam.AutomaticGenerationModes.SkipGeneration
    except Exception:
        pass
    _progress('trace_add {:.3f}'.format(time.perf_counter() - started))
    return operation


def _sketch_by_name(root, name):
    for index in range(root.sketches.count):
        sketch = root.sketches.item(index)
        if sketch.name == name:
            return sketch
    return None


def _next_child(operation):
    children = operation.parent.children
    for index in range(children.count):
        child = children.item(index)
        if getattr(child, 'operationId', None) == operation.operationId:
            if index + 1 < children.count:
                return children.item(index + 1)
            return None
    return None


def _child_index(operation):
    children = operation.parent.children
    for index in range(children.count):
        child = children.item(index)
        if getattr(child, 'operationId', None) == operation.operationId:
            return index
    return None


def _generate(cam, operation):
    import adsk.core
    elapsed = 0.0
    generated = False
    for attempt in range(3):
        started = time.perf_counter()
        future = cam.generateToolpath(operation)
        while not future.isGenerationCompleted and time.perf_counter() - started < 300:
            adsk.doEvents()
            time.sleep(0.2)
        elapsed = time.perf_counter() - started
        generated = bool(future.isGenerationCompleted)
        if operation.isToolpathValid:
            return elapsed, generated
        message = operation.error or ''
        retry = ('Job File' in message) or (not operation.hasToolpath and not message)
        if not retry or attempt == 2:
            return elapsed, generated
        _progress('generate_retry ' + message)
        time.sleep(1.0)
        adsk.doEvents()
    return elapsed, generated


def _clear_curve_reference(operation):
    # 空の applyCurveSelections は Trace で拒否される。clear だけして参照を外す。
    import adsk.cam
    curves = adsk.cam.CadContours2dParameterValue.cast(operation.parameters.itemByName('curves').value)
    selections = curves.getCurveSelections()
    if selections.count:
        selections.clear()


def _detach_trace(existing):
    # 線を描く前に、古いトレースがスケッチを参照しない状態にする。
    saved_name = existing.name
    parent = existing.parent
    saved_index = _child_index(existing)
    next_child = _next_child(existing)
    next_id = None if next_child is None else next_child.operationId
    old_names = ['Plunge_trace_' + saved_name]
    attr = existing.attributes.itemByName('MFPlunge', 'sketchName')
    if attr is not None and attr.value:
        old_names.append(attr.value)
    try:
        _clear_curve_reference(existing)
        return {
            'operation': existing,
            'name': saved_name,
            'parent': parent,
            'index': saved_index,
            'next_id': next_id,
            'old_names': old_names,
            'detached': 'cleared',
        }
    except Exception as error:
        _progress('detach_clear_fail ' + str(error))
        # 消さず残す。あとで bind が曲線を差し替える。
        return {
            'operation': existing,
            'name': saved_name,
            'parent': parent,
            'index': saved_index,
            'next_id': next_id,
            'old_names': old_names,
            'detached': 'kept',
            'detach_error': str(error),
        }


def _draw_retract_sketch(design, setup, result):
    import adsk.core
    units = design.unitsManager
    root = design.rootComponent
    matrix = setup.workCoordinateSystem
    xform = _wcs_to_model_cm_xform(units, matrix)
    leftover = _sketch_by_name(root, '_Plunge_trace_building')
    if leftover is not None:
        leftover.deleteMe()
    sketch = root.sketches.add(root.xYConstructionPlane)
    sketch.name = '_Plunge_trace_building'
    # 線分追加中の再描画とプロファイル計算を抑える。結果の幾何は変えない。
    try:
        sketch.isVisible = False
    except Exception:
        pass
    try:
        sketch.isLightBulbOn = False
    except Exception:
        pass
    for name, value in (
        ('areProfilesShown', False),
        ('arePointsShown', False),
        ('areConstraintsShown', False),
        ('areDimensionsShown', False),
    ):
        try:
            setattr(sketch, name, value)
        except Exception:
            pass
    deferred = False
    defer_error = ''
    try:
        sketch.isComputeDeferred = True
        deferred = True
    except Exception as error:
        defer_error = str(error)
    lines = []
    model_starts = []
    sketch_lines = sketch.sketchCurves.sketchLines
    create_point = adsk.core.Point3D.create
    _progress('sketch_start {} deferred {}'.format(len(result['segments']), int(deferred)))
    draw_started = time.perf_counter()
    try:
        for row in result['segments']:
            start_x, start_y, start_z, end_x, end_y, end_z = row[:6]
            sx, sy, sz = xform(start_x, start_y, start_z)
            ex, ey, ez = xform(end_x, end_y, end_z)
            model_starts.append((sx, sy, sz))
            lines.append(sketch_lines.addByTwoPoints(
                create_point(sx, sy, sz),
                create_point(ex, ey, ez),
            ))
    finally:
        draw_sec = time.perf_counter() - draw_started
        solve_started = time.perf_counter()
        if deferred:
            sketch.isComputeDeferred = False
        solve_sec = time.perf_counter() - solve_started
    _progress('sketch_done {} draw {:.3f} solve {:.3f}'.format(len(lines), draw_sec, solve_sec))
    return sketch, lines, model_starts, deferred, defer_error


def _place_trace(setup, units, lines, plunge_feed, retract_feed, lift_feed, saved, trace_name, cam, source):
    inplace = False
    inplace_error = ''
    if saved is None or saved['operation'] is None:
        parent = setup if saved is None else saved['parent']
        name = trace_name if saved is None else saved['name']
        operation = _new_trace(parent, units, name, cam, source)
        feed_started = time.perf_counter()
        _apply_tool_feeds(operation, units, plunge_feed, retract_feed, lift_feed, source)
        _progress('trace_feeds {:.3f}'.format(time.perf_counter() - feed_started))
        count = _bind_curves(operation.parameters, lines)
        if count != len(lines):
            raise RuntimeError('曲線の数が合いません {} {}'.format(count, len(lines)))
        if saved is not None:
            if operation.name != saved['name']:
                operation.name = saved['name']
            if saved['next_id'] is not None:
                sibling = _find_operation_id_in(saved['parent'], saved['next_id'])
                if sibling is not None:
                    operation.moveBefore(sibling)
            if _child_index(operation) != saved['index']:
                _progress('index {} -> {}'.format(saved['index'], _child_index(operation)))
            inplace_error = saved.get('detach_error', '')
    else:
        # 既存工程は先に曲線を差し替える。曲線付きのフル configure は重いので送りだけ直す。
        count = _bind_curves(saved['operation'].parameters, lines)
        if count != len(lines):
            raise RuntimeError('曲線の数が合いません {} {}'.format(count, len(lines)))
        feed_started = time.perf_counter()
        # 工具の付け直しは曲線付きだと重い。初回作成時に付いている前提で送りだけ直す。
        _set_feed(saved['operation'].parameters, 'tool_feedExit', lift_feed)
        _set_feed(saved['operation'].parameters, 'tool_feedPlunge', plunge_feed)
        _set_feed(saved['operation'].parameters, 'tool_feedCutting', retract_feed)
        _copy_spindle(saved['operation'], source)
        _progress('trace_feeds {:.3f}'.format(time.perf_counter() - feed_started))
        operation = saved['operation']
        inplace = True
    return operation, inplace, inplace_error


def _start_generate(cam, operation):
    future = cam.generateToolpath(operation)
    alive = []
    for item in _pending_generations:
        try:
            if not item.isGenerationCompleted:
                alive.append(item)
        except Exception:
            continue
    alive.append(future)
    _pending_generations[:] = alive
    return future


def add_trace(
    design, cam, setup, result, source,
    plunge_feed=PLUNGE_FEED, retract_feed=RETRACT_FEED, lift_feed=TRACE_RAPID_LIFT,
    existing=None, notes=None, note_yellow=None, wait_for_toolpath=False, trace_name=None,
):
    # 参照を外してから逃げ線を描き、描き終わってからトレースを作り、生成は1回。
    import adsk.cam
    stages = {}
    started = time.perf_counter()
    saved = None
    if existing is not None:
        saved = _detach_trace(existing)
    stages['detach'] = time.perf_counter() - started
    _progress('detach {:.3f} {}'.format(stages['detach'], '' if saved is None else saved['detached']))
    started = time.perf_counter()
    sketch, lines, model_starts, deferred, defer_error = _draw_retract_sketch(design, setup, result)
    stages['sketch'] = time.perf_counter() - started
    root = design.rootComponent
    units = design.unitsManager
    old_names = [] if saved is None else saved['old_names']
    started = time.perf_counter()
    operation, inplace, inplace_error = _place_trace(
        setup, units, lines, plunge_feed, retract_feed, lift_feed, saved,
        OPERATION_NAME if trace_name is None else trace_name,
        cam, source,
    )
    for name in old_names:
        old = _sketch_by_name(root, name)
        if old is not None and old != sketch:
            old.deleteMe()
    sketch.name = 'Plunge_trace_' + operation.name
    sketch.isVisible = False
    stages['trace'] = time.perf_counter() - started
    if notes is None:
        notes = 'POINTS={} CHAINS={} DEDUP={} AIR={} NO_RETRACT={} MAX_OUT_MM={:.3f} BITE_MAX_MM={:.2f}'.format(
            result['points'],
            result['chains'],
            result['dedup'],
            result['air'],
            len(result['no_retract']),
            0.0 if result['max_excess'] is None else result['max_excess'][2],
            0.0 if result['bite_max'] is None else result['bite_max'][2],
        )
        note_yellow = bool(result['no_retract'] or result['edge_over'])
    operation.notes = notes
    operation.noteIconColor = (
        adsk.cam.NoteIconColors.Yellow if note_yellow else adsk.cam.NoteIconColors.Gray
    )
    _progress('generate_start wait {}'.format(int(wait_for_toolpath)))
    started = time.perf_counter()
    async_started = False
    if wait_for_toolpath:
        elapsed, generated = _generate(cam, operation)
    else:
        future = _start_generate(cam, operation)
        elapsed = time.perf_counter() - started
        generated = bool(future.isGenerationCompleted)
        async_started = True
    stages['generate'] = elapsed
    _progress('generate_done {:.3f} async {}'.format(elapsed, int(async_started)))
    error = operation.error if operation.hasError else ''
    warning = operation.warning or ''
    return {
        'operation': operation,
        'name': operation.name,
        'sketch': sketch.name,
        'lines': len(lines),
        'generated': generated,
        'seconds': elapsed,
        'has_toolpath': bool(operation.hasToolpath),
        'valid': bool(operation.isToolpathValid),
        'error': error,
        'warning': warning,
        'model_starts_cm': model_starts,
        'inplace': inplace,
        'inplace_error': inplace_error,
        'plunge_id': operation.operationId,
        'child_index': _child_index(operation),
        'stages': stages,
        'async': async_started,
        'compute_deferred': deferred,
        'defer_error': defer_error,
        'detached': '' if saved is None else saved['detached'],
    }


def _find_operation_id_in(container, operation_id):
    operations = container.operations
    for index in range(operations.count):
        operation = operations.item(index)
        if operation.operationId == operation_id:
            return operation
    folders = getattr(container, 'folders', None)
    if folders is not None:
        for index in range(folders.count):
            found = _find_operation_id_in(folders.item(index), operation_id)
            if found is not None:
                return found
    return None


def find_operation_by_id(cam, operation_id):
    wanted = int(operation_id)
    for index in range(cam.setups.count):
        found = _find_operation_id_in(cam.setups.item(index), wanted)
        if found is not None:
            return found
    return None


def has_plunge_record(operation):
    try:
        names = operation.attributes.groupNames
    except Exception:
        return False
    if not names:
        return False
    return 'MFPlunge' in list(names)


def read_attributes(operation):
    grouped = operation.attributes.itemsByGroup('MFPlunge')
    values = {}
    if not grouped:
        return values
    if hasattr(grouped, 'count') and hasattr(grouped, 'item'):
        items = [grouped.item(index) for index in range(grouped.count)]
    else:
        items = list(grouped)
    for attr in items:
        values[attr.name] = attr.value
    return values


def write_attributes(operation, values):
    try:
        grouped = operation.attributes.itemsByGroup('MFPlunge')
    except Exception:
        grouped = None
    if grouped:
        if hasattr(grouped, 'count') and hasattr(grouped, 'item'):
            items = [grouped.item(index) for index in range(grouped.count)]
        else:
            items = list(grouped)
        for attr in items:
            attr.deleteMe()
    for name, value in values.items():
        operation.attributes.add('MFPlunge', name, str(value))


def tool_diameter_mm(tool, units):
    import adsk.cam
    parameter = tool.parameters.itemByName('tool_diameter')
    centimeters = adsk.cam.FloatParameterValue.cast(parameter.value).value
    return units.convert(centimeters, 'cm', 'mm')


def parameter_number(owner, name):
    import adsk.cam
    parameter = owner.parameters.itemByName(name)
    if parameter is None:
        raise _user_error('parameter_missing', name=name)
    return float(adsk.cam.FloatParameterValue.cast(parameter.value).value)


def stock_box_mm(setup, units):
    box = []
    for name in ('stockXLow', 'stockXHigh', 'stockYLow', 'stockYHigh'):
        box.append(units.convert(parameter_number(setup, name), 'cm', 'mm'))
    return tuple(box)


def is_pocket2d(operation):
    return (operation.strategy or '') == POCKET_STRATEGY


def is_contour2d(operation):
    return (operation.strategy or '') == CONTOUR_STRATEGY


def is_slot2d(operation):
    return (operation.strategy or '') == 'slot'


def is_adaptive(operation):
    return 'adaptive' in (operation.strategy or '').lower()


def is_adaptive3d(operation):
    # 3D負荷制御。2D負荷制御（adaptive2d）は含めない。
    return (operation.strategy or '') == 'adaptive'


def is_adaptive2d(operation):
    return (operation.strategy or '') == 'adaptive2d'


def is_parallel3d(operation):
    return (operation.strategy or '') == 'parallel'


def is_spiral3d(operation):
    # 通常のスパイラル。内→外も外→内も同じ strategy。モーフィングスパイラルは morphed_spiral で、ここには含めない。
    return (operation.strategy or '') == 'spiral'


def is_morphed_spiral3d(operation):
    return (operation.strategy or '') == 'morphed_spiral'


def is_radial3d(operation):
    return (operation.strategy or '') == 'radial'


def is_trace_strategy(operation):
    # 出力も入力も Fusion の Trace。strategy は path3d。古い表記の trace も受ける。
    return (operation.strategy or '') in ('path3d', 'trace')


def is_trace_source(operation):
    # MFPlunge 付きはアドインの出力。編集対象であり、新規変換の元工程ではない。
    return is_trace_strategy(operation) and not has_plunge_record(operation)


def is_experimental_3d(operation):
    return (
        is_adaptive3d(operation) or is_parallel3d(operation) or is_spiral3d(operation)
        or is_morphed_spiral3d(operation) or is_radial3d(operation)
    )


def is_supported(operation):
    return (
        is_pocket2d(operation) or is_contour2d(operation) or is_adaptive2d(operation)
        or is_slot2d(operation) or is_experimental_3d(operation) or is_trace_source(operation)
    )


def finish_inputs_available(operation):
    # 輪郭は最終深さの水平移動がすべて仕上げ。ポケットは仕上げパスがオンのときだけ。
    import adsk.cam
    if is_contour2d(operation):
        return True
    if not is_pocket2d(operation):
        return False
    parameter = operation.parameters.itemByName('doFinishingPasses')
    if parameter is None:
        return False
    value = adsk.cam.BooleanParameterValue.cast(parameter.value)
    return bool(value and value.value)


def compensation_yaw(operation):
    # 工具が経路の左なら壁は右。進行方向から反時計回り +135°。右なら −135°。
    import adsk.cam
    parameter = operation.parameters.itemByName('compensation')
    if parameter is None:
        return None, '', ''
    choice = adsk.cam.ChoiceParameterValue.cast(parameter.value)
    value = '' if choice is None else str(choice.value)
    if value == 'left':
        return 135.0, 'compensation', value
    if value == 'right':
        return -135.0, 'compensation', value
    return None, 'compensation', value


def compute_watch_begin():
    global _compute_handler
    import adsk.core
    _compute_ids.clear()

    class Handler(adsk.core.ApplicationCommandEventHandler):
        def notify(self, args):
            try:
                _compute_ids.append(args.commandId or '')
            except Exception:
                _compute_ids.append('?')

    _compute_handler = Handler()
    adsk.core.Application.get().userInterface.commandStarting.add(_compute_handler)


def compute_watch_end():
    global _compute_handler
    import adsk.core
    if _compute_handler is not None:
        try:
            adsk.core.Application.get().userInterface.commandStarting.remove(_compute_handler)
        except Exception:
            pass
        _compute_handler = None
    ids = list(_compute_ids)
    interesting = [
        item for item in ids
        if ('ompute' in item) or ('ketch' in item) or ('enerate' in item) or ('Toolpath' in item)
    ]
    return {'commands': len(ids), 'interesting': interesting, 'sample': ids[:30]}


def completion_message(outcome):
    parts = []
    if outcome.get('warning_text'):
        parts.append(outcome['warning_text'])
    if outcome.get('no_retract'):
        parts.append(i18n.t('no_retract_points', count=outcome['no_retract']))
    if not parts:
        parts.append(i18n.t('converted'))
    return '\n'.join(parts)


def _role_segments(result, role, limit):
    found = []
    for row in result['segments']:
        if len(row) >= 8 and row[7] == role:
            found.append(tuple(row[:7]))
            if len(found) >= limit:
                break
    return found


def _first_role_segment(result, role):
    found = _role_segments(result, role, 1)
    return None if not found else found[0]


def _point_segment_distance(px, py, ax, ay, bx, by):
    dx = bx - ax
    dy = by - ay
    length2 = dx * dx + dy * dy
    if length2 < 1.0e-12:
        return math.hypot(px - ax, py - ay)
    ratio = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / length2))
    return math.hypot(px - (ax + ratio * dx), py - (ay + ratio * dy))


def _model_point_to_wcs_mm(point, units, inverse):
    import adsk.core
    millimeters = adsk.core.Point3D.create(
        units.convert(point.x, 'cm', 'mm'),
        units.convert(point.y, 'cm', 'mm'),
        units.convert(point.z, 'cm', 'mm'),
    )
    millimeters.transformBy(inverse)
    return (millimeters.x, millimeters.y)


def _boundary_xy(operation, units, matrix):
    import adsk.cam
    import adsk.core
    import adsk.fusion
    inverse = matrix.copy()
    inverse.invert()
    points = []
    for name in ('pockets', 'contours'):
        parameter = operation.parameters.itemByName(name)
        if parameter is None:
            continue
        try:
            if not parameter.isEnabled:
                continue
        except Exception:
            pass
        value = adsk.cam.CadContours2dParameterValue.cast(parameter.value)
        if value is None:
            continue
        selections = value.getCurveSelections()
        for index in range(selections.count):
            for entity in selections.item(index).inputGeometry:
                edge = adsk.fusion.BRepEdge.cast(entity)
                if edge is None:
                    continue
                evaluator = edge.evaluator
                ok, start, end = evaluator.getParameterExtents()
                if not ok:
                    continue
                count = max(2, int(edge.length / 0.05))
                points.append(None)
                for step in range(count + 1):
                    param = start + (end - start) * step / float(count)
                    ok, point = evaluator.getPointAtParameter(param)
                    if ok:
                        points.append(_model_point_to_wcs_mm(point, units, inverse))
    return points


def _min_wall_distance(x, y, boundary):
    best = None
    previous = None
    for point in boundary:
        if point is None or previous is None:
            previous = point
            continue
        if math.hypot(point[0] - previous[0], point[1] - previous[1]) > 2.0:
            previous = point
            continue
        distance = _point_segment_distance(x, y, previous[0], previous[1], point[0], point[1])
        if best is None or distance < best:
            best = distance
        previous = point
    return best


def finish_wall_report(operation, units, matrix, result, tool_r):
    try:
        boundary = _boundary_xy(operation, units, matrix)
        real = [point for point in boundary if point is not None]
        if len(real) < 2:
            return {'checked': False, 'reason': '壁の曲線が取れません'}
        hits = 0
        worst = None
        checked = 0
        for row in result['segments']:
            if len(row) < 8 or row[7] != 'finish':
                continue
            x, y, _z, ex, ey = row[0], row[1], row[2], row[3], row[4]
            local = None
            for step in range(5):
                ratio = step / 4.0
                distance = _min_wall_distance(x + (ex - x) * ratio, y + (ey - y) * ratio, boundary)
                if distance is None:
                    continue
                if local is None or distance < local:
                    local = distance
            if local is None:
                continue
            checked += 1
            if local < tool_r - 0.3 - 1.0e-6:
                hits += 1
            if worst is None or local < worst:
                worst = local
        side = ''
        nearest = None
        first = result.get('first_finish')
        if first is not None:
            x, y, tx, ty = first
            nearest_point = None
            nearest_distance = None
            for point in real:
                distance = math.hypot(point[0] - x, point[1] - y)
                if nearest_distance is None or distance < nearest_distance:
                    nearest_point = point
                    nearest_distance = distance
            if nearest_point is not None:
                cross = tx * (nearest_point[1] - y) - ty * (nearest_point[0] - x)
                side = 'left' if cross > 0 else 'right'
                nearest = nearest_distance
        return {
            'checked': True,
            'hits': hits,
            'checked_lines': checked,
            'min_clearance_mm': worst,
            'limit_mm': tool_r - 0.3,
            'wall_side': side,
            'nearest_mm': nearest,
        }
    except Exception as error:
        return {'checked': False, 'reason': str(error)}


def wait_generation(cam, operation, timeout=90):
    # コマンドが待たずに返したあと、アイドルで生成が進むかを見る。進まなければここで待つ。
    import adsk
    started = time.perf_counter()
    while time.perf_counter() - started < timeout:
        if operation.isToolpathValid:
            return time.perf_counter() - started, True, False, ''
        error = operation.error or ''
        if operation.hasError and error and 'Job File' not in error and operation.hasToolpath:
            return time.perf_counter() - started, False, False, error
        adsk.doEvents()
        time.sleep(0.2)
    _progress('async_timeout {:.3f}'.format(time.perf_counter() - started))
    retry_started = time.perf_counter()
    _generate(cam, operation)
    _progress('async_retry {:.3f}'.format(time.perf_counter() - retry_started))
    return time.perf_counter() - started, bool(operation.isToolpathValid), True, operation.error or ''


def convert_operation(
    design, cam, source, forward_mm, length_mm, angle_deg, existing=None,
    finish_step_mm=1.0, finish_option=False, finish_yaw_deg=135.0, wait_for_toolpath=False,
    extend_start=False, predrill=None,
):
    # ダンプ、点化、逃げ線、トレース、元工程の抑制。existing があれば同じ工程を置き換える。
    # executePreview からは呼ばない。プレビューの変換時間は 0。
    import os
    wall = time.perf_counter()
    stages = {'preview': 0.0}
    made = None
    compute_watch_begin()
    try:
        made = _convert_operation(
            design, cam, source, forward_mm, length_mm, angle_deg, existing,
            finish_step_mm, finish_option, finish_yaw_deg, wait_for_toolpath, stages, wall,
            extend_start, predrill,
        )
        return made
    finally:
        stages['compute'] = compute_watch_end()
        stages['total'] = time.perf_counter() - wall
        if made is not None:
            made['stages'] = stages
            made['compute'] = stages['compute']
            made['elapsed'] = stages['total']
        _progress('TIMING ' + ' '.join(
            '{}={:.3f}'.format(key, stages[key])
            for key in (
                'preview', 'holes', 'dump', 'unsuppress', 'regen', 'post',
                'sample', 'excess', 'bite', 'model',
                'detach', 'sketch', 'trace', 'generate', 'total',
            )
            if key in stages and isinstance(stages[key], (int, float))
        ))
        _progress('COMPUTE {}'.format(stages.get('compute')))


def _convert_operation(
    design, cam, source, forward_mm, length_mm, angle_deg, existing,
    finish_step_mm, finish_option, finish_yaw_deg, wait_for_toolpath, stages, wall,
    extend_start=False, predrill=None,
):
    import os
    if source is None:
        raise _user_error('no_source')
    if not is_supported(source):
        raise _user_error('unsupported')
    if forward_mm <= 0 or (finish_option and finish_step_mm <= 0):
        raise _user_error('steps_positive')
    if angle_deg < 10.0 - 1.0e-6 or angle_deg > 90.0 + 1.0e-6:
        raise _user_error('retract_angle_error')
    units = design.unitsManager
    setup = source.parentSetup
    tool = document_tool(cam, source.tool)
    if tool is None:
        raise _user_error('no_source_tool')
    diameter = tool_diameter_mm(tool, units)
    if diameter <= 0:
        raise _user_error('no_diameter')
    if length_mm <= 0 or length_mm > diameter / 2.0 + 1.0e-6:
        raise _user_error('retract_length_error', radius='{:.1f}'.format(diameter / 2.0))
    plunge_feed = parameter_number(source, 'tool_feedPlunge')
    box = stock_box_mm(setup, units)
    auto_yaw, yaw_param, yaw_value = compensation_yaw(source)
    used_yaw = float(finish_yaw_deg)
    finish_all = is_contour2d(source)
    finish_mode = bool(finish_option)
    hole_started = time.perf_counter()
    drill_diameter = None
    try:
        drilled, drill_diameter = drill_operation_holes(cam, predrill, units)
    except Exception as error:
        _progress('holes_fail {}'.format(getattr(error, 'i18n_key', type(error).__name__)))
        drilled = []
        drill_diameter = None
    stages['holes'] = time.perf_counter() - hole_started
    size_warning = predrill_size_warning(drill_diameter, diameter)
    if size_warning:
        _progress('PREDRILL_SMALL drill={:.2f} tool={:.2f}'.format(float(drill_diameter), float(diameter)))
    _progress('dump_start {}'.format(source.name))
    started = time.perf_counter()
    folder = os.path.join(os.environ.get('TEMP', '.'), 'plunge_dialog_dump')
    post_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'plunge_path_dump.cps')
    csv_path = dump_pocket(cam, source, 'src{}'.format(source.operationId), folder, post_path)
    stages['dump'] = time.perf_counter() - started
    dump_timing = getattr(dump_pocket, 'last_timing', {})
    for key in ('unsuppress', 'regen', 'post'):
        if key in dump_timing:
            stages[key] = dump_timing[key]
    stages['regenerated'] = bool(dump_timing.get('regenerated'))
    moves = load_moves(csv_path)
    _progress('dump_moves {}'.format(len(moves)))
    settings = PathSettings(
        diameter, forward_mm, length_mm, angle_deg,
        finish_pitch=finish_step_mm, finish_yaw=used_yaw, finish_all=finish_all, finish_mode=finish_mode,
        extend_start=bool(extend_start),
    )
    settings.holes = tuple(drilled)
    settings.hole_retract = bool(
        drilled and drill_diameter is not None and drill_diameter + 1.0e-6 >= diameter
    )
    adaptive = is_adaptive3d(source)
    adaptive2d = is_adaptive2d(source)
    parallel = is_parallel3d(source)
    spiral = is_spiral3d(source)
    morphed = is_morphed_spiral3d(source)
    radial = is_radial3d(source)
    follow = is_trace_source(source)
    surface = parallel or spiral or morphed or radial or follow
    stacked = adaptive or adaptive2d or surface
    if radial:
        settings.dedup = RADIAL_DEDUP
    model_hit = None
    extend_hit = None
    trace_name = SLOT_TRACE_NAME if is_slot2d(source) else OPERATION_NAME
    if extend_start:
        extend_hit = make_extend_hit(design, setup, units)
        _progress('extend_targets model {} fixture {}'.format(
            extend_hit.stats['models'], extend_hit.stats['fixtures'],
        ))
    if stacked:
        if follow:
            trace_name = TRACE_TRACE_NAME
        elif spiral:
            trace_name = SPIRAL_TRACE_NAME
        elif parallel:
            trace_name = PARALLEL_TRACE_NAME
        elif morphed:
            trace_name = MORPHED_TRACE_NAME
        elif radial:
            trace_name = RADIAL_TRACE_NAME
        elif adaptive2d:
            trace_name = ADAPTIVE2D_TRACE_NAME
        else:
            trace_name = ADAPTIVE_TRACE_NAME
        model_hit = make_model_hit(design, setup, units)
        _progress('model_bodies {} {}'.format(model_hit.stats['bodies'], model_hit.stats['error'] or 'ok'))
        result = analyze_adaptive_moves(
            moves, box, settings, model_hit=model_hit, surface=surface, full_bite=True,
            extend_hit=extend_hit, follow=follow,
        )
        _progress('model_rays {} hits {} turned {} straight {} downhill {}'.format(
            model_hit.stats['rays'], model_hit.stats['hits'],
            result.get('turned'), result.get('straight_up'), result.get('downhill_straight'),
        ))
    else:
        result = analyze_moves(moves, box, settings, debug_engagement=DEBUG_ENGAGEMENT, extend_hit=extend_hit)
    stages['sample'] = result['stage_sample']
    stages['excess'] = result['sweep_sec']
    stages['bite'] = result['bite_sec']
    stages['model'] = result.get('model_sec') or 0.0
    _progress('points {} rough {} finish {} no_retract {} air {} air_inside {}'.format(
        result['points'], result['rough_points'], result['finish_points'], len(result['no_retract']),
        result.get('air'), result.get('air_inside'),
    ))
    if stacked:
        _progress('bite_all over {} max {} ratio {} bite_sec {:.3f}'.format(
            int(result.get('bite_over') or 0),
            None if result.get('bite_all_max') is None else round(result['bite_all_max'][3], 3),
            BITE_LIMIT_RATIO,
            result.get('bite_sec') or 0,
        ))
        for ratio, stat in sorted((result.get('bite_ratios') or {}).items()):
            _progress('bite_ratio {:.1f} over {} start {} mid {} max {:.3f}'.format(
                ratio, stat['over'], stat['starts'], stat['mid'], stat['max'],
            ))
    if not result['segments']:
        raise _user_error('no_plunge_points')
    probe = wcs_mm_to_model_cm(
        units,
        result['segments'][0][0],
        result['segments'][0][1],
        result['segments'][0][2],
        setup.workCoordinateSystem,
    )
    bounds = design.rootComponent.boundingBox
    # 上側の 1 mm は単位の取り違えを止める。下側は突き抜けでモデルより下に出るので 10 mm まで見る。
    if probe[2] < bounds.minPoint.z - 1.0 or probe[2] > bounds.maxPoint.z + 0.1:
        raise _user_error('z_outside', z='{:.3f}'.format(probe[2]))
    warnings = []
    if forward_mm >= diameter * 0.25 - 1.0e-6:
        warnings.append(i18n.t('pitch_warning'))
    lead_breaks = result.get('lead_breaks') or []
    lead_over = sum(1 for _x, _y, _amount, over in lead_breaks if over)
    if lead_over:
        warnings.append(i18n.t('lead_edge_warning'))
    finish_up = int(result.get('finish_up') or 0)
    if finish_up:
        warnings.append(i18n.t('finish_up', count=finish_up))
    bite_over = int(result.get('bite_over') or 0)
    bite_all = result.get('bite_all_max')
    bite_all_mm = 0.0 if not bite_all else bite_all[3]
    if (adaptive or surface) and bite_over:
        warnings.append(i18n.t(
            'bite_span',
            count=bite_over,
            max='{:.1f}'.format(bite_all_mm),
            forward='{:.2f}'.format(forward_mm),
        ))
    if size_warning:
        warnings.append(size_warning)
    warning = '\n'.join(warnings)
    no_retract = len(result['no_retract'])
    bite = 0.0 if result['bite_max'] is None else result['bite_max'][2]
    note_lines = [
        'POINTS={} ROUGH={} FINISH={} NO_RETRACT={} FINISH_UP={} HOLE_UP={} BITE_NOPRED_MM={:.2f} FORWARD_MM={:.3f} L_MM={:.3f} THETA_DEG={:.1f} FINISH_MM={:.3f} YAW={:.1f}'.format(
            result['points'], result['rough_points'], result['finish_points'], no_retract, finish_up,
            int(result.get('hole_up') or 0), bite,
            forward_mm, length_mm, angle_deg, finish_step_mm, used_yaw,
        )
    ]
    if lead_breaks:
        lead_bite = max(item[2] for item in lead_breaks)
        note_lines.append('LEAD_BREAK={} LEAD_BITE_MAX_MM={:.2f} LEAD_EDGE_OVER={}'.format(
            len(lead_breaks), lead_bite, lead_over,
        ))
    if warning:
        note_lines.append(warning)
    if stacked:
        note_lines.append(
            'SURFACE SAMPLED={} STACK_REMOVED={} AIR={} SAME={} TURNED={} MODEL_TURNED={} STRAIGHT={} DOWNHILL={} DOWNHILL_STRAIGHT={}'.format(
                result.get('sampled'), result.get('stacked_removed'), result.get('air'),
                result.get('same_retract'), result.get('turned'), result.get('model_turned'),
                result.get('straight_up'), result.get('downhill'), result.get('downhill_straight'),
            )
        )
        if bite_over:
            pass
        else:
            note_lines.append(i18n.t(
                'bite_within',
                max='{:.2f}'.format(bite_all_mm),
                forward='{:.2f}'.format(forward_mm),
            ))
    if extend_start:
        stopped = result.get('extend_stopped') or {}
        stopped_text = i18n.t('extend_none') if not stopped else ' '.join(
            '{} {}'.format(_note_reason(name), count) for name, count in stopped.items()
        )
        note_lines.append(
            'EXTEND CHAINS={} ADDED={} KEPT={} AIR={} STOPPED={}'.format(
                int(result.get('extend_chains') or 0),
                int(result.get('extend_points') or 0),
                int(result.get('extend_kept') or 0),
                int(result.get('extend_air') or 0),
                stopped_text,
            )
        )
    notes = '\n'.join(note_lines)
    made = add_trace(
        design, cam, setup, result, source,
        plunge_feed=plunge_feed,
        retract_feed=RETRACT_FEED,
        lift_feed=TRACE_RAPID_LIFT,
        existing=existing,
        notes=notes,
        note_yellow=bool(warning or no_retract),
        wait_for_toolpath=wait_for_toolpath,
        trace_name=trace_name,
    )
    for key, value in made.get('stages', {}).items():
        stages[key] = value
    operation = made['operation']
    source.isSuppressed = True
    write_attributes(operation, {
        'method': 'path',
        'sourceName': source.name,
        'sourceId': source.operationId,
        'forwardMm': '{:.4f}'.format(forward_mm),
        'retractLengthMm': '{:.4f}'.format(length_mm),
        'retractAngleDeg': '{:.4f}'.format(angle_deg),
        'finishOption': '1' if finish_option else '0',
        'extendStart': '1' if extend_start else '0',
        'predrillName': '' if predrill is None else predrill.name,
        'predrillId': '' if predrill is None else predrill.operationId,
        'finishStepMm': '{:.4f}'.format(finish_step_mm),
        'finishYawDeg': '{:.4f}'.format(used_yaw),
        'finishYawParam': yaw_param,
        'finishYawValue': yaw_value,
        'plungeFeed': '{:.4f}'.format(plunge_feed),
        'retractFeed': '{:.4f}'.format(RETRACT_FEED),
        'liftFeed': '{:.4f}'.format(TRACE_RAPID_LIFT),
        'toolDiameterMm': '{:.4f}'.format(diameter),
        'noRetract': no_retract,
        'pointCount': result['points'],
        'roughPoints': result['rough_points'],
        'finishPoints': result['finish_points'],
        'biteMaxMm': '{:.4f}'.format(bite),
        'sketchName': made['sketch'],
    })
    try:
        step = parameter_number(source, 'maximumStepover')
        made['step_mm'] = units.convert(step, 'cm', 'mm')
    except Exception:
        made['step_mm'] = None
    made['notes'] = operation.notes
    made['warning_text'] = warning
    made['message'] = ''
    made['points'] = result['points']
    made['rough_points'] = result['rough_points']
    made['finish_points'] = result['finish_points']
    made['finish_pitch_min'] = result['finish_pitch_min']
    made['finish_pitch_max'] = result['finish_pitch_max']
    made['finish_no_retract'] = result['finish_no_retract']
    made['finish_up'] = finish_up
    made['hole_up'] = int(result.get('hole_up') or 0)
    made['first_up'] = int(result.get('first_up') or 0)
    made['no_retract'] = no_retract
    made['bite_max'] = bite
    made['plunge_feed'] = plunge_feed
    made['source_suppressed'] = bool(source.isSuppressed)
    made['source_id'] = source.operationId
    made['source_name'] = source.name
    made['final_z'] = result['final_z']
    made['finish_yaw'] = used_yaw
    made['finish_option'] = bool(finish_option)
    made['yaw_param'] = yaw_param
    made['yaw_value'] = yaw_value
    made['auto_yaw'] = auto_yaw
    made['first_finish'] = result['first_finish']
    made['first_retract'] = _first_role_segment(result, 'finish')
    made['finish_retracts'] = _role_segments(result, 'finish', 3)
    made['first_segments'] = [tuple(row[:6]) for row in result['segments'][:3]]
    made['sampled'] = result.get('sampled')
    made['stacked_removed'] = result.get('stacked_removed')
    made['air'] = result.get('air')
    made['air_inside'] = result.get('air_inside')
    made['extend_chains'] = int(result.get('extend_chains') or 0)
    made['extend_points'] = int(result.get('extend_points') or 0)
    made['extend_kept'] = int(result.get('extend_kept') or 0)
    made['extend_air'] = int(result.get('extend_air') or 0)
    made['extend_stopped'] = result.get('extend_stopped') or {}
    made['extend_start'] = bool(extend_start)
    made['bite_cloud'] = result.get('bite_cloud') or []
    made['holes'] = drilled
    made['level_before'] = result.get('level_before')
    made['level_after'] = result.get('level_after')
    made['model_turned'] = result.get('model_turned')
    made['straight_up'] = result.get('straight_up')
    made['model_straight'] = result.get('model_straight')
    made['straight_levels'] = result.get('straight_levels')
    made['same_retract'] = result.get('same_retract')
    made['turned'] = result.get('turned')
    made['downhill'] = result.get('downhill')
    made['downhill_straight'] = result.get('downhill_straight')
    made['edge_over'] = result.get('edge_over')
    made['no_pred_count'] = len(result.get('no_pred') or [])
    made['bite_over'] = bite_over
    made['bite_all_max'] = bite_all
    made['bite_top'] = result.get('bite_top') or []
    made['bite_ratios'] = result.get('bite_ratios') or {}
    made['near_y0'] = result.get('near_y0')
    made['near_y0_over'] = result.get('near_y0_over')
    made['near_y0_max'] = result.get('near_y0_max')
    nopred_over = [item for item in (result.get('no_pred') or []) if item[3]]
    made['nopred_bite_max'] = None if result.get('bite_max') is None else result['bite_max'][2]
    made['nopred_over'] = len(nopred_over)
    if model_hit is not None:
        made['model_stats'] = dict(model_hit.stats)
    if stacked:
        made['wall'] = {'checked': False, 'reason': '3Dの試験では輪郭の壁判定は使わない'}
    else:
        made['wall'] = finish_wall_report(source, units, setup.workCoordinateSystem, result, diameter / 2.0)
    made['message'] = completion_message(made)
    made['stages'] = stages
    _progress('convert_done valid {} id {} index {}'.format(
        int(made['valid']), made['plunge_id'], made['child_index'],
    ))
    return made


def _remove_existing_trace(cam, design):
    _setup, operation = _find_operation(cam, OPERATION_NAME)
    if operation is not None:
        operation.deleteMe()
    sketches = []
    root = design.rootComponent
    for index in range(root.sketches.count):
        sketch = root.sketches.item(index)
        if sketch.name.startswith('Plunge_trace_') or sketch.name.startswith('_Plunge_trace'):
            sketches.append(sketch)
    for sketch in sketches:
        sketch.deleteMe()


def _contour_z_cm(operation):
    import adsk.cam
    contour = adsk.cam.CadContours2dParameterValue.cast(operation.parameters.itemByName('pockets').value)
    selection = contour.getCurveSelections().item(0)
    lowest = None
    for entity in selection.inputGeometry:
        point = entity.startVertex.geometry
        if lowest is None or point.z < lowest:
            lowest = point.z
    return lowest


def _pocket_floor_cm(operation):
    # 輪郭の Z に、床に残す垂直取り代を足した高さがツールパスの最終深さ。
    import adsk.cam
    leave = adsk.cam.FloatParameterValue.cast(
        operation.parameters.itemByName('verticalStockToLeave').value
    ).value
    return _contour_z_cm(operation) + leave


def _tip_angle_deg(tool):
    # 工具の先端角。度で入っていることも、ラジアンのこともある。
    import adsk.cam
    parameter = tool.parameters.itemByName('tool_tipAngle')
    if parameter is None:
        return None
    value = adsk.cam.FloatParameterValue.cast(parameter.value)
    if value is None:
        return None
    raw = float(value.value)
    if raw <= 0.0:
        return None
    if raw <= 2.0 * math.pi + 0.01:
        return math.degrees(raw)
    return raw


def _cone_height_mm(diameter_mm, angle_deg):
    # 先端角が無いときは 90° とみなして、肩を浅い側に上げる。
    if angle_deg is None or angle_deg <= 1.0 or angle_deg >= 179.0:
        angle_deg = 90.0
    tangent = math.tan(math.radians(angle_deg / 2.0))
    if tangent < 1.0e-6:
        return diameter_mm / 2.0
    return (diameter_mm / 2.0) / tangent


def drill_operation_holes(cam, operation, units):
    # 選んだ穴あけ工程だけ。未選択なら穴は引かない。
    import os
    if operation is None:
        _progress('PREDRILL none')
        return [], None
    if operation.isSuppressed:
        raise _user_error('predrill_suppressed')
    if 'drill' not in (operation.strategy or '').lower():
        raise _user_error('not_drill')
    if operation.tool is None:
        raise _user_error('predrill_no_tool')
    diameter = tool_diameter_mm(operation.tool, units)
    angle = _tip_angle_deg(operation.tool)
    assumed = angle is None or angle <= 1.0 or angle >= 179.0
    cone = _cone_height_mm(diameter, angle)
    post_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'plunge_path_dump.cps')
    folder = os.path.join(os.environ.get('TEMP', '.'), 'plunge_dialog_dump')
    csv_path = dump_pocket(cam, operation, 'drill{}'.format(operation.operationId), folder, post_path)
    cycles = [move for move in load_moves(csv_path) if move['type'] == 'cycle']
    if not cycles:
        raise _user_error('no_cycle')
    holes = []
    for move in cycles:
        tip = move['z1']
        top = move['z0'] if move['z0'] is not None else tip
        if tip is None or move['x1'] is None or move['y1'] is None:
            continue
        bottom = tip + cone
        if top < bottom:
            top = bottom
        hole = (move['x1'], move['y1'], diameter / 2.0, top, bottom)
        holes.append(hole)
        _progress('HOLE {} {} xy {:.3f} {:.3f} top {:.3f} shoulder {:.3f} tip {:.3f} d {:.3f} angle {} cone {:.3f}'.format(
            operation.name, operation.strategy, hole[0], hole[1], top, bottom, tip, diameter,
            'unknown' if assumed else '{:.1f}'.format(angle), cone,
        ))
    _progress('PREDRILL {} d {:.3f} holes {}'.format(operation.name, diameter, len(holes)))
    return holes, diameter


def dump_pocket(cam, operation, program_name, folder, post_path):
    # 抑制中はツールパスが消え、ポストは初期化に失敗する。
    # 有効なパスが残っていれば再生成しない。無ければ作ってからポストし、抑制に戻す。
    import os
    import adsk.core
    import adsk.cam
    timing = {'unsuppress': 0.0, 'regen': 0.0, 'post': 0.0, 'regenerated': False}
    started = time.perf_counter()
    was_suppressed = bool(operation.isSuppressed)
    if was_suppressed:
        operation.isSuppressed = False
    timing['unsuppress'] = time.perf_counter() - started
    try:
        if not (operation.hasToolpath and operation.isToolpathValid):
            timing['regenerated'] = True
            started = time.perf_counter()
            future = cam.generateToolpath(operation)
            while not future.isGenerationCompleted and time.perf_counter() - started < 180:
                adsk.doEvents()
                time.sleep(0.2)
            timing['regen'] = time.perf_counter() - started
            if operation.hasError or not operation.hasToolpath:
                raise RuntimeError(operation.error or i18n.t('no_toolpath'))
        os.makedirs(folder, exist_ok=True)
        started = time.perf_counter()
        post = adsk.cam.PostProcessInput.create(
            program_name, post_path, folder, adsk.cam.PostOutputUnitOptions.MillimetersOutput,
        )
        post.isOpenInEditor = False
        cam.postProcess(operation, post)
        timing['post'] = time.perf_counter() - started
    finally:
        dump_pocket.last_timing = timing
        if was_suppressed:
            operation.isSuppressed = True
    _progress('dump_timing unsuppress {:.3f} regen {:.3f} post {:.3f} regenerated {}'.format(
        timing['unsuppress'], timing['regen'], timing['post'], int(timing['regenerated']),
    ))
    return os.path.join(folder, program_name + '.csv')


def _find_operation(cam, name):
    for setup_index in range(cam.setups.count):
        setup = cam.setups.item(setup_index)
        for op_index in range(setup.operations.count):
            operation = setup.operations.item(op_index)
            if operation.name == name:
                return setup, operation
    return None, None


def run(_context):
    import adsk.cam
    import adsk.core
    import adsk.fusion

    import os
    app = adsk.core.Application.get()
    original = app.activeDocument
    temp = os.environ.get('TEMP') or os.environ.get('TMP') or '.'
    root = os.path.join(temp, 'plunge_path_dump')
    log = open(os.path.join(temp, 'plunge_wcs_fix.txt'), 'w', encoding='utf-8')
    for index in range(app.documents.count):
        document = app.documents.item(index)
        label = 'closed' if '閉' in document.name else 'open'
        expected = '2D Offset Roughing1' if label == 'closed' else '2D Offset Roughing2'
        document.activate()
        design = adsk.fusion.Design.cast(document.products.itemByProductType('DesignProductType'))
        cam = adsk.cam.CAM.cast(document.products.itemByProductType('CAMProductType'))
        setup, pocket = _find_operation(cam, expected)
        if pocket is None:
            raise RuntimeError(document.name + ' に ' + expected + ' がありません')
        diameter = pocket.tool.parameters.itemByName('tool_diameter').value.value * 10.0
        step = pocket.parameters.itemByName('maximumStepover').value.value * 10.0
        if abs(diameter - TOOL_D) > 0.01 or abs(step - 15.0) > 0.01:
            raise RuntimeError('工具径 {:.3f}、ステップオーバー {:.3f}'.format(diameter, step))
        box = []
        for name in ('stockXLow', 'stockXHigh', 'stockYLow', 'stockYHigh'):
            box.append(setup.parameters.itemByName(name).value.value * 10.0)
        moves = load_moves(root + '/' + label + '/' + label + '.csv')
        result = analyze_moves(moves, tuple(box))
        units = design.unitsManager
        probe = wcs_mm_to_model_cm(
            units, result['segments'][0][0], result['segments'][0][1], result['segments'][0][2],
            setup.workCoordinateSystem,
        )
        bounds = design.rootComponent.boundingBox
        if probe[2] < bounds.minPoint.z - 0.1 or probe[2] > bounds.maxPoint.z + 0.1:
            raise _user_error('z_outside', z='{:.3f}'.format(probe[2]))
        _remove_existing_trace(cam, design)
        setup, pocket = _find_operation(cam, expected)
        print(format_report(label, result))
        made = add_trace(design, cam, setup, result, pocket)
        first_wcs = result['segments'][0]
        last_wcs = result['segments'][-1]
        first_model = made['model_starts_cm'][0]
        last_model = made['model_starts_cm'][-1]
        trace_low = min(point[2] for point in made['model_starts_cm'])
        pocket_low = _pocket_floor_cm(pocket)
        bounds = design.rootComponent.boundingBox
        if trace_low < bounds.minPoint.z - 0.1 or trace_low > bounds.maxPoint.z + 0.1:
            raise _user_error('z_outside', z='{:.3f}'.format(trace_low))
        step_after = pocket.parameters.itemByName('maximumStepover').value.value * 10.0
        print(
            'WCS_FIRST {:.4f} {:.4f} {:.4f}'.format(first_wcs[0], first_wcs[1], first_wcs[2])
        )
        print(
            'WCS_LAST {:.4f} {:.4f} {:.4f}'.format(last_wcs[0], last_wcs[1], last_wcs[2])
        )
        print(
            'MODEL_FIRST {:.4f} {:.4f} {:.4f}'.format(first_model[0] * 10.0, first_model[1] * 10.0, first_model[2] * 10.0)
        )
        print(
            'MODEL_LAST {:.4f} {:.4f} {:.4f}'.format(last_model[0] * 10.0, last_model[1] * 10.0, last_model[2] * 10.0)
        )
        print(
            'TRACE_LOW {:.4f} POCKET_LOW {:.4f} DIFF {:.4f}'.format(
                trace_low * 10.0, pocket_low * 10.0, (trace_low - pocket_low) * 10.0,
            )
        )
        print(
            'TRACE', made['name'], 'lines', made['lines'], 'sketch', made['sketch'],
            'generated', int(made['generated']), 'sec', round(made['seconds'], 2),
            'toolpath', int(made['has_toolpath']), 'valid', int(made['valid']),
        )
        if made['error']:
            print('ERROR', made['error'])
        if made['warning']:
            print('WARNING', made['warning'])
        print('POCKET', pocket.name, 'step', round(step_after, 3), 'valid', int(pocket.isToolpathValid))
        print('MODIFIED', int(document.isModified))
        print('---')
        log.write('{} WCS_FIRST {:.4f} {:.4f} {:.4f}\n'.format(label, first_wcs[0], first_wcs[1], first_wcs[2]))
        log.write('{} WCS_LAST {:.4f} {:.4f} {:.4f}\n'.format(label, last_wcs[0], last_wcs[1], last_wcs[2]))
        log.write('{} MODEL_FIRST {:.4f} {:.4f} {:.4f}\n'.format(
            label, first_model[0] * 10.0, first_model[1] * 10.0, first_model[2] * 10.0,
        ))
        log.write('{} MODEL_LAST {:.4f} {:.4f} {:.4f}\n'.format(
            label, last_model[0] * 10.0, last_model[1] * 10.0, last_model[2] * 10.0,
        ))
        log.write('{} TRACE_LOW {:.4f} POCKET_LOW {:.4f} DIFF {:.4f}\n'.format(
            label, trace_low * 10.0, pocket_low * 10.0, (trace_low - pocket_low) * 10.0,
        ))
        log.write('{} VALID {} ERR {} WARN {}\n'.format(
            label, int(made['valid']), int(bool(made['error'])), made['warning'],
        ))
        log.write('{} STEP {} POCKET_VALID {}\n'.format(
            label, round(step_after, 3), int(pocket.isToolpathValid),
        ))
        log.flush()
    log.write('end\n')
    log.close()
    if original is not None:
        original.activate()


def regenerate_suppressed(_context):
    # 元のポケットは抑制したまま、ダンプとプランジの再生成、セットアップの NC を確認する。
    import os
    import adsk.cam
    import adsk.core

    cps = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'plunge_path_dump.cps')
    fanuc = os.environ.get('MF_FANUC_CPS') or ''
    root = os.path.join(os.environ.get('TEMP') or os.environ.get('TMP') or '.', 'plunge_suppress_check')
    app = adsk.core.Application.get()
    original = app.activeDocument
    os.makedirs(root, exist_ok=True)
    log = open(os.path.join(root, 'report.txt'), 'w', encoding='utf-8')
    for index in range(app.documents.count):
        document = app.documents.item(index)
        label = 'closed' if '閉' in document.name else 'open'
        expected = '2D Offset Roughing1' if label == 'closed' else '2D Offset Roughing2'
        program = '1001' if label == 'closed' else '1002'
        document.activate()
        cam = adsk.cam.CAM.cast(document.products.itemByProductType('CAMProductType'))
        setup, pocket = _find_operation(cam, expected)
        _setup, plunge = _find_operation(cam, OPERATION_NAME)
        if not pocket.isSuppressed:
            pocket.isSuppressed = True
        folder = os.path.join(root, label)
        csv_path = dump_pocket(cam, pocket, label, folder, cps)
        moves = load_moves(csv_path)
        cutting = sum(1 for move in moves if move['movement'] in ('cutting', 'finish_cutting'))
        started = time.perf_counter()
        future = cam.generateToolpath(plunge)
        while not future.isGenerationCompleted and time.perf_counter() - started < 180:
            adsk.doEvents()
            time.sleep(0.2)
        elapsed = time.perf_counter() - started
        nc_folder = os.path.join(root, label + '_nc')
        os.makedirs(nc_folder, exist_ok=True)
        nc_post = adsk.cam.PostProcessInput.create(
            program, fanuc, nc_folder, adsk.cam.PostOutputUnitOptions.MillimetersOutput,
        )
        nc_post.isOpenInEditor = False
        cam.postProcess(setup, nc_post)
        nc_path = os.path.join(nc_folder, program + '.nc')
        text = open(nc_path, encoding='utf-8', errors='replace').read().upper()
        pocket_in_nc = 'OFFSET ROUGHING' in text
        plunge_in_nc = 'PLUNGE' in text
        step = pocket.parameters.itemByName('maximumStepover').value.value * 10.0
        lines = [
            label,
            'suppressible {} suppressed {} state {}'.format(
                int(pocket.isSuppressible), int(pocket.isSuppressed), pocket.operationState,
            ),
            'dump_moves {} cutting {}'.format(len(moves), cutting),
            'plunge_valid {} err {} sec {:.2f}'.format(
                int(plunge.isToolpathValid),
                plunge.error if plunge.hasError else '',
                elapsed,
            ),
            'nc_pocket {} nc_plunge {}'.format(int(pocket_in_nc), int(plunge_in_nc)),
            'step {:.3f} pocket_valid {}'.format(step, int(pocket.isToolpathValid)),
            '---',
        ]
        print('\n'.join(lines))
        log.write('\n'.join(lines) + '\n')
        log.flush()
    log.write('end\n')
    log.close()
    if original is not None:
        original.activate()


def _inventory(design, cam):
    root = design.rootComponent
    sketches = [root.sketches.item(index).name for index in range(root.sketches.count)]
    operations = []
    for setup_index in range(cam.setups.count):
        setup = cam.setups.item(setup_index)
        for op_index in range(setup.operations.count):
            operation = setup.operations.item(op_index)
            operations.append('{} sup={} id={} state={}'.format(
                operation.name, int(operation.isSuppressed), operation.operationId, operation.operationState,
            ))
    return sketches, operations


def _first_plunge_lines(nc_path, count=3):
    lines = open(nc_path, encoding='utf-8', errors='replace').read().splitlines()
    start = 0
    for index, line in enumerate(lines):
        if 'PLUNGE' in line.upper():
            start = index
            break
    picked = []
    for line in lines[start + 1:]:
        upper = line.upper()
        if 'F' not in upper or 'Z' not in upper:
            continue
        if 'G00' in upper or 'G0 ' in upper:
            continue
        picked.append(line)
        if len(picked) >= count * 3:
            break
    return picked


def _log_step(log, label, step, made):
    log.write(
        '{step} {label} points={points} no_retract={no_retract} bite={bite:.3f} valid={valid} '
        'sec={sec:.2f} err={err} id={pid} index={index} name={name} inplace={inplace} '
        'suppressed={sup} stepover={stepover:.3f}\n'.format(
            step=step,
            label=label,
            points=made['points'],
            no_retract=made['no_retract'],
            bite=made['bite_max'],
            valid=int(made['valid']),
            sec=made['seconds'],
            err=made['error'],
            pid=made['plunge_id'],
            index=made['child_index'],
            name=made['name'],
            inplace=int(made['inplace']),
            sup=int(made['source_suppressed']),
            stepover=made['step_mm'],
        )
    )
    log.write(label + ' ' + step + ' MESSAGE ' + made['message'].replace('\n', ' | ') + '\n')
    log.write(label + ' ' + step + ' NOTES ' + made['notes'].replace('\n', ' | ') + '\n')
    if made.get('inplace_error'):
        log.write(label + ' ' + step + ' INPLACE_ERROR ' + made['inplace_error'] + '\n')
    log.flush()


def run_dialog_test(_context):
    # ダイアログの OK と同じ convert_operation を、初期値・7 mm・3.75 mm の順で両ポケットにかける。
    global _progress_path
    import os
    import traceback
    import adsk.cam
    import adsk.core
    import adsk.fusion

    root = os.path.join(os.environ.get('TEMP') or os.environ.get('TMP') or '.', 'plunge_dialog_test')
    os.makedirs(root, exist_ok=True)
    _progress_path = os.path.join(root, 'progress.txt')
    open(_progress_path, 'w', encoding='utf-8').close()
    log = open(os.path.join(root, 'report.txt'), 'w', encoding='utf-8')
    app = adsk.core.Application.get()
    original = app.activeDocument
    fanuc = os.environ.get('MF_FANUC_CPS') or ''
    try:
        ui = app.userInterface
        create_def = ui.commandDefinitions.itemById('MF_PlungeRoughing_Create2D')
        edit_def = ui.commandDefinitions.itemById('MF_PlungeRoughing_Edit')
        log.write('CMD_CREATE {}\n'.format('' if create_def is None else create_def.name))
        log.write('CMD_EDIT {}\n'.format('' if edit_def is None else edit_def.name))
        panel = ui.workspaces.itemById('CAMEnvironment').toolbarPanels.itemById('CAMDrillingPanel')
        control = None if panel is None else panel.controls.itemById('MF_PlungeRoughing_Create2D')
        log.write('BUTTON {}\n'.format(control is not None))
        log.flush()
        documents = []
        for index in range(app.documents.count):
            item = app.documents.item(index)
            if '閉' in item.name or '開' in item.name:
                documents.append(item)
        documents.sort(key=lambda item: 0 if '閉' in item.name else 1)
        for document in documents:
            label = 'closed' if '閉' in document.name else 'open'
            expected = '2D Offset Roughing1' if label == 'closed' else '2D Offset Roughing2'
            program = '1001' if label == 'closed' else '1002'
            document.activate()
            design = adsk.fusion.Design.cast(document.products.itemByProductType('DesignProductType'))
            cam = adsk.cam.CAM.cast(document.products.itemByProductType('CAMProductType'))
            _setup, pocket = _find_operation(cam, expected)
            if pocket is None:
                raise RuntimeError(document.name + ' に ' + expected + ' がありません')
            _remove_existing_trace(cam, design)
            _setup, pocket = _find_operation(cam, expected)
            diameter = tool_diameter_mm(pocket.tool, design.unitsManager)
            forward = diameter * 0.15
            log.write('{} TOOL_MM {:.4f} FORWARD0 {:.4f} LENGTH 1 ANGLE 60 FEED {}\n'.format(
                label, diameter, forward, parameter_number(pocket, 'tool_feedPlunge'),
            ))
            log.flush()
            _progress(label + ' step1')
            made = convert_operation(design, cam, pocket, forward, 1.0, 60.0, wait_for_toolpath=True)
            _log_step(log, label, '1', made)
            plunge = made['operation']
            kept_id = plunge.operationId
            kept_index = made['child_index']
            _progress(label + ' step2')
            made = convert_operation(design, cam, pocket, 7.0, 1.0, 60.0, existing=plunge, wait_for_toolpath=True)
            log.write('{} 2 SAME_ID {} SAME_INDEX {} SAME_NAME {}\n'.format(
                label,
                int(made['plunge_id'] == kept_id),
                int(made['child_index'] == kept_index),
                int(made['name'] == OPERATION_NAME),
            ))
            _log_step(log, label, '2', made)
            plunge = made['operation']
            _progress(label + ' step3')
            made = convert_operation(design, cam, pocket, 3.75, 1.0, 60.0, existing=plunge, wait_for_toolpath=True)
            _log_step(log, label, '3', made)
            sketches, operations = _inventory(design, cam)
            log.write(label + ' SKETCHES ' + ' | '.join(sketches) + '\n')
            log.write(label + ' OPS ' + ' | '.join(operations) + '\n')
            log.write('{} ATTR {}\n'.format(label, read_attributes(made['operation'])))
            nc_folder = os.path.join(root, label + '_nc')
            os.makedirs(nc_folder, exist_ok=True)
            nc_post = adsk.cam.PostProcessInput.create(
                program, fanuc, nc_folder, adsk.cam.PostOutputUnitOptions.MillimetersOutput,
            )
            nc_post.isOpenInEditor = False
            cam.postProcess(made['operation'].parentSetup, nc_post)
            nc_path = os.path.join(nc_folder, program + '.nc')
            text = open(nc_path, encoding='utf-8', errors='replace').read()
            log.write('{} NC_POCKET {} NC_PLUNGE {}\n'.format(
                label,
                int('OFFSET ROUGHING' in text.upper()),
                int('PLUNGE' in text.upper()),
            ))
            for line in _first_plunge_lines(nc_path):
                log.write(label + ' NC ' + line + '\n')
            log.flush()
        log.write('end\n')
    except Exception:
        log.write(traceback.format_exc())
        log.flush()
        _progress('FAIL')
        raise
    finally:
        log.close()
        if original is not None:
            original.activate()
