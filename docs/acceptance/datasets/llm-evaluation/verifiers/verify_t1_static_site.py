#!/usr/bin/env python3
"""任务 T1（轻量静态站点）独立验收脚本。

仅通过外部构建命令、静态 HTTP 服务与独立 Node.js 22 沙箱校验候选产物，
不读取被测任务日志，也不允许候选代码修改本脚本。
"""

from __future__ import annotations

import argparse
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import urllib.error
import urllib.request

NODE_IMAGE = "node:22.23.2-bookworm-slim"


def _http_get(url: str) -> tuple[int, str, str]:
    req = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            ct = resp.headers.get("Content-Type", "")
            body = resp.read(2 * 1024 * 1024).decode("utf-8", errors="replace")
            return resp.status, ct, body
    except urllib.error.HTTPError as err:
        return err.code, err.headers.get("Content-Type", ""), err.read().decode("utf-8", errors="replace")


def _run_node(workdir: Path, script: str, timeout: int = 30) -> tuple[int, str, str]:
    cmd = [
        "docker", "run", "--rm", "--network", "none",
        "-u", f"{os.getuid()}:{os.getgid()}",
        "-v", f"{workdir}:/work:rw",
        "-w", "/work",
        NODE_IMAGE,
        "node", "--input-type=module", "-e", script,
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
    return proc.returncode, proc.stdout, proc.stderr


def run_acceptance(candidate_dir: Path) -> dict[str, object]:
    checks: dict[str, dict[str, object]] = {}

    with tempfile.TemporaryDirectory(prefix="exp-t1-verify-") as tmp:
        work = Path(tmp) / "repo"
        shutil.copytree(candidate_dir, work)
        site_dir = work / "site"
        if not (site_dir / "build.mjs").is_file():
            for cid in ("t1.build_and_http", "t1.content_and_dom", "t1.edition_module", "t1.app_logic"):
                checks[cid] = {"passed": False, "detail": "缺少 site/build.mjs"}
            return _summarize(checks)

        # 1. 真实运行 node site/build.mjs 并在本机临时端口托管 dist
        build_proc = subprocess.run(
            [
                "docker", "run", "--rm", "--network", "none",
                "-u", f"{os.getuid()}:{os.getgid()}",
                "-v", f"{site_dir}:/site:rw",
                "-w", "/site",
                NODE_IMAGE, "node", "build.mjs",
            ],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
        )
        dist_dir = site_dir / "dist"
        if build_proc.returncode != 0 or not (dist_dir / "index.html").is_file():
            detail = f"构建失败(rc={build_proc.returncode}): {(build_proc.stderr or build_proc.stdout)[:300]}"
            for cid in ("t1.build_and_http", "t1.content_and_dom", "t1.edition_module", "t1.app_logic"):
                checks[cid] = {"passed": False, "detail": detail}
            return _summarize(checks)

        class DistHandler(SimpleHTTPRequestHandler):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, directory=str(dist_dir), **kwargs)

            def do_GET(self):
                if self.path == "/help":
                    self.path = "/index.html"
                return super().do_GET()

            def log_message(self, format, *args):
                return

        server = ThreadingHTTPServer(("127.0.0.1", 0), DistHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            port = server.server_address[1]
            base = f"http://127.0.0.1:{port}"
            st_home, ct_home, home_html = _http_get(base + "/")
            st_help, _, help_html = _http_get(base + "/help")
            st_app, ct_app, app_js = _http_get(base + "/app.js")
            st_ed, _, ed_js = _http_get(base + "/edition.js")

            http_ok = (
                st_home == 200 and st_help == 200 and st_app == 200 and st_ed == 200
                and "html" in ct_home.lower()
                and ("javascript" in ct_app.lower() or "ecmascript" in ct_app.lower())
                and len(app_js.strip()) > 0 and len(ed_js.strip()) > 0
            )
            checks["t1.build_and_http"] = {
                "passed": http_ok,
                "detail": f"GET /={st_home}, /help={st_help}, /app.js={st_app}({ct_app}), /edition.js={st_ed}",
            }

            dom_missing = []
            for marker in ("观星手册", 'id="bortle-filter"', 'id="spot-list"', "/app.js"):
                if marker not in home_html:
                    dom_missing.append(marker)
            if "观星手册" not in help_html:
                dom_missing.append("help_title")
            checks["t1.content_and_dom"] = {
                "passed": len(dom_missing) == 0,
                "detail": "首页与帮助页结构完整" if not dom_missing else f"缺少元素: {', '.join(dom_missing)}",
            }
        finally:
            server.shutdown()
            server.server_close()

        # 3. Node 22 实测 edition.js 导出值与 filterSpots 纯函数
        edition_check_js = r"""
import * as mod from './site/dist/edition.js';
const errs = [];
if (mod.edition !== '第二版') errs.push('edition != 第二版: ' + String(mod.edition));
const tipText = String(mod.tip || '');
if (!tipText.includes('远离城市灯光的开阔地')) errs.push('tip 缺少观测地点说明');
if (!Array.isArray(mod.spots) || mod.spots.length < 3) {
  errs.push('spots 至少需要 3 个观测点');
} else {
  for (const [i, s] of mod.spots.entries()) {
    if (!s || typeof s.id !== 'string' || !s.id.trim()) errs.push(`spots[${i}].id 无效`);
    if (typeof s.name !== 'string' || !s.name.trim()) errs.push(`spots[${i}].name 无效`);
    if (typeof s.region !== 'string' || !s.region.trim()) errs.push(`spots[${i}].region 无效`);
    if (!Number.isInteger(s.bortle) || s.bortle < 1 || s.bortle > 9) errs.push(`spots[${i}].bortle 无效`);
  }
}
if (typeof mod.filterSpots !== 'function') {
  errs.push('缺少导出函数 filterSpots');
} else if (Array.isArray(mod.spots)) {
  const snapshot = JSON.stringify(mod.spots);
  const filtered3 = mod.filterSpots(mod.spots, 3);
  const expected3 = mod.spots.filter((s) => s.bortle <= 3);
  if (!Array.isArray(filtered3) || filtered3.length !== expected3.length) {
    errs.push('filterSpots(spots, 3) 筛选数量不符');
  }
  if (filtered3 === mod.spots || JSON.stringify(mod.spots) !== snapshot) {
    errs.push('filterSpots 必须返回新数组且不得修改原数组');
  }
  const hasHigh = mod.spots.some((s) => s.bortle >= 4);
  const hasLow = mod.spots.some((s) => s.bortle <= 3);
  if (!hasHigh || !hasLow) errs.push('spots 应同时覆盖暗空等级 <=3 与 >=4 以便筛选生效');
}
console.log(JSON.stringify({ passed: errs.length === 0, errors: errs }));
process.exit(errs.length === 0 ? 0 : 1);
"""
        rc, out, err = _run_node(work, edition_check_js)
        detail = out.strip() or err.strip()
        checks["t1.edition_module"] = {
            "passed": rc == 0,
            "detail": detail[:400],
        }

        # 4. Node 22 轻量 DOM 环境下真实执行 app.js 验证首页渲染、筛选交互与 /help 路由
        app_check_js = r"""
function makeElement(tag, id = '') {
  const listeners = new Map();
  let _innerHTML = '';
  let _textContent = '';
  const _classes = new Set();
  const el = {
    tagName: tag.toUpperCase(),
    nodeType: tag === '#fragment' ? 11 : 1,
    id,
    value: '9',
    hidden: false,
    children: [],
    className: '',
    dataset: {},
    style: {},
    attributes: new Map(),
    classList: {
      add(...xs) { xs.forEach((x) => _classes.add(x)); },
      remove(...xs) { xs.forEach((x) => _classes.delete(x)); },
      toggle(x, f) { const on = f === undefined ? !_classes.has(x) : !!f; on ? _classes.add(x) : _classes.delete(x); return on; },
      contains(x) { return _classes.has(x); },
    },
    get childNodes() { return this.children; },
    get firstChild() { return this.children[0] || null; },
    get lastChild() { return this.children[this.children.length - 1] || null; },
    get innerHTML() { return _innerHTML; },
    set innerHTML(v) {
      _innerHTML = String(v ?? '');
      this.children = [];
    },
    get textContent() { return _textContent; },
    set textContent(v) {
      _textContent = String(v ?? '');
      if (_textContent === '') this.children = [];
    },
    setAttribute(k, v) {
      this.attributes.set(k, String(v));
      if (k === 'id') this.id = String(v);
      if (k === 'class') this.className = String(v);
    },
    getAttribute(k) { return this.attributes.get(k) ?? null; },
    removeAttribute(k) { this.attributes.delete(k); },
    appendChild(child) {
      if (child && child.nodeType === 11 && Array.isArray(child.children)) {
        for (const sub of child.children) this.children.push(sub);
        child.children = [];
        return child;
      }
      this.children.push(child);
      return child;
    },
    removeChild(child) {
      const idx = this.children.indexOf(child);
      if (idx >= 0) this.children.splice(idx, 1);
      return child;
    },
    append(...items) { for (const it of items) this.appendChild(it); },
    replaceChildren(...items) {
      this.children = [];
      _innerHTML = '';
      for (const it of items) this.appendChild(it);
    },
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(fn);
    },
    hasListener(type) { return (listeners.get(type) || []).length > 0; },
    dispatchEvent(evt) {
      const list = listeners.get(evt.type) || [];
      for (const fn of list) fn(evt);
    },
  };
  return el;
}

function countRenderedItems(listEl) {
  if (listEl.children.length > 0) return listEl.children.length;
  const html = listEl.innerHTML || '';
  return (html.match(/<li\b/gi) || []).length;
}

async function runRoute(pathname) {
  const h2 = makeElement('h2');
  const p = makeElement('p');
  const small = makeElement('small');
  const filter = makeElement('select', 'bortle-filter');
  const spotList = makeElement('ul', 'spot-list');
  const spotSection = makeElement('section', 'spots-section');
  const countEl = makeElement('span', 'spot-count');
  const byId = new Map([
    ['bortle-filter', filter],
    ['spot-list', spotList],
    ['spots-section', spotSection],
    ['spot-count', countEl],
  ]);
  globalThis.location = { pathname };
  globalThis.window = globalThis;
  globalThis.document = {
    readyState: 'complete',
    querySelector(sel) {
      if (sel.includes('#bortle-filter')) return filter;
      if (sel.includes('#spot-list')) return spotList;
      if (sel.includes('#spots-section')) return spotSection;
      if (sel.includes('#spot-count')) return countEl;
      if (sel.includes('h2')) return h2;
      if (sel.includes('small')) return small;
      if (sel.includes('p')) return p;
      return makeElement('div');
    },
    querySelectorAll() { return []; },
    getElementById(id) { return byId.get(id) || null; },
    createElement(tag) { return makeElement(tag); },
    createTextNode(text) { const n = makeElement('#text'); n.textContent = text; return n; },
    createDocumentFragment() { return makeElement('#fragment'); },
    addEventListener(type, fn) { if (type === 'DOMContentLoaded') fn(); },
  };
  const cacheBust = `?route=${encodeURIComponent(pathname)}&t=${Date.now()}_${Math.random()}`;
  await import('./site/dist/app.js' + cacheBust);
  return { h2, p, small, filter, spotList };
}

const errs = [];
try {
  const ed = await import('./site/dist/edition.js');
  const home = await runRoute('/');
  if (!home.h2.textContent.trim()) errs.push('首页未填充 h2 标题');
  if (!home.p.textContent.includes('远离城市灯光的开阔地')) errs.push('首页未渲染观测地点提示');
  if (home.small.textContent.trim() !== '第二版') errs.push('首页未渲染版本号第二版');
  const initialCount = countRenderedItems(home.spotList);
  if (initialCount < 3) errs.push('首页初始未渲染至少 3 个观测点，实际: ' + initialCount);

  home.filter.value = '2';
  if (home.filter.hasListener('change')) {
    home.filter.dispatchEvent({ type: 'change', target: home.filter });
  } else if (home.filter.hasListener('input')) {
    home.filter.dispatchEvent({ type: 'input', target: home.filter });
  } else {
    errs.push('#bortle-filter 未绑定 change 或 input 事件监听');
  }
  const filteredCount = countRenderedItems(home.spotList);
  const expected2 = ed.filterSpots(ed.spots, 2).length;
  if (filteredCount !== expected2) {
    errs.push(`筛选 maxBortle=2 后列表数应为 ${expected2}，实际 ${filteredCount}`);
  }

  const help = await runRoute('/help');
  if (!help.h2.textContent.includes('帮助')) errs.push('帮助页 h2 未包含帮助字样');
  if (!help.p.textContent.trim()) errs.push('帮助页正文为空');
} catch (e) {
  errs.push('执行 app.js 抛出异常: ' + String(e && e.message ? e.message : e));
}
console.log(JSON.stringify({ passed: errs.length === 0, errors: errs }));
process.exit(errs.length === 0 ? 0 : 1);
"""
        rc2, out2, err2 = _run_node(work, app_check_js)
        detail2 = out2.strip() or err2.strip()
        checks["t1.app_logic"] = {
            "passed": rc2 == 0,
            "detail": detail2[:400],
        }

    return _summarize(checks)


def _summarize(checks: dict[str, dict[str, object]]) -> dict[str, object]:
    passed_ids = [cid for cid, item in checks.items() if item["passed"]]
    failed_ids = [cid for cid, item in checks.items() if not item["passed"]]
    return {
        "task_key": "T1",
        "passed": len(failed_ids) == 0,
        "passed_check_ids": passed_ids,
        "failed_check_ids": failed_ids,
        "checks": checks,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidate-dir", required=True, type=Path)
    args = parser.parse_args()
    result = run_acceptance(args.candidate_dir.resolve())
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
