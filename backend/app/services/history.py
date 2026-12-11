"""Bounded SQL timeline union; no invented actor or historical transition."""
from sqlalchemy import BigInteger,Text,case,cast,func,literal,null,select,union_all
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import aliased
from app.models import ConeOperation,ConeOperationHistory,EventHistory,OperationLog
from app.services.audit import safe


def public_log(row):
    return {field:safe(getattr(row,field)) for field in ['id','actor_type','actor_id','action','resource_type','resource_id','result','description','details','created_at']}


def task_history(db,identifier,limit,offset):
    query=select(OperationLog).where(OperationLog.resource_type=='triangle_task',OperationLog.resource_id==identifier,
                                    OperationLog.result=='success').order_by(OperationLog.created_at,OperationLog.id).limit(limit).offset(offset)
    return [dict(id=row.id,task_id=identifier,action=row.action,old_status=row.details.get('old_status'),
                 new_status=row.details.get('new_status'),actor_type=row.actor_type,actor_id=row.actor_id,
                 description=safe(row.description),details=safe(row.details),created_at=row.created_at) for row in db.scalars(query)]


def timeline_query(identifier):
    empty=cast(literal('{}'),JSONB)
    number=cast(null(),BigInteger); string=cast(null(),Text)
    def project(prefix,source_id,kind,action,occurred,event_id,*,device_id=number,task_id=number,operation_id=number,
                alarm_id=number,actor_type=string,actor_id=number,old=string,new=string,description=string,details=empty):
        return [func.concat(prefix,source_id).label('id'),event_id.label('event_id'),kind.label('type'),
                action.label('action'),occurred.label('occurred_at'),source_id.label('source_id'),device_id.label('device_id'),
                task_id.label('triangle_task_id'),operation_id.label('cone_operation_id'),alarm_id.label('alarm_id'),
                actor_type.label('actor_type'),actor_id.label('actor_id'),old.label('old_status'),new.label('new_status'),
                description.label('description'),details.label('details')]
    event_audit=aliased(OperationLog)
    event_rows=select(*project('event_history:',EventHistory.id,literal('event'),EventHistory.action,EventHistory.created_at,EventHistory.event_id,
                              actor_type=event_audit.actor_type,actor_id=event_audit.actor_id,
                              old=EventHistory.old_status,new=EventHistory.new_status,description=EventHistory.description)).outerjoin(event_audit,
                              (event_audit.resource_type=='event') & (event_audit.event_id==EventHistory.event_id) &
                              (cast(event_audit.details['event_history_id'].astext,BigInteger)==EventHistory.id)).where(EventHistory.event_id==identifier)
    cone_rows=select(*project('cone_history:',ConeOperationHistory.id,case((ConeOperationHistory.device_id.is_not(None),literal('cone_member')),else_=literal('cone_operation')),
                             ConeOperationHistory.action,ConeOperationHistory.created_at,ConeOperation.event_id,
                             device_id=ConeOperationHistory.device_id,operation_id=ConeOperationHistory.operation_id,
                             actor_type=ConeOperationHistory.actor_type,actor_id=ConeOperationHistory.actor_id,
                             old=ConeOperationHistory.old_status,new=ConeOperationHistory.new_status,details=ConeOperationHistory.details)).join(ConeOperation,ConeOperation.id==ConeOperationHistory.operation_id).where(ConeOperation.event_id==identifier)
    logs=select(*project('operation_log:',OperationLog.id,OperationLog.resource_type,OperationLog.action,OperationLog.created_at,OperationLog.event_id,
                         device_id=cast(OperationLog.details['device_id'].astext,BigInteger),
                         task_id=case((OperationLog.resource_type=='triangle_task',OperationLog.resource_id),else_=cast(OperationLog.details['triangle_task_id'].astext,BigInteger)),
                         operation_id=cast(OperationLog.details['cone_operation_id'].astext,BigInteger),
                         alarm_id=case((OperationLog.resource_type=='alarm',OperationLog.resource_id),else_=number),
                         actor_type=OperationLog.actor_type,actor_id=OperationLog.actor_id,
                         old=OperationLog.details['old_status'].astext,new=OperationLog.details['new_status'].astext,
                         description=OperationLog.description,details=OperationLog.details)).where(OperationLog.event_id==identifier,
                         OperationLog.resource_type.in_(['triangle_task','alarm']),OperationLog.result=='success',OperationLog.action!='alarm_report')
    return union_all(event_rows,cone_rows,logs).subquery()


def timeline(db,identifier,limit,offset):
    rows=timeline_query(identifier)
    query=select(rows).order_by(rows.c.occurred_at,rows.c.id).limit(limit).offset(offset)
    return [safe(dict(row)) for row in db.execute(query).mappings()]
