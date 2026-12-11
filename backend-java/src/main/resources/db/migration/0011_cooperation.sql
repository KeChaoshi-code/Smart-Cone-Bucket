-- Preserved from backend/alembic; do not edit an applied migration.
CREATE TABLE cooperation_plans (
    id VARCHAR(40) NOT NULL, 
    user_id BIGINT NOT NULL, 
    gateway_id BIGINT NOT NULL, 
    request_id VARCHAR(128) NOT NULL, 
    fingerprint VARCHAR(64) NOT NULL, 
    state VARCHAR(32) NOT NULL, 
    data JSONB NOT NULL, 
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
    CONSTRAINT pk_cooperation_plans PRIMARY KEY (id), 
    CONSTRAINT uq_cooperation_request UNIQUE (user_id, request_id), 
    CONSTRAINT fk_cooperation_plans_user_id_users FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE RESTRICT, 
    CONSTRAINT fk_cooperation_plans_gateway_id_devices FOREIGN KEY(gateway_id) REFERENCES devices (id) ON DELETE RESTRICT
);

CREATE INDEX ix_cooperation_plans_user_id ON cooperation_plans (user_id);

CREATE UNIQUE INDEX uq_cooperation_gateway_active ON cooperation_plans (gateway_id) WHERE state NOT IN ('completed','aborted','cancelled');
