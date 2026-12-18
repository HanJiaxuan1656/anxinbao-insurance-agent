import { Alert, Button, Empty, Popconfirm, Spin, Tag } from 'antd';

import { formatAgentTicketTime } from '../../agentTicketState';
import { formatMoney, orderStatusColor, orderStatusLabel } from '../../profileState';
import type { OrderRecord } from '../../types';

interface OrdersTabProps {
  loading: boolean;
  orders: OrderRecord[];
  orderActionError: string | null;
  payingOrderId: string | null;
  cancellingOrderId: string | null;
  onPayOrder: (orderId: string) => void;
  onCancelOrder: (orderId: string) => void;
  onSelectOrder: (order: OrderRecord) => void;
}

export function OrdersTab({
  loading,
  orders,
  orderActionError,
  payingOrderId,
  cancellingOrderId,
  onPayOrder,
  onCancelOrder,
  onSelectOrder,
}: OrdersTabProps) {
  if (loading) {
    return (
      <div className="chat-loading">
        <Spin />
      </div>
    );
  }
  return (
    <>
      {orderActionError ? (
        <Alert className="saved-plan-alert" type="error" showIcon message={orderActionError} />
      ) : null}
      {orders.length === 0 ? (
        <Empty description="暂无订单记录，提交投保单并通过核保后将生成待支付订单" />
      ) : (
        <div className="profile-list">
          {orders.map((order) => {
            const isPendingPayment = order.status.toLowerCase() === 'pending_payment';
            return (
              <article className="profile-card" key={order.id}>
                <div className="profile-card__top">
                  <div>
                    <div className="profile-card__title">
                      <strong>订单号：{order.order_number}</strong>
                      <Tag color={orderStatusColor(order.status)}>
                        {orderStatusLabel(order.status)}
                      </Tag>
                    </div>
                    <p className="profile-card__sub">
                      下单时间：{formatAgentTicketTime(order.created_at)}
                      {order.confirmation_id ? ` · 确认号：${order.confirmation_id}` : ''}
                    </p>
                  </div>
                  <div className="profile-card__ops">
                    {isPendingPayment ? (
                      <>
                        <Popconfirm
                          title="取消待支付订单"
                          description="确认取消这笔订单吗？取消后可重新试算与投保。"
                          okText="确认取消"
                          cancelText="暂不"
                          onConfirm={() => onCancelOrder(order.id)}
                        >
                          <Button
                            size="small"
                            loading={cancellingOrderId === order.id}
                            disabled={payingOrderId === order.id}
                          >
                            取消订单
                          </Button>
                        </Popconfirm>
                        <Button
                          size="small"
                          type="primary"
                          loading={payingOrderId === order.id}
                          disabled={cancellingOrderId === order.id}
                          onClick={() => onPayOrder(order.id)}
                        >
                          模拟支付
                        </Button>
                      </>
                    ) : null}
                    <Button
                      size="small"
                      type="primary"
                      ghost
                      onClick={() => onSelectOrder(order)}
                    >
                      查看详情
                    </Button>
                  </div>
                </div>
                <div className="profile-order-items">
                  {order.items.length > 0 ? (
                    order.items.map((item, idx) => (
                      <div className="profile-order-item" key={`${order.id}-${idx}`}>
                        <span>
                          {String(item.product_name ?? `产品 #${item.product_id ?? idx + 1}`)}
                          {item.insurer ? ` · ${String(item.insurer)}` : ''}
                        </span>
                        <strong>{formatMoney(item.premium_amount as string | number | null)}</strong>
                      </div>
                    ))
                  ) : (
                    <span className="profile-muted">无商品明细</span>
                  )}
                </div>
                <div className="profile-card__footer">
                  <span>订单总保费</span>
                  <strong>{formatMoney(order.total_premium)}</strong>
                </div>
              </article>
            );
          })}
        </div>
      )}
    </>
  );
}
