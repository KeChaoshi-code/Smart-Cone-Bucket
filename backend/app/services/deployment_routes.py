"""Compile App turns into complete firmware routes; no simulated motor clock."""
from decimal import Decimal
from app.services import gateway as g
from app.schemas.gateway import route_budget


def normalize_turns(turns, turn, length):
    if turns is not None and not isinstance(turns, list):
        g.fault('invalid_turn', 'turns必须为数组或null')
    if turns and turn is not None:
        g.fault('invalid_turn', 'turn与非空turns不能同时出现')
    values = turns or ([turn] if turn is not None else [])
    if len(values) > 5:
        g.fault('invalid_turn', '转弯不能超过5处')
    result = []
    previous = Decimal(0)
    for index, value in enumerate(values, 1):
        if not isinstance(value, dict) or set(value) - {'dir', 'atM', 'deg'}:
            g.fault('invalid_turn', f'第{index}个转弯必须为包含dir、atM和可选deg的对象')
        direction = value.get('dir')
        if not isinstance(direction, str) or direction.lower() not in {'left', 'right'}:
            g.fault('invalid_turn', f'第{index}个转弯的dir必须为left或right')
        at = value.get('atM')
        if type(at) not in (int, float):
            g.fault('invalid_turn', f'第{index}个转弯的atM必须为有限数字')
        distance = Decimal(str(at))
        if not distance.is_finite() or distance * 10 != (distance * 10).to_integral_value():
            g.fault('invalid_turn', f'第{index}个转弯的atM必须为0.1米精度的有限数字')
        if not 0 < distance < Decimal(str(length)) or distance <= previous:
            g.fault('invalid_turn', f'第{index}个转弯须满足0<atM<L并按距离严格递增')
        angle = value.get('deg', 90)
        if type(angle) not in (int, float) or angle != 90:
            g.fault('invalid_turn', f'第{index}个转弯仅支持90度')
        result.append({'dir': direction.lower(), 'atM': float(distance), 'deg': 90.0})
        previous = distance
    return result


def stored_turns(data):
    metadata = data.get('metadata', {})
    return normalize_turns(metadata.get('turns'), metadata.get('turn') if not metadata.get('turns') else None, metadata.get('L', 0))


def route(metres, turns):
    target = Decimal(str(metres)) * 100
    if not target.is_finite() or target != target.to_integral_value() or target <= 0:
        g.fault('invalid_params', '目标距离必须为正数且精确到整数厘米；零距离目标请从运动计划移除')
    steps = []

    def forward(centimetres):
        while centimetres:
            value = min(centimetres, 500)
            steps.append({'action': 'forward', 'value': value})
            centimetres -= value

    previous = 0
    for turn in turns:
        point = int(Decimal(str(turn['atM'])) * 100)
        if point >= target:
            break
        forward(point - previous)
        steps.append({'action': turn['dir'], 'value': 90})
        previous = point
    forward(int(target) - previous)
    budget = route_budget(steps)
    if len(steps) > 12 or budget > 120000:
        g.fault('route_budget_exceeded',
            f'完整路线需要{len(steps)}段、预算{budget/1000:g}秒；当前固件最多12段、120秒，请减少转弯或缩短路线。5次90度转弯的最低预算为127.1秒，须升级设备协议',
            detail={'requiredSteps': len(steps), 'requiredBudgetMs': budget, 'maxSteps': 12, 'routeBudgetMs': 120000})
    return steps


def step_progress(node, raw):
    """Return the validated original route step and its encoder/time percentage."""
    index, percent = raw.get('deployment_step'), raw.get('step_progress_percent')
    steps = node.get('steps', [])
    if (raw.get('deployment_id') == node.get('task_id') and node.get('task_id')
        and raw.get('task_revision') == node.get('task_revision')
        and type(index) is int and 1 <= index <= len(steps)
        and type(percent) is int and 0 <= percent <= 100):
        return index, percent
    return None


def distance_progress(node, raw):
    target = node.get('targetM', 0)
    if not target:
        return 0, False, 'not_available'
    if node.get('result') == 'arrived':
        return target, True, 'firmware_completed'
    if not node.get('task_id'):
        return 0, True, 'not_started'
    progress = step_progress(node, raw)
    if progress:
        index, percent = progress
        steps = node['steps']
        centimetres = sum(s['value'] for s in steps[:index-1] if s['action'] in {'forward', 'backward'})
        if steps[index-1]['action'] in {'forward', 'backward'}:
            centimetres += steps[index-1]['value'] * percent / 100
        return round(max(0, min(target, centimetres / 100)), 4), True, 'device_step_progress'
    return 0, False, 'not_available'


def observe_turns(data, states, *, timestamp):
    """Persist each observed completed turn once, even if a poll skips steps."""
    if not stored_turns(data):
        return
    history = data.setdefault('turn_history', [])
    for node, raw in zip(data['nodes'], states):
        progress = step_progress(node, raw)
        completed_steps = len(node['steps']) if node.get('result') == 'arrived' else (progress[0]-1 + (progress[1] == 100) if progress else 0)
        known = node.get('nextTurnIndex', int(node.get('turnApplied') is True))
        turn_index = 0
        cumulative_cm = 0
        heading = 0
        for step_index, step in enumerate(node['steps']):
            if step['action'] in {'forward', 'backward'}:
                cumulative_cm += step['value']
            elif step['action'] in {'left', 'right'}:
                turn_index += 1
                heading = (heading + (90 if step['action'] == 'right' else -90)) % 360
                if step_index < completed_steps and turn_index > known:
                    history.append({'seq':len(history)+1, 'traceId':f"{node.get('task_id')}:turn:{turn_index}", 'type':'turn', 'from':node['target_device_code'], 'to':None,
                        'device_code':node['target_device_code'], 'turnIndex':turn_index,
                        'dir':step['action'], 'atM':cumulative_cm/100, 'deg':90,
                        'headingDeg':heading, 'state':'done', 'at':timestamp,
                        'source':'device_step_progress', 'poseMeasured':False,
                        'commandId':node.get('task_id'), 'taskRevision':node.get('task_revision')})
                    known = turn_index
        node['nextTurnIndex'] = known


def schematic_pose(node, raw):
    """A route-frame estimate, never GNSS/IMU or evidence of physical arrival."""
    if node.get('pose_uncertain'):
        return None
    steps = node.get('steps', [])
    if not node.get('task_id'):
        progress = (1, 0)
    elif node.get('result') == 'arrived':
        progress = (len(steps), 100)
    else:
        progress = step_progress(node, raw)
    if not progress:
        return None
    index, percent = progress
    # Integrate the reported step, including a partially completed turn.
    x = y = heading = 0.0
    for number, step in enumerate(steps):
        factor = 1 if number < index-1 else percent/100 if number == index-1 else 0
        if step['action'] in {'left', 'right'}:
            heading = (heading + step['value'] * factor * (1 if step['action'] == 'right' else -1)) % 360
        elif step['action'] in {'forward', 'backward'}:
            import math
            distance = step['value']/100 * factor * (1 if step['action'] == 'forward' else -1)
            x += distance * math.sin(math.radians(heading)); y += distance * math.cos(math.radians(heading))
    return {'pos':{'x':round(x,4), 'y':round(y,4)}, 'headingDeg':round(heading,4),
            'poseSource':'route_progress_estimate', 'poseMeasured':False,
            'headingReference':'deployment_start_assumed_north'}
