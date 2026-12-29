import type { PrismTheme } from "prism-react-renderer";

/**
 * CloudHelm Prism 语法高亮主题。
 * 颜色直接绑定 tokens.css 中的 --syntax-* 与 --bg-pre 变量，
 * 切换浅色/深色主题时即时生效。
 */
export const cloudhelmPrismTheme: PrismTheme = {
  plain: {
    color: "var(--syntax-plain)",
    backgroundColor: "var(--bg-pre)",
  },
  styles: [
    { types: ["comment", "prolog", "doctype", "cdata"], style: { color: "var(--syntax-comment)", fontStyle: "italic" } },
    { types: ["keyword", "operator", "boolean"], style: { color: "var(--syntax-keyword)" } },
    { types: ["string", "char", "regex", "url"], style: { color: "var(--syntax-string)" } },
    { types: ["number", "constant", "symbol"], style: { color: "var(--syntax-number)" } },
    { types: ["function", "class-name"], style: { color: "var(--syntax-function)" } },
    { types: ["builtin", "namespace", "type-definition"], style: { color: "var(--syntax-type)" } },
    { types: ["attr-name", "property", "tag"], style: { color: "var(--syntax-attr)" } },
    { types: ["punctuation"], style: { color: "var(--syntax-punctuation)" } },
    { types: ["deleted"], style: { color: "var(--syntax-deleted)" } },
    { types: ["inserted"], style: { color: "var(--syntax-inserted)" } },
  ],
};

const LANGUAGE_ALIASES: Record<string, string> = {
  ts: "typescript",
  mts: "typescript",
  cts: "typescript",
  typescript: "typescript",
  tsx: "tsx",
  js: "javascript",
  mjs: "javascript",
  cjs: "javascript",
  node: "javascript",
  javascript: "javascript",
  jsx: "jsx",
  py: "python",
  py3: "python",
  python3: "python",
  python: "python",
  sh: "bash",
  shell: "bash",
  zsh: "bash",
  bash: "bash",
  console: "bash",
  shellsession: "bash",
  yml: "yaml",
  yaml: "yaml",
  md: "markdown",
  markdown: "markdown",
  rs: "rust",
  rust: "rust",
  kt: "kotlin",
  kts: "kotlin",
  kotlin: "kotlin",
  golang: "go",
  go: "go",
  "c++": "cpp",
  cc: "cpp",
  cxx: "cpp",
  hpp: "cpp",
  "h++": "cpp",
  hh: "cpp",
  cpp: "cpp",
  h: "c",
  c: "c",
  objc: "objectivec",
  "obj-c": "objectivec",
  objectivec: "objectivec",
  htm: "html",
  html: "html",
  xml: "xml",
  svg: "svg",
  jsonc: "json",
  json5: "json",
  json: "json",
  gql: "graphql",
  graphql: "graphql",
  psql: "sql",
  mysql: "sql",
  sqlite: "sql",
  postgres: "sql",
  postgresql: "sql",
  sql: "sql",
  scss: "css",
  sass: "css",
  less: "css",
  css: "css",
  coffee: "coffeescript",
  coffeescript: "coffeescript",
  patch: "diff",
  diff: "diff",
  dockerfile: "docker",
  ps1: "powershell",
  pwsh: "powershell",
  plaintext: "text",
  plain: "text",
  txt: "text",
  text: "text",
  raw: "text",
  none: "text",
};

/**
 * 将 Markdown 代码块声明或文件扩展名缩写归一到 Prism 语言标识。
 */
export function normalizeCodeLanguage(lang?: string): string {
  if (!lang) return "text";
  const token = lang
    .trim()
    .toLowerCase()
    .split(/[\s,{]/)[0]
    ?.replace(/^(?:language-|lang-)/, "")
    .replace(/^\./, "");
  if (!token) return "text";
  return LANGUAGE_ALIASES[token] ?? token;
}
