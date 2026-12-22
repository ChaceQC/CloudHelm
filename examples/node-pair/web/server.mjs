import { readFileSync } from "node:fs";
import { createServer } from "node:http";

const version = readFileSync("version.txt", "utf8").trim();
const api = process.env.API_HOST;

createServer(async (request, response) => {
  response.setHeader("X-Service-Version", version);
  if (!api && request.url === "/status") {
    response.writeHead(200, { "Content-Type": "application/json" });
    response.end(JSON.stringify({ status: "ok" }));
  } else if (api && request.url === "/") {
    response.writeHead(200, { "Content-Type": "text/plain; charset=utf-8" });
    response.end(version);
  } else if (api && request.url === "/api/status") {
    try {
      const upstream = await fetch(`http://${api}:3000/status`, { signal: AbortSignal.timeout(2000) });
      const body = await upstream.text();
      response.writeHead(upstream.status, { "Content-Type": "application/json" });
      response.end(body);
    } catch {
      response.writeHead(502).end();
    }
  } else {
    response.writeHead(404).end();
  }
}).listen(api ? 8080 : 3000, "0.0.0.0");
