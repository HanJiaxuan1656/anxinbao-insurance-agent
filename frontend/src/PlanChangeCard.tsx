import { Button } from 'antd';
import { extractInsuredProfileEntries, formatMoney } from './profileState';
import type { InsurancePlan, PlanInterrupt } from './types';

interface Props {
  change: NonNullable<PlanInterrupt['change']>;
  title: string;
  replacement: unknown;
  loading: boolean;
  onApprove: () => void;
  onDiscard: () => void;
}

function PlanVersion({ title, plan }: { title: string; plan: InsurancePlan }) {
  const profile = extractInsuredProfileEntries({ insured_profile: plan.insured_profile });
  return (
    <section className="plan-item">
      <strong>{title} · {plan.plan_name}</strong>
      <p>{profile.map(({ label, value }) => `${label}：${value}`).join(' · ') || '未填写画像'}</p>
      {plan.summary && <p>{plan.summary}</p>}
      {plan.items.map((item) => (
        <div key={item.product_id}>
          {item.product_name} · 年预算 {formatMoney(item.annual_premium_budget)}
          {item.recommendation_reason && <p>{item.recommendation_reason}</p>}
        </div>
      ))}
    </section>
  );
}

export function PlanChangeCard({ change, title, replacement, loading, onApprove, onDiscard }: Props) {
  const deleting = change.operation === 'delete';
  const next = replacement as InsurancePlan | null;
  return (
    <div className="plan-interrupt">
      <h3>{title}</h3>
      {deleting ? (
        <>
          <ul>{change.targets.map((plan) => (
            <li key={plan.id}>{plan.plan_name} · {plan.id}</li>
          ))}</ul>
          {change.protected_count > 0 && <p>另有 {change.protected_count} 份受保护方案，不会删除。</p>}
        </>
      ) : (
        <div className="plan-items">
          <small>方案编号 {change.targets[0].id}</small>
          {change.original && <PlanVersion title="原方案" plan={change.original} />}
          {next && <PlanVersion title="修改后" plan={next} />}
        </div>
      )}
      <div className="plan-actions">
        <Button type="primary" danger={deleting} loading={loading} onClick={onApprove}>
          {deleting ? '确认删除方案' : '确认修改方案'}
        </Button>
        <Button disabled={loading} onClick={onDiscard}>取消，保留原方案</Button>
      </div>
    </div>
  );
}
