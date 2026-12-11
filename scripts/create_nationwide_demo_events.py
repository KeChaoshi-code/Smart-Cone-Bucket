"""Create the reviewed nationwide presentation dataset through the live Web API.

Default: validate and preview only. --apply creates demo records, preserves all
other events, and skips this batch's existing event codes on subsequent runs.
Credentials stay in memory; no users, devices or device commands are created.
"""
import argparse
from collections import Counter
import json
from pathlib import Path
import sys
import urllib.error
import urllib.parse
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'backend'))
DATASET = ROOT / 'docs/demo/nationwide-events.json'
SOURCE = 'demo-nationwide-v1'
PREFIX = 'DEMO-NATIONWIDE-V1-'


def load_dataset():
    from app.schemas.api import EventCreate
    document = json.loads(DATASET.read_text())
    entries = document['events']
    codes = set()
    for entry in entries:
        value = EventCreate.model_validate(entry['request'])
        if value.event_code in codes or not value.event_code.startswith(PREFIX) or value.source != SOURCE:
            raise ValueError('演示事件命名空间冲突')
        if not value.title.startswith('【演示】') or entry['status'] not in {'pending', 'active', 'closing'}:
            raise ValueError('演示标识或目标状态无效')
        if not 73 < value.longitude < 136 or not 18 < value.latitude < 54:
            raise ValueError('位置超出本批演示区域')
        if not entry['osm_way_id'] or entry['road_node'] != [value.longitude, value.latitude]:
            raise ValueError('事件位置必须与已获取的道路节点一致')
        codes.add(value.event_code)
    if len(codes) != 50 or len({entry['city'] for entry in entries}) != 42:
        raise ValueError('演示数据规模与预期不符')
    return document


def summary(document):
    entries = document['events']
    return {'events': len(entries), 'cities': len({e['city'] for e in entries}),
            'province_level_regions': len({e['province'] for e in entries}),
            'types': dict(Counter(e['request']['event_type'] for e in entries)),
            'statuses': dict(Counter(e['status'] for e in entries))}


def apply(document, origin):
    from sqlalchemy import select
    from app.db.session import get_session_factory
    from app.models import User
    from app.core.accounts import account_type
    from app.core.security import create_access_token
    with get_session_factory()() as db:
        user = next((u for u in db.scalars(select(User).where(User.enabled.is_(True), User.role == 'admin').order_by(User.id))
                     if account_type(u) in {'web', 'both'}), None)
        if user is None:
            raise ValueError('当前项目没有可用的云平台管理员')
        token = create_access_token(user.id)
    opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def request(method, path, value=None):
        payload = json.dumps(value, ensure_ascii=False).encode() if value is not None else None
        req = urllib.request.Request(origin + path, data=payload, method=method,
            headers={'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'})
        try:
            with opener.open(req, timeout=20) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            raise RuntimeError(f'事件接口返回 HTTP {error.code}，可重复执行补齐未完成记录') from None

    existing = {}
    for offset in range(0, 100001, 200):
        page = request('GET', '/api/v1/events?' + urllib.parse.urlencode({'q': PREFIX, 'limit': 200, 'offset': offset}))
        for event in page:
            if event['event_code'].startswith(PREFIX):
                existing[event['event_code']] = event
        if len(page) < 200:
            break
    # Preflight the entire batch before writing, preserving prior edits.
    for entry in document['events']:
        previous = existing.get(entry['request']['event_code'])
        if previous and (previous['source'] != SOURCE or previous['event_type'] != entry['request']['event_type']):
            raise ValueError('已有事件与演示数据冲突，未继续写入')

    created = skipped = resumed = 0
    for entry in document['events']:
        value = entry['request']
        event = existing.get(value['event_code'])
        if event is None:
            event = request('POST', '/api/v1/events', value)
            created += 1
        else:
            skipped += 1
        # Only finish this dataset's partial initial import; never reopen or
        # overwrite events that an operator subsequently closed/invalidated.
        if event['event_status'] == 'pending' and entry['status'] in {'active', 'closing'}:
            event = request('POST', f"/api/v1/events/{event['id']}/activate",
                {'description': '【演示】全国地图展示：确认虚构演示情景并激活'})
            resumed += 1
        if event['event_status'] == 'active' and entry['status'] == 'closing':
            request('POST', f"/api/v1/events/{event['id']}/request-close",
                {'description': '【演示】现场处置完成，展示待关闭的复核流程'})
        if (created + skipped) % 12 == 0:
            print(f'已处理 {created+skipped}/{len(document["events"])} 条', flush=True)
    return {'created': created, 'existing_skipped': skipped, 'activated': resumed}


def main():
    parser = argparse.ArgumentParser(description='全国道路演示事件：默认预览，--apply 写入当前项目')
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--api-url', default='http://127.0.0.1:8000')
    args = parser.parse_args()
    if args.api_url not in {'http://127.0.0.1:8000', 'http://127.0.0.1:8080'}:
        parser.error('仅允许连接当前项目的本机 API 或 Web 代理')
    try:
        document = load_dataset()
        print(json.dumps(summary(document), ensure_ascii=False), flush=True)
        if args.apply:
            print(json.dumps(apply(document, args.api_url), ensure_ascii=False), flush=True)
        else:
            print('预览完成，未写入数据库。增加 --apply 创建这批演示事件。')
    except Exception as error:
        print(f'未完成：{type(error).__name__}。请检查服务及演示数据；重复执行会跳过已创建记录。', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
