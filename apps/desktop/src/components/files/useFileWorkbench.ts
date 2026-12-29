import { useCallback, useEffect, useRef, useState } from "react";
import { codeOf, sessionChanged, type PickAndUploadOptions } from "../../api";
import type {
  FileContentView,
  FileTreeEntry,
  FileTreeView,
  FileUploadResult,
} from "../../types";
import type { Hub } from "../../useHub";
import {
  ancestorDirsOf,
  parentDirOf,
  type FileWorkbenchMode,
} from "./fileWorkbenchHelpers";
import { useFileTransfers } from "./useFileTransfers";

export interface UseFileWorkbenchConfig {
  hub: Hub;
  mode: FileWorkbenchMode;
  scopeKey: string;
  enabled: boolean;
  archiveBaseName: string;
  buildTreeRoute: (path?: string) => string;
  buildFileRoute: (path: string) => string;
  buildRawRoute: (path: string, download?: boolean) => string;
  buildArchiveRoute: (path?: string) => string;
  buildWriteRoute: () => string;
  buildUploadRoute: () => string;
  getWritePayloadExtra: () => Record<string, unknown>;
  getUploadOptionsExtra: () => Partial<PickAndUploadOptions>;
  onAfterWriteSuccess?: (result: Record<string, unknown> | undefined) => void;
  onAfterUploadSuccess?: (result: FileUploadResult | undefined) => void;
  onWriteError?: (code: string) => void;
}

export function useFileWorkbench(config: UseFileWorkbenchConfig) {
  const { hub, scopeKey, enabled } = config;
  const cfgRef = useRef(config);
  cfgRef.current = config;

  const [rootEntries, setRootEntries] = useState<FileTreeEntry[]>([]);
  const [rootMeta, setRootMeta] = useState<{ ref: string; commit: string | null; truncated: boolean }>({
    ref: "",
    commit: null,
    truncated: false,
  });
  const [childrenCache, setChildrenCache] = useState<Record<string, FileTreeEntry[]>>({});
  const [expandedDirs, setExpandedDirs] = useState<Set<string>>(() => new Set());
  const [loadingDirs, setLoadingDirs] = useState<Set<string>>(() => new Set());
  const [dirErrors, setDirErrors] = useState<Record<string, string>>({});
  const [rootLoading, setRootLoading] = useState(false);
  const [rootError, setRootError] = useState("");

  const [selectedPath, setSelectedPath] = useState("");
  const [activeDir, setActiveDir] = useState("");
  const [fileView, setFileView] = useState<FileContentView | null>(null);
  const [fileLoading, setFileLoading] = useState(false);
  const [fileError, setFileError] = useState("");
  const [mutating, setMutating] = useState(false);
  const [mutationError, setMutationError] = useState("");

  const scopeSeqRef = useRef(0);
  const fileReqSeqRef = useRef(0);
  const expandedDirsRef = useRef(expandedDirs);
  expandedDirsRef.current = expandedDirs;
  const selectedPathRef = useRef(selectedPath);
  selectedPathRef.current = selectedPath;
  const childrenCacheRef = useRef(childrenCache);
  childrenCacheRef.current = childrenCache;

  const loadDirectory = useCallback(async (dirPath: string, expectedSeq: number) => {
    const isCurrent = () => scopeSeqRef.current === expectedSeq;
    const route = cfgRef.current.buildTreeRoute(dirPath);
    if (!dirPath) {
      setRootLoading(true);
      setRootError("");
    } else {
      setLoadingDirs(prev => new Set(prev).add(dirPath));
      setDirErrors(prev => {
        if (!prev[dirPath]) return prev;
        const next = { ...prev };
        delete next[dirPath];
        return next;
      });
    }
    try {
      const tree = await cfgRef.current.hub.query<FileTreeView>(route, isCurrent);
      if (!isCurrent()) return;
      if (!dirPath) {
        setRootEntries(tree.entries ?? []);
        setRootMeta({
          ref: tree.ref ?? "",
          commit: tree.commit ?? null,
          truncated: Boolean(tree.truncated),
        });
      } else {
        setChildrenCache(prev => ({ ...prev, [dirPath]: tree.entries ?? [] }));
      }
    } catch (reason) {
      if (!isCurrent() || sessionChanged(reason)) return;
      const code = codeOf(reason);
      if (!dirPath) setRootError(code);
      else setDirErrors(prev => ({ ...prev, [dirPath]: code }));
    } finally {
      if (isCurrent()) {
        if (!dirPath) {
          setRootLoading(false);
        } else {
          setLoadingDirs(prev => {
            const next = new Set(prev);
            next.delete(dirPath);
            return next;
          });
        }
      }
    }
  }, []);

  const loadFileContent = useCallback(async (path: string, expectedSeq = scopeSeqRef.current) => {
    if (!path) {
      setFileView(null);
      setFileError("");
      setFileLoading(false);
      return;
    }
    const reqSeq = ++fileReqSeqRef.current;
    const isCurrent = () => scopeSeqRef.current === expectedSeq && fileReqSeqRef.current === reqSeq;
    setFileLoading(true);
    setFileError("");
    try {
      const view = await cfgRef.current.hub.query<FileContentView>(
        cfgRef.current.buildFileRoute(path),
        isCurrent,
      );
      if (!isCurrent()) return;
      setFileView(view);
    } catch (reason) {
      if (!isCurrent() || sessionChanged(reason)) return;
      setFileView(null);
      setFileError(codeOf(reason));
    } finally {
      if (isCurrent()) setFileLoading(false);
    }
  }, []);

  useEffect(() => {
    const seq = ++scopeSeqRef.current;
    fileReqSeqRef.current += 1;
    setRootEntries([]);
    setChildrenCache({});
    setExpandedDirs(new Set());
    setLoadingDirs(new Set());
    setDirErrors({});
    setRootError("");
    setSelectedPath("");
    setActiveDir("");
    setFileView(null);
    setFileError("");
    setMutationError("");
    if (enabled && hub.generation) {
      void loadDirectory("", seq);
    } else {
      setRootLoading(false);
    }
  }, [scopeKey, enabled, hub.generation, loadDirectory]);

  const refreshTree = useCallback(async (options?: { keepExpanded?: boolean; reloadSelected?: boolean; selectPath?: string }) => {
    if (!enabled || !hub.generation) return;
    const seq = scopeSeqRef.current;
    const toReopen = options?.keepExpanded ? [...expandedDirsRef.current] : [];
    setChildrenCache({});
    setDirErrors({});
    if (!options?.keepExpanded) setExpandedDirs(new Set());
    await loadDirectory("", seq);
    if (scopeSeqRef.current !== seq) return;
    for (const dir of toReopen) void loadDirectory(dir, seq);

    const nextPath = options?.selectPath !== undefined ? options.selectPath : selectedPathRef.current;
    if (options?.selectPath !== undefined) {
      setSelectedPath(options.selectPath);
      setActiveDir(parentDirOf(options.selectPath));
    }
    if (nextPath && (options?.reloadSelected !== false || options?.selectPath !== undefined)) {
      void loadFileContent(nextPath, seq);
    } else if (!nextPath) {
      setFileView(null);
      setFileError("");
    }
  }, [enabled, hub.generation, loadDirectory, loadFileContent]);

  const transfers = useFileTransfers({
    generation: hub.generation,
    scopeKey,
    archiveBaseName: config.archiveBaseName,
    buildRawRoute: config.buildRawRoute,
    buildArchiveRoute: config.buildArchiveRoute,
    buildUploadRoute: config.buildUploadRoute,
    getUploadOptionsExtra: config.getUploadOptionsExtra,
    onAfterUploadSuccess: async result => {
      cfgRef.current.onAfterUploadSuccess?.(result);
      await refreshTree({ keepExpanded: true, reloadSelected: true });
    },
    onWriteError: config.onWriteError,
  });

  const toggleDir = useCallback((dirPath: string) => {
    const seq = scopeSeqRef.current;
    setExpandedDirs(prev => {
      const next = new Set(prev);
      if (next.has(dirPath)) {
        next.delete(dirPath);
      } else {
        next.add(dirPath);
        if (!childrenCacheRef.current[dirPath]) void loadDirectory(dirPath, seq);
      }
      return next;
    });
  }, [loadDirectory]);

  const openPath = useCallback(async (path: string) => {
    if (!path) return;
    const seq = scopeSeqRef.current;
    const ancestors = ancestorDirsOf(path);
    if (ancestors.length > 0) {
      setExpandedDirs(prev => {
        const next = new Set(prev);
        for (const dir of ancestors) next.add(dir);
        return next;
      });
      for (const dir of ancestors) {
        if (!childrenCacheRef.current[dir]) void loadDirectory(dir, seq);
      }
    }
    setSelectedPath(path);
    setActiveDir(parentDirOf(path));
    await loadFileContent(path, seq);
  }, [loadDirectory, loadFileContent]);

  const selectFile = useCallback((entry: FileTreeEntry) => {
    setSelectedPath(entry.path);
    setActiveDir(parentDirOf(entry.path));
    void loadFileContent(entry.path);
  }, [loadFileContent]);

  const submitWriteMutation = useCallback(async (
    body: Record<string, unknown>,
    afterOptions?: { selectPath?: string; clearSelectionIfMatches?: string },
  ): Promise<boolean> => {
    setMutating(true);
    setMutationError("");
    try {
      const route = cfgRef.current.buildWriteRoute();
      const payload = { ...cfgRef.current.getWritePayloadExtra(), ...body };
      const outcome = await cfgRef.current.hub.command(route, payload, "POST", {
        suppressErrorToast: true,
      });
      if (!outcome.ok) {
        const code = outcome.error || "file_operation_failed";
        setMutationError(code);
        cfgRef.current.onWriteError?.(code);
        return false;
      }
      cfgRef.current.onAfterWriteSuccess?.(outcome.receipt?.result);
      const cleared = afterOptions?.clearSelectionIfMatches;
      const shouldClear = Boolean(
        cleared
        && (selectedPathRef.current === cleared || selectedPathRef.current.startsWith(`${cleared}/`)),
      );
      await refreshTree({
        keepExpanded: true,
        reloadSelected: !shouldClear,
        selectPath: afterOptions?.selectPath !== undefined
          ? afterOptions.selectPath
          : shouldClear
            ? ""
            : undefined,
      });
      return true;
    } catch (reason) {
      const code = codeOf(reason);
      setMutationError(code);
      cfgRef.current.onWriteError?.(code);
      return false;
    } finally {
      setMutating(false);
    }
  }, [refreshTree]);

  const expandAncestors = (path: string) => {
    const ancestors = ancestorDirsOf(path);
    if (ancestors.length > 0) {
      setExpandedDirs(prev => {
        const next = new Set(prev);
        for (const d of ancestors) next.add(d);
        return next;
      });
    }
  };

  return {
    rootEntries,
    rootMeta,
    childrenCache,
    expandedDirs,
    loadingDirs,
    dirErrors,
    rootLoading,
    rootError,
    selectedPath,
    activeDir,
    fileView,
    fileLoading,
    fileError,
    mutating,
    mutationError,
    clearMutationError: useCallback(() => setMutationError(""), []),
    ...transfers,
    refreshTree,
    toggleDir,
    openPath,
    selectFile,
    selectDir: useCallback((dirPath: string) => setActiveDir(dirPath), []),
    reloadFile: useCallback(() => {
      if (selectedPathRef.current) void loadFileContent(selectedPathRef.current);
    }, [loadFileContent]),
    saveFile: useCallback(async (contentUtf8: string, commitMessage?: string) => {
      const targetPath = selectedPathRef.current;
      if (!targetPath) return false;
      return submitWriteMutation({
        action: "write",
        path: targetPath,
        content_utf8: contentUtf8,
        ...(commitMessage ? { commit_message: commitMessage } : {}),
      });
    }, [submitWriteMutation]),
    createFile: useCallback(async (path: string, initialContent: string, commitMessage?: string) => {
      expandAncestors(path);
      return submitWriteMutation(
        { action: "write", path, content_utf8: initialContent, ...(commitMessage ? { commit_message: commitMessage } : {}) },
        { selectPath: path },
      );
    }, [submitWriteMutation]),
    createFolder: useCallback(async (path: string, commitMessage?: string) => {
      expandAncestors(path);
      return submitWriteMutation({
        action: "mkdir",
        path,
        ...(commitMessage ? { commit_message: commitMessage } : {}),
      });
    }, [submitWriteMutation]),
    renameEntry: useCallback(async (oldPath: string, newPath: string, commitMessage?: string) => {
      const wasSelected = selectedPathRef.current === oldPath;
      const wasUnderDir = selectedPathRef.current.startsWith(`${oldPath}/`);
      const nextSelected = wasSelected
        ? newPath
        : wasUnderDir
          ? newPath + selectedPathRef.current.slice(oldPath.length)
          : undefined;
      return submitWriteMutation(
        { action: "rename", path: oldPath, new_path: newPath, ...(commitMessage ? { commit_message: commitMessage } : {}) },
        { selectPath: nextSelected },
      );
    }, [submitWriteMutation]),
    deleteEntry: useCallback(async (path: string, commitMessage?: string) => {
      return submitWriteMutation(
        { action: "delete", path, ...(commitMessage ? { commit_message: commitMessage } : {}) },
        { clearSelectionIfMatches: path },
      );
    }, [submitWriteMutation]),
  };
}
