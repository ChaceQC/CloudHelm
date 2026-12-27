import { createContext, useCallback, useContext, useMemo, useState, type ReactNode } from "react";

export type UxMode = "standard" | "expert";

const STORAGE_KEY = "cloudhelm-ux-mode";

function loadInitialMode(): UxMode {
  try {
    const saved = localStorage.getItem(STORAGE_KEY);
    if (saved === "standard" || saved === "expert") return saved;
  } catch {
    // 忽略受限存储环境错误
  }
  return "standard";
}

export interface UxModeContextValue {
  mode: UxMode;
  isExpert: boolean;
  setMode: (next: UxMode) => void;
  toggleMode: () => void;
}

const defaultValue: UxModeContextValue = {
  mode: "standard",
  isExpert: false,
  setMode: () => {},
  toggleMode: () => {},
};

const UxModeContext = createContext<UxModeContextValue>(defaultValue);

export function UxModeProvider({ children }: { children: ReactNode }) {
  const [mode, setModeState] = useState<UxMode>(loadInitialMode);

  const setMode = useCallback((next: UxMode) => {
    setModeState(next);
    try {
      localStorage.setItem(STORAGE_KEY, next);
    } catch {
      // 忽略受限存储环境错误
    }
  }, []);

  const toggleMode = useCallback(() => {
    setModeState(prev => {
      const next: UxMode = prev === "expert" ? "standard" : "expert";
      try {
        localStorage.setItem(STORAGE_KEY, next);
      } catch {
        // 忽略受限存储环境错误
      }
      return next;
    });
  }, []);

  const value = useMemo<UxModeContextValue>(
    () => ({
      mode,
      isExpert: mode === "expert",
      setMode,
      toggleMode,
    }),
    [mode, setMode, toggleMode],
  );

  return <UxModeContext.Provider value={value}>{children}</UxModeContext.Provider>;
}

export function useUxMode(): UxModeContextValue {
  return useContext(UxModeContext);
}
