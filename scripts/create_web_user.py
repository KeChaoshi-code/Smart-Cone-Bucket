"""Local role provisioning with existing admin authentication and hidden input."""
import argparse
from getpass import getpass
from pathlib import Path
import sys
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'backend'))

def provision(db, admin_username, admin_password, username, role, password, account_type='web'):
    from sqlalchemy import select
    from app.models import User
    from app.core.security import hash_password, verify_password, PASSWORD_MIN_LENGTH
    if role not in {'operator','viewer'} or not 1 <= len(username.strip()) <= 64 or not PASSWORD_MIN_LENGTH <= len(password) <= 1024:
        raise ValueError('Invalid account fields')
    if account_type not in {'app', 'web'} or account_type == 'app' and role != 'viewer':
        raise ValueError('App accounts require viewer role')
    admin = db.scalar(select(User).where(User.username == admin_username))
    if admin is None or not admin.enabled or admin.role != 'admin' or not verify_password(admin_password, admin.password_hash):
        raise ValueError('Existing enabled administrator authentication required')
    if db.scalar(select(User.id).where(User.username == username.strip())) is not None:
        raise ValueError('Username already exists; no account overwritten')
    user=User(username=username.strip(),role=role,account_type=account_type,password_hash=hash_password(password),enabled=True)
    db.add(user)
    if isinstance(getattr(db,'info',None),dict):
        from app.services.audit import record
        db.flush();record(db,'created','user',user.id,actor=('web',admin.id),details={'role':role,'account_type':account_type})
    db.commit()


def main():
    parser=argparse.ArgumentParser(description='Create operator/viewer with existing administrator authentication')
    parser.add_argument('--username',required=True)
    parser.add_argument('--role',choices=['operator','viewer'],required=True)
    parser.add_argument('--account-type',choices=['app','web'],default='web')
    args=parser.parse_args()
    if not sys.stdin.isatty(): raise SystemExit('Interactive terminal required; secrets never accepted as CLI arguments')
    try:
        admin_username=input('Existing admin username: ').strip()
        admin_password=getpass('Existing admin password (hidden): ')
        from app.core.security import PASSWORD_MIN_LENGTH
        password=getpass(f'New user password ({PASSWORD_MIN_LENGTH}–1024 characters, hidden): ')
        if password != getpass('Confirm new password: '): raise ValueError('Confirmation mismatch')
        from app.db.session import get_session_factory
        with get_session_factory()() as db: provision(db,admin_username,admin_password,args.username,args.role,password,args.account_type)
    except Exception as error:
        raise SystemExit(f'User creation failed ({type(error).__name__}); check admin authentication, username availability, password length and database. Secrets withheld; existing accounts unchanged.') from None
    print(f'{args.account_type} user created. No password or token printed.')

if __name__ == '__main__': main()
