import { beforeEach, describe, expect, it, vi } from "vitest";
import {
  purgeProjectConvCache,
  purgeSessionConvCache,
  purgeTaskConvCache,
  putConvCacheToolIo,
  putConvCacheTurns,
  readConvCacheBefore,
  readConvCacheTail,
  readConvCacheToolIo,
} from "../hub/convCache";
import type { AgentToolIoView } from "../types";

const invokeMock = vi.fn<(...args: unknown[]) => Promise<unknown>>();
const isTauriMock = vi.fn<() => boolean>(() => false);

vi.mock("@tauri-apps/api/core", () => ({
  invoke: (...args: unknown[]) => invokeMock(...args),
  isTauri: () => isTauriMock(),
}));

describe("convCache 本地加密缓存封装", () => {
  beforeEach(() => {
    invokeMock.mockReset();
    isTauriMock.mockReset();
    isTauriMock.mockReturnValue(false);
  });

  it("非 Tauri 环境下优雅降级为空结果与 no-op，不发起原生 IPC", async () => {
    expect(await readConvCacheTail("p1", "t1", "s1", 50)).toEqual({
      items: [],
      earliest_turn_seq: null,
      latest_turn_seq: null,
      has_older_cached: false,
      reached_start: false,
      last_stream_cursor: 0,
    });
    expect(await readConvCacheBefore("p1", "t1", "s1", 50, 50)).toEqual({
      hit_complete: false,
      items: [],
      earliest_turn_seq: null,
      has_older_cached: false,
      reached_start: false,
    });
    expect(await readConvCacheToolIo("p1", "t1", "s1", "tc-1")).toBeNull();
    await putConvCacheTurns({
      projectId: "p1",
      taskId: "t1",
      sessionId: "s1",
      items: [],
      rangeStart: null,
      rangeEnd: null,
      reachedStart: false,
      streamCursor: 0,
    });
    await purgeProjectConvCache("p1");
    await purgeTaskConvCache("t1");
    await purgeSessionConvCache("s1");
    expect(invokeMock).not.toHaveBeenCalled();
  });

  it("Tauri 环境下以 camelCase 参数调用 8 个 IPC 命令，异常时静默降级不阻塞", async () => {
    isTauriMock.mockReturnValue(true);
    const toolIo: AgentToolIoView = {
      session_id: "s1",
      run_id: "r1",
      tool_call_id: "tc-1",
      tool_name: "sandbox_exec",
      action: "sandbox.exec",
      display_kind: "terminal",
      arguments: { argv: ["echo", "ok"] },
      output: { exit_code: 0 },
      ok: true,
      duration_ms: 120,
      truncated: false,
      created_at: "2026-12-29T00:00:00Z",
      finished_at: "2026-12-29T00:00:01Z",
    };

    invokeMock.mockResolvedValueOnce({
      items: [{
        session_id: "s1",
        turn_seq: 5,
        run_id: "r1",
        kind: "assistant_text",
        input_id: null,
        tool_call_id: null,
        child_session_id: null,
        payload: { text: "ok" },
        created_at: "2026-12-29T00:00:00Z",
      }],
      earliest_turn_seq: 5,
      latest_turn_seq: 5,
      has_older_cached: false,
      reached_start: true,
      last_stream_cursor: 19,
    });
    const tail = await readConvCacheTail("p1", "t1", "s1", 50);
    expect(tail.items).toHaveLength(1);
    expect(tail.last_stream_cursor).toBe(19);
    expect(invokeMock).toHaveBeenLastCalledWith("hub_conv_cache_read_tail", {
      projectId: "p1",
      taskId: "t1",
      sessionId: "s1",
      limit: 50,
    });

    invokeMock.mockResolvedValueOnce(toolIo);
    expect(await readConvCacheToolIo("p1", "t1", "s1", "tc-1")).toEqual(toolIo);

    invokeMock.mockResolvedValueOnce(undefined);
    await putConvCacheToolIo("p1", "t1", "s1", "tc-1", toolIo);
    expect(invokeMock).toHaveBeenLastCalledWith("hub_conv_cache_put_tool_io", {
      projectId: "p1",
      taskId: "t1",
      sessionId: "s1",
      toolCallId: "tc-1",
      payload: toolIo,
    });

    // IPC 失败时静默降级不抛错
    invokeMock.mockRejectedValue(new Error("sqlite_locked"));
    expect((await readConvCacheTail("p1", "t1", "s1", 50)).items).toEqual([]);
    expect((await readConvCacheBefore("p1", "t1", "s1", 5, 50)).hit_complete).toBe(false);
    expect(await readConvCacheToolIo("p1", "t1", "s1", "tc-1")).toBeNull();
    await expect(purgeProjectConvCache("p1")).resolves.toBeUndefined();
    await expect(purgeTaskConvCache("t1")).resolves.toBeUndefined();
    await expect(purgeSessionConvCache("s1")).resolves.toBeUndefined();
  });
});
