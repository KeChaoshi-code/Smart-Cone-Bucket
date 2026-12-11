import hashlib
import hmac
import ipaddress
import secrets
import time
from urllib.parse import urlsplit
from fastapi import APIRouter, Request, Response
from sqlalchemy import select
from app.api.dependencies import Admin, DB
from app.api.routes import PageSize, Offset
from app.core.errors import APIError
from app.core.security import PASSWORD_MIN_LENGTH
from app.models import User
from app.schemas.users import FirstAdminCreate, UserCreate
from app.services.users import create_user, initialization_required, initialize_first_admin, public_user

router=APIRouter(prefix='/api/v1',tags=['users'])
SETUP_COOKIE='risk-setup-proof'
SETUP_COOKIE_PATH='/api/v1/auth/setup'
SETUP_PROOF_KEY=secrets.token_bytes(32)
SETUP_PROOF_TTL=600

def loopback(value):
    try:return ipaddress.ip_address(value).is_loopback
    except ValueError:return value == 'localhost'

def local_setup_request(request):
    if not request.client or not loopback(request.client.host):return False
    for header in ['x-real-ip','x-forwarded-for']:
        value=request.headers.get(header)
        if value and not all(loopback(part.strip()) for part in value.split(',')):return False
    origin=request.headers.get('origin')
    if origin:
        try:
            parsed=urlsplit(origin)
            if parsed.scheme not in {'http','https'} or not parsed.hostname or not loopback(parsed.hostname):return False
            if parsed.username or parsed.password or parsed.path or parsed.query or parsed.fragment:return False
        except ValueError:return False
    return True

def setup_proof():
    nonce=secrets.token_urlsafe(32)
    value=f'{int(time.time())}.{nonce}'
    signature=hmac.new(SETUP_PROOF_KEY,value.encode(),hashlib.sha256).hexdigest()
    return nonce,f'{value}.{signature}'

def validate_setup_proof(request):
    cookie=request.cookies.get(SETUP_COOKIE,'')
    header=request.headers.get('x-setup-csrf','')
    try:
        if len(cookie)>256 or len(header)>64:raise ValueError()
        timestamp,nonce,signature=cookie.split('.')
        age=time.time()-int(timestamp)
        expected=hmac.new(SETUP_PROOF_KEY,f'{timestamp}.{nonce}'.encode(),hashlib.sha256).hexdigest()
        if not 0<=age<=SETUP_PROOF_TTL or not hmac.compare_digest(expected,signature) or not hmac.compare_digest(nonce,header) or not nonce:raise ValueError()
    except (ValueError,TypeError):
        raise APIError(403,'SETUP_PROOF_REQUIRED','首次配置验证已失效，请刷新页面后重试') from None

@router.get('/auth/setup')
def setup_status(request:Request,response:Response,db:DB):
    required=initialization_required(db)
    available=required and local_setup_request(request)
    response.headers['Cache-Control']='no-store'
    result={'initialization_required':required,'setup_available':available,'password_min_length':PASSWORD_MIN_LENGTH}
    if available:
        nonce,cookie=setup_proof()
        response.set_cookie(SETUP_COOKIE,cookie,max_age=SETUP_PROOF_TTL,httponly=True,samesite='strict',secure=request.url.scheme=='https',path=SETUP_COOKIE_PATH)
        result['csrf_token']=nonce
    else:response.delete_cookie(SETUP_COOKIE,path=SETUP_COOKIE_PATH)
    return result

@router.post('/auth/setup',status_code=201)
def setup(data:FirstAdminCreate,request:Request,response:Response,db:DB):
    if not local_setup_request(request):
        raise APIError(403,'LOCAL_SETUP_REQUIRED','请通过本机地址或 SSH 端口转发完成首次配置')
    validate_setup_proof(request)
    user=initialize_first_admin(db,data)
    response.headers['Cache-Control']='no-store'
    response.delete_cookie(SETUP_COOKIE,path=SETUP_COOKIE_PATH)
    return public_user(user)

@router.get('/users')
def users(admin:Admin,response:Response,db:DB,limit:PageSize=50,offset:Offset=0):
    response.headers['Cache-Control']='no-store'
    return [public_user(user) for user in db.scalars(select(User).order_by(User.id.desc()).limit(limit).offset(offset))]

@router.post('/users',status_code=201)
def add_user(data:UserCreate,admin:Admin,response:Response,db:DB):
    response.headers['Cache-Control']='no-store'
    return public_user(create_user(db,data))
