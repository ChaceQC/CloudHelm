import { useEffect, useRef, useState } from "react";
import { IconCheck, IconChevronRight, IconCopy, IconZap } from "../Icons";
import { MarkdownView, type MarkdownFileContext } from "../MarkdownView";
import { TimeText } from "../Primitives";
import type {
  AssistantTextFeedItem,
  SteerMessageFeedItem,
  ThinkingFeedItem,
  UserMessageFeedItem,
} from "./sessionStreamReducer";

export function CopyTextButton({
  text,
  label = "复制",
  ariaLabel,
}: {
  text: string;
  label?: string;
  ariaLabel: string;
}) {
  const [copied, setCopied] = useState(false);
  const timerRef = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  useEffect(() => () => clearTimeout(timerRef.current), []);

  const handleCopy = () => {
    void navigator.clipboard?.writeText(text).then(() => {
      setCopied(true);
      clearTimeout(timerRef.current);
      timerRef.current = setTimeout(() => setCopied(false), 1500);
    }).catch(() => {});
  };

  return (
    <button
      type="button"
      className={`ch-copy-icon-btn${copied ? " copied" : ""}`}
      aria-label={ariaLabel}
      onClick={handleCopy}
    >
      {copied ? <IconCheck size={14} /> : <IconCopy size={14} />}
      <span>{copied ? "已复制" : label}</span>
    </button>
  );
}

export function UserMessageBlock({
  item,
  fileContext,
}: {
  item: UserMessageFeedItem | SteerMessageFeedItem;
  fileContext?: MarkdownFileContext;
}) {
  const isSteer = item.kind === "steer_message";
  const isExternalSender = item.senderKind === "agent" || item.senderKind === "system";
  const senderLabel = item.senderKind === "agent"
    ? "主会话指派"
    : item.senderKind === "system"
      ? "系统"
      : null;
  const showMetaHeader = isExternalSender || isSteer;

  return (
    <div data-feed-key={item.key} className={`ch-msg-user-row${isExternalSender ? " is-left" : ""}`}>
      {showMetaHeader && (
        <div className="ch-msg-user-meta">
          {senderLabel && <span className="ch-msg-sender">{senderLabel}</span>}
          {isSteer && (
            <span className="ch-msg-badge info">
              <IconZap size={14} />
              <span>引导</span>
            </span>
          )}
          {isSteer && item.interruptStreaming && (
            <span className="ch-msg-badge warn">已打断输出</span>
          )}
        </div>
      )}
      <article className={`ch-msg-user${isSteer ? " is-steer" : ""}${isExternalSender ? " is-delegated" : ""}`}>
        <MarkdownView content={item.text} fileContext={fileContext} />
      </article>
      <div className="ch-msg-user-foot">
        <TimeText value={item.createdAt} />
        <CopyTextButton text={item.text} label="复制" ariaLabel="复制消息正文" />
      </div>
    </div>
  );
}

export function ThinkingBlock({
  item,
  manualOpen,
  onToggle,
  fileContext,
}: {
  item: ThinkingFeedItem;
  manualOpen: boolean | undefined;
  onToggle: (key: string, next: boolean) => void;
  fileContext?: MarkdownFileContext;
}) {
  const bodyRef = useRef<HTMLDivElement | null>(null);
  const isOpen = manualOpen !== undefined ? manualOpen : item.streaming;
  const charCount = item.text.trim().length;

  useEffect(() => {
    if (item.streaming && isOpen && bodyRef.current) {
      bodyRef.current.scrollTop = bodyRef.current.scrollHeight;
    }
  }, [item.streaming, isOpen, item.text.length]);

  const label = item.streaming
    ? "正在思考…"
    : `思考过程 · 约 ${charCount} 字（${isOpen ? "点击收起" : "点击展开"}）`;

  return (
    <div data-feed-key={item.key} className="ch-thinking-block">
      <button
        type="button"
        className="ch-thinking-toggle"
        aria-expanded={isOpen}
        onClick={() => onToggle(item.key, !isOpen)}
      >
        <IconChevronRight size={14} className={`ch-thinking-chevron${isOpen ? " open" : ""}`} />
        <span>{label}</span>
      </button>
      {isOpen && (
        <div ref={bodyRef} className={`ch-thinking-body${item.streaming ? " is-streaming" : ""}`}>
          <MarkdownView content={item.text} streaming={item.streaming} fileContext={fileContext} />
        </div>
      )}
    </div>
  );
}

export function AssistantTextBlock({
  item,
  fileContext,
}: {
  item: AssistantTextFeedItem;
  fileContext?: MarkdownFileContext;
}) {
  return (
    <article data-feed-key={item.key} className="ch-assistant-block">
      {!item.streaming && item.text && (
        <div className="ch-assistant-actions">
          <CopyTextButton text={item.text} label="复制 Markdown" ariaLabel="复制 Markdown 原文" />
        </div>
      )}
      <MarkdownView content={item.text} streaming={item.streaming} fileContext={fileContext} />
      {item.streaming && <span className="ch-conv-stream-caret" aria-hidden="true" />}
    </article>
  );
}
