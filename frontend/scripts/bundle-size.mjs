// Report the size of the production bundle (raw and gzip) as Markdown, for CI summaries.
import { readdirSync, readFileSync, statSync } from "node:fs";
import { join } from "node:path";
import { gzipSync } from "node:zlib";

const dir = join(import.meta.dirname, "..", "dist", "assets");
const kb = (bytes) => `${(bytes / 1024).toFixed(1)} kB`;

const rows = readdirSync(dir)
  .filter((name) => /\.(js|css)$/.test(name))
  .map((name) => {
    const file = join(dir, name);
    return { name, raw: statSync(file).size, gzip: gzipSync(readFileSync(file)).length };
  })
  .sort((a, b) => b.raw - a.raw);

const total = rows.reduce((sum, r) => ({ raw: sum.raw + r.raw, gzip: sum.gzip + r.gzip }), {
  raw: 0,
  gzip: 0,
});

console.log("| Asset | Size | Gzip |\n|---|---:|---:|");
for (const r of rows) console.log(`| ${r.name} | ${kb(r.raw)} | ${kb(r.gzip)} |`);
console.log(`| **Total** | **${kb(total.raw)}** | **${kb(total.gzip)}** |`);
