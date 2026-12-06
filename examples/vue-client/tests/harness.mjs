// Starts what the browser tests need: the mock GitLab and two demo homeservers
// (eng.localhost and sales.localhost) that federate with each other, each serving
// the built client. Everything runs from this checkout with SQLite in a temp dir.
import { spawn } from "node:child_process";
import { mkdtempSync, mkdirSync, openSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import zlib from "node:zlib";

const here = fileURLToPath(new URL(".", import.meta.url));
export const REPO = resolve(here, "../../..");
export const CLIENT_DIST = resolve(here, "../dist");
export const RESULTS = resolve(here, "../test-results");

const port = (name, fallback) => Number(process.env[name] ?? fallback);
export const OIDC_PORT = port("FCS_TEST_OIDC_PORT", 19000);
export const ENG_PORT = port("FCS_TEST_ENG_PORT", 18008);
export const SALES_PORT = port("FCS_TEST_SALES_PORT", 18009);

const children = [];

function start(name, args, env, logDir) {
  const log = openSync(join(logDir, `${name}.log`), "w");
  const child = spawn("uv", ["run", ...args], {
    cwd: REPO,
    env: { ...process.env, ...env },
    stdio: ["ignore", log, log],
    detached: true,
  });
  children.push(child);
  return child;
}

async function waitFor(url, what) {
  for (let i = 0; i < 120; i++) {
    try {
      if ((await fetch(url)).ok) return;
    } catch {
      // not up yet
    }
    await new Promise((r) => setTimeout(r, 500));
  }
  throw new Error(`${what} did not start (${url}); see the logs in ${RESULTS}`);
}

function serverEnv(name, ownPort, peer, peerPort, data) {
  return {
    DEMO_HOST: "127.0.0.1",
    DEMO_PORT: String(ownPort),
    DEMO_BRAND: name === "eng" ? "Engineering" : "Sales",
    FCS_SERVER_NAME: `${name}.localhost`,
    FCS_PUBLIC_BASEURL: `http://localhost:${ownPort}/chat`,
    FCS_DATABASE_URL: `sqlite+aiosqlite:///${data}/fcs.db`,
    FCS_MEDIA__STORE_PATH: `${data}/media`,
    FCS_SIGNING_KEY_PATH: `${data}/signing.key`,
    FCS_FEDERATION__MODE: "allowlist",
    FCS_FEDERATION__ALLOWLIST: JSON.stringify([`${peer}.localhost`]),
    FCS_FEDERATION__SERVERS: JSON.stringify({ [`${peer}.localhost`]: `http://localhost:${peerPort}` }),
    FCS_AUTH__GITLAB__ISSUER: `http://localhost:${OIDC_PORT}`,
    FCS_AUTH__GITLAB__CLIENT_ID: "fcs",
    FCS_AUTH__GITLAB__CLIENT_SECRET: "secret",
    FCS_AUTH__GITLAB__ALLOWED_GROUPS: JSON.stringify([name]),
    FCS_AUTH__GITLAB__ADMIN_GROUPS: JSON.stringify([name === "eng" ? "eng/chat-admins" : "sales"]),
    FCS_AUTH__SSO_REDIRECT_ALLOWLIST: JSON.stringify([`http://localhost:${ownPort}/*`]),
    // The temporary-user sign-in (local development) is tested on eng.
    FCS_AUTH__DEV_LOGIN: name === "eng" ? "true" : "false",
    // So is password sign-in, with open sign-up.
    FCS_AUTH__PASSWORD_LOGIN: name === "eng" ? "true" : "false",
    FCS_AUTH__REGISTRATION: "open",
    DEMO_WEB_DIR: CLIENT_DIST,
  };
}

export async function startServers() {
  mkdirSync(RESULTS, { recursive: true });
  const data = mkdtempSync(join(tmpdir(), "fcs-browser-"));
  for (const name of ["eng", "sales"]) mkdirSync(join(data, name));
  start("mock-gitlab", ["fcs", "mock-oidc", "--port", String(OIDC_PORT), "--issuer", `http://localhost:${OIDC_PORT}`], {}, RESULTS);
  start("eng", ["python", "examples/demo/server.py"], serverEnv("eng", ENG_PORT, "sales", SALES_PORT, join(data, "eng")), RESULTS);
  start("sales", ["python", "examples/demo/server.py"], serverEnv("sales", SALES_PORT, "eng", ENG_PORT, join(data, "sales")), RESULTS);
  await waitFor(`http://localhost:${OIDC_PORT}/.well-known/openid-configuration`, "mock GitLab");
  await waitFor(`http://localhost:${ENG_PORT}/config.json`, "eng.localhost");
  await waitFor(`http://localhost:${SALES_PORT}/config.json`, "sales.localhost");
  return { eng: `http://localhost:${ENG_PORT}`, sales: `http://localhost:${SALES_PORT}` };
}

function signal(child, sig) {
  try {
    process.kill(-child.pid, sig); // the whole group: uv and the server it runs
  } catch {
    // already gone
  }
}

/** Stop the servers and wait for them, so the ports are free for the next run. */
export async function stopServers() {
  const exited = children.map(
    (child) => child.exitCode !== null || child.signalCode !== null
      ? Promise.resolve()
      : new Promise((r) => child.once("exit", r)),
  );
  for (const child of children) signal(child, "SIGTERM");
  const timeout = new Promise((r) => setTimeout(r, 10000, "timeout"));
  if ((await Promise.race([Promise.all(exited), timeout])) === "timeout") {
    for (const child of children) signal(child, "SIGKILL");
  }
}

/** A browser session per user. Collects page errors and failed requests. */
export class Session {
  constructor(browser) {
    this.browser = browser;
    this.pages = [];
    this.errors = [];
  }

  async login(base, user, name) {
    const ctx = await this.browser.newContext({ viewport: { width: 1400, height: 860 } });
    const page = await ctx.newPage();
    page.on("pageerror", (e) => this.errors.push(`${user}: ${e.message}`));
    page.on("response", (r) => {
      // Every client probes the admin API once to decide whether to show the
      // admin link: a 403 there is expected.
      if (r.status() >= 400 && !(r.status() === 403 && r.url().includes("/_fcs/admin/"))) {
        this.errors.push(`${user}: HTTP ${r.status()} ${r.request().method()} ${r.url()}`);
      }
    });
    await page.goto(base);
    await page.getByRole("button", { name: "Sign in with GitLab" }).click();
    await page.getByRole("link", { name: new RegExp(name) }).click();
    await page.getByText("Rooms", { exact: true }).waitFor({ timeout: 20000 });
    this.pages.push({ user, page });
    return page;
  }

  async screenshot(page, name) {
    if (process.env.SCREENSHOTS) await page.screenshot({ path: join(RESULTS, `${name}.png`) });
  }

  async failureScreenshots(prefix) {
    for (const { user, page } of this.pages) {
      await page.screenshot({ path: join(RESULTS, `${prefix}-${user}.png`) }).catch(() => {});
    }
  }

  async close() {
    for (const { page } of this.pages) await page.context().close().catch(() => {});
  }
}

export const composerOf = (page) => page.getByPlaceholder(/^Message [#@]/);

/** A real PNG (a gradient), so the browser can decode and measure it. */
export function makePng(w, h) {
  const table = Array.from({ length: 256 }, (_, n) => {
    let c = n;
    for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
    return c >>> 0;
  });
  const crc = (buf) => {
    let c = 0xffffffff;
    for (const b of buf) c = table[(c ^ b) & 0xff] ^ (c >>> 8);
    return (c ^ 0xffffffff) >>> 0;
  };
  const chunk = (type, data) => {
    const len = Buffer.alloc(4);
    len.writeUInt32BE(data.length);
    const body = Buffer.concat([Buffer.from(type), data]);
    const sum = Buffer.alloc(4);
    sum.writeUInt32BE(crc(body));
    return Buffer.concat([len, body, sum]);
  };
  const header = Buffer.alloc(13);
  header.writeUInt32BE(w, 0);
  header.writeUInt32BE(h, 4);
  header[8] = 8; // bit depth
  header[9] = 2; // RGB
  const rows = [];
  for (let y = 0; y < h; y++) {
    rows.push(0);
    for (let x = 0; x < w; x++) rows.push((x * 4) & 255, (y * 5) & 255, 200);
  }
  return Buffer.concat([
    Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]),
    chunk("IHDR", header),
    chunk("IDAT", zlib.deflateSync(Buffer.from(rows))),
    chunk("IEND", Buffer.alloc(0)),
  ]);
}
