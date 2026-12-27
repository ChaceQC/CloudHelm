import { describe, expect, it } from "vitest";
import {
  applyEffectsToDomainRevs,
  applyReceiptDomainEffects,
  bumpAllDomainRevs,
  collectEventEffects,
  createEmptyEffects,
  diffChangedBindings,
  INITIAL_DOMAIN_REVS,
  isDeleteEvent,
} from "../lib/syncDomains";
import type { ProjectEnvironmentRef, SyncEvent } from "../types";

function makeEvent(partial: Partial<SyncEvent>): SyncEvent {
  return {
    cursor: 1,
    event_id: "ev-1",
    project_id: "proj-1",
    aggregate_kind: "task",
    aggregate_id: "task-1",
    aggregate_version: 1,
    event_type: "task.updated",
    schema_version: "sync-r1",
    ...partial,
  };
}

function makeEnv(partial: Partial<ProjectEnvironmentRef>): ProjectEnvironmentRef {
  return {
    binding_id: "binding-prod",
    environment_id: "env-prod",
    target_id: "target-1",
    revision: 1,
    digest: "sha256:0000",
    live_release_id: null,
    active_operation_id: null,
    active_delivery_id: null,
    confirmed_delivery_id: null,
    version_status: "uninitialized",
    observation_status: "missing",
    ...partial,
  };
}

describe("syncDomains 后端影响域精准刷新", () => {
  it("collectEventEffects 直接消费事件中的 affected_domains 与 affected_binding_ids 并映射 merge_queue", () => {
    const effects = createEmptyEffects();
    collectEventEffects(
      effects,
      [
        makeEvent({
          aggregate_kind: "integration",
          aggregate_id: "mq-1",
          affected_domains: ["merge_queue", "deliveries", "inbox"],
          affected_binding_ids: [],
        }),
        makeEvent({
          cursor: 2,
          event_id: "ev-2",
          aggregate_kind: "deployment",
          aggregate_id: "dep-1",
          affected_domains: ["deployments", "environments", "overview"],
          affected_binding_ids: ["binding-prod"],
        }),
      ],
      [],
    );

    const next = applyEffectsToDomainRevs(INITIAL_DOMAIN_REVS, effects);
    expect(next.mergeQueue).toBe(1);
    expect(next.deliveries).toBe(1);
    expect(next.inbox).toBe(1);
    expect(next.deployments).toBe(1);
    expect(next.environments).toBe(1);
    expect(next.overview).toBe(1);
    expect(next.environmentById["binding-prod"]).toBe(1);
    // 未声明的域必须保持为 0
    expect(next.tasks).toBe(0);
    expect(next.releases).toBe(0);
    expect(next.incidents).toBe(0);
    expect(next.actions).toBe(0);
    expect(next.project).toBe(0);
  });

  it("collectEventEffects 在事件未携带 affected_domains 时不会按 aggregate_kind 盲猜", () => {
    const effects = createEmptyEffects();
    collectEventEffects(
      effects,
      [makeEvent({ aggregate_kind: "task", aggregate_id: "t-1" })],
      [],
    );
    const next = applyEffectsToDomainRevs(INITIAL_DOMAIN_REVS, effects);
    expect(next).toBe(INITIAL_DOMAIN_REVS);
  });

  it("collectEventEffects 在 environments 域缺省 binding_ids 时可通过 active_operation_id 关联具体环境", () => {
    const effects = createEmptyEffects();
    collectEventEffects(
      effects,
      [
        makeEvent({
          aggregate_kind: "deployment",
          aggregate_id: "op-deploy-42",
          affected_domains: ["environments"],
          affected_binding_ids: [],
        }),
      ],
      [makeEnv({ binding_id: "binding-stage", active_operation_id: "op-deploy-42" })],
    );
    const next = applyEffectsToDomainRevs(INITIAL_DOMAIN_REVS, effects);
    expect(next.environments).toBe(1);
    expect(next.environmentById["binding-stage"]).toBe(1);
  });

  it("applyReceiptDomainEffects 精准依据命令响应头刷新受影响域，无域时返回原对象不乱全刷", () => {
    const unchanged = applyReceiptDomainEffects(INITIAL_DOMAIN_REVS, [], []);
    expect(unchanged).toBe(INITIAL_DOMAIN_REVS);

    const updated = applyReceiptDomainEffects(
      INITIAL_DOMAIN_REVS,
      ["tasks", "merge_queue", "actions", "unknown_future_domain"],
      ["binding-a", " binding-b "],
    );
    expect(updated.tasks).toBe(1);
    expect(updated.mergeQueue).toBe(1);
    expect(updated.actions).toBe(1);
    // 传入 binding_ids 自动附带递增 environments
    expect(updated.environments).toBe(1);
    expect(updated.environmentById["binding-a"]).toBe(1);
    expect(updated.environmentById["binding-b"]).toBe(1);
    expect(updated.overview).toBe(0);
    expect(updated.incidents).toBe(0);
  });

  it("bumpAllDomainRevs、diffChangedBindings 与 isDeleteEvent 行为正确", () => {
    const bumped = bumpAllDomainRevs(INITIAL_DOMAIN_REVS, ["binding-prod"]);
    expect(bumped.overview).toBe(1);
    expect(bumped.tasks).toBe(1);
    expect(bumped.mergeQueue).toBe(1);
    expect(bumped.environmentById["binding-prod"]).toBe(2);

    const prev = [makeEnv({ binding_id: "b1", revision: 1 }), makeEnv({ binding_id: "b2", revision: 1 })];
    const next = [makeEnv({ binding_id: "b1", revision: 2 }), makeEnv({ binding_id: "b2", revision: 1 })];
    expect(diffChangedBindings(prev, next)).toEqual(["b1"]);

    expect(isDeleteEvent(makeEvent({ event_type: "task.deleted" }))).toBe(true);
    expect(isDeleteEvent(makeEvent({ event_type: "task.updated" }))).toBe(false);
  });
});
