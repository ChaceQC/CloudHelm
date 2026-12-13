import { useEffect, useState } from "react";
import type { ButtonHTMLAttributes, ReactNode } from "react";
import { stringify } from "../api";
import { formatLocalTime, formatRelativeTime, formatUtcTime, shortenId } from "../lib/format";
import { explainCode, statusInfo } from "../lib/status";
import { IconAlert, IconArrowUpRight, IconCheck, IconChevronDown, IconCopy, IconInfo } from "./Icons";

export function StatusBadge({ value, label }: { value: string; label?: string }) {
  const info = statusInfo(value);
  return (
    <span className={`ch-status ${info.tone}`} title={value}>
      <span className="ch-status-dot" />
      {label ?? info.label}
    </span>
  );
}

export function IdChip({
  value,
  label,
  full = false,
  onClick,
  jumpTitle,
}: {
  value: string | null | undefined;
  label?: string;
  full?: boolean;
  onClick?: () => void;
  jumpTitle?: string;
}) {
  const [copied, setCopied] = useState(false);

  useEffect(() => {
    if (!copied) return;
    const id = setTimeout(() => setCopied(false), 1400);
    return () => clearTimeout(id);
  }, [copied]);

  if (!value) return <span className="ch-muted">—</span>;
  const display = full ? value : shortenId(value);

  const copy = (e: React.MouseEvent) => {
    e.stopPropagation();
    void navigator.clipboard?.writeText(value).then(() => setCopied(true)).catch(() => {});
  };

  return (
    <span className="ch-id-chip" title={value}>
      {label && <span className="ch-id-chip-label">{label}</span>}
      {onClick ? (
        <button
          type="button"
          className="ch-id-chip-jump"
          onClick={e => { e.stopPropagation(); onClick(); }}
          title={jumpTitle ?? `跳转查看 ${value}`}
        >
          <span>{display}</span>
          <IconArrowUpRight size={11} />
        </button>
      ) : (
        <span>{display}</span>
      )}
      <button
        type="button"
        className={`ch-id-chip-copy ${copied ? "copied" : ""}`}
        onClick={copy}
        aria-label={`复制 ${value}`}
        title={copied ? "已复制" : "复制完整标识"}
      >
        {copied ? <IconCheck size={11} /> : <IconCopy size={11} />}
      </button>
    </span>
  );
}

export function TimeText({
  value,
  mode = "auto",
  fallback = "—",
}: {
  value: string | null | undefined;
  mode?: "auto" | "countdown";
  fallback?: string;
}) {
  const [now, setNow] = useState(() => Date.now());

  useEffect(() => {
    if (!value) return;
    const id = setInterval(() => setNow(Date.now()), mode === "countdown" ? 15000 : 60000);
    return () => clearInterval(id);
  }, [value, mode]);

  if (!value) return <span className="ch-muted">{fallback}</span>;
  const local = formatLocalTime(value);
  const utc = formatUtcTime(value);
  const rel = formatRelativeTime(value, now, mode);

  return (
    <span className="ch-time" title={`UTC: ${utc}\n本地: ${local}\n原始: ${value}`}>
      <span>{local}</span>
      {rel && <span className={`ch-time-rel ${rel.tone}`}>{rel.text}</span>}
    </span>
  );
}

export function ErrorNotice({
  code,
  prefix,
  tone = "danger",
  action,
}: {
  code: string;
  prefix?: string;
  tone?: "danger" | "warn";
  action?: ReactNode;
}) {
  const explained = explainCode(code);
  const showRawTag = explained.title !== code;

  return (
    <div className={`ch-callout ${tone}`} role={tone === "danger" ? "alert" : "status"}>
      <span className="ch-callout-icon"><IconAlert size={15} /></span>
      <div className="ch-callout-body">
        <div className="ch-callout-title">
          {prefix && <span>{prefix}：</span>}
          <span>{explained.title}</span>
          {showRawTag && <span className="ch-code-tag">{code}</span>}
        </div>
        {explained.hint && <div>{explained.hint}</div>}
      </div>
      {action}
    </div>
  );
}

export function Callout({
  tone = "info",
  title,
  children,
  action,
}: {
  tone?: "info" | "warn" | "danger" | "success" | "neutral";
  title?: string;
  children: ReactNode;
  action?: ReactNode;
}) {
  return (
    <div className={`ch-callout ${tone === "neutral" ? "" : tone}`}>
      <span className="ch-callout-icon">
        {tone === "warn" || tone === "danger" ? <IconAlert size={15} /> : <IconInfo size={15} />}
      </span>
      <div className="ch-callout-body">
        {title && <div className="ch-callout-title">{title}</div>}
        <div>{children}</div>
      </div>
      {action}
    </div>
  );
}

export function EmptyState({
  icon,
  title,
  description,
  action,
}: {
  icon?: ReactNode;
  title: string;
  description?: string;
  action?: ReactNode;
}) {
  return (
    <div className="ch-empty">
      {icon && <div className="ch-empty-icon">{icon}</div>}
      <h3 className="ch-empty-title">{title}</h3>
      {description && <p className="ch-empty-desc">{description}</p>}
      {action}
    </div>
  );
}

export function KeyValueGrid({ items }: { items: { label: string; value: ReactNode }[] }) {
  return (
    <dl className="ch-kv-grid">
      {items.map(item => (
        <div className="ch-kv-item" key={item.label}>
          <dt>{item.label}</dt>
          <dd>{item.value == null || item.value === "" ? <span className="ch-muted">—</span> : item.value}</dd>
        </div>
      ))}
    </dl>
  );
}

export function JsonDrawer({ value, title = "查看原始数据 JSON", defaultOpen = false }: {
  value: unknown;
  title?: string;
  defaultOpen?: boolean;
}) {
  return (
    <details className="ch-disclosure" open={defaultOpen}>
      <summary>
        <span>{title}</span>
        <IconChevronDown size={14} />
      </summary>
      <div className="ch-disclosure-body">
        <pre className="ch-pre">{stringify(value)}</pre>
      </div>
    </details>
  );
}

interface ActionButtonProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: "default" | "primary" | "danger" | "ghost";
  size?: "md" | "sm";
  disabledReason?: string;
}

export function ActionButton({
  variant = "default",
  size = "md",
  disabled,
  disabledReason,
  title,
  className = "",
  children,
  ...rest
}: ActionButtonProps) {
  const variantClass = variant === "default" ? "" : `ch-btn-${variant}`;
  const sizeClass = size === "sm" ? "ch-btn-sm" : "";
  const effectiveTitle = disabled && disabledReason ? disabledReason : title;

  const button = (
    <button
      {...rest}
      disabled={disabled}
      title={disabled && disabledReason ? undefined : effectiveTitle}
      className={`ch-btn ${variantClass} ${sizeClass} ${className}`.trim()}
    >
      {children}
    </button>
  );

  if (disabled && disabledReason) {
    return (
      <span className="ch-disabled-wrap" data-tooltip={disabledReason} title={disabledReason}>
        {button}
      </span>
    );
  }
  return button;
}

export function SegmentedControl<T extends string>({
  value,
  options,
  onChange,
  ariaLabel,
}: {
  value: T;
  options: { value: T; label: string; icon?: ReactNode }[];
  onChange: (next: T) => void;
  ariaLabel: string;
}) {
  return (
    <div className="ch-segmented" role="tablist" aria-label={ariaLabel}>
      {options.map(opt => (
        <button
          key={opt.value}
          type="button"
          role="tab"
          aria-selected={value === opt.value}
          className={`ch-segmented-btn ${value === opt.value ? "active" : ""}`}
          onClick={() => onChange(opt.value)}
        >
          {opt.icon}
          <span>{opt.label}</span>
        </button>
      ))}
    </div>
  );
}
