// Two servers: a room on eng.localhost with a member from sales.localhost, history
// from before the join (backfill), messages and reactions both ways, and an agent
// on one server answering a user on the other.
import { composerOf, makePng } from "./harness.mjs";

export async function federation(s, { eng, sales }) {
  const carol = await s.login(sales, "carol", "Carol Chen");
  const alice = await s.login(eng, "alice", "Alice Anders");

  // Alice invites carol by her full Matrix ID.
  await alice.getByRole("button", { name: "Create a room" }).first().click();
  await alice.getByLabel("Name").fill("Deal desk");
  await alice.getByLabel("Topic").fill("Engineering and sales, across two servers");
  await alice.getByPlaceholder("Search by name, or enter @user:server").fill("@carol:sales.localhost");
  await alice.getByRole("button", { name: /@carol:sales.localhost/ }).click();
  await alice.getByRole("button", { name: "Create", exact: true }).click();
  await alice.getByRole("heading", { name: "Deal desk" }).waitFor();
  const aliceComposer = composerOf(alice);
  await aliceComposer.fill("Hi Carol, this room lives on eng.localhost.");
  await aliceComposer.press("Enter");

  // The invite crosses over; after joining, carol sees the earlier message.
  await carol.getByRole("button", { name: "Accept" }).click({ timeout: 30000 });
  await carol.getByRole("heading", { name: "Deal desk" }).waitFor({ timeout: 30000 });
  await carol.getByText("Hi Carol, this room lives on eng.localhost.").waitFor({ timeout: 30000 });
  await carol.getByText("⇄ 2 servers").waitFor();
  const carolComposer = composerOf(carol);
  await carolComposer.fill("Hello from sales.localhost!");
  await carolComposer.press("Enter");
  await alice.getByText("Hello from sales.localhost!").waitFor({ timeout: 30000 });

  const msg = alice.locator("article", { hasText: "Hello from sales.localhost!" });
  await msg.hover();
  await msg.getByTitle("React").click();
  await msg.getByRole("button", { name: "🎉" }).click();
  await carol.locator("article", { hasText: "Hello from sales.localhost!" }).getByRole("button", { name: /🎉/ }).waitFor({ timeout: 30000 });

  // Images both ways: each server fetches the other's upload over federation.
  await alice.locator("input[type=file]").first().setInputFiles({ name: "eng-chart.png", mimeType: "image/png", buffer: makePng(80, 40) });
  await carol.waitForFunction(() => document.querySelector("article img[alt='eng-chart.png']")?.naturalWidth === 80, null, { timeout: 30000 });
  await carol.locator("input[type=file]").first().setInputFiles({ name: "sales-chart.png", mimeType: "image/png", buffer: makePng(30, 60) });
  await alice.waitForFunction(() => document.querySelector("article img[alt='sales-chart.png']")?.naturalHeight === 60, null, { timeout: 30000 });
  await s.screenshot(carol, "10a-federation-images");

  // Carol adds her server's helpdesk agent; it answers alice, who is on eng.
  await carol.getByRole("button", { name: "Members" }).click();
  await carol.locator(".add-agents button", { hasText: "Helpdesk" }).click();
  await alice.getByText(/Helpdesk joined/).waitFor({ timeout: 30000 });
  await aliceComposer.fill("!help what time is it?");
  await aliceComposer.press("Enter");
  await alice.locator("article", { hasText: "!help what time is it?" }).getByRole("button", { name: /1 reply/ }).click({ timeout: 30000 });
  await alice.getByText(/UTC on/).first().waitFor({ timeout: 30000 });
  await s.screenshot(alice, "10-federation-eng");
  await s.screenshot(carol, "11-federation-sales");

  // eng's admin console lists sales as a healthy destination.
  const admin = await s.login(eng, "admin", "Chat Admin");
  await admin.getByText("Server admin").click();
  await admin.getByRole("button", { name: "Federation", exact: true }).click();
  await admin.locator("tr", { hasText: "sales.localhost" }).getByText("ok").waitFor({ timeout: 15000 });
  await s.screenshot(admin, "12-admin-federation");

  // eng keeps a copy of carol's image; the admin sees it under "From other servers".
  await admin.getByRole("button", { name: "Media", exact: true }).click();
  await admin.getByRole("tab", { name: "From other servers" }).click();
  const copy = admin.locator("tr", { hasText: "sales-chart.png" });
  await copy.getByText("sales.localhost", { exact: true }).waitFor({ timeout: 15000 });
  await copy.getByRole("button", { name: "Quarantine" }).click();
  await copy.getByText("quarantined", { exact: true }).waitFor();
  await s.screenshot(admin, "13-admin-remote-media");
}
