"""Translate App fixed-distance plans (metres) to firmware steps (centimetres)."""
import math

from app.core.errors import APIError
from app.schemas.gateway import route_budget


def distance_steps(metres):
    if type(metres) not in {int, float} or not 0 < metres <= 100 or not math.isfinite(metres):
        raise APIError(400, 'bad_request', '距离必须为有限正数，单位为米，且不超过100米；实际路线还需满足固件时长限制')
    centimetres = round(metres * 100)
    if centimetres < 1:
        raise APIError(400, 'bad_request', '目标距离小于固件 1 cm 分辨率')
    steps = []
    while centimetres > 0:
        amount = min(500, centimetres)
        steps.append({'action': 'forward', 'value': amount})
        centimetres -= amount
    return steps


def fixed_distance_steps(value, *, check_budget=True):
    if 'segments' not in value or value['segments'] == []:
        if value.get('steps') is not None:
            raise APIError(400, 'bad_request', 'targetM/segments 不能与标准 steps 混用')
        if value.get('targetM') is None:
            raise APIError(400, 'bad_request', 'fixed_distance 缺少距离：请提供 targetM（米），或米制 segments 数组')
        return distance_steps(value['targetM'])
    if value.get('steps') is not None:
        raise APIError(400, 'bad_request', '米制 segments 不能与标准 steps 混用；targetM 可同时提供，但须与 segments 总距离一致')
    segments = value['segments']
    if not isinstance(segments, list) or not 1 <= len(segments) <= 10:
        raise APIError(400, 'bad_request', 'fixed_distance 的 segments 必须为1–10项的平面数组，距离单位为米')
    steps = []
    forward_cm = 0
    for segment in segments:
        if not isinstance(segment, dict) or set(segment) != {'action', 'value'}:
            raise APIError(400, 'bad_request', 'fixed_distance 的每项 segment 需为 action/value 对象，value 单位为米')
        action = str(segment['action']).lower()
        if action in ('fwd', 'forward'):
            if type(segment['value']) not in (int, float) or not 0 < segment['value'] <= 50:
                raise APIError(400, 'bad_request', 'fwd 距离必须为正数且不超过50米')
            translated = distance_steps(segment['value'])
            forward_cm += sum(step['value'] for step in translated)
            steps.extend(translated)
        elif action == 'turn':
            angle = segment['value']
            if type(angle) not in (int, float) or not 5 <= abs(angle) <= 180 or angle != round(angle):
                raise APIError(400, 'bad_request', 'turn 需为 ±5–180 的整数角度（固件分辨率1度）')
            steps.append({'action': 'left' if angle < 0 else 'right', 'value': int(abs(angle))})
        else:
            raise APIError(400, 'bad_request', '米制 segments 仅支持 fwd/forward 或 turn')
    if value.get('targetM') is not None:
        target = value['targetM']
        if type(target) not in (int, float) or not 0 <= target <= 200:
            raise APIError(400, 'bad_request', '多段 targetM 必须为0–200米')
        # Compare the normalized centimetres, avoiding floating-point sum errors.
        # targetM is a redundant total, never an additional movement segment.
        if round(target * 100) != forward_cm:
            raise APIError(400, 'bad_request', 'targetM 与 segments 的总距离不一致（两者单位均为米），请核对后重试')
    if forward_cm > 20000:
        raise APIError(400, 'bad_request', '多段前进总距离不能超过200米')
    if check_budget and (len(steps) > 12 or route_budget(steps) > 120000):
        raise APIError(409, 'route_exceeds_firmware_budget',
                       f'任务距离已成功解析；转换后共{len(steps)}步，固件时长预算{route_budget(steps) / 1000:g}秒，超过单条路线12步或120秒限制。请缩短距离，或使用分段任务逐段确认执行')
    return steps
