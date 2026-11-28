// A small runner for the pages' modules, run in a real browser by tests/test_js.py.
// Each test module exports `tests`: [name, fn] pairs; fn may be async. The results go into
// the page, where the browser's DOM dump hands them to pytest.

const MODULES = ["./clock.test.js", "./net.test.js", "./route.test.js", "./live.test.js", "./game.test.js",
                 "./admin.test.js"];

const lines = [];
let passed = 0;
let failed = 0;
for (const path of MODULES) {
  let tests;
  try {
    ({ tests } = await import(path));
  } catch (err) {
    failed++;
    lines.push(`FAIL ${path} :: could not load: ${err && err.message}`);
    continue;
  }
  for (const [name, fn] of tests) {
    try {
      await fn();
      passed++;
      lines.push(`PASS ${path} :: ${name}`);
    } catch (err) {
      failed++;
      lines.push(`FAIL ${path} :: ${name}: ${err && err.message}`);
    }
  }
}
lines.push(`DONE passed=${passed} failed=${failed}`);
document.getElementById("out").textContent = lines.join("\n");
