import test from "node:test";
import assert from "node:assert/strict";
import {readFileSync, existsSync} from "node:fs";

for (const file of ["site.html","index.html"]) {
  const html = readFileSync(new URL("../" + file, import.meta.url), "utf8");
  test(file + " has unique element IDs and local media", () => {
    const ids = [...html.matchAll(/\sid="([^"]+)"/g)].map(m => m[1]);
    assert.equal(ids.length, new Set(ids).size);
    for (const [,path] of html.matchAll(/\s(?:src|poster)="([^"]+)"/g)) {
      assert.ok(existsSync(new URL("../" + path.replace(/^\/app\//,""),import.meta.url)),path);
    }
  });
  test(file + " keeps the first-run flow independent of model and dataset", () => {
    assert.doesNotMatch(html,/refund|france|italy|gpt-2|qwen|neutrino/i);
    assert.match(html,/id="watch"/);
  });
}
test("benchmark promotion uses its own reference run ID", () => {
  const html = readFileSync(new URL("../index.html",import.meta.url),"utf8");
  const diagnostics = readFileSync(new URL("../src/diagnostics.js",import.meta.url),"utf8");
  assert.match(html,/<form id="reference-run"/);
  assert.match(html,/<input id="benchmark-reference-run"/);
  assert.ok(diagnostics.includes('$("benchmark-reference-run").value.trim()'));
});
