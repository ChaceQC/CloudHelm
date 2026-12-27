import { describe, expect, it, vi } from "vitest";
import { HubError } from "../api";
import { resolveErrorNotice } from "../lib/errorNotice";

describe("errorNotice 统一错误解析", () => {
  it("优先使用后端 ApiErrorResponse 返回的中文 message 与 hint，不触发 fallbackLookup", () => {
    const fallback = vi.fn(() => ({
      title: "旧词典标题",
      hint: "旧词典提示",
    }));

    const notice = resolveErrorNotice(
      {
        code: "deployment_plan_stale",
        message: "当前部署计划已过时，无法继续批准",
        hint: "请重新生成计划并核对最新配置修订号。",
        blocking_object_ids: ["plan_01", "env_prod", "plan_01"],
        status: 409,
      },
      fallback,
    );

    expect(notice).toEqual({
      code: "deployment_plan_stale",
      title: "当前部署计划已过时，无法继续批准",
      hint: "请重新生成计划并核对最新配置修订号。",
      blockingObjects: ["plan_01", "env_prod"],
      status: 409,
    });
    expect(fallback).not.toHaveBeenCalled();
  });

  it("支持携带后端 message 与 hint 的增强版 HubError", () => {
    const err = new HubError("release_not_valid", 409, ["rel_99"]) as HubError & {
      hint?: string;
    };
    err.message = "发布版本的验收记录已过期，不能直接部署";
    err.hint = "请先重新触发正式验收，再创建新的部署计划。";

    const notice = resolveErrorNotice(err);
    expect(notice).toEqual({
      code: "release_not_valid",
      title: "发布版本的验收记录已过期，不能直接部署",
      hint: "请先重新触发正式验收，再创建新的部署计划。",
      blockingObjects: ["rel_99"],
      status: 409,
    });
  });

  it("普通 HubError 仅含英文错误码时自动回退到 fallbackLookup", () => {
    const err = new HubError("rollback_database_migration_incompatible", 409, ["env_1"]);
    const fallback = vi.fn((code: string) =>
      code === "rollback_database_migration_incompatible"
        ? {
            title: "目标版本与当前数据库迁移版本不兼容，已阻止回滚",
            hint: "如需回退数据，请前往数据备份页执行恢复。",
          }
        : undefined,
    );

    const notice = resolveErrorNotice(err, fallback);
    expect(fallback).toHaveBeenCalledWith("rollback_database_migration_incompatible");
    expect(notice).toEqual({
      code: "rollback_database_migration_incompatible",
      title: "目标版本与当前数据库迁移版本不兼容，已阻止回滚",
      hint: "如需回退数据，请前往数据备份页执行恢复。",
      blockingObjects: ["env_1"],
      status: 409,
    });
  });

  it("纯本地离线错误（如 hub_unavailable）在无 fallbackLookup 时返回清晰中文提示", () => {
    const notice = resolveErrorNotice(new HubError("hub_unavailable"));
    expect(notice.code).toBe("hub_unavailable");
    expect(notice.title).toBe("无法连接到 Hub 服务");
    expect(notice.hint).toContain("Hub 服务");
    expect(notice.blockingObjects).toEqual([]);
    expect(notice.status).toBe(0);
  });

  it("未知英文错误码即使 fallbackLookup 原样回显，也不会把裸错误码直接甩给用户", () => {
    // 模拟旧 explainCode 在未命中时直接返回 { title: rawCode } 的行为
    const echoFallback = (code: string) => ({ title: code });
    const notice = resolveErrorNotice(
      { code: "some_brand_new_backend_code", status: 502 },
      echoFallback,
    );

    expect(notice.code).toBe("some_brand_new_backend_code");
    expect(notice.title).not.toBe("some_brand_new_backend_code");
    expect(notice.title).toMatch(/[\u4e00-\u9fff]/);
    expect(notice.hint).toContain("some_brand_new_backend_code");
    expect(notice.status).toBe(502);
  });

  it("未知英文错误码在无状态码时也提供中文标题与排查提示", () => {
    const notice = resolveErrorNotice("unmapped_native_bridge_error");
    expect(notice.code).toBe("unmapped_native_bridge_error");
    expect(notice.title).toBe("操作未能完成");
    expect(notice.hint).toContain("unmapped_native_bridge_error");
  });

  it("正确解析嵌套在 body 或 rejection 中的错误响应与 SyntaxError", () => {
    const nestedNotice = resolveErrorNotice({
      status: 403,
      rejection: {
        code: "role_action_denied",
        message: "当前角色无权批准生产环境部署",
        status: 403,
      },
    });
    expect(nestedNotice).toEqual({
      code: "role_action_denied",
      title: "当前角色无权批准生产环境部署",
      blockingObjects: [],
      status: 403,
    });

    const syntaxNotice = resolveErrorNotice(new SyntaxError("Unexpected token } in JSON"));
    expect(syntaxNotice.code).toBe("invalid_json");
    expect(syntaxNotice.title).toContain("JSON");
    expect(syntaxNotice.hint).toContain("Unexpected token");
  });

  it("安全兜底处理 null / undefined / 空对象", () => {
    for (const bad of [null, undefined, {}, ""]) {
      const notice = resolveErrorNotice(bad);
      expect(notice.code).toBe("unknown_error");
      expect(notice.title).toBe("操作未能完成");
      expect(notice.hint).toBeTruthy();
      expect(notice.blockingObjects).toEqual([]);
      expect(notice.status).toBe(0);
    }
  });
});
