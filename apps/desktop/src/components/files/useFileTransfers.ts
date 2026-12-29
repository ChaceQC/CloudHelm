import { useCallback, useEffect, useRef, useState } from "react";
import {
  codeOf,
  downloadFile,
  listenFileTransferProgress,
  pickAndUploadFiles,
  type FilePickMode,
  type FileTransferProgress,
  type PickAndUploadOptions,
} from "../../api";
import type { FileTreeEntry, FileUploadResult } from "../../types";
import {
  leafNameOf,
  summarizeUploadResult,
  type UploadSummaryNotice,
} from "./fileWorkbenchHelpers";

export interface UseFileTransfersOptions {
  generation: string | null;
  scopeKey: string;
  archiveBaseName: string;
  buildRawRoute: (path: string, download?: boolean) => string;
  buildArchiveRoute: (path?: string) => string;
  buildUploadRoute: () => string;
  getUploadOptionsExtra: () => Partial<PickAndUploadOptions>;
  onAfterUploadSuccess?: (result: FileUploadResult | undefined) => Promise<void> | void;
  onWriteError?: (code: string) => void;
}

export function useFileTransfers(options: UseFileTransfersOptions) {
  const optsRef = useRef(options);
  optsRef.current = options;

  const [transferProgress, setTransferProgress] = useState<FileTransferProgress | null>(null);
  const [transferBusy, setTransferBusy] = useState(false);
  const [transferError, setTransferError] = useState("");
  const [uploadNotice, setUploadNotice] = useState<UploadSummaryNotice | null>(null);
  const [downloadNotice, setDownloadNotice] = useState("");
  const activeTransferIdRef = useRef<string | null>(null);

  useEffect(() => {
    setTransferError("");
    setUploadNotice(null);
    setDownloadNotice("");
  }, [options.scopeKey]);

  useEffect(() => {
    let active = true;
    let unlisten: (() => void) | undefined;
    void listenFileTransferProgress(ev => {
      if (!active) return;
      if (activeTransferIdRef.current && ev.transfer_id !== activeTransferIdRef.current) return;
      setTransferProgress(ev);
      if (ev.phase === "completed" || ev.phase === "failed") {
        activeTransferIdRef.current = null;
      }
    }).then(stop => {
      if (!active) stop();
      else unlisten = stop;
    }).catch(() => {});
    return () => {
      active = false;
      unlisten?.();
    };
  }, []);

  const triggerUpload = useCallback(async (
    pickMode: FilePickMode,
    extra?: { targetDir?: string; extractArchive?: boolean; commitMessage?: string },
  ): Promise<boolean> => {
    const transferId = `upload-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
    activeTransferIdRef.current = transferId;
    setTransferBusy(true);
    setTransferError("");
    setUploadNotice(null);
    setDownloadNotice("");
    try {
      const reply = await pickAndUploadFiles<FileUploadResult>({
        generation: optsRef.current.generation ?? undefined,
        route: optsRef.current.buildUploadRoute(),
        pickMode,
        targetDir: extra?.targetDir || undefined,
        extractArchive: extra?.extractArchive,
        commitMessage: extra?.commitMessage,
        transferId,
        ...optsRef.current.getUploadOptionsExtra(),
      });
      if (reply.cancelled) {
        activeTransferIdRef.current = null;
        setTransferProgress(null);
        return false;
      }
      setUploadNotice(summarizeUploadResult(reply.body));
      await optsRef.current.onAfterUploadSuccess?.(reply.body);
      return true;
    } catch (reason) {
      const code = codeOf(reason);
      setTransferError(code);
      optsRef.current.onWriteError?.(code);
      return false;
    } finally {
      activeTransferIdRef.current = null;
      setTransferBusy(false);
    }
  }, []);

  const triggerDownload = useCallback(async (route: string, suggestedFilename: string) => {
    const transferId = `download-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
    activeTransferIdRef.current = transferId;
    setTransferBusy(true);
    setTransferError("");
    setUploadNotice(null);
    setDownloadNotice("");
    try {
      const res = await downloadFile({
        generation: optsRef.current.generation ?? undefined,
        route,
        suggestedFilename,
        transferId,
      });
      if (res.cancelled) {
        activeTransferIdRef.current = null;
        setTransferProgress(null);
        return;
      }
      setDownloadNotice(
        res.saved_path ? `已保存到：${res.saved_path}` : `已下载 ${suggestedFilename}`,
      );
    } catch (reason) {
      setTransferError(codeOf(reason));
    } finally {
      activeTransferIdRef.current = null;
      setTransferBusy(false);
    }
  }, []);

  const downloadFilePath = useCallback((path: string) => {
    const route = optsRef.current.buildRawRoute(path, true);
    void triggerDownload(route, leafNameOf(path) || "download");
  }, [triggerDownload]);

  const downloadEntry = useCallback((entry: FileTreeEntry) => {
    if (entry.kind === "directory") {
      const route = optsRef.current.buildArchiveRoute(entry.path);
      void triggerDownload(route, `${leafNameOf(entry.path) || "archive"}.zip`);
    } else {
      downloadFilePath(entry.path);
    }
  }, [triggerDownload, downloadFilePath]);

  const downloadArchive = useCallback((dirPath = "") => {
    const route = optsRef.current.buildArchiveRoute(dirPath);
    const label = dirPath ? leafNameOf(dirPath) : optsRef.current.archiveBaseName;
    void triggerDownload(route, `${label || "archive"}.zip`);
  }, [triggerDownload]);

  return {
    transferProgress,
    transferBusy,
    transferError,
    clearTransferError: useCallback(() => setTransferError(""), []),
    uploadNotice,
    downloadNotice,
    clearTransferNotice: useCallback(() => {
      setUploadNotice(null);
      setDownloadNotice("");
    }, []),
    triggerUpload,
    downloadEntry,
    downloadFilePath,
    downloadArchive,
  };
}
