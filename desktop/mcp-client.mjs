import { createRequire } from "node:module";
import { readFileSync } from "node:fs";
import { pathToFileURL } from "node:url";

const input = JSON.parse(readFileSync(0, "utf8"));
if (input.matchers) {
  const tests = input.matchers.map((value) => {
    if (!value || value === "*") return () => true;
    if (/^[A-Za-z0-9_ ,|-]+$/.test(value)) {
      const alternatives = value.split(/[,|]/).map((part) => part.trim());
      return (name) => alternatives.includes(name);
    }
    const expression = new RegExp(value);
    return (name) => expression.test(name);
  });
  process.stdout.write(JSON.stringify(tests.map((test) =>
    Object.fromEntries(input.names.map((name) => [name, test(name)])))));
} else {
  const require = createRequire(new URL("../runtime-pnpm/package.json", import.meta.url));
  const resolve = (name) => pathToFileURL(require.resolve(`@modelcontextprotocol/sdk/${name}`)).href;
  const { Client } = await import(resolve("client"));
  const source = input.transport;
  let transport;
  if (source.type === "http") {
    const { StreamableHTTPClientTransport } = await import(resolve("client/streamableHttp.js"));
    transport = new StreamableHTTPClientTransport(new URL(source.url), {
      requestInit: { headers: source.headers },
      fetch: (url, options) => fetch(url, { ...options, redirect: "error" }),
    });
  } else {
    const { StdioClientTransport } = await import(resolve("client/stdio.js"));
    transport = new StdioClientTransport({
      command: source.command, args: source.args, env: source.env, cwd: process.cwd(), stderr: "pipe",
    });
    transport.stderr?.resume();
  }
  const client = new Client({ name: "paper-reproduction", version: "1.1.0" });
  try {
    await client.connect(transport);
    if (input.list) {
      const tools = [];
      let cursor;
      do {
        const page = await client.listTools(cursor ? { cursor } : {});
        for (const tool of page.tools) {
          tools.push({ name: tool.name, description: tool.description, inputSchema: tool.inputSchema });
        }
        cursor = page.nextCursor;
      } while (cursor && tools.length < 100);
      process.stdout.write(JSON.stringify(tools.slice(0, 100)));
    } else {
      const result = await client.callTool({ name: input.tool, arguments: input.arguments });
      process.stdout.write(JSON.stringify(result));
    }
  } finally {
    if (source.type === "http") {
      await transport.terminateSession().catch(() => {});
    }
    await client.close();
  }
}
