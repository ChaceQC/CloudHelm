import { useEffect, useRef, useState } from "react";
import { IconLink } from "../Icons";
import { Callout } from "../Primitives";
import { explainError } from "../../lib/status";
import type { Hub } from "../../useHub";

export type AuthTab = "password" | "pairing";

export function isLoopbackHttp(value: string): boolean {
  const trimmed = value.trim().toLowerCase();
  return trimmed.startsWith("http://127.0.0.1") || trimmed.startsWith("http://[::1]");
}

export function AuthErrorCallout({ error, prefix }: { error: unknown; prefix?: string }) {
  if (!error) return null;
  const notice = explainError(error);
  return (
    <Callout tone="danger" title={prefix ? `${prefix}：${notice.title}` : notice.title}>
      {notice.hint ?? "请核对输入信息后重试。"}
    </Callout>
  );
}

export interface AuthCredentialsFormProps {
  hub: Hub;
  recentHubs: string[];
  onRecordRecentHub: (url: string) => void;
  initialBaseUrl?: string;
  initialUsername?: string;
  initialTab?: AuthTab;
  initialError?: unknown;
  prefillVersion?: number;
  focusPasswordSignal?: number;
  onSuccess?: (cleanUrl: string) => void;
  onClearExternalError?: () => void;
}

export function AuthCredentialsForm({
  hub,
  recentHubs,
  onRecordRecentHub,
  initialBaseUrl,
  initialUsername,
  initialTab = "password",
  initialError = null,
  prefillVersion = 0,
  focusPasswordSignal = 0,
  onSuccess,
  onClearExternalError,
}: AuthCredentialsFormProps) {
  const [authTab, setAuthTab] = useState<AuthTab>(initialTab);
  const [base, setBase] = useState(() => initialBaseUrl ?? recentHubs[0] ?? "http://127.0.0.1:19080");
  const [username, setUsername] = useState(() => initialUsername ?? "");
  const [password, setPassword] = useState("");
  const [pairingCode, setPairingCode] = useState("");
  const [rememberAccount, setRememberAccount] = useState(true);
  const [autoLogin, setAutoLogin] = useState(false);
  const [authError, setAuthError] = useState<unknown>(initialError);
  const passwordInputRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    if (prefillVersion === 0) return;
    if (initialBaseUrl !== undefined) setBase(initialBaseUrl);
    if (initialUsername !== undefined) setUsername(initialUsername);
    setAuthTab(initialTab);
    setAuthError(initialError ?? null);
    setPassword("");
  }, [prefillVersion]);

  useEffect(() => {
    if (focusPasswordSignal === 0) return;
    const timer = setTimeout(() => {
      passwordInputRef.current?.focus();
    }, 0);
    return () => clearTimeout(timer);
  }, [focusPasswordSignal]);

  const connecting = hub.connection === "connecting";
  const isLoopback = isLoopbackHttp(base);

  const handleRememberChange = (checked: boolean) => {
    setRememberAccount(checked);
    if (!checked) setAutoLogin(false);
  };

  const prepareUrl = () => {
    const cleanUrl = base.trim().replace(/\/+$/, "");
    const allowLoopback = isLoopbackHttp(cleanUrl);
    return { cleanUrl, allowLoopback };
  };

  const handlePasswordLogin = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!username.trim() || !password) return;
    setAuthError(null);
    onClearExternalError?.();
    const { cleanUrl, allowLoopback } = prepareUrl();
    const res = await hub.loginPassword(cleanUrl, username.trim(), password, allowLoopback, {
      rememberAccount,
      autoLogin: rememberAccount ? autoLogin : false,
    });
    if (res.ok) {
      onRecordRecentHub(cleanUrl);
      setPassword("");
      onSuccess?.(cleanUrl);
    } else if (res.error) {
      setAuthError(res.error);
    }
  };

  const handlePairingLogin = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!pairingCode.trim()) return;
    setAuthError(null);
    onClearExternalError?.();
    const { cleanUrl, allowLoopback } = prepareUrl();
    const res = await hub.loginPairing(cleanUrl, pairingCode.trim(), allowLoopback, {
      rememberAccount,
      autoLogin: rememberAccount ? autoLogin : false,
    });
    if (res.ok) {
      onRecordRecentHub(cleanUrl);
      setPairingCode("");
      onSuccess?.(cleanUrl);
    } else if (res.error) {
      setAuthError(res.error);
    }
  };

  const hubUrlField = (
    <div className="ch-field">
      <span className="ch-field-label">Hub 地址</span>
      <input
        className="ch-input ch-input-mono"
        type="url"
        value={base}
        onChange={e => setBase(e.target.value)}
        required
        spellCheck={false}
        placeholder="https://hub.example.com 或 http://127.0.0.1:19080"
      />
      {recentHubs.length > 0 && (
        <div className="ch-preset-row">
          <span className="ch-field-hint">最近：</span>
          {recentHubs.map(url => (
            <button
              key={url}
              type="button"
              className={`ch-preset-btn ch-mono ${base === url ? "active" : ""}`}
              onClick={() => setBase(url)}
            >
              {url}
            </button>
          ))}
        </div>
      )}
    </div>
  );

  const loginOptionChecks = (
    <div className="ch-auth-options">
      <label className="ch-check ch-auth-option">
        <input
          type="checkbox"
          checked={rememberAccount}
          onChange={e => handleRememberChange(e.target.checked)}
        />
        <span>保存此账号，下次免密登录</span>
      </label>
      <label className={`ch-check ch-auth-option${!rememberAccount ? " is-disabled" : ""}`}>
        <input
          type="checkbox"
          checked={autoLogin}
          disabled={!rememberAccount}
          onChange={e => setAutoLogin(e.target.checked)}
        />
        <span>启动时自动登录</span>
      </label>
    </div>
  );

  const displayedError = authError ?? (hub.error || null);

  return (
    <div className="ch-stack">
      <div className="ch-auth-tabs" role="tablist" aria-label="登录方式">
        <button
          type="button"
          role="tab"
          aria-selected={authTab === "password"}
          className={`ch-auth-tab ${authTab === "password" ? "active" : ""}`}
          onClick={() => { setAuthTab("password"); setAuthError(null); }}
        >
          账号密码登录
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={authTab === "pairing"}
          className={`ch-auth-tab ${authTab === "pairing" ? "active" : ""}`}
          onClick={() => { setAuthTab("pairing"); setAuthError(null); }}
        >
          配对码登录
        </button>
      </div>

      {authTab === "password" ? (
        <form className="ch-form-stack" onSubmit={e => void handlePasswordLogin(e)}>
          {hubUrlField}
          <label className="ch-field">
            <span className="ch-field-label">用户名</span>
            <input
              className="ch-input"
              type="text"
              autoComplete="username"
              value={username}
              onChange={e => setUsername(e.target.value)}
              required
              placeholder="输入登录用户名"
            />
          </label>
          <label className="ch-field">
            <span className="ch-field-label">密码</span>
            <input
              ref={passwordInputRef}
              className="ch-input"
              type="password"
              autoComplete="current-password"
              value={password}
              onChange={e => setPassword(e.target.value)}
              required
              placeholder="输入登录密码"
            />
          </label>
          {isLoopback && (
            <Callout tone="info" title="检测到本机 HTTP 地址">
              点击登录会自动允许本机 HTTP 连接；正式环境请使用 HTTPS 地址。
            </Callout>
          )}
          <AuthErrorCallout error={displayedError} />
          {loginOptionChecks}
          <button
            type="submit"
            className="ch-btn ch-btn-primary"
            style={{ width: "100%" }}
            disabled={connecting || !username.trim() || !password}
          >
            <IconLink size={14} />
            <span>{connecting ? "登录中…" : "登录并连接 Hub"}</span>
          </button>
        </form>
      ) : (
        <form className="ch-form-stack" onSubmit={e => void handlePairingLogin(e)}>
          {hubUrlField}
          <label className="ch-field">
            <span className="ch-field-label">一次性配对码</span>
            <input
              className="ch-input ch-input-mono"
              type="text"
              value={pairingCode}
              onChange={e => setPairingCode(e.target.value)}
              required
              spellCheck={false}
              placeholder="例如 CH-XXXX-XXXX"
            />
            <span className="ch-field-hint">
              可在已登录设备的「设置 → 连接与诊断」中生成一次性配对码，兑换后立即失效。
            </span>
          </label>
          {isLoopback && (
            <Callout tone="info" title="检测到本机 HTTP 地址">
              点击登录会自动允许本机 HTTP 连接；正式环境请使用 HTTPS 地址。
            </Callout>
          )}
          <AuthErrorCallout error={displayedError} />
          {loginOptionChecks}
          <button
            type="submit"
            className="ch-btn ch-btn-primary"
            style={{ width: "100%" }}
            disabled={connecting || !pairingCode.trim()}
          >
            <IconLink size={14} />
            <span>{connecting ? "验证配对码中…" : "使用配对码登录"}</span>
          </button>
        </form>
      )}
    </div>
  );
}
