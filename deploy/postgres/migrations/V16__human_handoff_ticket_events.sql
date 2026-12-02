-- Keep existing ticket rows and their current status; add structured contact history.
BEGIN;

ALTER TABLE human_handoff_tickets
    DROP CONSTRAINT IF EXISTS chk_human_handoff_tickets_status;
ALTER TABLE human_handoff_tickets
    ADD CONSTRAINT chk_human_handoff_tickets_status
        CHECK (status IN (
            'open', 'in_progress', 'resolved', 'closed',
            'withdrawn', 'pending_representative'
        ));

CREATE TABLE IF NOT EXISTS human_handoff_ticket_events (
    id UUID PRIMARY KEY,
    ticket_id UUID NOT NULL REFERENCES human_handoff_tickets(id) ON DELETE CASCADE,
    outcome VARCHAR(40) NOT NULL,
    note TEXT,
    follow_up_at TIMESTAMP WITH TIME ZONE,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT chk_human_handoff_ticket_events_outcome CHECK (outcome IN (
        'contact_no_answer', 'follow_up_needed', 'user_withdrew',
        'issue_resolved', 'representative_requested'
    ))
);

CREATE INDEX IF NOT EXISTS idx_human_handoff_ticket_events_ticket_created
    ON human_handoff_ticket_events(ticket_id, created_at, id);

COMMENT ON TABLE human_handoff_ticket_events IS '客服工单联系结果与跟进记录';
COMMENT ON COLUMN human_handoff_ticket_events.note IS '客服填写的联系备注，不应记录不必要的敏感信息';

COMMIT;
