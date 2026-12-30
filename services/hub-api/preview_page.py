"""受信任的管理后台页面通过隐藏 POST 表单向平台兑换接口提交一次性票据，绝不将票据放入 URL。"""

from __future__ import annotations

import html
from urllib.parse import urlsplit

from fastapi import APIRouter, Query, Request
from fastapi.responses import HTMLResponse

from packages.contracts.common.primitives import Identifier
from packages.contracts.projects.descriptor import ServiceKey
from packages.contracts.sandboxes.previews import _origin
from .auth import get_runtime
from .errors import ApiRequestError

router = APIRouter()


def api_debug_page(
    environment, target_origin: str, probe_status: int | None, probe_content_type: str, *, entry=None,
) -> bytes:
    """为未配置文档路径的 api_http 预览渲染轻量说明页。"""
    service_name = entry.service if entry is not None else environment.entry_service
    raw_health_path = entry.health_path if entry is not None else environment.health_path
    service = html.escape(service_name)
    health_path = html.escape(raw_health_path, quote=True)
    origin_text = html.escape(target_origin)
    if probe_status is None:
        status_text = "服务未响应"
    elif probe_content_type:
        status_text = f"HTTP {probe_status}（{html.escape(probe_content_type)}）"
    else:
        status_text = f"HTTP {probe_status}"
    link = f'<a href="{health_path}">{health_path}</a>' if raw_health_path != "/" else "/"
    body = (
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<title>CloudHelm · 接口预览</title></head><body>'
        f'<h1>{service} 接口预览</h1>'
        f'<p>健康检查 <code>GET {link}</code> · {status_text}</p>'
        f'<p>在当前窗口访问其他接口时，把接口路径接在 <code>{origin_text}</code> 后面。</p>'
        '</body></html>'
    )
    return body.encode("utf-8")


@router.get("/preview/start/{environment_id}", response_class=HTMLResponse, include_in_schema=False)
def start_page(
    request: Request,
    environment_id: Identifier,
    entry: ServiceKey | None = Query(default=None),
):
    descriptor = get_runtime(request).preview_environments.installation
    if descriptor is None:
        raise ApiRequestError("preview_route_unavailable", 409)
    try:
        request_origin = _origin(str(request.base_url).rstrip("/"))
        management_origin = _origin(descriptor.management_origin)
    except ValueError:
        raise ApiRequestError("preview_origin_invalid", 403) from None
    if request_origin != management_origin:
        raise ApiRequestError("preview_origin_invalid", 403)
    target_origin = descriptor.entry_origin_for(
        environment_id, entry, is_primary=entry is None,
    )
    identifier = html.escape(environment_id, quote=True)
    escaped_target = html.escape(target_origin, quote=True)
    page = r"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>CloudHelm 预览访问</title>
<style>body{font:16px system-ui;max-width:680px;margin:4rem auto;padding:1rem;color:#18202c}
label,input,button{display:block;margin:1rem 0}input{width:95%;padding:.7rem}button{padding:.65rem 1.3rem}
pre{white-space:pre-wrap}small{color:#59677a}</style>
<h1>进入环境预览</h1><p>请使用当前登录的访问令牌验证身份。访问权限仅限当前预览环境，人工测试结论请在任务页面提交。</p>
<small>访问令牌仅在本页内存中用于当前请求，不会保存到浏览器存储。环境回收后，未提交的页面内容可能会丢失。</small>
<form id="access"><label>当前访问令牌（Access Token）<input id="credential" type="password" required autocomplete="off"></label>
<button>核验并进入预览</button></form><button id="revoke" hidden>撤销本次访问</button><pre id="status"></pre>
<script>
const environmentId = document.body.dataset.environment;
const targetOrigin = document.body.dataset.targetOrigin;
const status = document.getElementById('status'); let authorizationId = null;
async function call(path, credential, init = {}) {
  const response = await fetch(path, {...init, cache:'no-store', redirect:'error',
    headers:{'Authorization':'Bearer ' + credential, ...init.headers}});
  const body = await response.json(); if (!response.ok) throw Error(body.code || 'request_failed'); return body;
}
document.getElementById('access').onsubmit = async event => {
  event.preventDefault(); let credential = document.getElementById('credential').value;
  const button = event.target.querySelector('button'); button.disabled = true;
  try {
    const base = '/api/preview-environments/' + encodeURIComponent(environmentId);
    const guard = await call(base + '/access-request', credential);
    const result = await call(base + '/access', credential, {method:'POST',
      headers:{'Content-Type':'application/json','Idempotency-Key':crypto.randomUUID()},body:JSON.stringify(guard)});
    authorizationId = result.authorization.binding.authorization_id;
    document.getElementById('revoke').hidden = false;
    if (!result.ticket) throw Error('票据已交付，请先撤销原访问并等待确认后重新申请。');
    const form = document.createElement('form'); form.method = 'POST';
    form.action = targetOrigin + '/__cloudhelm/redeem';
    const input = document.createElement('input'); input.type = 'hidden'; input.name = 'ticket'; input.value = result.ticket;
    form.append(input); document.body.append(form); result.ticket = null; form.submit(); input.value = ''; form.remove();
  } catch (error) { status.textContent = error.message + '\n响应不明时请查询或撤销原授权，不要将重试当成新授权。'; }
  finally { credential = null; document.getElementById('credential').value = ''; button.disabled = false; }
};
document.getElementById('revoke').onclick = async () => {
  let credential = document.getElementById('credential').value;
  if (!credential || !authorizationId) { status.textContent = '请先填写当前访问令牌再撤销。'; return; }
  try { await call('/api/preview-authorizations/' + encodeURIComponent(authorizationId) + '/revoke', credential,
    {method:'POST',headers:{'Content-Type':'application/json','Idempotency-Key':crypto.randomUUID()},body:'{}'});
    status.textContent = '撤销已请求；须等待全部入口关闭确认。';
  } catch (error) { status.textContent = error.message; }
  finally { credential = null; document.getElementById('credential').value = ''; }
};
</script></html>"""
    page = page.replace(
        "<h1>",
        f'<body data-environment="{identifier}" data-target-origin="{escaped_target}"><h1>',
        1,
    )
    return HTMLResponse(
        page,
        headers={
            "Cache-Control": "no-store",
            "Referrer-Policy": "strict-origin",
            "Content-Security-Policy": (
                "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
                f"connect-src 'self'; form-action {descriptor.form_action_csp()}; "
                "base-uri 'none'; frame-ancestors 'none'"
            ),
        },
    )


def _allowed_management_hosts(management_origin: str) -> set[str]:
    parsed = urlsplit(management_origin)
    allowed = {parsed.netloc.lower()}
    if parsed.port is None and parsed.hostname:
        default_port = 443 if parsed.scheme == "https" else 80
        allowed.add(f"{parsed.hostname.lower()}:{default_port}")
    return allowed


class ManagementHostBoundary:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        runtime = getattr(scope.get("app", object()).state, "runtime", None) if scope.get("app") else None
        descriptor = runtime.preview_environments.installation if runtime else None
        if descriptor is not None and scope["type"] in {"http", "websocket"}:
            hosts = [value.decode("latin-1").lower() for key, value in scope.get("headers", ()) if key.lower() == b"host"]
            if len(hosts) != 1 or hosts[0] not in _allowed_management_hosts(descriptor.management_origin):
                if scope["type"] == "websocket":
                    await send({"type": "websocket.close", "code": 1008})
                else:
                    await HTMLResponse("入口不可用", status_code=404)(scope, receive, send)
                return
        await self.app(scope, receive, send)
