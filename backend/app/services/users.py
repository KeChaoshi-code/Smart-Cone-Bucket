"""Account initialization is closed once any account exists; credentials stay private."""
from sqlalchemy import select, text
from app.models import User
from app.core.errors import APIError
from app.core.security import hash_password
from app.core.accounts import account_type
from app.services.audit import record

SETUP_LOCK_ID = 78043061001001

def initialization_required(db):
    return db.scalar(select(User.id).limit(1)) is None

def public_user(user):
    return {**{key:getattr(user,key) for key in ['id','username','role','enabled','created_at']}, 'account_type': account_type(user)}

def initialize_first_admin(db, data):
    # All browser and CLI initialization paths share the transaction lock.
    db.execute(text('SELECT pg_advisory_xact_lock(:key)'), {'key': SETUP_LOCK_ID})
    if not initialization_required(db):
        raise APIError(409,'SETUP_COMPLETED','系统已有账号，请使用已有账号登录')
    user=User(username=data.username,password_hash=hash_password(data.password.get_secret_value()),role='admin',account_type='web',enabled=True)
    db.add(user)
    if isinstance(getattr(db,'info',None),dict):
        db.flush();record(db,'initialized','user',user.id,actor=('web',user.id),details={'role':'admin'})
    db.commit();db.refresh(user)
    return user

def create_user(db, data):
    if db.scalar(select(User.id).where(User.username == data.username)) is not None:
        raise APIError(409,'USERNAME_EXISTS','用户名已存在，请换一个用户名')
    user=User(username=data.username,password_hash=hash_password(data.password.get_secret_value()),role=data.role,account_type=data.account_type,enabled=True)
    db.add(user)
    if isinstance(getattr(db,'info',None),dict):
        db.flush();record(db,'created','user',user.id,details={'role':user.role,'account_type':user.account_type})
    db.commit();db.refresh(user)
    return user
