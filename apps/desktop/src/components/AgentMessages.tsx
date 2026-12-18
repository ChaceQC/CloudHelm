import type { AgentSummary } from "../agent-contract.generated";
import { formatLocalTime } from "../lib/format";
import { IconChevronDown } from "./Icons";
import { IdChip } from "./Primitives";

const roleName = (key: string) => key === "frontend" ? "前端" : key === "backend" ? "后端" : key;
const delivery = { queued: "已发送，待送达", delivered: "已送达", processed: "收件方已处理" };

export function AgentMessages({ agent, workItemId }: { agent: AgentSummary; workItemId: string }) {
  const { waits } = agent;
  const sessions = new Set(agent.sessions.filter(item => item.work_item_id === workItemId).map(item => item.session_id));
  const messages = agent.messages.filter(message =>
    sessions.has(message.sender_session_id) || sessions.has(message.recipient_session_id));
  if (!messages.length) return null;

  const questions = new Set(messages.filter(m => m.kind === "question").map(m => m.message_id));
  const answered = new Set(messages.filter(m => m.kind === "answer").map(m => m.correlation_id));
  const waiting = new Set(waits.filter(w => w.state === "waiting").map(w => w.operation_id));
  return (
    <details className="ch-disclosure" open>
      <summary><span>本项对话 · {messages.length} 条消息</span><IconChevronDown size={14} /></summary>
      <div className="ch-disclosure-body ch-form-stack">
        {messages.map(message => {
          const question = message.kind === "question";
          const canJump = !question && questions.has(message.correlation_id);
          return (
            <article className="ch-card" key={message.message_id} id={message.message_id} tabIndex={-1}
              style={{ overflowWrap: "anywhere" }}>
              <div className="ch-btn-group">
                <strong>{roleName(message.sender_key)} → {roleName(message.recipient_key)} · {question ? "提问" : "回复"}</strong>
                <span className={`ch-status ${message.state === "processed" ? "success" : "info"}`}>{delivery[message.state]}</span>
                {question && !answered.has(message.message_id) && (waiting.has(message.message_id)
                  ? <span className="ch-status warn">已登记等待回复</span>
                  : <span className="ch-muted">尚无回复</span>)}
                <IdChip label={question ? "问题编号" : "原问题"} value={message.correlation_id}
                  jumpTitle="回到原问题" onClick={canJump ? () => {
                    const target = document.getElementById(message.correlation_id);
                    target?.focus({ preventScroll: true });
                    target?.scrollIntoView({ block: "center" });
                  } : undefined} />
              </div>
              <div style={{ whiteSpace: "pre-wrap" }}>{message.body}</div>
              <div className="ch-btn-group ch-muted">
                {message.path && <span>相关文件 <code className="ch-mono">{message.path}</code></span>}
                <span>任务分工 v{message.plan_revision} · 接口约定 v{message.contract_revision}</span>
              </div>
              <div className="ch-btn-group ch-muted">
                <span>发送于 {formatLocalTime(message.created_at)}</span>
                {message.delivered_at && <span>送达于 {formatLocalTime(message.delivered_at)}</span>}
                {message.processed_at && <span>处理于 {formatLocalTime(message.processed_at)}</span>}
              </div>
            </article>
          );
        })}
      </div>
    </details>
  );
}
