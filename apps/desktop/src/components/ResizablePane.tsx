import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type KeyboardEvent as ReactKeyboardEvent,
  type PointerEvent as ReactPointerEvent,
  type ReactNode,
} from "react";

export type ResizeSide = "right" | "left";

export interface UseResizableWidthOptions {
  storageKey: string;
  defaultWidth: number;
  minWidth: number;
  maxWidth: number;
  side?: ResizeSide;
}

export interface ResizablePaneProps {
  as?: "section" | "aside" | "div";
  className?: string;
  ariaLabel?: string;
  storageKey: string;
  defaultWidth: number;
  minWidth: number;
  maxWidth: number;
  side?: ResizeSide;
  children: ReactNode;
}

const KEYBOARD_STEP = 16;

function getViewportCap(side: ResizeSide, viewportWidth: number): number {
  if (!Number.isFinite(viewportWidth) || viewportWidth <= 0) return Infinity;
  return side === "left"
    ? Math.floor(viewportWidth * 0.94)
    : Math.floor(viewportWidth * 0.6);
}

function getEffectiveMax(minWidth: number, maxWidth: number, side: ResizeSide, viewportWidth: number): number {
  const cap = getViewportCap(side, viewportWidth);
  return Math.max(minWidth, Math.min(maxWidth, cap));
}

function clampWidth(value: number, minWidth: number, maxWidth: number): number {
  return Math.min(maxWidth, Math.max(minWidth, Math.round(value)));
}

function readStoredWidth(storageKey: string, defaultWidth: number, minWidth: number, maxWidth: number): number {
  try {
    const raw = localStorage.getItem(storageKey);
    if (raw !== null) {
      const parsed = Number(raw);
      if (Number.isFinite(parsed)) {
        return clampWidth(parsed, minWidth, maxWidth);
      }
    }
  } catch { /* ignore storage errors */ }
  return clampWidth(defaultWidth, minWidth, maxWidth);
}

function persistWidth(storageKey: string, value: number): void {
  try {
    localStorage.setItem(storageKey, String(Math.round(value)));
  } catch { /* ignore storage errors */ }
}

export function useResizableWidth({
  storageKey,
  defaultWidth,
  minWidth,
  maxWidth,
  side = "right",
}: UseResizableWidthOptions) {
  const [viewportWidth, setViewportWidth] = useState(() =>
    typeof window !== "undefined" ? window.innerWidth : 1440,
  );
  const [stored, setStored] = useState(() => ({
    key: storageKey,
    width: readStoredWidth(storageKey, defaultWidth, minWidth, maxWidth),
  }));
  const [dragging, setDragging] = useState(false);

  const rawWidth = stored.key === storageKey
    ? stored.width
    : readStoredWidth(storageKey, defaultWidth, minWidth, maxWidth);

  const effectiveMax = getEffectiveMax(minWidth, maxWidth, side, viewportWidth);
  const width = clampWidth(rawWidth, minWidth, effectiveMax);

  const latestWidthRef = useRef(width);
  latestWidthRef.current = width;

  const dragCleanupRef = useRef<(() => void) | null>(null);

  useEffect(() => {
    setStored({
      key: storageKey,
      width: readStoredWidth(storageKey, defaultWidth, minWidth, maxWidth),
    });
  }, [storageKey, defaultWidth, minWidth, maxWidth]);

  useEffect(() => {
    const onResize = () => setViewportWidth(window.innerWidth);
    window.addEventListener("resize", onResize);
    return () => window.removeEventListener("resize", onResize);
  }, []);

  useEffect(() => () => {
    dragCleanupRef.current?.();
    dragCleanupRef.current = null;
  }, [storageKey]);

  const applyWidth = useCallback((next: number, save: boolean) => {
    const clamped = clampWidth(next, minWidth, effectiveMax);
    setStored({ key: storageKey, width: clamped });
    latestWidthRef.current = clamped;
    if (save) persistWidth(storageKey, clamped);
  }, [minWidth, effectiveMax, storageKey]);

  const resetWidth = useCallback(() => {
    applyWidth(defaultWidth, true);
  }, [applyWidth, defaultWidth]);

  const onPointerDown = useCallback((e: ReactPointerEvent<HTMLDivElement>) => {
    if (e.button !== 0) return;
    e.preventDefault();
    dragCleanupRef.current?.();

    const startX = e.clientX;
    const startWidth = latestWidthRef.current;
    const maxAtStart = getEffectiveMax(minWidth, maxWidth, side, window.innerWidth);
    const prevCursor = document.body.style.cursor;
    const prevUserSelect = document.body.style.userSelect;

    document.body.style.cursor = "col-resize";
    document.body.style.userSelect = "none";
    setDragging(true);

    const onPointerMove = (moveEvent: PointerEvent) => {
      const delta = side === "right" ? moveEvent.clientX - startX : startX - moveEvent.clientX;
      const next = clampWidth(startWidth + delta, minWidth, maxAtStart);
      latestWidthRef.current = next;
      setStored({ key: storageKey, width: next });
    };

    let finished = false;
    const finish = (save: boolean) => {
      if (finished) return;
      finished = true;
      window.removeEventListener("pointermove", onPointerMove);
      window.removeEventListener("pointerup", onPointerUp);
      window.removeEventListener("pointercancel", onPointerCancel);
      document.body.style.cursor = prevCursor;
      document.body.style.userSelect = prevUserSelect;
      setDragging(false);
      dragCleanupRef.current = null;
      if (save) persistWidth(storageKey, latestWidthRef.current);
    };

    const onPointerUp = () => finish(true);
    const onPointerCancel = () => finish(true);

    dragCleanupRef.current = () => finish(false);
    window.addEventListener("pointermove", onPointerMove);
    window.addEventListener("pointerup", onPointerUp);
    window.addEventListener("pointercancel", onPointerCancel);
  }, [minWidth, maxWidth, side, storageKey]);

  const onDoubleClick = useCallback(() => {
    resetWidth();
  }, [resetWidth]);

  const onKeyDown = useCallback((e: ReactKeyboardEvent<HTMLDivElement>) => {
    if (e.key === "ArrowLeft") {
      e.preventDefault();
      const delta = side === "right" ? -KEYBOARD_STEP : KEYBOARD_STEP;
      applyWidth(latestWidthRef.current + delta, true);
    } else if (e.key === "ArrowRight") {
      e.preventDefault();
      const delta = side === "right" ? KEYBOARD_STEP : -KEYBOARD_STEP;
      applyWidth(latestWidthRef.current + delta, true);
    } else if (e.key === "Home") {
      e.preventDefault();
      resetWidth();
    }
  }, [side, applyWidth, resetWidth]);

  const handleProps = {
    role: "separator" as const,
    "aria-orientation": "vertical" as const,
    "aria-label": "调整面板宽度",
    "aria-valuemin": minWidth,
    "aria-valuemax": effectiveMax,
    "aria-valuenow": width,
    tabIndex: 0,
    title: "拖拽调整宽度，双击恢复默认",
    className: `ch-resize-handle side-${side}${dragging ? " dragging" : ""}`,
    onPointerDown,
    onDoubleClick,
    onKeyDown,
  };

  return { width, dragging, resetWidth, handleProps };
}

export function ResizablePane({
  as = "div",
  className,
  ariaLabel,
  storageKey,
  defaultWidth,
  minWidth,
  maxWidth,
  side = "right",
  children,
}: ResizablePaneProps) {
  const { width, handleProps } = useResizableWidth({
    storageKey,
    defaultWidth,
    minWidth,
    maxWidth,
    side,
  });

  const Tag = as;
  const mergedClassName = [className, "ch-resizable-pane"].filter(Boolean).join(" ");

  return (
    <Tag className={mergedClassName} aria-label={ariaLabel} style={{ width }}>
      {children}
      <div
        {...handleProps}
        aria-label={ariaLabel ? `调整${ariaLabel}宽度` : handleProps["aria-label"]}
      />
    </Tag>
  );
}
