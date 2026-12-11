"""Explicit device-side confirmation helper; never accepts Web or CLI secrets."""
import argparse
from getpass import getpass
import json
from pathlib import Path
import sys
from urllib.parse import urlparse,quote
from urllib.request import Request,urlopen
from urllib.error import HTTPError
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'backend'))

def main():
    parser=argparse.ArgumentParser(description='Confirm the local outcome of a task using its own device credential')
    parser.add_argument('--base-url',default='http://127.0.0.1:8000')
    parser.add_argument('--device-code',required=True)
    parser.add_argument('--task-id',required=True,type=int)
    parser.add_argument('--state',required=True,choices=['deploying','deployed','returning','completed','rejected','paused','aborted','failed'])
    parser.add_argument('--actual-longitude',type=float)
    parser.add_argument('--actual-latitude',type=float)
    args=parser.parse_args()
    parsed=urlparse(args.base_url)
    if parsed.scheme not in {'http','https'} or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path not in {'','/'}:parser.error('base-url must be an HTTP(S) origin without credentials')
    if not 1 <= args.task_id <= 9223372036854775807:parser.error('task-id must be a positive database ID')
    if not sys.stdin.isatty():raise SystemExit('Interactive terminal required for hidden device token input')
    if args.state in {'deployed','completed'} and (args.actual_longitude is None or args.actual_latitude is None):parser.error('deployed/completed require --actual-longitude and --actual-latitude')
    try:
        from app.schemas.triangle import TaskConfirmation
        reason=input('Device-local exception reason: ').strip() if args.state in {'rejected','paused','aborted','failed'} else None
        fields={'state':args.state,'actual_longitude':args.actual_longitude,'actual_latitude':args.actual_latitude,'failure_reason':reason}
        payload=TaskConfirmation(**fields).model_dump(exclude_none=True)
        token=getpass('Independent device token (hidden): ')
        if not token.startswith('rip_device_') or len(token)>128:raise ValueError('Independent device credential required')
        base=args.base_url.rstrip('/')+f"/api/v1/device-ingest/{quote(args.device_code,safe='')}/triangle-tasks"
        current=None
        for offset in range(0,100001,200):
            request=Request(base+f'?limit=200&offset={offset}',headers={'Authorization':'Bearer '+token})
            with urlopen(request,timeout=15) as response:page=json.load(response)
            current=next((task for task in page if task['id']==args.task_id),None)
            if current is not None or len(page)<200:break
        if current is None:raise ValueError('Task does not belong to this device or exceeds paging range')
        payload['expected_revision']=current['revision']
        from simulate_triangle import post
        result=post(args.base_url.rstrip('/'),args.device_code,token,f'triangle-tasks/{args.task_id}/confirm',payload)
        print('Device confirmation:',result['task_code'],result['task_status'],'revision',result['revision'])
    except HTTPError as error:raise SystemExit(f'Confirmation stopped: HTTP {error.code}; check credential, ownership, revision and legal transition. Secrets withheld.') from None
    except Exception as error:raise SystemExit(f'Confirmation failed ({type(error).__name__}); check fields, current task state and local outcome. Secrets withheld.') from None

if __name__=='__main__':main()
