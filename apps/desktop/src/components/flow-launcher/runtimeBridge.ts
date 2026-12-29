import { useEffect, useSyncExternalStore } from "react";
import type { AppNavigation } from "../../lib/navigation";
import type { Hub } from "../../useHub";

let activeHubRef: Hub | null = null;
let activeNavRef: AppNavigation | null = null;
let version = 0;
const listeners = new Set<() => void>();

function emit(): void {
  version += 1;
  for (const listener of listeners) {
    listener();
  }
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function registerActiveHub(hub: Hub | null | undefined): void {
  if (!hub || activeHubRef === hub) return;
  activeHubRef = hub;
  emit();
}

export function registerActiveNav(nav: AppNavigation | null | undefined): void {
  if (!nav || activeNavRef === nav) return;
  activeNavRef = nav;
  emit();
}

export function getActiveHub(): Hub | null {
  return activeHubRef;
}

export function getActiveNav(): AppNavigation | null {
  return activeNavRef;
}

export function useRegisterFlowRuntime(hub?: Hub | null, nav?: AppNavigation | null): void {
  useEffect(() => {
    if (hub) registerActiveHub(hub);
  }, [hub]);
  useEffect(() => {
    if (nav) registerActiveNav(nav);
  }, [nav]);
}

export function useActiveHub(explicitHub?: Hub | null): Hub | null {
  useSyncExternalStore(subscribe, () => version, () => version);
  return explicitHub ?? activeHubRef;
}

export function useActiveNav(explicitNav?: AppNavigation | null): AppNavigation | null {
  useSyncExternalStore(subscribe, () => version, () => version);
  return explicitNav ?? activeNavRef;
}

export function resetFlowRuntimeBridge(): void {
  activeHubRef = null;
  activeNavRef = null;
  emit();
}
