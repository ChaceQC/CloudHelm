import { useEffect, useId, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";
import type { ButtonHTMLAttributes, KeyboardEvent, ReactNode } from "react";
import { createPortal } from "react-dom";
import { stringify } from "../api";
import { formatCompactTime, formatLocalTime, formatRelativeTime, formatUtcTime, shortenId } from "../lib/format";
import { useHubTime } from "../lib/hubTime";
import { explainCode, statusInfo, type StatusDomain } from "../lib/status";
import { IconAlert, IconArrowUpRight, IconCheck, IconChevronDown, IconCopy, IconInfo } from "./Icons";

const mountedErrorCounts = new Map<string, number>();
const errorNoticeListeners = new Set<() => void>();
let errorNoticeVersion = 0;

function registerInlineError(code: string): () => void {
  mountedErrorCounts.set(code, (mountedErrorCounts.get(code) ?? 0) + 1);
  errorNoticeVersion += 1;
  for (const fn of errorNoticeListeners) fn();
  return () => {
    const next = (mountedErrorCounts.get(code) ?? 1) - 1;
    if (next <= 0) mountedErrorCounts.delete(code);
    else mountedErrorCounts.set(code, next);
    errorNoticeVersion += 1;
    for (const fn of errorNoticeListeners) fn();
  };
}

function subscribeErrorNotices(listener: () => void): () => void {
  errorNoticeListeners.add(listener);
  return () => { errorNoticeListeners.delete(listener); };
}

export function useHasInlineError(code: string | null | undefined): boolean {
  useSyncExternalStore(subscribeErrorNotices, () => errorNoticeVersion);
  if (!code) return false;
  return (mountedErrorCounts.get(code) ?? 0) > 0;
}

export function StatusBadge({ value, label, domain }: { value: string; label?: string; domain?: StatusDomain }) {
  const info = statusInfo(value, domain);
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
  const [copyState, setCopyState] = useState<"idle" | "copied" | "failed">("idle");

  useEffect(() => {
    if (copyState === "idle") return;
    const id = setTimeout(() => setCopyState("idle"), copyState === "failed" ? 2000 : 1400);
    return () => clearTimeout(id);
  }, [copyState]);

  if (!value) return <span className="ch-muted">—</span>;
  const display = full ? value : shortenId(value);

  const copy = (e: React.MouseEvent) => {
    e.stopPropagation();
    if (!navigator.clipboard?.writeText) {
      setCopyState("failed");
      return;
    }
    void navigator.clipboard.writeText(value)
      .then(() => setCopyState("copied"))
      .catch(() => setCopyState("failed"));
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
          <span className="ch-id-chip-text">{display}</span>
          <IconArrowUpRight size={11} />
        </button>
      ) : (
        <span className="ch-id-chip-text">{display}</span>
      )}
      <button
        type="button"
        className={`ch-id-chip-copy ${copyState === "copied" ? "copied" : copyState === "failed" ? "failed" : ""}`.trim()}
        onClick={copy}
        aria-label={`复制 ${value}`}
        title={
          copyState === "copied"
            ? "已复制"
            : copyState === "failed"
              ? "复制失败，请手动选中复制"
              : "复制完整标识"
        }
      >
        {copyState === "copied" ? (
          <IconCheck size={11} />
        ) : copyState === "failed" ? (
          <IconAlert size={11} />
        ) : (
          <IconCopy size={11} />
        )}
      </button>
    </span>
  );
}

export function TimeText({
  value,
  mode = "auto",
  fallback = "—",
  relativeOnly = false,
}: {
  value: string | null | undefined;
  mode?: "auto" | "countdown";
  fallback?: string;
  relativeOnly?: boolean;
}) {
  const now = useHubTime(!value ? null : mode === "countdown" || relativeOnly ? 15_000 : 60_000);

  if (!value) return <span className="ch-muted">{fallback}</span>;
  const local = formatLocalTime(value);
  const utc = formatUtcTime(value);
  const tooltip = `本地: ${local}\nUTC: ${utc}\n原始: ${value}`;

  if (mode === "countdown") {
    const rel = formatRelativeTime(value, now, "countdown");
    return (
      <span className="ch-time" title={tooltip}>
        <span className={rel && rel.tone !== "normal" ? `ch-time-rel ${rel.tone}` : undefined}>
          {rel?.text ?? local}
        </span>
      </span>
    );
  }

  if (relativeOnly) {
    const rel = formatRelativeTime(value, now, "auto");
    return (
      <span className="ch-time" title={tooltip}>
        <span>{rel?.text ?? formatCompactTime(value, now)}</span>
      </span>
    );
  }

  return (
    <span className="ch-time" title={tooltip}>
      <span>{formatCompactTime(value, now)}</span>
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
  useEffect(() => registerInlineError(code), [code]);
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
  const [copyState, setCopyState] = useState<"idle" | "copied" | "failed">("idle");
  const formatted = useMemo(() => stringify(value), [value]);

  useEffect(() => {
    if (copyState === "idle") return;
    const id = setTimeout(() => setCopyState("idle"), copyState === "failed" ? 2000 : 1400);
    return () => clearTimeout(id);
  }, [copyState]);

  const copyJson = () => {
    if (!navigator.clipboard?.writeText) {
      setCopyState("failed");
      return;
    }
    void navigator.clipboard.writeText(formatted)
      .then(() => setCopyState("copied"))
      .catch(() => setCopyState("failed"));
  };

  return (
    <details className="ch-disclosure" open={defaultOpen}>
      <summary>
        <span>{title}</span>
        <IconChevronDown size={14} />
      </summary>
      <div className="ch-disclosure-body">
        <div className="ch-json-drawer-toolbar">
          <button
            type="button"
            className="ch-btn ch-btn-sm ch-btn-ghost"
            onClick={copyJson}
          >
            {copyState === "copied" ? (
              <IconCheck size={12} />
            ) : copyState === "failed" ? (
              <IconAlert size={12} />
            ) : (
              <IconCopy size={12} />
            )}
            <span>
              {copyState === "copied"
                ? "已复制"
                : copyState === "failed"
                  ? "复制失败"
                  : "复制 JSON"}
            </span>
          </button>
        </div>
        <pre className="ch-pre">{formatted}</pre>
      </div>
    </details>
  );
}

const TOOLTIP_MARGIN = 8;
const TOOLTIP_GAP = 6;

function DisabledActionWrap({ reason, children }: { reason: string; children: ReactNode }) {
  const tooltipId = useId();
  const wrapRef = useRef<HTMLSpanElement>(null);
  const tooltipRef = useRef<HTMLDivElement>(null);
  const [open, setOpen] = useState(false);
  const [pos, setPos] = useState<{ left: number; top: number } | null>(null);

  useLayoutEffect(() => {
    if (!open) {
      setPos(null);
      return;
    }
    const updatePosition = () => {
      const wrap = wrapRef.current;
      const tip = tooltipRef.current;
      if (!wrap || !tip) return;
      const rect = wrap.getBoundingClientRect();
      const tipRect = tip.getBoundingClientRect();
      const vw = window.innerWidth;
      const vh = window.innerHeight;

      let left = rect.left + rect.width / 2 - tipRect.width / 2;
      const maxLeft = Math.max(TOOLTIP_MARGIN, vw - tipRect.width - TOOLTIP_MARGIN);
      left = Math.min(Math.max(TOOLTIP_MARGIN, left), maxLeft);

      const aboveTop = rect.top - tipRect.height - TOOLTIP_GAP;
      const belowTop = rect.bottom + TOOLTIP_GAP;
      let top = aboveTop;
      if (aboveTop < TOOLTIP_MARGIN && belowTop + tipRect.height <= vh - TOOLTIP_MARGIN) {
        top = belowTop;
      } else if (aboveTop < TOOLTIP_MARGIN) {
        top = (vh - rect.bottom) >= rect.top
          ? Math.min(belowTop, Math.max(TOOLTIP_MARGIN, vh - tipRect.height - TOOLTIP_MARGIN))
          : TOOLTIP_MARGIN;
      }

      setPos({ left: Math.round(left), top: Math.round(top) });
    };

    updatePosition();
    window.addEventListener("scroll", updatePosition, true);
    window.addEventListener("resize", updatePosition);
    return () => {
      window.removeEventListener("scroll", updatePosition, true);
      window.removeEventListener("resize", updatePosition);
    };
  }, [open, reason]);

  return (
    <span
      ref={wrapRef}
      className="ch-disabled-wrap"
      tabIndex={0}
      aria-describedby={open ? tooltipId : undefined}
      onMouseEnter={() => setOpen(true)}
      onMouseLeave={() => setOpen(false)}
      onFocus={() => setOpen(true)}
      onBlur={() => setOpen(false)}
      onKeyDown={e => {
        if (e.key === "Escape") setOpen(false);
      }}
    >
      {children}
      {open && typeof document !== "undefined" && createPortal(
        <div
          ref={tooltipRef}
          id={tooltipId}
          role="tooltip"
          className="ch-portal-tooltip"
          style={pos
            ? { position: "fixed", left: pos.left, top: pos.top }
            : { position: "fixed", left: -9999, top: -9999, visibility: "hidden" }}
        >
          {reason}
        </div>,
        document.body,
      )}
    </span>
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
      <DisabledActionWrap reason={disabledReason}>
        {button}
      </DisabledActionWrap>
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
  const btnRefs = useRef<(HTMLButtonElement | null)[]>([]);
  const activeIdx = options.findIndex(opt => opt.value === value);
  const tabbableIdx = activeIdx >= 0 ? activeIdx : 0;

  const handleKeyDown = (e: KeyboardEvent<HTMLButtonElement>, idx: number) => {
    const count = options.length;
    if (count === 0) return;
    let nextIdx = -1;
    if (e.key === "ArrowRight") nextIdx = (idx + 1) % count;
    else if (e.key === "ArrowLeft") nextIdx = (idx - 1 + count) % count;
    else if (e.key === "Home") nextIdx = 0;
    else if (e.key === "End") nextIdx = count - 1;
    if (nextIdx < 0) return;
    e.preventDefault();
    const next = options[nextIdx];
    if (next) {
      onChange(next.value);
      btnRefs.current[nextIdx]?.focus();
    }
  };

  return (
    <div className="ch-segmented" role="tablist" aria-label={ariaLabel}>
      {options.map((opt, idx) => (
        <button
          key={opt.value}
          ref={el => { btnRefs.current[idx] = el; }}
          type="button"
          role="tab"
          aria-selected={value === opt.value}
          tabIndex={idx === tabbableIdx ? 0 : -1}
          className={`ch-segmented-btn ${value === opt.value ? "active" : ""}`}
          onClick={() => onChange(opt.value)}
          onKeyDown={e => handleKeyDown(e, idx)}
        >
          {opt.icon}
          <span>{opt.label}</span>
        </button>
      ))}
    </div>
  );
}
