import { createRequire } from "node:module";
import { spawn } from "node:child_process";
import { existsSync } from "node:fs";
import { fileURLToPath, pathToFileURL } from "node:url";
import { homedir } from "node:os";
import { join } from "node:path";

const require = createRequire(new URL("../runtime-pnpm/package.json", import.meta.url));
const sdk = (path) => import(pathToFileURL(require.resolve(`@modelcontextprotocol/sdk/${path}`)).href);
const { Server } = await sdk("server");
const { StdioServerTransport } = await sdk("server/stdio.js");
const { ListToolsRequestSchema, CallToolRequestSchema } = await sdk("types.js");
const command = fileURLToPath(new URL("../agent_control.py", import.meta.url));
const windows = process.platform === "win32";
const venv = fileURLToPath(new URL(windows ? "../.venv/Scripts/python.exe" : "../.venv/bin/python3", import.meta.url));
const local = join(homedir(), ".local/bin/python3");
const python = existsSync(venv) ? venv : (!windows && existsSync(local) ? local : (windows ? "python" : "python3"));
const run = { run_id: { type: "string", pattern: "^[a-f0-9]{32}$" } };

function tool(name, description, properties = {}, required = []) {
  return { name, description, inputSchema: { type: "object", properties, required, additionalProperties: false } };
}

const tools = [
  tool("get_workflow", "Read the saved paper reproduction graph, prompt and node routing settings."),
  tool("apply_workflow", "Save a validated workspace (graph, prompts and Agent routes). Executable extensions must be edited in the desktop app.",
    { workspace: { type: "object" } }, ["workspace"]),
  tool("stage_inputs", "Stage paper files and an independently prepared acceptance plan for a live run.",
    { materials: { type: "array", items: { type: "object", properties: {
      name: { type: "string" }, base64: { type: "string" },
    }, required: ["name", "base64"] } }, acceptance_plan: { type: "object" } }, ["materials", "acceptance_plan"]),
  tool("start_run", "Start the saved graph as a demo or a live run with staged input; returns a run ID immediately.",
    { mode: { type: "string", enum: ["demo", "live"] }, input_id: { type: "string" } }),
  tool("run_status", "See progress events and current status of an Agent-launched run.", run, ["run_id"]),
  tool("cancel_run", "Cancel the local workflow and stop dispatching further work. Already-dispatched remote jobs may continue.", run, ["run_id"]),
  tool("get_report", "Get the report when ready. Raw adversarial critique is not included.", run, ["run_id"]),
];

function execute(name, args) {
  return new Promise((resolve) => {
    const child = spawn(python, ["-X", "utf8", command, name], { stdio: ["pipe", "pipe", "ignore"], windowsHide: true });
    let output = "";
    child.stdout.setEncoding("utf8");
    child.stdout.on("data", (chunk) => {
      output += chunk;
      if (output.length > 16 * 1024 * 1024) child.kill();
    });
    child.stdin.on("error", () => {});
    child.on("error", () => resolve({ error: "无法启动本机工作流控制程序。" }));
    child.on("close", () => {
      try { resolve(JSON.parse(output)); }
      catch { resolve({ error: "工作流控制程序没有返回有效 JSON。" }); }
    });
    child.stdin.end(JSON.stringify(args));
  });
}

const server = new Server({ name: "paper-reproduction", version: "1.6.0" }, { capabilities: { tools: {} } });
server.setRequestHandler(ListToolsRequestSchema, () => ({ tools }));
server.setRequestHandler(CallToolRequestSchema, async ({ params }) => {
  const result = tools.some((item) => item.name === params.name)
    ? await execute(params.name, params.arguments ?? {})
    : { error: "Unknown workflow tool." };
  return { content: [{ type: "text", text: JSON.stringify(result) }], isError: Boolean(result.error) };
});
await server.connect(new StdioServerTransport());
