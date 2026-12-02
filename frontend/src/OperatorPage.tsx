import {
  ClockCircleOutlined,
  PhoneOutlined,
  ReloadOutlined,
  SafetyCertificateOutlined,
} from '@ant-design/icons';
import { Alert, Button, Card, Empty, Form, Input, Modal, Select, Spin, Tag, Timeline, message } from 'antd';
import { useCallback, useEffect, useMemo, useState } from 'react';

import { ApiError, createOperatorTicketEvent, listOperatorTickets, updateOperatorTicketStatus } from './api';
import type { OperatorHandoffTicket, OperatorTicketOutcome, OperatorTicketStatus } from './types';

interface ContactEventFormValues {
  outcome: OperatorTicketOutcome;
  note?: string;
  follow_up_at?: string;
}

const statusOptions: Array<{ value: OperatorTicketStatus | 'all'; label: string }> = [
  { value: 'all', label: '全部工单' },
  { value: 'open', label: '待处理' },
  { value: 'in_progress', label: '处理中' },
  { value: 'pending_representative', label: '待客服代表接手' },
  { value: 'resolved', label: '已完成' },
  { value: 'withdrawn', label: '用户已撤回' },
  { value: 'closed', label: '已关闭（历史）' },
];

const statusLabels: Record<OperatorTicketStatus, string> = {
  open: '待处理',
  in_progress: '处理中',
  resolved: '已完成',
  closed: '旧版已关闭',
  withdrawn: '用户已撤回',
  pending_representative: '待客服代表接手',
};

const outcomeLabels: Record<OperatorTicketOutcome, string> = {
  contact_no_answer: '电话未接通',
  follow_up_needed: '已联系，仍需跟进',
  user_withdrew: '用户表示不再需要人工',
  issue_resolved: '问题已解决',
  representative_requested: '需要客服代表接手',
};

const outcomeOptions: Array<{ value: OperatorTicketOutcome; label: string }> = Object.entries(outcomeLabels)
  .map(([value, label]) => ({ value: value as OperatorTicketOutcome, label }));

const outcomeDescriptions: Record<OperatorTicketOutcome, string> = {
  contact_no_answer: '记录本次未接通，工单保持处理中。可以填写下次联系时间。',
  follow_up_needed: '记录仍需跟进，工单保持处理中。',
  user_withdrew: '只有用户明确表示不再需要时才选择；工单将标记为用户已撤回。',
  issue_resolved: '确认用户问题已经解决后选择；工单将标记为已解决。',
  representative_requested: '工单进入待客服代表接手队列；系统不会自动分配代表或发送通知。',
};

function formatDate(value: string): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return new Intl.DateTimeFormat('zh-CN', {
    year: 'numeric', month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit',
  }).format(date);
}

function dialablePhone(phone: string | null | undefined): string | null {
  if (!phone || !/^[+]?[-\d\s()]+$/.test(phone.trim())) return null;
  return phone.trim().replace(/[\s()-]/g, '');
}

function StatusTag({ status }: { status: OperatorTicketStatus }) {
  const color = status === 'open' ? 'orange' : status === 'in_progress' ? 'blue' : status === 'resolved' ? 'green' : status === 'pending_representative' ? 'purple' : status === 'withdrawn' ? 'default' : 'default';
  return <Tag color={color}>{statusLabels[status]}</Tag>;
}

function errorMessage(error: unknown): string {
  if (error instanceof ApiError && error.status === 503) return '客服工作台尚未在服务端配置访问令牌，请先配置 OPERATOR_API_TOKEN。';
  if (error instanceof ApiError && error.status === 401) return '令牌无效或已失效，请检查后重新连接。';
  return error instanceof Error ? error.message : '暂时无法读取工单，请稍后重试。';
}

export function OperatorPage({ onBack }: { onBack: () => void }) {
  const [messageApi, contextHolder] = message.useMessage();
  const [tokenInput, setTokenInput] = useState('');
  const [operatorToken, setOperatorToken] = useState('');
  const [statusFilter, setStatusFilter] = useState<OperatorTicketStatus | 'all'>('all');
  const [tickets, setTickets] = useState<OperatorHandoffTicket[]>([]);
  const [error, setError] = useState('');
  const [connecting, setConnecting] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [busyTicketId, setBusyTicketId] = useState('');
  const [lastUpdated, setLastUpdated] = useState('');
  const [eventTicket, setEventTicket] = useState<OperatorHandoffTicket | null>(null);
  const [eventForm] = Form.useForm<ContactEventFormValues>();
  const selectedOutcome = Form.useWatch('outcome', eventForm);
  const [savingEvent, setSavingEvent] = useState(false);

  const fetchTickets = useCallback(async (token: string, filter: OperatorTicketStatus | 'all', signal?: AbortSignal) => {
    const rows = await listOperatorTickets(token, filter, signal);
    setTickets(rows);
    setLastUpdated(new Date().toISOString());
    setError('');
  }, []);

  async function connect() {
    const candidate = tokenInput.trim();
    if (!candidate) {
      setError('请输入客服工作台令牌。');
      return;
    }
    setConnecting(true);
    setError('');
    try {
      await fetchTickets(candidate, statusFilter);
      setOperatorToken(candidate);
      setTokenInput('');
    } catch (cause) {
      setError(errorMessage(cause));
    } finally {
      setConnecting(false);
    }
  }

  useEffect(() => {
    if (!operatorToken) return undefined;
    const controller = new AbortController();
    let active = true;
    const refresh = async () => {
      if (active) setRefreshing(true);
      try {
        await fetchTickets(operatorToken, statusFilter, controller.signal);
      } catch (cause) {
        if (active && !controller.signal.aborted) setError(errorMessage(cause));
      } finally {
        if (active) setRefreshing(false);
      }
    };
    void refresh();
    const timer = window.setInterval(() => void refresh(), 15_000);
    return () => {
      active = false;
      controller.abort();
      window.clearInterval(timer);
    };
  }, [operatorToken, statusFilter, fetchTickets]);

  const counts = useMemo(() => tickets.reduce((result, ticket) => {
    result[ticket.status] += 1;
    return result;
  }, { open: 0, in_progress: 0, resolved: 0, closed: 0, withdrawn: 0, pending_representative: 0 }), [tickets]);

  async function changeStatus(ticket: OperatorHandoffTicket, nextStatus: OperatorTicketStatus) {
    setBusyTicketId(ticket.id);
    try {
      const updated = await updateOperatorTicketStatus(operatorToken, ticket.id, nextStatus);
      setTickets((current) => current
        .map((item) => item.id === updated.id ? updated : item)
        .filter((item) => statusFilter === 'all' || item.status === statusFilter));
      messageApi.success('工单已更新为「' + statusLabels[nextStatus] + '」');
    } catch (cause) {
      const text = errorMessage(cause);
      setError(text);
      messageApi.error(text);
    } finally {
      setBusyTicketId('');
    }
  }

  function openContactForm(ticket: OperatorHandoffTicket) {
    setEventTicket(ticket);
    eventForm.resetFields();
    eventForm.setFieldsValue({ outcome: 'contact_no_answer' });
  }

  async function saveContactEvent() {
    if (!eventTicket) return;
    try {
      const values = await eventForm.validateFields();
      setSavingEvent(true);
      const updated = await createOperatorTicketEvent(operatorToken, eventTicket.id, {
        outcome: values.outcome,
        ...(values.note?.trim() ? { note: values.note.trim() } : {}),
        ...(values.follow_up_at ? { follow_up_at: new Date(values.follow_up_at).toISOString() } : {}),
      });
      setTickets((current) => current
        .map((item) => item.id === updated.id ? updated : item)
        .filter((item) => statusFilter === 'all' || item.status === statusFilter));
      setEventTicket(null);
      messageApi.success('联系结果和工单状态已保存');
    } catch (cause) {
      if (cause && typeof cause === 'object' && 'errorFields' in cause) return;
      const text = errorMessage(cause);
      setError(text);
      messageApi.error(text);
    } finally {
      setSavingEvent(false);
    }
  }

  function disconnect() {
    setOperatorToken('');
    setTickets([]);
    setTokenInput('');
    setError('');
    setLastUpdated('');
  }

  return (
    <main className="operator-page">
      {contextHolder}
      <Modal
        title="记录联系结果"
        open={eventTicket !== null}
        okText="保存记录"
        cancelText="取消"
        confirmLoading={savingEvent}
        onCancel={() => setEventTicket(null)}
        onOk={() => void saveContactEvent()}
        destroyOnClose
      >
        <p className="operator-modal-hint">记录一次电话联系的结果。历史记录会保留在工单中，不能被覆盖。</p>
        <Form form={eventForm} layout="vertical" preserve={false}>
          <Form.Item name="outcome" label="联系结果" rules={[{ required: true, message: '请选择联系结果' }]}>
            <Select options={outcomeOptions} />
          </Form.Item>
          {selectedOutcome && (
            <Alert className="operator-outcome-hint" type="info" showIcon message={outcomeDescriptions[selectedOutcome]} />
          )}
          <Form.Item name="follow_up_at" label="下次联系时间（选填）">
            <Input type="datetime-local" />
          </Form.Item>
          <Form.Item name="note" label="客服备注（选填）" rules={[{ max: 1000, message: '备注最多 1000 个字符' }]}>
            <Input.TextArea rows={3} maxLength={1000} showCount placeholder="记录用户反馈或后续处理要点" />
          </Form.Item>
        </Form>
      </Modal>
      <header className="operator-header">
        <button className="operator-brand" onClick={onBack} type="button" aria-label="返回安心保首页">
          <span className="operator-brand__mark"><SafetyCertificateOutlined /></span>
          <span><strong>安心保</strong><small>人工服务工作台</small></span>
        </button>
        <div className="operator-header__actions">
          {operatorToken && <span className="operator-connection"><i /> 工作台已连接</span>}
          <Button type="text" onClick={onBack}>返回首页</Button>
          {operatorToken && <Button onClick={disconnect}>退出工作台</Button>}
        </div>
      </header>

      <section className="operator-content">
        <div className="operator-intro">
          <div>
            <span className="operator-eyebrow">人工服务 · CALLBACK DESK</span>
            <h1>客服工单</h1>
            <p>查看用户提交的问题，联系用户并更新处理进度。</p>
          </div>
          {operatorToken && (
            <Button icon={<ReloadOutlined />} loading={refreshing} onClick={() => void fetchTickets(operatorToken, statusFilter).catch((cause) => setError(errorMessage(cause)))}>
              刷新列表
            </Button>
          )}
        </div>

        {!operatorToken ? (
          <Card className="operator-connect-card" bordered={false}>
            <div className="operator-connect-card__icon"><SafetyCertificateOutlined /></div>
            <h2>登录客服工作台</h2>
            <p>请输入由项目管理员配置的工作台令牌。令牌仅保存在当前页面，退出或关闭页面后即清除。</p>
            <form className="operator-token-form" onSubmit={(event) => { event.preventDefault(); void connect(); }}>
              <Input.Password
                autoComplete="current-password"
                aria-label="客服工作台令牌"
                placeholder="输入工作台令牌"
                value={tokenInput}
                onChange={(event) => setTokenInput(event.target.value)}
              />
              <Button type="primary" htmlType="submit" loading={connecting}>连接工作台</Button>
            </form>
            {error && <Alert className="operator-alert" type="error" showIcon message={error} />}
            <div className="operator-connect-note"><SafetyCertificateOutlined /> 用户联系方式仅对已授权的客服工作台开放</div>
          </Card>
        ) : (
          <>
            {error && <Alert className="operator-alert" type="error" showIcon message={error} closable onClose={() => setError('')} />}
            <div className="operator-summary">
              <div><span>当前列表</span><strong>{tickets.length}<small> 张工单</small></strong></div>
              <div><span>待处理</span><strong>{counts.open}</strong></div>
              <div><span>处理中</span><strong>{counts.in_progress}</strong></div>
              <div><span>待代表接手</span><strong>{counts.pending_representative}</strong></div>
              <div className="operator-updated"><span>{lastUpdated ? '更新于 ' + formatDate(lastUpdated) : '等待更新'}</span><small>每 15 秒自动刷新</small></div>
            </div>
            <div className="operator-list-toolbar">
              <div><h2>服务请求</h2><p>查看联系方式后，请使用电话或软电话联系用户。</p></div>
              <Select
                aria-label="按工单状态筛选"
                value={statusFilter}
                options={statusOptions}
                onChange={(value: OperatorTicketStatus | 'all') => setStatusFilter(value)}
              />
            </div>
            {refreshing && tickets.length === 0 ? (
              <div className="operator-loading"><Spin /><span>正在加载工单</span></div>
            ) : tickets.length === 0 ? (
              <Card className="operator-empty" bordered={false}>
                <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={statusFilter === 'all' ? '暂无工单' : '此状态下暂无工单'} />
              </Card>
            ) : (
              <div className="operator-ticket-list">
                {tickets.map((ticket) => {
                  const phone = dialablePhone(ticket.contact_phone);
                  const busy = busyTicketId === ticket.id;
                  return (
                    <Card className="operator-ticket" bordered={false} key={ticket.id}>
                      <div className="operator-ticket__top">
                        <div><span className="operator-ticket__category">{ticket.category}</span><StatusTag status={ticket.status} /></div>
                        <time>{formatDate(ticket.created_at)} 提交</time>
                      </div>
                      <div className="operator-ticket__reason">
                        <span>用户问题</span>
                        <p>{ticket.reason}</p>
                      </div>
                      <div className="operator-ticket__details">
                        <div className="operator-contact">
                          <span>回拨电话</span>
                          {phone ? (
                            <a href={'tel:' + phone}><PhoneOutlined /> {ticket.contact_phone}</a>
                          ) : <strong>{ticket.contact_phone || '未提供'}</strong>}
                        </div>
                        <div><span>联系人</span><strong>{ticket.contact_name || '未提供'}</strong></div>
                        <div><span>保单号</span><strong>{ticket.policy_no || '未提供'}</strong></div>
                        <div><span>方便联系时间</span><strong>{ticket.preferred_time || '未指定'}</strong></div>
                      </div>
                      {ticket.status === 'pending_representative' && (
                        <Alert
                          className="operator-escalation-note"
                          type="warning"
                          showIcon
                          message="等待客服代表接手"
                          description="当前状态只记录待交接需求，系统不会自动分配人员或通知代表。"
                        />
                      )}
                      {ticket.status === 'closed' && (
                        <p className="operator-legacy-note">旧版关闭状态未记录原因；不能据此判断用户已撤回或问题已解决。</p>
                      )}
                      <div className="operator-ticket__history">
                        <h3>联系记录 <span>{ticket.events.length}</span></h3>
                        {ticket.events.length === 0 ? (
                          <p className="operator-no-history">暂无联系记录</p>
                        ) : (
                          <Timeline
                            items={ticket.events.map((event) => ({
                              color: event.outcome === 'issue_resolved' ? 'green' : event.outcome === 'user_withdrew' ? 'gray' : event.outcome === 'representative_requested' ? 'purple' : 'blue',
                              children: (
                                <div className="operator-event-entry">
                                  <div><strong>{outcomeLabels[event.outcome]}</strong><time>{formatDate(event.created_at)}</time></div>
                                  {event.note && <p>{event.note}</p>}
                                  {event.follow_up_at && <small>下次联系：{formatDate(event.follow_up_at)}</small>}
                                </div>
                              ),
                            }))}
                          />
                        )}
                      </div>
                      <div className="operator-ticket__footer">
                        <span>工单号 {ticket.id}</span>
                        <div>
                          {(ticket.status === 'open' || ticket.status === 'in_progress') && (
                            <Button icon={<PhoneOutlined />} onClick={() => openContactForm(ticket)}>记录联系结果</Button>
                          )}
                          {ticket.status === 'open' && (
                            <Button icon={<ClockCircleOutlined />} loading={busy} onClick={() => void changeStatus(ticket, 'in_progress')}>接单处理</Button>
                          )}
                          {ticket.status === 'pending_representative' && (
                            <Button icon={<ClockCircleOutlined />} loading={busy} onClick={() => void changeStatus(ticket, 'in_progress')}>客服代表接手</Button>
                          )}
                          {ticket.status === 'resolved' && (
                            <Button icon={<ClockCircleOutlined />} loading={busy} onClick={() => void changeStatus(ticket, 'in_progress')}>重新跟进</Button>
                          )}
                          {(ticket.status === 'resolved' || ticket.status === 'pending_representative') && (
                            <Button onClick={() => openContactForm(ticket)}>补充联系记录</Button>
                          )}
                          {(ticket.status === 'withdrawn' || ticket.status === 'closed') && <span className="operator-terminal-note">已结束，不可继续处理</span>}
                        </div>
                      </div>
                    </Card>
                  );
                })}
              </div>
            )}
          </>
        )}
        <footer className="operator-footnote">工单确认仅表示已提交人工服务请求，客服需根据用户提供的联系方式自行回拨；系统不会自动拨号或发送通知。</footer>
      </section>
    </main>
  );
}
