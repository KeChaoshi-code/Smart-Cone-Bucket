"""Explicit allowlisted business audit; never log HTTP bodies or credentials."""
from datetime import datetime,timezone
import re
from app.models.history import OperationLog

PRIVATE = re.compile(r'password|token|secret|credential|fingerprint|binding_code|database_url|cookie|authorization',re.I)
REDACTIONS = [re.compile(r'rip_device_[A-Za-z0-9_-]+'),
              re.compile(r'eyJ[A-Za-z0-9_-]*\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+'),
              re.compile(r'postgres(?:ql)?(?:\+[A-Za-z0-9_-]+)?://[^\s]+',re.I),
              re.compile(r'(?i)(?:password|secret|authorization|token|binding_code)\s*[:=]\s*[^\s,;]+')]


def safe(value):
    if isinstance(value,dict): return {str(key):safe(item) for key,item in value.items() if not PRIVATE.search(str(key))}
    if isinstance(value,(list,tuple)): return [safe(item) for item in value]
    if isinstance(value,datetime): return value.astimezone(timezone.utc).isoformat()
    if isinstance(value,str):
        for pattern in REDACTIONS: value=pattern.sub('[REDACTED]',value)
        return value[:10000]
    if value is None or isinstance(value,(bool,int,float)): return value
    return None


def set_actor(db,kind,identifier):
    if isinstance(getattr(db,'info',None),dict): db.info['actor']=(kind,identifier)


def record(db,action,resource_type,resource_id=None,*,actor=None,event_id=None,description=None,details=None,result='success',idempotency_key=None,payload_fingerprint=None):
    # Dependency stubs used by schema/auth tests do not provide ORM persistence.
    if not isinstance(getattr(db,'info',None),dict): return None
    kind,identifier=actor or db.info.get('actor',('system',None))
    row=OperationLog(actor_type=kind,actor_id=identifier,action=action,resource_type=resource_type,
                     resource_id=resource_id,event_id=event_id,result=result,
                     description=safe(description),details=safe(details or {}),created_at=datetime.now(timezone.utc),
                     idempotency_key=idempotency_key,payload_fingerprint=payload_fingerprint)
    db.add(row)
    return row
