const response = await fetch("http://127.0.0.1:3000/status");
if (!response.ok || (await response.json()).status !== "ok") process.exit(1);
