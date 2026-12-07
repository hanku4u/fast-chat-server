// Browser tests for the example client against real homeservers.
//
//   npm run build && npm run test:browser
//
// Needs uv (the servers run from this checkout) and a Playwright Chromium
// (npx playwright install chromium). SCREENSHOTS=1 saves a screenshot of each
// step to test-results/; failures always do, along with the server logs.
import { chromium } from "playwright";
import { existsSync } from "node:fs";
import { aiProvider } from "./ai-provider.mjs";
import { connections } from "./connections.mjs";
import { documents } from "./documents.mjs";
import { federation } from "./federation.mjs";
import { CLIENT_DIST, RESULTS, Session, startServers, stopServers } from "./harness.mjs";
import { mobile } from "./mobile.mjs";
import { singleServer } from "./single-server.mjs";

const scenarios = { "single server": singleServer, federation, "own AI provider": aiProvider, connections, documents, mobile };

if (!existsSync(CLIENT_DIST)) {
  console.error("Build the client first: npm run build");
  process.exit(2);
}

let failed = 0;
let browser;
try {
  const urls = await startServers();
  browser = await chromium.launch();
  for (const [name, run] of Object.entries(scenarios)) {
    const session = new Session(browser);
    const started = Date.now();
    try {
      await run(session, urls);
      if (session.errors.length) throw new Error(`errors in the browser:\n  ${session.errors.join("\n  ")}`);
      console.log(`ok   ${name} (${((Date.now() - started) / 1000).toFixed(1)}s)`);
    } catch (e) {
      failed++;
      console.log(`FAIL ${name}: ${e.message}`);
      await session.failureScreenshots(`fail-${name.replace(/\s+/g, "-")}`);
    } finally {
      await session.close();
    }
  }
} catch (e) {
  failed++;
  console.log(`FAIL setup: ${e.message}`);
} finally {
  await browser?.close();
  await stopServers();
}
if (failed) console.log(`Screenshots and server logs: ${RESULTS}`);
process.exit(failed ? 1 : 0);
