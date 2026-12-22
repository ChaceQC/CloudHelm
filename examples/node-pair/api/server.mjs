import { readFileSync } from "node:fs";
import { createServer } from "node:http";

const version = readFileSync("version.txt", "utf8").trim();

createServer((request, response) => {
  if (request.url !== "/status") {
    response.writeHead(404).end();
    return;
  }
  response.writeHead(200, { "Content-Type": "application/json", "X-Service-Version": version });
  response.end(JSON.stringify({ status: "ok" }));
}).listen(3000, "0.0.0.0");
