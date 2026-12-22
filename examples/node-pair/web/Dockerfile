# Runner 将 nodebase 绑定到已核对的离线 Node 镜像。
FROM nodebase AS build
WORKDIR /app
ENV HOME=/private-cache/home NPM_CONFIG_CACHE=/private-cache/npm NPM_CONFIG_USERCONFIG=/private-cache/user.npmrc NPM_CONFIG_GLOBALCONFIG=/private-cache/global.npmrc
COPY package.json package-lock.json ./
COPY server.mjs health.mjs version.txt ./dist/
RUN --network=none --mount=type=tmpfs,target=/private-cache,size=268435456 --mount=type=tmpfs,target=/tmp,size=67108864 <<'BUILD'
set -eu
node <<'JS'
const fs = require("node:fs");
const { execFileSync } = require("node:child_process");
for (const [path, size] of [["/private-cache", 268435456], ["/tmp", 67108864]]) {
    const stat = fs.statfsSync(path);
    if (stat.type !== 0x1021994 || stat.bsize * stat.blocks !== size) process.exit(21);
}
if (fs.readFileSync("/proc/net/route", "utf8").trim().split("\n").length !== 1) process.exit(22);
for (const path of ["/var/run/docker.sock", "/run/docker.sock", "/probe/context", "/app/.git"]) {
    if (fs.existsSync(path)) process.exit(23);
}
fs.mkdirSync("/private-cache/home", {recursive: true});
console.log("CLOUDHELM_FRONTEND_TOOLCHAIN=" + JSON.stringify({
    node: process.version, npm: execFileSync("npm", ["--version"], {encoding: "utf8"}).trim(),
    no_ipv4_routes: true, control_paths_absent: true
}));
JS
npm ci --offline --ignore-scripts --include=dev --include=optional --no-audit --no-fund
node --check dist/server.mjs
node --check dist/health.mjs
BUILD

FROM nodebase AS runtime
WORKDIR /app
COPY --from=build --chown=1000:1000 --chmod=0555 /app/dist/ ./
USER 1000:1000
CMD ["node", "server.mjs"]
