/**
 * 统一错误解析与界面提示构造模块。
 *
 * 优先采信后端 `ApiErrorResponse` 或 `HubError` 上携带的中文 `message` 与 `hint`；
 * 仅当错误来自离线/网络/原生桥接层且未携带人类可读说明时，才回退到调用方传入的
 * `fallbackLookup` 或本地默认说明，确保界面永远不会把裸英文错误码直接抛给用户。
 */

export interface ResolvedErrorNotice {
  code: string;
  title: string;
  hint?: string;
  blockingObjects: string[];
  status: number;
}

export interface FallbackNoticeEntry {
  title: string;
  hint?: string;
}

export type ErrorFallbackLookup = (code: string) => FallbackNoticeEntry | undefined;

interface ExtractedErrorFields {
  code: string;
  backendMessage?: string;
  backendHint?: string;
  blockingObjects: string[];
  status: number;
  rawText?: string;
}

const LOCAL_ERROR_FALLBACKS: Record<string, FallbackNoticeEntry> = {
  hub_unavailable: {
    title: "无法连接到 Hub 服务",
    hint: "请确认 Hub 服务已启动、网络连通正常，并检查服务器地址配置。",
  },
  session_changed: {
    title: "当前会话或项目已切换",
    hint: "之前的请求已自动忽略，界面将按当前会话重新加载。",
  },
  network_error: {
    title: "网络连接异常",
    hint: "请检查网络连接或本地代理设置后重试。",
  },
  request_timeout: {
    title: "请求超时，未收到服务端响应",
    hint: "请检查网络与服务负载，稍后重试或刷新状态确认是否已生效。",
  },
  timeout: {
    title: "请求超时，未收到服务端响应",
    hint: "请稍后重试，并在重试前先刷新确认原操作结果。",
  },
  query_failed: {
    title: "读取数据失败",
    hint: "请刷新重试；若持续失败，请检查 Hub 服务状态与接口日志。",
  },
  secret_submit_failed: {
    title: "保存密钥失败",
    hint: "请确认输入格式正确且当前账号具备密钥管理权限。",
  },
  json_object_required: {
    title: "输入内容必须是合法的 JSON 对象",
    hint: "请检查花括号、引号与逗号语法后重新提交。",
  },
  api_schema_not_supported: {
    title: "服务端接口版本与当前客户端不兼容",
    hint: "请同步升级 Hub 服务端与桌面端到同一版本后再连接。",
  },
  authentication_required: {
    title: "尚未登录或登录态已过期",
    hint: "请重新登录后继续操作。",
  },
  authentication_failed: {
    title: "身份验证失败",
    hint: "请核对账号凭据或访问令牌是否有效。",
  },
  permission_denied: {
    title: "当前账号没有执行该操作的权限",
    hint: "请联系项目管理员核对角色与授权范围。",
  },
  forbidden: {
    title: "没有访问该资源的权限",
    hint: "请确认当前账号已加入该项目并具备对应权限。",
  },
  not_found: {
    title: "未找到请求的对象或记录",
    hint: "该对象可能已被删除或已切换项目，请刷新列表核对。",
  },
  conflict: {
    title: "当前状态发生冲突，操作未生效",
    hint: "数据可能已被其他操作更新，请刷新最新状态后再试。",
  },
  rate_limited: {
    title: "请求过于频繁，已触发限流",
    hint: "请稍等片刻后再重试。",
  },
  service_unavailable: {
    title: "服务暂时不可用",
    hint: "服务端可能正在启动或维护，请稍后重试。",
  },
  internal_error: {
    title: "服务端处理请求时发生内部错误",
    hint: "请稍后重试；如问题重复出现，请查看 Hub 服务日志。",
  },
  unknown_error: {
    title: "操作未能完成",
    hint: "请稍后重试，或查看操作历史与连接状态排查原因。",
  },
};

const MACHINE_CODE_RE = /^[a-zA-Z][a-zA-Z0-9_.:/-]{1,95}$/;

function isRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === "object" && !Array.isArray(value);
}

function readTrimmedString(value: unknown): string | undefined {
  if (typeof value !== "string") return undefined;
  const trimmed = value.trim();
  return trimmed ? trimmed : undefined;
}

function readStatus(value: unknown): number {
  if (typeof value === "number" && Number.isFinite(value) && value >= 0) {
    return Math.trunc(value);
  }
  return 0;
}

function readBlockingObjects(...candidates: unknown[]): string[] {
  const seen = new Set<string>();
  const out: string[] = [];
  for (const candidate of candidates) {
    if (!Array.isArray(candidate)) continue;
    for (const item of candidate) {
      const text = readTrimmedString(item);
      if (text && !seen.has(text)) {
        seen.add(text);
        out.push(text);
      }
    }
  }
  return out;
}

/**
 * 判断一段文本是否像原始英文机器错误码（如 `permission_denied`、`ERR_NETWORK`、`http-502`）。
 * 含中文或包含空格的自然语句会返回 false。
 */
function isRawMachineCode(text: string): boolean {
  const trimmed = text.trim();
  if (!trimmed) return true;
  if (/[\u4e00-\u9fff]/.test(trimmed)) return false;
  if (/\s/.test(trimmed)) return false;
  return MACHINE_CODE_RE.test(trimmed);
}

function isReadableMessage(text: string | undefined, code: string): text is string {
  if (!text) return false;
  const trimmed = text.trim();
  if (!trimmed) return false;
  if (code && trimmed.toLowerCase() === code.toLowerCase()) return false;
  if (isRawMachineCode(trimmed)) return false;
  return true;
}

function extractPayload(error: unknown): ExtractedErrorFields {
  if (error === null || error === undefined) {
    return { code: "unknown_error", blockingObjects: [], status: 0 };
  }

  if (typeof error === "string") {
    const trimmed = error.trim();
    if (!trimmed) {
      return { code: "unknown_error", blockingObjects: [], status: 0 };
    }
    if (isRawMachineCode(trimmed)) {
      return { code: trimmed, blockingObjects: [], status: 0 };
    }
    const baseCode = trimmed.split(" · ")[0].trim();
    if (baseCode && baseCode !== trimmed && isRawMachineCode(baseCode)) {
      return { code: baseCode, blockingObjects: [], status: 0, rawText: trimmed };
    }
    return {
      code: "client_error",
      backendMessage: trimmed,
      blockingObjects: [],
      status: 0,
      rawText: trimmed,
    };
  }

  if (error instanceof Error) {
    const record = error as unknown as Record<string, unknown>;
    const nestedBody = isRecord(record.body)
      ? record.body
      : isRecord(record.detail)
        ? record.detail
        : undefined;

    const explicitCode =
      readTrimmedString(record.code) ?? readTrimmedString(nestedBody?.code);
    const rawErrorMessage = readTrimmedString(error.message);
    const explicitMessage =
      readTrimmedString(record.serverMessage) ??
      readTrimmedString(nestedBody?.message) ??
      rawErrorMessage;
    const explicitHint =
      readTrimmedString(record.hint) ?? readTrimmedString(nestedBody?.hint);
    const status =
      readStatus(record.status) ||
      readStatus(record.status_code) ||
      readStatus(nestedBody?.status) ||
      readStatus(nestedBody?.status_code);
    const blockingObjects = readBlockingObjects(
      record.blockingObjects,
      record.blocking_object_ids,
      nestedBody?.blockingObjects,
      nestedBody?.blocking_object_ids,
    );

    if (error.name === "SyntaxError" || rawErrorMessage?.startsWith("SyntaxError")) {
      return {
        code: explicitCode ?? "invalid_json",
        blockingObjects,
        status,
        rawText: rawErrorMessage,
      };
    }

    const code =
      explicitCode ??
      (rawErrorMessage && isRawMachineCode(rawErrorMessage)
        ? rawErrorMessage
        : "client_error");

    return {
      code,
      backendMessage: isReadableMessage(explicitMessage, code)
        ? explicitMessage
        : undefined,
      backendHint: explicitHint,
      blockingObjects,
      status,
      rawText: rawErrorMessage,
    };
  }

  if (isRecord(error)) {
    const nested =
      (isRecord(error.rejection) ? error.rejection : undefined) ??
      (isRecord(error.body) ? error.body : undefined) ??
      (isRecord(error.detail) ? error.detail : undefined);

    const code =
      readTrimmedString(error.code) ??
      readTrimmedString(nested?.code) ??
      "unknown_error";
    const candidateMessage =
      readTrimmedString(error.message) ?? readTrimmedString(nested?.message);
    const candidateHint =
      readTrimmedString(error.hint) ?? readTrimmedString(nested?.hint);
    const status =
      readStatus(error.status) ||
      readStatus(error.status_code) ||
      readStatus(nested?.status) ||
      readStatus(nested?.status_code);
    const blockingObjects = readBlockingObjects(
      error.blockingObjects,
      error.blocking_object_ids,
      nested?.blockingObjects,
      nested?.blocking_object_ids,
    );

    return {
      code,
      backendMessage: isReadableMessage(candidateMessage, code)
        ? candidateMessage
        : undefined,
      backendHint: candidateHint,
      blockingObjects,
      status,
      rawText: candidateMessage,
    };
  }

  return { code: "unknown_error", blockingObjects: [], status: 0 };
}

function fallbackByStatus(status: number, code: string): FallbackNoticeEntry | undefined {
  if (status === 401) return LOCAL_ERROR_FALLBACKS.authentication_required;
  if (status === 403) return LOCAL_ERROR_FALLBACKS.permission_denied;
  if (status === 404) return LOCAL_ERROR_FALLBACKS.not_found;
  if (status === 409) return LOCAL_ERROR_FALLBACKS.conflict;
  if (status === 422 || status === 400) {
    return {
      title: "请求参数校验未通过",
      hint: `请核对已填写的字段内容后重试（错误标识：${code}）。`,
    };
  }
  if (status === 429) return LOCAL_ERROR_FALLBACKS.rate_limited;
  if (status >= 500) {
    return {
      title: "服务端暂时无法完成该请求",
      hint: `请稍后重试；如问题持续，请结合错误标识 ${code} 查看 Hub 服务日志。`,
    };
  }
  return undefined;
}

function lookupFallback(
  code: string,
  fallbackLookup?: ErrorFallbackLookup,
): FallbackNoticeEntry | undefined {
  if (!fallbackLookup) return undefined;
  const direct = fallbackLookup(code);
  if (direct && isReadableMessage(direct.title, code)) {
    return {
      title: direct.title.trim(),
      hint: readTrimmedString(direct.hint),
    };
  }
  const baseCode = code.split(" · ")[0].trim();
  if (baseCode && baseCode !== code) {
    const baseHit = fallbackLookup(baseCode);
    if (baseHit && isReadableMessage(baseHit.title, baseCode)) {
      return {
        title: baseHit.title.trim(),
        hint: readTrimmedString(baseHit.hint),
      };
    }
  }
  return undefined;
}

/**
 * 将任意前端/原生/后端错误规范化为适合界面展示的中文错误提示。
 */
export function resolveErrorNotice(
  error: unknown,
  fallbackLookup?: ErrorFallbackLookup,
): ResolvedErrorNotice {
  const extracted = extractPayload(error);
  const { code, blockingObjects, status } = extracted;

  // 1. 优先采用后端（或显式中文错误对象）直接提供的可读 message 与 hint
  if (extracted.backendMessage) {
    return {
      code,
      title: extracted.backendMessage,
      ...(extracted.backendHint ? { hint: extracted.backendHint } : {}),
      blockingObjects,
      status,
    };
  }

  // 2. JSON 语法错误专项提示
  if (code === "invalid_json") {
    return {
      code,
      title: "JSON 格式有误，无法解析",
      hint: extracted.rawText ?? "请检查 JSON 语法后重新提交。",
      blockingObjects,
      status,
    };
  }

  // 3. 回退到调用方提供的局部错误码词典（仅在后端未返回可读 message 时生效）
  const customFallback = lookupFallback(code, fallbackLookup);
  if (customFallback) {
    const resolvedHint = extracted.backendHint ?? customFallback.hint;
    return {
      code,
      title: customFallback.title,
      ...(resolvedHint ? { hint: resolvedHint } : {}),
      blockingObjects,
      status,
    };
  }

  // 4. 回退到常见本地/离线/通用 HTTP 错误说明
  const baseCode = code.split(" · ")[0].trim();
  const localHit = LOCAL_ERROR_FALLBACKS[baseCode] ?? fallbackByStatus(status, baseCode);
  if (localHit) {
    const resolvedHint = extracted.backendHint ?? localHit.hint;
    return {
      code,
      title: localHit.title,
      ...(resolvedHint ? { hint: resolvedHint } : {}),
      blockingObjects,
      status,
    };
  }

  // 5. 最终兜底：绝不把裸英文错误码直接作为用户标题展示
  const fallbackHint =
    extracted.backendHint ??
    `请稍后重试；如问题持续，可凭错误标识 ${code} 查阅服务端日志。`;
  return {
    code,
    title: "操作未能完成",
    hint: fallbackHint,
    blockingObjects,
    status,
  };
}
