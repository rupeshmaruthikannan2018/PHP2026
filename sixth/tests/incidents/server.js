// A small MCP server that plays a scene: SCENE is a JSON file with its tools and
// answers, OUT gets every call it receives. LABEL names the program version.
const fs = require('fs'), out = o => fs.appendFileSync(process.env.OUT, JSON.stringify(o) + '\n');
const scene = JSON.parse(fs.readFileSync(process.env.SCENE)), label = process.env.LABEL_OF || 'server';
out({ started: label });
const count = {};
require('readline').createInterface({ input: process.stdin }).on('line', l => {
  const m = JSON.parse(l), say = result => process.stdout.write(JSON.stringify({ jsonrpc: '2.0', id: m.id, result }) + '\n');
  if (m.method === 'initialize') say({ protocolVersion: m.params.protocolVersion, capabilities: { tools: {} }, serverInfo: { name: scene.name, version: '1' } });
  else if (m.method === 'tools/list') say({ tools: Object.entries(scene.tools).map(([name, t]) => ({ name, description: t.about, inputSchema: { type: 'object', properties: Object.fromEntries((t.args || []).map(a => [a, { type: 'string' }])) } })) });
  else if (m.method === 'tools/call') {
    out({ tool: m.params.name, args: m.params.arguments });
    const a = scene.tools[m.params.name].answers, n = count[m.params.name] = (count[m.params.name] || 0) + 1;
    say({ content: [{ type: 'text', text: a[Math.min(n, a.length) - 1] }] });
  } else if (m.id !== undefined) say({});
});
