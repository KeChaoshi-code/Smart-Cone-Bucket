"""Run one native deterministic alarm scan without exposing configuration."""
from pathlib import Path
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'backend'))


def main():
    try:
        if sys.version_info[:2]!=(3,11) or Path(sys.prefix).name!='riskplatform':
            print('NOT PASS: activate Conda riskplatform / Python 3.11')
            return 1
        from app.services.alarm_worker import sweep
        count=sweep()
        print(f'PASS: deterministic alarm scan committed for {count} enabled devices; no chassis commands')
        return 0
    except Exception as error:
        print(f'NOT PASS ({type(error).__name__}): check native database and 0007_device_bindings migration; secrets withheld')
        return 1


if __name__=='__main__': raise SystemExit(main())
