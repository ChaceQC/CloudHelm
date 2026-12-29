import { useEffect, useState } from "react";
import type { AppNavigation } from "../../lib/navigation";
import type { Hub } from "../../useHub";
import { IconFileCheck, IconRocket } from "../Icons";
import { ModalShell } from "../ModalShell";
import { ReleaseOnlyPanel } from "./ReleaseOnlyPanel";
import { TestOnlyPanel } from "./TestOnlyPanel";

export type QuickFlowKind = "test_only" | "release_only";

export interface QuickFlowModalProps {
  open: boolean;
  kind: QuickFlowKind;
  hub: Hub;
  nav?: AppNavigation | null;
  initialSourceRevisionId?: string;
  initialReleaseId?: string;
  initialSourceAcceptanceId?: string | null;
  onClose: () => void;
}

export function QuickFlowModal({
  open,
  kind,
  hub,
  nav,
  initialSourceRevisionId,
  initialReleaseId,
  initialSourceAcceptanceId,
  onClose,
}: QuickFlowModalProps) {
  const [activeKind, setActiveKind] = useState<QuickFlowKind>(kind);
  const [promotedRevId, setPromotedRevId] = useState<string | undefined>(initialSourceRevisionId);
  const [promotedAccId, setPromotedAccId] = useState<string | null | undefined>(initialSourceAcceptanceId);

  useEffect(() => {
    if (!open) return;
    setActiveKind(kind);
    setPromotedRevId(initialSourceRevisionId);
    setPromotedAccId(initialSourceAcceptanceId);
  }, [open, kind, initialSourceRevisionId, initialSourceAcceptanceId]);

  if (!open) return null;

  const isRelease = activeKind === "release_only";

  return (
    <ModalShell
      open={open}
      size="lg"
      closeOnBackdrop
      onClose={onClose}
      title={isRelease ? (
        <><IconRocket size={16} /><span>直接发布 / 打包版本</span></>
      ) : (
        <><IconFileCheck size={16} /><span>独立源码测试</span></>
      )}
    >
      {isRelease ? (
        <ReleaseOnlyPanel
          hub={hub}
          nav={nav}
          initialSourceRevisionId={promotedRevId ?? initialSourceRevisionId}
          initialReleaseId={initialReleaseId}
          initialSourceAcceptanceId={promotedAccId ?? initialSourceAcceptanceId}
          onDeliveryStarted={() => {
            if (nav?.openDelivery) onClose();
          }}
        />
      ) : (
        <TestOnlyPanel
          hub={hub}
          initialSourceRevisionId={initialSourceRevisionId}
          onPromoteToRelease={(revId, accId) => {
            setPromotedRevId(revId);
            setPromotedAccId(accId);
            setActiveKind("release_only");
          }}
        />
      )}
    </ModalShell>
  );
}
