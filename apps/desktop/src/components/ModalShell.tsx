import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useId,
  useRef,
  useState,
  type FormEvent,
  type MouseEvent,
  type ReactNode,
} from "react";
import { IconAlert, IconClose } from "./Icons";

export type ModalSize = "sm" | "md" | "lg" | "xl";

interface OverlayLayer {
  id: symbol;
  onEscape: () => void;
}

const overlayStack: OverlayLayer[] = [];
let keyListenerAttached = false;

function handleGlobalKeyDown(event: KeyboardEvent) {
  if (event.key !== "Escape" || overlayStack.length === 0) return;
  const top = overlayStack[overlayStack.length - 1];
  event.preventDefault();
  event.stopPropagation();
  top.onEscape();
}

function syncKeyListener() {
  if (overlayStack.length > 0 && !keyListenerAttached) {
    window.addEventListener("keydown", handleGlobalKeyDown, true);
    keyListenerAttached = true;
  } else if (overlayStack.length === 0 && keyListenerAttached) {
    window.removeEventListener("keydown", handleGlobalKeyDown, true);
    keyListenerAttached = false;
  }
}

export function isTopOverlay(id: symbol): boolean {
  return overlayStack.length > 0 && overlayStack[overlayStack.length - 1].id === id;
}

/**
 * 将弹层（Modal、Drawer、CommandPalette）注册到全局 Escape 栈中。
 * 按下 Escape 时仅关闭栈顶弹层，避免抽屉内打开弹窗时连环关闭。
 */
export function useOverlayLayer(active: boolean, onEscape: () => void): symbol {
  const idRef = useRef<symbol | null>(null);
  if (idRef.current === null) idRef.current = Symbol("overlay-layer");
  const escapeRef = useRef(onEscape);
  escapeRef.current = onEscape;

  useEffect(() => {
    if (!active) return;
    const id = idRef.current!;
    const layer: OverlayLayer = { id, onEscape: () => escapeRef.current() };
    overlayStack.push(layer);
    syncKeyListener();
    return () => {
      const idx = overlayStack.findIndex(item => item.id === id);
      if (idx !== -1) overlayStack.splice(idx, 1);
      syncKeyListener();
    };
  }, [active]);

  return idRef.current;
}

/**
 * 防止在输入框内拖选文字滑出弹层外松手时误关弹层：
 * 只有鼠标左键按下和松开都落在遮罩本身时，才触发关闭。
 */
export function useBackdropGuard(onClose: () => void, enabled: boolean) {
  const startedOnBackdropRef = useRef(false);

  const onMouseDown = useCallback((event: MouseEvent<HTMLElement>) => {
    startedOnBackdropRef.current = event.button === 0 && event.target === event.currentTarget;
  }, []);

  const onMouseUp = useCallback((event: MouseEvent<HTMLElement>) => {
    const shouldClose = enabled
      && event.button === 0
      && startedOnBackdropRef.current
      && event.target === event.currentTarget;
    startedOnBackdropRef.current = false;
    if (shouldClose) onClose();
  }, [enabled, onClose]);

  return { onMouseDown, onMouseUp };
}

const FOCUSABLE_SELECTOR = [
  "a[href]",
  "button:not([disabled])",
  'input:not([disabled]):not([type="hidden"])',
  "select:not([disabled])",
  "textarea:not([disabled])",
  '[tabindex]:not([tabindex="-1"])',
].join(", ");

const PREFERRED_FIELD_SELECTOR = [
  'input:not([disabled]):not([type="hidden"])',
  "textarea:not([disabled])",
  "select:not([disabled])",
].join(", ");

function getFocusableElements(container: HTMLElement): HTMLElement[] {
  return Array.from(container.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR)).filter(el => {
    if (el.getAttribute("aria-hidden") === "true") return false;
    const style = window.getComputedStyle(el);
    return style.display !== "none" && style.visibility !== "hidden" && el.getClientRects().length > 0;
  });
}

/**
 * 将 Tab / Shift+Tab 键盘焦点限制在当前栈顶弹层内，并在关闭后把焦点归还给原触发元素。
 */
export function useFocusTrap(active: boolean, containerRef: React.RefObject<HTMLElement | null>, layerId: symbol) {
  useEffect(() => {
    if (!active) return;
    const previousFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null;

    const frame = requestAnimationFrame(() => {
      const container = containerRef.current;
      if (!container) return;
      if (document.activeElement && container.contains(document.activeElement) && document.activeElement !== container) {
        return;
      }
      const preferred = Array.from(container.querySelectorAll<HTMLElement>(PREFERRED_FIELD_SELECTOR))
        .find(el => el.getClientRects().length > 0);
      if (preferred) {
        preferred.focus();
        return;
      }
      const focusables = getFocusableElements(container);
      const nonClose = focusables.find(el => !el.dataset.modalClose);
      (nonClose ?? focusables[0] ?? container).focus();
    });

    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== "Tab" || !isTopOverlay(layerId)) return;
      const container = containerRef.current;
      if (!container) return;
      const focusables = getFocusableElements(container);
      if (focusables.length === 0) {
        event.preventDefault();
        container.focus();
        return;
      }
      const first = focusables[0];
      const last = focusables[focusables.length - 1];
      const current = document.activeElement;
      if (event.shiftKey) {
        if (!current || current === first || !container.contains(current)) {
          event.preventDefault();
          last.focus();
        }
      } else if (!current || current === last || !container.contains(current)) {
        event.preventDefault();
        first.focus();
      }
    };

    window.addEventListener("keydown", onKeyDown);
    return () => {
      cancelAnimationFrame(frame);
      window.removeEventListener("keydown", onKeyDown);
      if (previousFocus && document.contains(previousFocus)) {
        previousFocus.focus();
      }
    };
  }, [active, containerRef, layerId]);
}

const ModalRequestCloseContext = createContext<(() => void) | null>(null);

export function useModalRequestClose(): (() => void) | null {
  return useContext(ModalRequestCloseContext);
}

function DiscardConfirmOverlay({
  open,
  onKeepEditing,
  onDiscard,
}: {
  open: boolean;
  onKeepEditing: () => void;
  onDiscard: () => void;
}) {
  const titleId = useId();
  const dialogRef = useRef<HTMLDivElement | null>(null);
  const layerId = useOverlayLayer(open, onKeepEditing);
  useFocusTrap(open, dialogRef, layerId);
  const backdrop = useBackdropGuard(onKeepEditing, open);

  if (!open) return null;

  return (
    <div
      className="ch-backdrop"
      style={{ zIndex: "calc(var(--z-modal) + 12)" }}
      role="dialog"
      aria-modal="true"
      aria-labelledby={titleId}
      onMouseDown={backdrop.onMouseDown}
      onMouseUp={backdrop.onMouseUp}
    >
      <div ref={dialogRef} tabIndex={-1} className="ch-modal ch-modal-sm">
        <div className="ch-modal-head">
          <h2 id={titleId} className="ch-modal-title" style={{ display: "flex", alignItems: "center", gap: 8 }}>
            <span style={{ color: "var(--warn-fg)", display: "inline-flex" }}><IconAlert size={16} /></span>
            放弃未保存的修改？
          </h2>
          <button
            type="button"
            className="ch-btn ch-btn-ghost ch-btn-icon"
            data-modal-close="1"
            onClick={onKeepEditing}
            aria-label="继续编辑"
          >
            <IconClose size={15} />
          </button>
        </div>
        <div className="ch-modal-body">
          <p style={{ margin: 0 }}>当前有尚未保存的内容，确定放弃修改并关闭窗口？</p>
        </div>
        <div className="ch-modal-foot">
          <button type="button" className="ch-btn" onClick={onKeepEditing}>继续编辑</button>
          <button type="button" className="ch-btn ch-btn-danger" onClick={onDiscard}>放弃并关闭</button>
        </div>
      </div>
    </div>
  );
}

export interface ModalShellProps {
  open?: boolean;
  title: ReactNode;
  titleId?: string;
  size?: ModalSize;
  closeOnBackdrop?: boolean;
  dirty?: boolean;
  busy?: boolean;
  onClose: () => void;
  headerExtra?: ReactNode;
  footer?: ReactNode | ((requestClose: () => void) => ReactNode);
  asForm?: boolean;
  onSubmit?: (event: FormEvent<HTMLFormElement>) => void;
  bodyClassName?: string;
  ariaLabel?: string;
  children: ReactNode | ((requestClose: () => void) => ReactNode);
}

export function ModalShell({
  open = true,
  title,
  titleId: externalTitleId,
  size = "md",
  closeOnBackdrop = false,
  dirty = false,
  busy = false,
  onClose,
  headerExtra,
  footer,
  asForm = false,
  onSubmit,
  bodyClassName = "",
  ariaLabel,
  children,
}: ModalShellProps) {
  const autoTitleId = useId();
  const titleId = externalTitleId ?? autoTitleId;
  const [confirmDiscard, setConfirmDiscard] = useState(false);
  const dialogRef = useRef<HTMLDivElement | HTMLFormElement | null>(null);

  useEffect(() => {
    if (!open) setConfirmDiscard(false);
  }, [open]);

  const requestClose = useCallback(() => {
    if (busy) return;
    if (dirty) {
      setConfirmDiscard(true);
      return;
    }
    onClose();
  }, [busy, dirty, onClose]);

  const layerId = useOverlayLayer(open, requestClose);
  useFocusTrap(open, dialogRef as React.RefObject<HTMLElement | null>, layerId);
  const backdrop = useBackdropGuard(requestClose, open && closeOnBackdrop && !busy);

  if (!open) return null;

  const sizeClass = `ch-modal-${size}`;
  const bodyContent = typeof children === "function" ? children(requestClose) : children;
  const footerContent = typeof footer === "function" ? footer(requestClose) : footer;

  const inner = (
    <>
      <div className="ch-modal-head">
        <div style={{ display: "flex", alignItems: "center", gap: 8, minWidth: 0 }}>
          <h2 id={titleId} className="ch-modal-title" style={{ display: "flex", alignItems: "center", gap: 8, minWidth: 0 }}>
            {title}
          </h2>
          {headerExtra}
        </div>
        <button
          type="button"
          className="ch-btn ch-btn-ghost ch-btn-icon"
          data-modal-close="1"
          onClick={requestClose}
          disabled={busy}
          aria-label="关闭"
        >
          <IconClose size={15} />
        </button>
      </div>
      <div className={`ch-modal-body ${bodyClassName}`.trim()}>{bodyContent}</div>
      {footerContent !== undefined && footerContent !== null && (
        <div className="ch-modal-foot">{footerContent}</div>
      )}
    </>
  );

  return (
    <ModalRequestCloseContext.Provider value={requestClose}>
      <div
        className="ch-backdrop"
        role="dialog"
        aria-modal="true"
        aria-labelledby={ariaLabel ? undefined : titleId}
        aria-label={ariaLabel}
        onMouseDown={backdrop.onMouseDown}
        onMouseUp={backdrop.onMouseUp}
      >
        {asForm ? (
          <form
            ref={dialogRef as React.RefObject<HTMLFormElement | null>}
            tabIndex={-1}
            className={`ch-modal ${sizeClass}`}
            onSubmit={onSubmit}
          >
            {inner}
          </form>
        ) : (
          <div
            ref={dialogRef as React.RefObject<HTMLDivElement | null>}
            tabIndex={-1}
            className={`ch-modal ${sizeClass}`}
          >
            {inner}
          </div>
        )}
      </div>
      <DiscardConfirmOverlay
        open={confirmDiscard}
        onKeepEditing={() => setConfirmDiscard(false)}
        onDiscard={() => {
          setConfirmDiscard(false);
          onClose();
        }}
      />
    </ModalRequestCloseContext.Provider>
  );
}
