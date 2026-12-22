# Runner 将 nodebase 和 nginxbase 绑定到已核对的离线 OCI 镜像。
FROM nodebase AS build
WORKDIR /app
ENV HOME=/private-cache/home NPM_CONFIG_CACHE=/private-cache/npm NPM_CONFIG_USERCONFIG=/private-cache/user.npmrc NPM_CONFIG_GLOBALCONFIG=/private-cache/global.npmrc
COPY package.json package-lock.json build.mjs ./
COPY src ./src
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
npm run --offline --ignore-scripts build
node <<'JS'
const fs = require("node:fs");
const { createHash } = require("node:crypto");
const files = [];
function walk(path) {
    for (const item of fs.readdirSync(path, {withFileTypes: true})) {
        const name = path + "/" + item.name;
        if (item.isDirectory()) walk(name);
        else if (item.isFile()) {
            const raw = fs.readFileSync(name);
            files.push({path: name.slice(5), bytes: raw.length,
                sha256: "sha256:" + createHash("sha256").update(raw).digest("hex")});
        } else process.exit(24);
    }
}
walk("dist");
files.sort((a, b) => Buffer.compare(Buffer.from(a.path), Buffer.from(b.path)));
console.log("CLOUDHELM_FRONTEND_DIST=" + JSON.stringify(files));
JS
BUILD

FROM nginxbase AS runtime
RUN --network=none ["rm", "-f", "/usr/share/nginx/html/index.html", "/usr/share/nginx/html/50x.html"]
COPY --chmod=0444 nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build --chmod=0555 /app/dist /usr/share/nginx/html
EXPOSE 8080
