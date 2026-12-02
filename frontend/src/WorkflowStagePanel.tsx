import type { AdditionalInfo, WorkflowStage, WorkflowStageName } from './types';

const STAGE_LABELS: Record<WorkflowStageName, string> = {
  research: '资料核验',
  planning: '方案拟定',
  review: '方案复核',
  revision: '方案调整',
  awaiting_confirmation: '等待确认',
  needs_info: '补充信息',
  stopped: '已停止',
};

const STATUS_LABELS: Record<WorkflowStage['status'], string> = {
  running: '进行中',
  completed: '已完成',
  blocked: '已暂停',
};

function stageLabel(stage: WorkflowStage): string {
  if (stage.stage === 'awaiting_confirmation' || stage.stage === 'needs_info' || stage.stage === 'stopped') {
    return STAGE_LABELS[stage.stage];
  }
  return STAGE_LABELS[stage.stage] + ' · ' + STATUS_LABELS[stage.status];
}

export function WorkflowStagePanel({ info }: { info: AdditionalInfo[] | undefined }) {
  const stages = (info ?? []).flatMap((item) => item.type === 'workflow_stages' ? item.stages : []);
  const latest = stages[stages.length - 1];
  if (!latest) return null;
  return (
    <details className="workflow-progress">
      <summary>
        <span className={'workflow-progress__status workflow-progress__status--' + latest.status}>
          {stageLabel(latest)}
        </span>
        <span aria-live="polite">{latest.message}</span>
      </summary>
      <ol aria-label="方案处理阶段记录">
        {stages.map((stage, index) => (
          <li key={stage.stage + '-' + index}>
            <span>{stageLabel(stage)}</span>
            <p>{stage.message}</p>
          </li>
        ))}
      </ol>
    </details>
  );
}
