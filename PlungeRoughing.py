# プランジ変換。元の2Dポケットの経路を前進ステップで割り、トレースにする。
# 旧方式の格子と下穴ドリル（create_trace_operation / create_operation）は残してある。ダイアログからは呼ばない。
# 長さの計算は cm。ダイアログの長さは mm 表示。角度は度。送りは mm/min。

import math
import os
import sys
import time
import traceback

import adsk.cam
import adsk.core
import adsk.fusion

_ADDIN_DIR = os.path.dirname(os.path.abspath(__file__))
if _ADDIN_DIR not in sys.path:
    sys.path.insert(0, _ADDIN_DIR)
import i18n
import plunge_path

ADDIN_VERSION = '0.1.0'

# 開発用の表示言語。None のときは Fusion の表示言語。8言語以外は英語。
# 'ja' 'en' 'de' 'it' 'zh-CN' 'zh-TW' 'ru' 'ko'
FORCE_LANGUAGE = None

COMMAND_ID = 'MF_PlungeRoughing_Create2D'
EDIT_COMMAND_ID = 'MF_PlungeRoughing_Edit'
LEGACY_PANEL_ID = 'CAMDrillingPanel'
MODIFY_PANEL_ID = 'CAMEditPanel'
WORKSPACE_ID = 'CAMEnvironment'
OPERATION_NAME = '2D - Plunge'

# アプローチはストック上面からの mm。穴の底はスケッチ点の Z。
# フェーズ3の穴あけ作成が使う。トレースの初期値は別。
TOP_MM = 5.0
FEED_MM = 8.0
RETRACT_MM = 12.0
CLEARANCE_MM = 20.0

# トレース作成時だけ入れる。あとから高さタブで変えてよい。スケッチの Z とは独立。
TRACE_FEED_MM = 2.0
TRACE_RETRACT_MM = 5.0
TRACE_CLEARANCE_MM = 10.0
TRACE_RAPID_LIFT = 10000.0

# 輪郭の折れ線。0.01 cm = 0.1 mm。
CHORD_CM = 0.01
# エッジ端点がつながっているとみなすすきま。
CONNECT_CM = 0.001

_handlers = []
_menu_handler = None
_edit_target_id = None



def mm_to_cm(units, millimeters):
    # ドキュメントが mm でも inch でも、入力の単位名は mm、API の長さは cm。
    return units.convert(millimeters, 'mm', 'cm')


def cm_to_mm(units, centimeters):
    return units.convert(centimeters, 'cm', 'mm')


def document():
    app = adsk.core.Application.get()
    current = app.activeDocument
    if current is None:
        raise RuntimeError(i18n.t('no_document'))
    return app, current


def ensure_cam(app, current):
    try:
        return adsk.cam.CAM.cast(current.products.itemByProductType('CAMProductType'))
    except RuntimeError:
        app.userInterface.workspaces.itemById(WORKSPACE_ID).activate()
        return adsk.cam.CAM.cast(current.products.itemByProductType('CAMProductType'))


def ensure_setup(cam):
    for index in range(cam.setups.count):
        setup = cam.setups.item(index)
        if setup.isActive:
            return setup
    if cam.setups.count:
        return cam.setups.item(0)
    setup_input = cam.setups.createInput(adsk.cam.OperationTypes.MillingOperation)
    setup_input.name = 'Plunge Setup'
    return cam.setups.add(setup_input)


def set_choice(parameters, name, value):
    adsk.cam.ChoiceParameterValue.cast(parameters.itemByName(name).value).value = value


def set_length_mm(parameters, units, name, millimeters):
    adsk.cam.FloatParameterValue.cast(parameters.itemByName(name).value).value = mm_to_cm(units, millimeters)


def tool_diameter_cm(tool):
    if tool is None:
        return 0.0
    parameter = tool.parameters.itemByName('tool_diameter')
    if parameter is None:
        return 0.0
    value = adsk.cam.FloatParameterValue.cast(parameter.value)
    return 0.0 if value is None else value.value


def tool_is_drill(tool):
    flag = tool.parameters.itemByName('tool_isDrill')
    if flag is not None:
        value = adsk.cam.BooleanParameterValue.cast(flag.value)
        if value is not None:
            return bool(value.value)
    kind = tool.parameters.itemByName('tool_type')
    if kind is None:
        return False
    choice = adsk.cam.ChoiceParameterValue.cast(kind.value)
    text = '' if choice is None else (choice.value or '')
    return 'drill' in text.lower()


def tool_label(tool, index):
    description = getattr(tool, 'description', '') or ''
    if description:
        return description
    return '工具 {}'.format(index + 1)


def document_tools(cam):
    library = cam.documentToolLibrary
    return [library.item(index) for index in range(library.count)]


def shared_document_tool(cam, tool):
    # 代入用。source.tool のコピーをそのまま渡さない（ライブラリ増殖防止）。
    return plunge_path.document_tool(cam, tool)


def _dist2(a, b):
    return math.hypot(a[0] - b[0], a[1] - b[1])


def _dist3(a, b):
    return math.sqrt((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2 + (a[2] - b[2]) ** 2)


def _xyz(point):
    return (point.x, point.y, point.z)


def _curve_length(evaluator, low, high):
    try:
        result = evaluator.getLengthAtParameter(low, high)
    except (TypeError, RuntimeError, AttributeError):
        return 0.0
    if isinstance(result, (int, float)):
        return float(result)
    if isinstance(result, tuple) and len(result) >= 2 and isinstance(result[1], (int, float)):
        return float(result[1]) if result[0] else 0.0
    return 0.0


def _sample_world_xy(evaluator, reverse, map_point):
    ok, start_parameter, end_parameter = evaluator.getParameterExtents()
    if not ok:
        raise RuntimeError('曲線の範囲を取れませんでした')
    if reverse:
        start_parameter, end_parameter = end_parameter, start_parameter
    low = min(start_parameter, end_parameter)
    high = max(start_parameter, end_parameter)
    length = _curve_length(evaluator, low, high)
    if length <= 0:
        ok0, p0 = evaluator.getPointAtParameter(start_parameter)
        ok1, p1 = evaluator.getPointAtParameter(end_parameter)
        if not (ok0 and ok1):
            raise RuntimeError('曲線の点を取れませんでした')
        length = p0.distanceTo(p1)
    steps = max(1, int(math.ceil(length / CHORD_CM)))
    if steps > 200000:
        raise RuntimeError('輪郭が長すぎます')
    points = []
    for index in range(steps + 1):
        parameter = start_parameter + (end_parameter - start_parameter) * (index / steps)
        ok_point, point = evaluator.getPointAtParameter(parameter)
        if not ok_point:
            raise RuntimeError('曲線の点を取れませんでした')
        world = map_point(point)
        points.append((world.x, world.y))
    return points


def _close_ring(points):
    if len(points) < 3:
        raise RuntimeError('輪郭の点が足りません')
    ring = list(points)
    if _dist2(ring[0], ring[-1]) > 1e-6:
        ring.append(ring[0])
    return ring


def _edge_ends(edge):
    evaluator = edge.evaluator
    ok, start_parameter, end_parameter = evaluator.getParameterExtents()
    if not ok:
        raise RuntimeError('エッジの端を取れませんでした')
    ok0, start = evaluator.getPointAtParameter(start_parameter)
    ok1, end = evaluator.getPointAtParameter(end_parameter)
    if not (ok0 and ok1):
        raise RuntimeError('エッジの端を取れませんでした')
    return _xyz(start), _xyz(end)


def _chain_edges(edges):
    unused = list(edges)
    chains = []
    while unused:
        edge = unused.pop()
        start, end = _edge_ends(edge)
        chain = [(edge, start, end)]
        extended = True
        while extended:
            extended = False
            for index, candidate in enumerate(unused):
                cand_start, cand_end = _edge_ends(candidate)
                tail = chain[-1][2]
                head = chain[0][1]
                if _dist3(cand_start, tail) <= CONNECT_CM:
                    chain.append((candidate, cand_start, cand_end))
                    unused.pop(index)
                    extended = True
                    break
                if _dist3(cand_end, tail) <= CONNECT_CM:
                    chain.append((candidate, cand_end, cand_start))
                    unused.pop(index)
                    extended = True
                    break
                if _dist3(cand_end, head) <= CONNECT_CM:
                    chain.insert(0, (candidate, cand_start, cand_end))
                    unused.pop(index)
                    extended = True
                    break
                if _dist3(cand_start, head) <= CONNECT_CM:
                    chain.insert(0, (candidate, cand_end, cand_start))
                    unused.pop(index)
                    extended = True
                    break
        chains.append(chain)
    return chains


def _ring_from_chain(chain):
    gap = _dist3(chain[-1][2], chain[0][1])
    if gap > CONNECT_CM:
        raise RuntimeError('囲みが閉じていません（すきま {:.3f} mm）'.format(gap * 10.0))
    ring = []
    for edge, start, _end in chain:
        end_a, end_b = _edge_ends(edge)
        reverse = _dist3(end_a, start) > _dist3(end_b, start)
        sampled = _sample_world_xy(edge.evaluator, reverse, lambda point: point)
        if ring and sampled:
            sampled = sampled[1:]
        ring.extend(sampled)
    return _close_ring(ring)


def _map_sketch_point(sketch, point):
    mapped = adsk.core.Point3D.create(point.x, point.y, point.z)
    mapped.transformBy(sketch.transform)
    occurrence = sketch.assemblyContext
    if occurrence:
        mapped.transformBy(occurrence.transform)
    return mapped


def _ring_from_profile_loop(sketch, loop):
    ring = []
    for curve in loop.profileCurves:
        sampled = _sample_world_xy(
            curve.geometry.evaluator,
            False,
            lambda point, sketch=sketch: _map_sketch_point(sketch, point),
        )
        if ring and sampled:
            sampled = sampled[1:]
        ring.extend(sampled)
    return _close_ring(ring)


def boundary_loops(entities):
    # 戻りは [外側, 島...]。各輪郭は XY（cm）の閉じた点列。
    if not entities:
        raise RuntimeError('囲みを選択してください')
    profiles = [adsk.fusion.Profile.cast(entity) for entity in entities]
    profiles = [profile for profile in profiles if profile]
    edges = [adsk.fusion.BRepEdge.cast(entity) for entity in entities]
    edges = [edge for edge in edges if edge]
    if len(profiles) + len(edges) != len(entities):
        raise RuntimeError('囲みは閉じたエッジか、スケッチのプロファイルにしてください')
    if profiles and edges:
        raise RuntimeError('囲みはエッジかプロファイルのどちらか一方にしてください')
    if profiles:
        if len(profiles) != 1:
            raise RuntimeError('プロファイルは1つ選んでください')
        profile = profiles[0]
        sketch = profile.parentSketch
        outer = []
        holes = []
        for loop in profile.profileLoops:
            ring = _ring_from_profile_loop(sketch, loop)
            if loop.isOuter:
                outer.append(ring)
            else:
                holes.append(ring)
        if len(outer) != 1:
            raise RuntimeError('プロファイルの外側の輪郭が1つではありません')
        return outer + holes
    chains = _chain_edges(edges)
    if len(chains) != 1:
        raise RuntimeError('囲みは1つの閉じたつながりにしてください（{} 個）'.format(len(chains)))
    return [_ring_from_chain(chains[0])]


def _point_in_ring(x, y, ring):
    count = len(ring) - 1
    inside = False
    previous = count - 1
    for index in range(count):
        xi, yi = ring[index]
        xj, yj = ring[previous]
        if (yi > y) != (yj > y):
            cross = (xj - xi) * (y - yi) / (yj - yi) + xi
            if x < cross:
                inside = not inside
        previous = index
    return inside


def _segment_distance(x, y, start, end):
    dx = end[0] - start[0]
    dy = end[1] - start[1]
    length2 = dx * dx + dy * dy
    if length2 <= 1e-18:
        return math.hypot(x - start[0], y - start[1])
    ratio = ((x - start[0]) * dx + (y - start[1]) * dy) / length2
    if ratio < 0.0:
        ratio = 0.0
    elif ratio > 1.0:
        ratio = 1.0
    return math.hypot(x - (start[0] + ratio * dx), y - (start[1] + ratio * dy))


def _distance_to_ring(x, y, ring):
    best = None
    for index in range(len(ring) - 1):
        distance = _segment_distance(x, y, ring[index], ring[index + 1])
        if best is None or distance < best:
            best = distance
    return best


def nearest_boundary_cm(loops, x, y):
    return min(_distance_to_ring(x, y, ring) for ring in loops)


def _inside_offset(loops, x, y, offset_cm):
    outer = loops[0]
    if not _point_in_ring(x, y, outer):
        return False
    # 境界上は範囲の内。計算誤差だけ 0.0001 mm を許す。
    limit = offset_cm - 1.0e-6
    if _distance_to_ring(x, y, outer) < limit:
        return False
    for hole in loops[1:]:
        if _point_in_ring(x, y, hole):
            return False
        if _distance_to_ring(x, y, hole) < limit:
            return False
    return True


def _axis_coords(center, pitch, low, high):
    coords = []
    index = 0
    while True:
        value = center + index * pitch
        if value > high + 1e-9:
            break
        if value >= low - 1e-9:
            coords.append(value)
        index += 1
        if index > 100000:
            raise RuntimeError('ピッチが小さすぎます')
    index = 1
    while True:
        value = center - index * pitch
        if value < low - 1e-9:
            break
        coords.append(value)
        index += 1
        if index > 100000:
            raise RuntimeError('ピッチが小さすぎます')
    coords.sort()
    return coords


def grid_points(loops, offset_cm, lateral_cm, forward_cm, zigzag):
    # 格子の原点は囲みのバウンディングボックス中心。横は X、前進は +Y。
    if offset_cm < 0 or lateral_cm <= 0 or forward_cm <= 0:
        raise RuntimeError('ピッチとオフセットを確認してください')
    xs = [point[0] for point in loops[0]]
    ys = [point[1] for point in loops[0]]
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    center_x = (min_x + max_x) / 2.0
    center_y = (min_y + max_y) / 2.0
    rows = []
    for y in _axis_coords(center_y, forward_cm, min_y, max_y):
        row = []
        for x in _axis_coords(center_x, lateral_cm, min_x, max_x):
            if _inside_offset(loops, x, y, offset_cm):
                row.append((x, y))
        if not row:
            continue
        row.sort(key=lambda point: point[0])
        if zigzag and len(rows) % 2 == 1:
            row.reverse()
        rows.append(row)
    ordered = []
    for row in rows:
        ordered.extend(row)
    return ordered


def face_inner_rings(face):
    # 底面の内側輪郭だけを島にする。外側は選んだ囲みの方を使う。
    rings = []
    for loop in face.loops:
        if loop.isOuter:
            continue
        sampled = []
        for coedge in loop.coEdges:
            piece = _sample_world_xy(
                coedge.edge.evaluator,
                coedge.isOpposedToEdge,
                lambda point: point,
            )
            if sampled and piece:
                piece = piece[1:]
            sampled.extend(piece)
        if len(sampled) >= 3:
            rings.append(_close_ring(sampled))
    return rings


def machining_loops(boundary_entities, floor_face):
    loops = boundary_loops(boundary_entities)
    return [loops[0]] + loops[1:] + face_inner_rings(floor_face)


def _unit2(vx, vy):
    length = math.hypot(vx, vy)
    if length < 1.0e-9:
        return None
    return (vx / length, vy / length)


def _disk_excess(x, y, disks):
    # 削り済みの円の外に、何 cm はみ出しているか。中に入っていれば 0。
    nearest = None
    for center_x, center_y, radius in disks:
        excess = math.hypot(x - center_x, y - center_y) - radius
        if nearest is None or excess < nearest:
            nearest = excess
    if nearest is None or nearest < 0.0:
        return 0.0
    return nearest


def _stock_depth(x, y, box):
    # セットアップのストック直方体の内側なら、縁までの距離。外なら 0。
    x0, x1, y0, y1 = box
    if x < x0 or x > x1 or y < y0 or y > y1:
        return 0.0
    return min(x - x0, x1 - x, y - y0, y1 - y)


def _material_excess(x, y, disks, box):
    # 材料が当たるのは、ストックの中で、この工程の円の外だけ。
    depth = _stock_depth(x, y, box)
    if depth <= 1.0e-9:
        return 0.0
    outside = _disk_excess(x, y, disks)
    if outside <= 0.0:
        return 0.0
    if outside < depth:
        return outside
    return depth


def _circle_excess(center_x, center_y, radius, disks, box):
    worst = _material_excess(center_x, center_y, disks, box)
    if radius <= 0.0:
        return worst
    for fraction in (0.5, 1.0):
        sample_radius = radius * fraction
        for step in range(0, 360, 2):
            angle = math.radians(step)
            excess = _material_excess(
                center_x + sample_radius * math.cos(angle),
                center_y + sample_radius * math.sin(angle),
                disks,
                box,
            )
            if excess > worst:
                worst = excess
    return worst


def _sweep_excess(start_xy, end_xy, tool_radius, disks, box):
    # P から E まで動く工具円の、材料へのはみ出し。XY だけ見る。
    length = math.hypot(end_xy[0] - start_xy[0], end_xy[1] - start_xy[1])
    steps = max(1, int(math.ceil(length / 0.02)))
    worst = 0.0
    for step in range(steps + 1):
        ratio = step / steps
        center_x = start_xy[0] + (end_xy[0] - start_xy[0]) * ratio
        center_y = start_xy[1] + (end_xy[1] - start_xy[1]) * ratio
        excess = _circle_excess(center_x, center_y, tool_radius, disks, box)
        if excess > worst:
            worst = excess
    return worst


def _attribute_value(operation, name):
    try:
        item = operation.attributes.itemByName('MFPlunge', name)
    except RuntimeError:
        return None
    if item is None:
        return None
    return item.value


def _previous_plunge_disks(setup, units):
    # 同じセットアップで、すでに MFPlunge の座標がある工程。工具径はその工程の値。
    disks = []
    for index in range(setup.operations.count):
        operation = setup.operations.item(index)
        count_text = _attribute_value(operation, 'pointCount')
        diameter_text = _attribute_value(operation, 'cutterDiameterMm')
        if not count_text or not diameter_text:
            continue
        radius_cm = mm_to_cm(units, float(diameter_text)) / 2.0
        for point_index in range(int(float(count_text))):
            text = _attribute_value(operation, 'pt{}'.format(point_index))
            if not text:
                continue
            x_text, y_text = text.split(',')
            disks.append((mm_to_cm(units, float(x_text)), mm_to_cm(units, float(y_text)), radius_cm))
    return disks


def _drop_inside_disks(points, disks):
    kept = []
    for x_cm, y_cm in points:
        if _covered_by_disks(x_cm, y_cm, disks):
            continue
        kept.append((x_cm, y_cm))
    return kept


def _setup_stock_box_cm(setup):
    # セットアップに定義されたストックだけ。前の工程の残り材料は見ない。
    mode = adsk.cam.ChoiceParameterValue.cast(setup.parameters.itemByName('job_stockMode').value).value
    if mode not in ('default', 'fixedbox'):
        raise RuntimeError('逃げ判定は、セットアップの直方体ストックだけ対応しています（{}）'.format(mode))
    box = []
    for name in ('stockXLow', 'stockXHigh', 'stockYLow', 'stockYHigh'):
        box.append(adsk.cam.FloatParameterValue.cast(setup.parameters.itemByName(name).value).value)
    if any(math.isnan(value) for value in box) or box[0] >= box[1] or box[2] >= box[3]:
        raise RuntimeError('セットアップのストック寸法が取れません')
    return tuple(box)


def _group_rows(points):
    rows = []
    for point in points:
        if not rows or abs(point[1] - rows[-1][0][1]) > 1.0e-5:
            rows.append([point])
        else:
            rows[-1].append(point)
    return rows


def _nearest_center_distance(x, y, centers):
    best = None
    for center_x, center_y in centers:
        distance = math.hypot(x - center_x, y - center_y)
        if best is None or distance < best:
            best = distance
    if best is None:
        return 1.0e9
    return best


def _covered_by_disks(x, y, disks):
    for center_x, center_y, radius in disks:
        if math.hypot(x - center_x, y - center_y) - radius <= 1.0e-6:
            return True
    return False


def _scan_offset_region(loops, offset_cm, step_cm, centers=None, tool_radius=0.0, extra_disks=None):
    # 工具中心を置ける範囲を、一定間隔で拾う。既に工具円の中は飛ばす。
    xs = [point[0] for point in loops[0]]
    ys = [point[1] for point in loops[0]]
    samples = []
    x = min(xs)
    limit_x = max(xs)
    limit_y = max(ys)
    while x <= limit_x + 1.0e-9:
        y = min(ys)
        while y <= limit_y + 1.0e-9:
            covered = False
            if centers:
                covered = _nearest_center_distance(x, y, centers) - tool_radius <= 1.0e-6
            if not covered and extra_disks and _covered_by_disks(x, y, extra_disks):
                covered = True
            if not covered and _inside_offset(loops, x, y, offset_cm):
                gap = nearest_boundary_cm(loops, x, y) - offset_cm
                samples.append((x, y, gap))
            y += step_cm
        x += step_cm
    return samples


def _rest_components(samples, step_cm):
    index_of = {}
    for index, sample in enumerate(samples):
        key = (int(round(sample[0] / step_cm)), int(round(sample[1] / step_cm)))
        index_of[key] = index
    seen = set()
    components = []
    for start in range(len(samples)):
        if start in seen:
            continue
        stack = [start]
        seen.add(start)
        component = []
        while stack:
            current = stack.pop()
            component.append(samples[current])
            cell_x = int(round(samples[current][0] / step_cm))
            cell_y = int(round(samples[current][1] / step_cm))
            for step_x in (-1, 0, 1):
                for step_y in (-1, 0, 1):
                    other = index_of.get((cell_x + step_x, cell_y + step_y))
                    if other is not None and other not in seen:
                        seen.add(other)
                        stack.append(other)
        components.append(component)
    return components


def _subtract_disk(samples, center_x, center_y, tool_radius):
    # 足した工具円に入った点を落とす。残った点のすき間だけ更新する。
    kept = []
    for x_cm, y_cm, clearance in samples:
        disk_gap = math.hypot(x_cm - center_x, y_cm - center_y) - tool_radius
        if disk_gap <= 1.0e-6:
            continue
        if disk_gap < clearance:
            clearance = disk_gap
        kept.append((x_cm, y_cm, clearance))
    return kept


def fill_rest(loops, centers, offset_cm, tool_radius, threshold_cm, step_cm=0.05, extra_disks=None):
    # オフセット形状から工具円を引いた残り。幅は内接円の直径。細いものは突かない。
    # 形状の走査は1回。あとは足した円でサンプルを落とす。
    extra_disks = list(extra_disks or [])
    rest = []
    for x_cm, y_cm, edge_gap in _scan_offset_region(
        loops, offset_cm, step_cm, centers, tool_radius, extra_disks,
    ):
        disk_gap = _nearest_center_distance(x_cm, y_cm, centers) - tool_radius
        for center_x, center_y, radius in extra_disks:
            extra_gap = math.hypot(x_cm - center_x, y_cm - center_y) - radius
            if extra_gap < disk_gap:
                disk_gap = extra_gap
        rest.append((x_cm, y_cm, min(edge_gap, disk_gap)))
    placed = []
    remain_cm = 0.0
    thin = 0.0
    for _round in range(40):
        if not rest:
            remain_cm = 0.0
            break
        widest = None
        thin = 0.0
        for component in _rest_components(rest, step_cm):
            clearance = max(sample[2] for sample in component)
            width = 2.0 * clearance
            if width + 1.0e-9 < threshold_cm:
                if width > thin:
                    thin = width
                continue
            sample = max(component, key=lambda item: item[2])
            if widest is None or width > widest[0]:
                widest = (width, sample[0], sample[1])
        if widest is None:
            remain_cm = thin
            break
        placed.append((widest[1], widest[2]))
        rest = _subtract_disk(rest, widest[1], widest[2], tool_radius)
    else:
        remain_cm = thin
    return placed, remain_cm


def _rotate_to_nearest(points, targets):
    if not points or not targets:
        return points
    best_index = 0
    best_distance = None
    for index, point in enumerate(points):
        for target in targets:
            distance = math.hypot(point[0] - target[0], point[1] - target[1])
            if best_distance is None or distance < best_distance:
                best_distance = distance
                best_index = index
    if best_index == 0:
        return points
    return points[best_index:] + points[:best_index]


def retract_moves(points, tool_radius, predrill_disks, length_cm, angle_rad, allowance_cm, stock_box):
    # 戻りは (点, 終点, 逃げなし)。はみ出しが許容以下なら合格。駄目なら真上に L。
    rows = _group_rows(points)
    index_in_row = {}
    row_of = {}
    for row_index, row in enumerate(rows):
        for point_index, point in enumerate(row):
            index_in_row[id(point)] = point_index
            row_of[id(point)] = row
    moves = []
    reports = []
    no_retract = 0
    max_excess = 0.0
    completed = []
    row_index_of = {}
    for row_index, row in enumerate(rows):
        for point in row:
            row_index_of[id(point)] = row_index
    for point_number, point in enumerate(points, start=1):
        row = row_of[id(point)]
        point_index = index_in_row[id(point)]
        travel = None
        if point_index < len(row) - 1:
            travel = _unit2(row[point_index + 1][0] - point[0], row[point_index + 1][1] - point[1])
        elif point_index > 0:
            travel = _unit2(point[0] - row[point_index - 1][0], point[1] - row[point_index - 1][1])
        candidates = []
        if travel is not None and angle_rad < math.radians(89.9):
            candidates.append((-travel[0], -travel[1]))
        if angle_rad < math.radians(89.9):
            previous_row = (0.0, -1.0)
            if not candidates or abs(candidates[0][0] - previous_row[0]) > 1.0e-6 or abs(candidates[0][1] - previous_row[1]) > 1.0e-6:
                candidates.append(previous_row)
        # この工程の突き円と下穴だけ。ストックの外は材料が無い。前の工程は見ない。
        disks = [(done[0], done[1], tool_radius) for done in completed]
        disks.append((point[0], point[1], tool_radius))
        disks.extend(predrill_disks)
        chosen = None
        chosen_excess = 0.0
        best_excess = None
        horizontal = length_cm * math.cos(angle_rad)
        vertical = length_cm * math.sin(angle_rad)
        tried = []
        for direction in candidates:
            end = (
                point[0] + horizontal * direction[0],
                point[1] + horizontal * direction[1],
                point[2] + vertical,
            )
            dot = None if travel is None else travel[0] * direction[0] + travel[1] * direction[1]
            if horizontal <= 1.0e-5:
                excess = 0.0
                chosen = end
                chosen_excess = 0.0
                best_excess = 0.0
                tried.append((direction, excess, dot))
                break
            excess = _sweep_excess(point, end, tool_radius, disks, stock_box)
            tried.append((direction, excess, dot))
            if best_excess is None or excess < best_excess:
                best_excess = excess
            if excess <= allowance_cm + 1.0e-6:
                chosen = end
                chosen_excess = excess
                break
        straight_up = horizontal <= 1.0e-5 or chosen is None
        if straight_up:
            chosen = (point[0], point[1], point[2] + length_cm)
            chosen_excess = 0.0 if best_excess is None else best_excess
            no_retract += 1
        if chosen_excess > max_excess:
            max_excess = chosen_excess
        moves.append((point, chosen, straight_up))
        reports.append((point_number, row_index_of[id(point)], point_index, travel, tried, len(disks), not straight_up))
        completed.append(point)
    return moves, no_retract, max_excess, reports


def _set_feed(parameters, name, mm_per_min):
    parameter = parameters.itemByName(name)
    adsk.cam.FloatParameterValue.cast(parameter.value).value = mm_per_min


def _save_attributes(operation, values):
    for name, value in values.items():
        operation.attributes.add('MFPlunge', name, str(value))


def _set_trace_heights(parameters, units):
    set_choice(parameters, 'feedHeight_mode', 'from stock top')
    set_length_mm(parameters, units, 'feedHeight_offset', TRACE_FEED_MM)
    set_choice(parameters, 'retractHeight_mode', 'from stock top')
    set_length_mm(parameters, units, 'retractHeight_offset', TRACE_RETRACT_MM)
    set_choice(parameters, 'clearanceHeight_mode', 'from retract height')
    set_length_mm(parameters, units, 'clearanceHeight_offset', TRACE_CLEARANCE_MM)


def create_predrill(setup, design, drill_tool, xyz_cm, stock_top_cm, plunge_feed, sketch_points=None):
    units = design.unitsManager
    sketch = None
    if sketch_points is None:
        root = design.rootComponent
        sketch = root.sketches.add(root.xYConstructionPlane)
        sketch_points = []
        for x_cm, y_cm, z_cm in xyz_cm:
            sketch_points.append(sketch.sketchPoints.add(adsk.core.Point3D.create(x_cm, y_cm, z_cm)))
    points = sketch_points
    operation_input = setup.operations.createInput('drill')
    operation_input.displayName = '2D - Plunge Drill'
    operation_input.generationMode = adsk.cam.AutomaticGenerationModes.SkipGeneration
    parameters = operation_input.parameters
    set_choice(parameters, 'holeMode', 'selection-points')
    adsk.cam.CadObjectParameterValue.cast(parameters.itemByName('holePoints').value).value = points
    _set_trace_heights(parameters, units)
    set_choice(parameters, 'topHeight_mode', 'from stock top')
    set_length_mm(parameters, units, 'topHeight_offset', 0.0)
    set_choice(parameters, 'bottomHeight_mode', 'from hole top')
    adsk.cam.FloatParameterValue.cast(parameters.itemByName('bottomHeight_offset').value).value = stock_top_cm
    operation = setup.operations.add(operation_input)
    cam = adsk.cam.CAM.cast(design.parentDocument.products.itemByProductType('CAMProductType'))
    operation.tool = shared_document_tool(cam, drill_tool)
    set_choice(operation.parameters, 'cycleType', 'drilling')
    _set_feed(operation.parameters, 'tool_feedPlunge', plunge_feed)
    if sketch is not None:
        sketch.name = 'Plunge_drill_' + operation.name
        sketch.isVisible = False
    return operation, sketch


def create_trace_operation(
    tool,
    drill_tool,
    boundary_entities,
    floor_face,
    lateral_cm,
    forward_cm,
    floor_stock_cm,
    wall_stock_cm,
    zigzag,
    retract_length_cm,
    retract_angle_rad,
    allowance_cm,
    dead_center_cm,
    rest_threshold_cm,
    edge_cm,
    use_previous,
    predrill_xyz,
    plunge_feed,
    retract_feed,
    lift_rapid,
    lift_feed,
):
    app, current = document()
    design = adsk.fusion.Design.cast(current.products.itemByProductType('DesignProductType'))
    units = design.unitsManager
    cam = ensure_cam(app, current)
    setup = ensure_setup(cam)
    tool_radius = tool_diameter_cm(tool) / 2.0
    drill_radius = tool_diameter_cm(drill_tool) / 2.0
    if tool_radius <= 0 or drill_radius <= 0:
        raise RuntimeError('工具径が取れません')
    if retract_length_cm <= 0:
        raise RuntimeError('逃げ長さは 0 より大きくしてください')
    if retract_angle_rad < 0 or retract_angle_rad > math.radians(90) + 1.0e-6:
        raise RuntimeError('持ち上げ角は 0 から 90 度にしてください')
    if allowance_cm < 0:
        raise RuntimeError('逃げのはみ出し許容が負です')
    if dead_center_cm < 0:
        raise RuntimeError('中心の刃なし径が負です')
    if rest_threshold_cm < 0:
        raise RuntimeError('残りのしきい値が負です')
    if edge_cm < 0:
        raise RuntimeError('刃の有効長が負です')
    loops = machining_loops(boundary_entities, floor_face)
    offset_cm = tool_radius + wall_stock_cm
    xy_cm = grid_points(loops, offset_cm, lateral_cm, forward_cm, zigzag)
    if not xy_cm:
        raise RuntimeError('工具中心が入る範囲がありません')
    previous_disks = _previous_plunge_disks(setup, units) if use_previous else []
    if previous_disks:
        xy_cm = _drop_inside_disks(xy_cm, previous_disks)
        if not xy_cm:
            raise RuntimeError('前のプランジで、置く場所が残っていません')
    if predrill_xyz:
        xy_cm = _rotate_to_nearest(xy_cm, predrill_xyz)
    added_xy, remain_cm = fill_rest(
        loops, xy_cm, offset_cm, tool_radius, rest_threshold_cm, extra_disks=previous_disks,
    )
    z_cm = floor_z_cm(floor_face) + floor_stock_cm
    points = [(x_cm, y_cm, z_cm) for x_cm, y_cm in xy_cm]
    points.extend((x_cm, y_cm, z_cm) for x_cm, y_cm in added_xy)
    shallow = False
    if predrill_xyz:
        drill_xyz = list(predrill_xyz)
        shallow = any(point[2] > z_cm + 1.0e-4 for point in drill_xyz)
    else:
        drill_xyz = [points[0]]
    predrill_disks = [(point[0], point[1], drill_radius) for point in drill_xyz]
    predrill_disks.extend(previous_disks)
    stock_box = _setup_stock_box_cm(setup)
    moves, no_retract, max_excess_cm, _reports = retract_moves(
        points, tool_radius, predrill_disks, retract_length_cm, retract_angle_rad, allowance_cm, stock_box,
    )
    stock_top_cm = adsk.cam.FloatParameterValue.cast(
        setup.parameters.itemByName('job_stockOffsetTop').value
    ).value
    predrill, _predrill_sketch = create_predrill(
        setup, design, drill_tool, drill_xyz, stock_top_cm, plunge_feed,
    )
    sketch = design.rootComponent.sketches.add(design.rootComponent.xYConstructionPlane)
    lines = []
    for start, end, _straight in moves:
        lines.append(sketch.sketchCurves.sketchLines.addByTwoPoints(
            adsk.core.Point3D.create(start[0], start[1], start[2]),
            adsk.core.Point3D.create(end[0], end[1], end[2]),
        ))
    operation_input = setup.operations.createInput('trace')
    operation_input.displayName = OPERATION_NAME
    operation_input.generationMode = adsk.cam.AutomaticGenerationModes.SkipGeneration
    parameters = operation_input.parameters
    curves = adsk.cam.CadContours2dParameterValue.cast(parameters.itemByName('curves').value)
    selections = curves.getCurveSelections()
    for line in lines:
        chain = selections.createNewChainSelection()
        chain.inputGeometry = [line]
        chain.isOpen = True
        chain.isReverted = False
    curves.applyCurveSelections(selections)
    set_choice(parameters, 'compensation', 'center')
    adsk.cam.FloatParameterValue.cast(parameters.itemByName('axialOffset').value).value = 0.0
    adsk.cam.BooleanParameterValue.cast(parameters.itemByName('preserveOrder').value).value = True
    adsk.cam.BooleanParameterValue.cast(parameters.itemByName('bothWays').value).value = False
    adsk.cam.BooleanParameterValue.cast(parameters.itemByName('keepToolDown').value).value = False
    adsk.cam.BooleanParameterValue.cast(parameters.itemByName('doLeadIn').value).value = False
    adsk.cam.BooleanParameterValue.cast(parameters.itemByName('doLeadOut').value).value = False
    set_choice(parameters, 'retractionPolicy', 'full')
    _set_trace_heights(parameters, units)
    adsk.cam.BooleanParameterValue.cast(parameters.itemByName('useZFeed').value).value = True
    operation = setup.operations.add(operation_input)
    cam = adsk.cam.CAM.cast(design.parentDocument.products.itemByProductType('CAMProductType'))
    operation.tool = shared_document_tool(cam, tool)
    # 逃げ線は切削送り。線の端からフィード高さまでは引き上げ送り。
    # 早送りは G0 にできず、退出送りを 10000 mm/min にする。
    exit_feed = TRACE_RAPID_LIFT if lift_rapid else lift_feed
    _set_feed(operation.parameters, 'tool_feedExit', exit_feed)
    _set_feed(operation.parameters, 'tool_feedPlunge', plunge_feed)
    _set_feed(operation.parameters, 'tool_feedCutting', retract_feed)
    cutter_mm = cm_to_mm(units, tool_radius * 2.0)
    drill_mm = cm_to_mm(units, drill_radius * 2.0)
    notices = []
    if abs(drill_mm - cutter_mm) < 0.001:
        notices.append('下穴径とカッター径が同じため、引き上げ時に工具が穴の壁をこすります')
    elif drill_mm < cutter_mm:
        notices.append('最初の突きは逃げなしになります')
    dead_mm = cm_to_mm(units, dead_center_cm)
    if drill_mm <= dead_mm + 1.0e-6:
        notices.append('下穴が小さく、カッター中心の刃のない部分が材料に当たります')
    if shallow:
        notices.append('下穴の深さが床＋底の取り代より浅いです')
    if use_previous and not previous_disks:
        notices.append('前のプランジ工程が無いので、新品の材料として計算しました')
    edge_mm = cm_to_mm(units, edge_cm)
    if lateral_cm > edge_cm + 1.0e-6 or forward_cm > edge_cm + 1.0e-6:
        notices.append('ピッチが刃の有効長を超えています。刃のない部分が材料に当たります')
    max_out_mm = cm_to_mm(units, max_excess_cm)
    remain_mm = cm_to_mm(units, remain_cm)
    note = (
        'NO_RETRACT={} POINTS={} ADDED={} REMAIN_MM={:.3f} MAX_OUT_MM={:.4f} '
        'ALLOW_MM={:.3f} DEAD_MM={:.3f} EDGE_MM={:.3f} L_MM={:.3f} THETA_DEG={:.1f} '
        'PLUNGE_FEED={} RETRACT_FEED={} LIFT={}'
    ).format(
        no_retract,
        len(points),
        len(added_xy),
        remain_mm,
        max_out_mm,
        cm_to_mm(units, allowance_cm),
        dead_mm,
        edge_mm,
        cm_to_mm(units, retract_length_cm),
        math.degrees(retract_angle_rad),
        plunge_feed,
        retract_feed,
        exit_feed,
    )
    if notices:
        note += '\n' + '\n'.join(notices)
        operation.noteIconColor = adsk.cam.NoteIconColors.Yellow
    operation.notes = note
    predrill.notes = note
    sketch.name = 'Plunge_trace_' + operation.name
    sketch.isVisible = False
    _save_attributes(operation, {
        'lateralMm': '{:.4f}'.format(cm_to_mm(units, lateral_cm)),
        'forwardMm': '{:.4f}'.format(cm_to_mm(units, forward_cm)),
        'floorStockMm': '{:.4f}'.format(cm_to_mm(units, floor_stock_cm)),
        'wallStockMm': '{:.4f}'.format(cm_to_mm(units, wall_stock_cm)),
        'zigzag': '1' if zigzag else '0',
        'retractLengthMm': '{:.4f}'.format(cm_to_mm(units, retract_length_cm)),
        'retractAngleDeg': '{:.4f}'.format(math.degrees(retract_angle_rad)),
        'allowanceMm': '{:.4f}'.format(cm_to_mm(units, allowance_cm)),
        'maxOutMm': '{:.4f}'.format(max_out_mm),
        'deadCenterMm': '{:.4f}'.format(dead_mm),
        'edgeMm': '{:.4f}'.format(edge_mm),
        'restThresholdMm': '{:.4f}'.format(cm_to_mm(units, rest_threshold_cm)),
        'addedPoints': len(added_xy),
        'remainMm': '{:.4f}'.format(remain_mm),
        'plungeFeed': plunge_feed,
        'retractFeed': retract_feed,
        'liftRapid': '1' if lift_rapid else '0',
        'liftFeed': exit_feed,
        'noRetract': no_retract,
        'drillDiameterMm': '{:.4f}'.format(drill_mm),
        'cutterDiameterMm': '{:.4f}'.format(cutter_mm),
        'pointCount': len(points),
    })
    for point_index, point in enumerate(points):
        operation.attributes.add(
            'MFPlunge',
            'pt{}'.format(point_index),
            '{:.4f},{:.4f}'.format(cm_to_mm(units, point[0]), cm_to_mm(units, point[1])),
        )
    warning = generate(cam, operation)
    predrill_warning = generate(cam, predrill)
    return operation, predrill, no_retract, max_out_mm, len(added_xy), remain_mm, notices, warning, predrill_warning


def floor_z_cm(face):
    face = adsk.fusion.BRepFace.cast(face)
    if face is None or face.geometry.surfaceType != adsk.core.SurfaceTypes.PlaneSurfaceType:
        raise RuntimeError('底は平らな面を1つ選んでください')
    normal = adsk.core.Plane.cast(face.geometry).normal
    if abs(abs(normal.z) - 1.0) > 1.0e-3:
        raise RuntimeError('底の面が水平ではありません')
    return face.centroid.z


def make_sketch_points(design, xy_cm, z_cm):
    root = design.rootComponent
    sketch = root.sketches.add(root.xYConstructionPlane)
    points = []
    for x_cm, y_cm in xy_cm:
        points.append(sketch.sketchPoints.add(adsk.core.Point3D.create(x_cm, y_cm, z_cm)))
    return sketch, points


def create_operation(
    tool,
    tip_width_cm,
    depth_step_cm,
    boundary_entities,
    floor_face,
    lateral_cm,
    forward_cm,
    floor_stock_cm,
    wall_stock_cm,
    zigzag,
):
    app, current = document()
    design = adsk.fusion.Design.cast(current.products.itemByProductType('DesignProductType'))
    units = design.unitsManager
    cam = ensure_cam(app, current)
    setup = ensure_setup(cam)
    radius_cm = tool_diameter_cm(tool) / 2.0
    if radius_cm <= 0:
        raise RuntimeError('工具径が取れません')
    if floor_stock_cm < 0 or wall_stock_cm < 0:
        raise RuntimeError('取り代が負です')
    loops = boundary_loops(boundary_entities)
    xy_cm = grid_points(
        loops,
        radius_cm + wall_stock_cm,
        lateral_cm,
        forward_cm,
        zigzag,
    )
    if not xy_cm:
        raise RuntimeError('工具中心が入る範囲がありません')
    z_cm = floor_z_cm(floor_face) + floor_stock_cm
    sketch, points = make_sketch_points(design, xy_cm, z_cm)
    operation_input = setup.operations.createInput('drill')
    operation_input.displayName = OPERATION_NAME
    operation_input.generationMode = adsk.cam.AutomaticGenerationModes.SkipGeneration
    parameters = operation_input.parameters
    set_choice(parameters, 'holeMode', 'selection-points')
    adsk.cam.CadObjectParameterValue.cast(parameters.itemByName('holePoints').value).value = points
    set_choice(parameters, 'cycleType', 'break-through-drilling')
    # 部品の上から入る。WCS 原点からの固定値だと、このモデルではストックの中になる。
    set_choice(parameters, 'clearanceHeight_mode', 'from stock top')
    set_length_mm(parameters, units, 'clearanceHeight_offset', CLEARANCE_MM)
    set_choice(parameters, 'retractHeight_mode', 'from stock top')
    set_length_mm(parameters, units, 'retractHeight_offset', RETRACT_MM)
    set_choice(parameters, 'feedHeight_mode', 'from stock top')
    set_length_mm(parameters, units, 'feedHeight_offset', FEED_MM)
    set_choice(parameters, 'topHeight_mode', 'from stock top')
    set_length_mm(parameters, units, 'topHeight_offset', TOP_MM)
    # スケッチ点の Z は from hole top で穴ごとの底になる。
    # セットアップの stock top offset の分だけ下へずれるので、同じ量を底のオフセットで戻す。
    set_choice(parameters, 'bottomHeight_mode', 'from hole top')
    stock_top_cm = adsk.cam.FloatParameterValue.cast(
        setup.parameters.itemByName('job_stockOffsetTop').value
    ).value
    adsk.cam.FloatParameterValue.cast(parameters.itemByName('bottomHeight_offset').value).value = stock_top_cm
    operation = setup.operations.add(operation_input)
    cam = adsk.cam.CAM.cast(design.parentDocument.products.itemByProductType('CAMProductType'))
    operation.tool = shared_document_tool(cam, tool)
    operation.notes = (
        'TIP_WIDTH_MM={:.3f} DEPTH_STEP_MM={:.3f} '
        'LATERAL_MM={:.3f} FORWARD_MM={:.3f} '
        'FLOOR_STOCK_MM={:.3f} WALL_STOCK_MM={:.3f} DIR={} POINTS={}'
    ).format(
        cm_to_mm(units, tip_width_cm),
        cm_to_mm(units, depth_step_cm),
        cm_to_mm(units, lateral_cm),
        cm_to_mm(units, forward_cm),
        cm_to_mm(units, floor_stock_cm),
        cm_to_mm(units, wall_stock_cm),
        'zigzag' if zigzag else 'oneway',
        len(points),
    )
    sketch.name = 'Plunge_points_' + operation.name
    sketch.isVisible = False
    warning = generate(cam, operation)
    return operation, warning


def generate(cam, operation):
    # 完了フラグが、ツールパスが付くより先に立つことがある。そのときはもう一度出す。
    for _attempt in range(2):
        future = cam.generateToolpath(operation)
        started = time.time()
        while not future.isGenerationCompleted and time.time() - started < 90:
            adsk.doEvents()
            time.sleep(0.2)
        adsk.doEvents()
        if operation.hasToolpath or operation.hasError:
            break
        time.sleep(0.3)
        adsk.doEvents()
        if operation.hasToolpath or operation.hasError:
            break
    if operation.hasError:
        return operation.error
    return operation.warning


def active_setup(cam):
    for index in range(cam.setups.count):
        setup = cam.setups.item(index)
        if setup.isActive:
            return setup
    if cam.setups.count:
        return cam.setups.item(0)
    return None


def browser_operations(setup):
    found = []

    def walk(container):
        children = container.children
        for index in range(children.count):
            child = children.item(index)
            operation = adsk.cam.Operation.cast(child)
            if operation is not None:
                found.append(operation)
            elif hasattr(child, 'children'):
                walk(child)

    walk(setup)
    return found


def selected_records(cam):
    found = []
    for index in range(cam.setups.count):
        for operation in browser_operations(cam.setups.item(index)):
            if operation.isSelected and plunge_path.has_plunge_record(operation):
                found.append(operation)
    return found


def operation_label(operation):
    label = operation.name
    if operation.isSuppressed:
        label += i18n.t('suppressed')
    return label


def source_notice(operation):
    lines = []
    if plunge_path.is_trace_source(operation):
        lines.append(i18n.t('notice_trace'))
        return '\n'.join(lines)
    if plunge_path.is_experimental_3d(operation):
        lines.append(i18n.t('notice_experimental'))
        if (
            plunge_path.is_parallel3d(operation) or plunge_path.is_spiral3d(operation)
            or plunge_path.is_morphed_spiral3d(operation)
            or plunge_path.is_radial3d(operation)
        ):
            lines.append(i18n.t('notice_surface'))
        else:
            lines.append(i18n.t('notice_horizontal'))
        return '\n'.join(lines)
    if plunge_path.is_slot2d(operation):
        lines.append(i18n.t('notice_slot'))
        return '\n'.join(lines)
    if plunge_path.is_adaptive2d(operation):
        lines.append(i18n.t('notice_adaptive2d'))
        return '\n'.join(lines)
    if plunge_path.is_adaptive(operation):
        lines.append(i18n.t('adaptive_dense'))
    if not plunge_path.is_supported(operation):
        lines.append(i18n.t('unsupported'))
    elif plunge_path.is_contour2d(operation):
        lines.append(i18n.t('notice_contour'))
    elif plunge_path.finish_inputs_available(operation):
        lines.append(i18n.t('notice_pocket_finish'))
    else:
        lines.append(i18n.t('notice_pocket'))
        lines.append(i18n.t('notice_pocket_nofinish'))
    return '\n'.join(lines)


def dialog_info(mode):
    body = i18n.t('info_edit') if mode == 'edit' else i18n.t('info_create')
    return i18n.t('dialog_version', version=ADDIN_VERSION) + '\n' + body


def dialog_text(mode, operation):
    notice = source_notice(operation) if operation is not None else ''
    if operation is not None and (
        plunge_path.is_experimental_3d(operation) or plunge_path.is_slot2d(operation)
        or plunge_path.is_trace_source(operation)
    ):
        return notice
    if notice:
        return dialog_info(mode) + '\n' + notice
    return dialog_info(mode)


def suggested_yaw_degrees(operation):
    if operation is None:
        return 135.0
    angle, _param, _value = plunge_path.compensation_yaw(operation)
    if angle is None:
        return 135.0
    return angle


def apply_finish_option(inputs, operation, fill_angle):
    enabled = bool(inputs.itemById('finishOption').value)
    step = inputs.itemById('finishStep')
    yaw = inputs.itemById('finishYaw')
    step.isVisible = enabled
    yaw.isVisible = enabled
    if fill_angle:
        yaw.value = math.radians(suggested_yaw_degrees(operation))


class DialogState:
    def __init__(self):
        self.filling = False
        self.operations = []
        self.drills = []
        self.mode = 'create'
        self.edit_operation = None
        self.units = None
        self.missing_source = False


def predrill_operations(operations, source):
    found = []
    source_id = None if source is None else source.operationId
    for operation in operations:
        if source_id is not None and operation.operationId == source_id:
            continue
        if operation.isSuppressed:
            continue
        if 'drill' not in (operation.strategy or '').lower():
            continue
        found.append(operation)
    return found


def predrill_selection_index(drills, preset):
    # 0 は「なし」。記録が無い、空、一覧に無いときはなし。
    if not preset:
        return 0
    wanted_id = str(preset.get('predrillId') or '')
    wanted_name = preset.get('predrillName') or ''
    if not wanted_id and not wanted_name:
        return 0
    if wanted_id:
        for index, operation in enumerate(drills):
            if str(operation.operationId) == wanted_id:
                return index + 1
    if wanted_name:
        for index, operation in enumerate(drills):
            if operation.name == wanted_name:
                return index + 1
    return 0


def fill_predrill_items(dropdown, drills, selected_index):
    items = dropdown.listItems
    items.clear()
    items.add(i18n.t('none'), selected_index <= 0)
    for index, operation in enumerate(drills):
        items.add(operation.name, index + 1 == selected_index)


def fill_dialog(inputs, state, preset=None):
    state.filling = True
    try:
        inputs.addTextBoxCommandInput('info', '', dialog_info(state.mode), 7, True)
        dropdown = inputs.addDropDownCommandInput(
            'source',
            i18n.t('source'),
            adsk.core.DropDownStyles.TextListDropDownStyle,
        )
        dropdown.tooltip = i18n.t('source_tip')
        selected_index = 0
        if preset and preset.get('sourceId') is not None:
            for index, operation in enumerate(state.operations):
                if operation.operationId == int(preset['sourceId']):
                    selected_index = index
                    break
        elif state.mode == 'create':
            for index, operation in enumerate(state.operations):
                if plunge_path.is_pocket2d(operation):
                    selected_index = index
                    break
            else:
                for index, operation in enumerate(state.operations):
                    if plunge_path.is_contour2d(operation):
                        selected_index = index
                        break
        if not state.operations:
            dropdown.listItems.add(i18n.t('no_operation_item'), True)
        for index, operation in enumerate(state.operations):
            dropdown.listItems.add(operation_label(operation), index == selected_index)
        source = state.operations[selected_index] if state.operations else None
        state.drills = predrill_operations(state.operations, source)
        predrill = inputs.addDropDownCommandInput(
            'predrill',
            i18n.t('predrill'),
            adsk.core.DropDownStyles.TextListDropDownStyle,
        )
        predrill.tooltip = i18n.t('predrill_tip')
        fill_predrill_items(predrill, state.drills, predrill_selection_index(state.drills, preset))
        tool = None
        if state.operations:
            tool = state.operations[selected_index].tool
        diameter_cm = tool_diameter_cm(tool)
        forward_cm = diameter_cm * 0.15
        length_cm = mm_to_cm(state.units, 1.0)
        angle = math.radians(60.0)
        if preset:
            if preset.get('forwardMm'):
                forward_cm = mm_to_cm(state.units, float(preset['forwardMm']))
            if preset.get('retractLengthMm'):
                length_cm = mm_to_cm(state.units, float(preset['retractLengthMm']))
            if preset.get('retractAngleDeg'):
                angle = math.radians(float(preset['retractAngleDeg']))
        forward_input = inputs.addValueInput(
            'forwardStep',
            i18n.t('forward'),
            'mm',
            adsk.core.ValueInput.createByReal(forward_cm),
        )
        forward_input.tooltip = i18n.t('forward_tip')
        length_input = inputs.addValueInput(
            'retractLength',
            i18n.t('retract_length'),
            'mm',
            adsk.core.ValueInput.createByReal(length_cm),
        )
        length_input.tooltip = i18n.t('retract_length_tip')
        angle_input = inputs.addValueInput(
            'retractAngle',
            i18n.t('retract_angle'),
            'deg',
            adsk.core.ValueInput.createByReal(angle),
        )
        angle_input.tooltip = i18n.t('retract_angle_tip')
        angle_input.minimumValue = math.radians(10.0)
        angle_input.maximumValue = math.pi / 2.0
        notice = inputs.addTextBoxCommandInput('retractNotice', '', '', 2, True)
        notice.isVisible = False
        extend_on = bool(preset and preset.get('extendStart') == '1')
        extend_input = inputs.addBoolValueInput('extendStart', i18n.t('extend_start'), True, '', extend_on)
        extend_input.tooltip = i18n.t('extend_start_tip')
        finish_cm = mm_to_cm(state.units, 1.0)
        finish_on = False
        selected = state.operations[selected_index] if state.operations else None
        finish_yaw = math.radians(suggested_yaw_degrees(selected))
        if preset:
            if preset.get('finishStepMm'):
                finish_cm = mm_to_cm(state.units, float(preset['finishStepMm']))
            if 'finishOption' in preset:
                finish_on = preset.get('finishOption') == '1'
            elif preset.get('finishAuto') == '1':
                finish_on = True
            if preset.get('finishYawDeg'):
                finish_yaw = math.radians(float(preset['finishYawDeg']))
        finish_input = inputs.addBoolValueInput('finishOption', i18n.t('finish_option'), True, '', finish_on)
        finish_input.tooltip = i18n.t('finish_option_tip')
        step_input = inputs.addValueInput(
            'finishStep',
            i18n.t('finish_step'),
            'mm',
            adsk.core.ValueInput.createByReal(finish_cm),
        )
        step_input.tooltip = i18n.t('finish_step_tip')
        yaw_input = inputs.addValueInput(
            'finishYaw',
            i18n.t('finish_yaw'),
            'deg',
            adsk.core.ValueInput.createByReal(finish_yaw),
        )
        yaw_input.tooltip = i18n.t('finish_yaw_tip')
        yaw_input.minimumValue = -math.pi
        yaw_input.maximumValue = math.pi
        step_input.isVisible = finish_on
        yaw_input.isVisible = finish_on
        if state.missing_source:
            inputs.itemById('info').text = i18n.t('deleted_source')
        elif state.operations:
            inputs.itemById('info').text = dialog_text(state.mode, state.operations[selected_index])
    finally:
        state.filling = False


class CreatedHandler(adsk.core.CommandCreatedEventHandler):
    def __init__(self, mode):
        super().__init__()
        self.mode = mode

    def notify(self, args):
        ui = adsk.core.Application.get().userInterface
        try:
            command = adsk.core.Command.cast(args.command)
            app, current = document()
            design = adsk.fusion.Design.cast(current.products.itemByProductType('DesignProductType'))
            cam = ensure_cam(app, current)
            state = DialogState()
            state.mode = self.mode
            state.units = design.unitsManager
            preset = None
            if self.mode == 'edit':
                targets = selected_records(cam)
                if not targets and _edit_target_id is not None:
                    target = plunge_path.find_operation_by_id(cam, _edit_target_id)
                    if target is not None:
                        targets = [target]
                if len(targets) != 1:
                    ui.messageBox(i18n.t('select_one'))
                    return
                state.edit_operation = targets[0]
                preset = plunge_path.read_attributes(state.edit_operation)
                if 'sourceId' not in preset:
                    ui.messageBox(i18n.t('no_record'))
                    return
                source = plunge_path.find_operation_by_id(cam, preset['sourceId'])
                state.missing_source = source is None
                state.operations = browser_operations(state.edit_operation.parentSetup)
            else:
                setup = active_setup(cam)
                if setup is None:
                    ui.messageBox(i18n.t('no_setup'))
                    return
                state.operations = browser_operations(setup)
            # アドインが書いた Trace は編集対象。元工程の一覧には出さない。
            state.operations = [
                operation for operation in state.operations
                if not plunge_path.has_plunge_record(operation)
            ]
            try:
                command.isAutoExecute = False
            except Exception:
                pass
            # executePreview は登録しない。入力を変えても変換は走らず、OK のときだけ実行する。
            inputs = command.commandInputs
            fill_dialog(inputs, state, preset)
            # ラベル列が省略記号で切れない幅。高さ 0 は入力に合わせる。
            command.setDialogSize(560, 0)
            changed = InputChangedHandler(state)
            command.inputChanged.add(changed)
            validate = ValidateHandler(state)
            command.validateInputs.add(validate)
            execute = ExecuteHandler(state)
            command.execute.add(execute)
            _handlers.extend((changed, validate, execute, state))
        except Exception:
            ui.messageBox(i18n.t('dialog_open_failed', detail=traceback.format_exc()))


class InputChangedHandler(adsk.core.InputChangedEventHandler):
    def __init__(self, state):
        super().__init__()
        self.state = state

    def notify(self, args):
        ui = adsk.core.Application.get().userInterface
        try:
            if self.state.filling:
                return
            changed = args.input
            if changed is None or not self.state.operations:
                return
            inputs = changed.parentCommand.commandInputs
            if changed.id == 'finishOption':
                selected = inputs.itemById('source').selectedItem
                operation = None
                if selected is not None and 0 <= selected.index < len(self.state.operations):
                    operation = self.state.operations[selected.index]
                apply_finish_option(inputs, operation, fill_angle=False)
                return
            if changed.id != 'source':
                return
            selected = inputs.itemById('source').selectedItem
            if selected is None or selected.index < 0 or selected.index >= len(self.state.operations):
                return
            operation = self.state.operations[selected.index]
            diameter_cm = tool_diameter_cm(operation.tool)
            inputs.itemById('forwardStep').value = diameter_cm * 0.15
            inputs.itemById('info').text = dialog_text(self.state.mode, operation)
            self.state.filling = True
            try:
                self.state.drills = predrill_operations(self.state.operations, operation)
                current = inputs.itemById('predrill').selectedItem
                kept = '' if current is None or current.index <= 0 else current.name
                fill_predrill_items(
                    inputs.itemById('predrill'),
                    self.state.drills,
                    predrill_selection_index(self.state.drills, {'predrillName': kept}),
                )
            finally:
                self.state.filling = False
            apply_finish_option(inputs, operation, fill_angle=True)
        except Exception:
            ui.messageBox(i18n.t('source_change_failed', detail=traceback.format_exc()))


def retract_reasons(inputs, state):
    reasons = []
    angle_deg = math.degrees(inputs.itemById('retractAngle').value)
    length_mm = cm_to_mm(state.units, inputs.itemById('retractLength').value)
    if angle_deg < 10.0 - 1.0e-4 or angle_deg > 90.0 + 1.0e-4:
        reasons.append(i18n.t('retract_angle_error'))
    radius_mm = None
    selected = inputs.itemById('source').selectedItem
    if selected is not None and state.operations and 0 <= selected.index < len(state.operations):
        radius_mm = cm_to_mm(state.units, tool_diameter_cm(state.operations[selected.index].tool) / 2.0)
    if radius_mm is None:
        if length_mm <= 1.0e-9:
            reasons.append(i18n.t('retract_length_positive'))
    elif length_mm <= 1.0e-9 or length_mm > radius_mm + 1.0e-6:
        reasons.append(i18n.t('retract_length_error', radius='{:.1f}'.format(radius_mm)))
    return reasons


class ValidateHandler(adsk.core.ValidateInputsEventHandler):
    def __init__(self, state):
        super().__init__()
        self.state = state

    def notify(self, args):
        inputs = args.inputs
        reasons = retract_reasons(inputs, self.state)
        notice = inputs.itemById('retractNotice')
        if notice is not None:
            notice.text = '\n'.join(reasons)
            notice.isVisible = bool(reasons)
        if reasons:
            args.areInputsValid = False


class ExecuteHandler(adsk.core.CommandEventHandler):
    def __init__(self, state):
        super().__init__()
        self.state = state

    def notify(self, args):
        ui = adsk.core.Application.get().userInterface
        try:
            inputs = args.command.commandInputs
            if self.state.missing_source:
                ui.messageBox(i18n.t('deleted_source'))
                return
            if not self.state.operations:
                ui.messageBox(i18n.t('no_operations'))
                return
            selected = inputs.itemById('source').selectedItem
            index = None if selected is None else selected.index
            if index is None or index < 0 or index >= len(self.state.operations):
                ui.messageBox(i18n.t('select_source'))
                return
            source = self.state.operations[index]
            if self.state.mode == 'edit':
                app, current = document()
                cam = ensure_cam(app, current)
                preset = plunge_path.read_attributes(self.state.edit_operation)
                stored = None
                if preset.get('sourceId'):
                    stored = plunge_path.find_operation_by_id(cam, preset['sourceId'])
                if preset.get('sourceId') and stored is None:
                    ui.messageBox(i18n.t('deleted_source'))
                    return
            notices = []
            if (
                plunge_path.is_adaptive(source)
                and not plunge_path.is_adaptive3d(source)
                and not plunge_path.is_adaptive2d(source)
            ):
                notices.append(i18n.t('adaptive_dense'))
            if not plunge_path.is_supported(source):
                notices.append(i18n.t('unsupported'))
                ui.messageBox('\n'.join(notices))
                return
            if notices:
                ui.messageBox('\n'.join(notices))
            reasons = retract_reasons(inputs, self.state)
            if reasons:
                ui.messageBox('\n'.join(reasons))
                return
            forward_mm = cm_to_mm(self.state.units, inputs.itemById('forwardStep').value)
            length_mm = cm_to_mm(self.state.units, inputs.itemById('retractLength').value)
            angle_deg = math.degrees(inputs.itemById('retractAngle').value)
            finish_step_mm = cm_to_mm(self.state.units, inputs.itemById('finishStep').value)
            finish_option = bool(inputs.itemById('finishOption').value)
            finish_yaw_deg = math.degrees(inputs.itemById('finishYaw').value)
            extend_start = bool(inputs.itemById('extendStart').value)
            predrill_item = inputs.itemById('predrill').selectedItem
            predrill_index = None if predrill_item is None else predrill_item.index
            predrill = None
            if predrill_index is not None and predrill_index > 0:
                drill_at = predrill_index - 1
                if 0 <= drill_at < len(self.state.drills):
                    predrill = self.state.drills[drill_at]
            app, current = document()
            design = adsk.fusion.Design.cast(current.products.itemByProductType('DesignProductType'))
            cam = ensure_cam(app, current)
            existing = self.state.edit_operation
            if existing is not None:
                existing = plunge_path.find_operation_by_id(cam, existing.operationId) or existing
            outcome = plunge_path.convert_operation(
                design, cam, source, forward_mm, length_mm, angle_deg, existing=existing,
                finish_step_mm=finish_step_mm, finish_option=finish_option, finish_yaw_deg=finish_yaw_deg,
                wait_for_toolpath=True, extend_start=extend_start, predrill=predrill,
            )
            ui.messageBox(
                i18n.t('dialog_version', version=ADDIN_VERSION) + '\n' + outcome['message']
            )
        except Exception:
            text = traceback.format_exc()
            if i18n.t('deleted_source') in text:
                ui.messageBox(i18n.t('deleted_source'))
                return
            ui.messageBox(i18n.t('convert_failed', detail=text))


def resource_folder():
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), 'resources', 'PlungeRoughing2D')


def milling_tab(ui):
    workspace = ui.workspaces.itemById(WORKSPACE_ID)
    tab = workspace.toolbarTabs.itemById('MillingTab')
    if tab is None:
        raise RuntimeError(i18n.t('no_milling_tab'))
    return tab


def milling_modify_panel(ui):
    # 表示名は言語で変わる。ミリングタブの Modify は CAMEditPanel。
    tab = milling_tab(ui)
    panel = tab.toolbarPanels.itemById(MODIFY_PANEL_ID)
    if panel is not None:
        return panel
    for index in range(tab.toolbarPanels.count):
        candidate = tab.toolbarPanels.item(index)
        if (candidate.name or '').strip().lower() in ('modify', '修正'):
            return candidate
    raise RuntimeError(i18n.t('no_modify_panel'))


def workspace_panels(ui):
    workspace = ui.workspaces.itemById(WORKSPACE_ID)
    panels = []
    tabs = workspace.toolbarTabs
    for index in range(tabs.count):
        tab = tabs.item(index)
        for panel_index in range(tab.toolbarPanels.count):
            panels.append(tab.toolbarPanels.item(panel_index))
    return panels


def remove_controls(controls, command_id):
    removed = 0
    control = controls.itemById(command_id)
    if control:
        control.deleteMe()
        removed += 1
    dropdowns = []
    for index in range(controls.count):
        dropdown = adsk.core.DropDownControl.cast(controls.item(index))
        if dropdown is not None:
            dropdowns.append(dropdown)
    for dropdown in dropdowns:
        removed += remove_controls(dropdown.controls, command_id)
    return removed


def remove_existing_command(ui):
    global _menu_handler
    for panel in workspace_panels(ui):
        remove_controls(panel.controls, COMMAND_ID)
        remove_controls(panel.controls, EDIT_COMMAND_ID)
    for panel_id in (LEGACY_PANEL_ID, MODIFY_PANEL_ID):
        try:
            panel = milling_tab(ui).toolbarPanels.itemById(panel_id)
        except Exception:
            panel = None
        if panel is not None:
            remove_controls(panel.controls, COMMAND_ID)
            remove_controls(panel.controls, EDIT_COMMAND_ID)
    try:
        legacy = ui.workspaces.itemById(WORKSPACE_ID).toolbarPanels.itemById(LEGACY_PANEL_ID)
    except Exception:
        legacy = None
    if legacy is not None:
        remove_controls(legacy.controls, COMMAND_ID)
        remove_controls(legacy.controls, EDIT_COMMAND_ID)
    for command_id in (COMMAND_ID, EDIT_COMMAND_ID):
        definition = ui.commandDefinitions.itemById(command_id)
        if definition:
            definition.deleteMe()
    if _menu_handler is not None:
        try:
            ui.markingMenuDisplaying.remove(_menu_handler)
        except Exception:
            pass
        _menu_handler = None
    _handlers.clear()


class MarkingMenuHandler(adsk.core.MarkingMenuEventHandler):
    def notify(self, args):
        global _edit_target_id
        try:
            app = adsk.core.Application.get()
            current = app.activeDocument
            if current is None:
                return
            cam = adsk.cam.CAM.cast(current.products.itemByProductType('CAMProductType'))
            if cam is None:
                return
            targets = selected_records(cam)
            event_args = adsk.core.MarkingMenuEventArgs.cast(args)
            controls = event_args.linearMarkingMenu.controls
            existing = controls.itemById(EDIT_COMMAND_ID)
            if len(targets) != 1:
                _edit_target_id = None
                if existing:
                    existing.deleteMe()
                return
            _edit_target_id = targets[0].operationId
            if existing is None:
                definition = app.userInterface.commandDefinitions.itemById(EDIT_COMMAND_ID)
                if definition is not None:
                    controls.addCommand(definition)
        except Exception:
            return


def run(context):
    global _menu_handler
    import importlib
    i18n.FORCE_LANGUAGE = FORCE_LANGUAGE
    importlib.reload(plunge_path)
    app = adsk.core.Application.get()
    ui = app.userInterface
    try:
        app.log('Plunge Roughing add-in v{} starting'.format(ADDIN_VERSION))
        remove_existing_command(ui)
        definition = ui.commandDefinitions.addButtonDefinition(
            COMMAND_ID,
            i18n.t('button_create'),
            i18n.t('button_create_tip'),
            resource_folder(),
        )
        created = CreatedHandler('create')
        definition.commandCreated.add(created)
        _handlers.append(created)
        panel = milling_modify_panel(ui)
        control = panel.controls.addCommand(definition)
        control.isPromoted = True
        control.isPromotedByDefault = True
        edit_definition = ui.commandDefinitions.addButtonDefinition(
            EDIT_COMMAND_ID,
            i18n.t('button_edit'),
            i18n.t('button_edit_tip'),
            resource_folder(),
        )
        edit_created = CreatedHandler('edit')
        edit_definition.commandCreated.add(edit_created)
        _handlers.append(edit_created)
        _menu_handler = MarkingMenuHandler()
        ui.markingMenuDisplaying.add(_menu_handler)
        _handlers.append(_menu_handler)
        app.log('Plunge Roughing add-in v{} ready'.format(ADDIN_VERSION))
    except Exception:
        ui.messageBox(i18n.t('start_failed', detail=traceback.format_exc()))


def stop(context):
    ui = adsk.core.Application.get().userInterface
    try:
        remove_existing_command(ui)
    except Exception:
        ui.messageBox(i18n.t('stop_failed', detail=traceback.format_exc()))
