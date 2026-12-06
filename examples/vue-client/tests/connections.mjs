// Connections to company services: Tracker (eng) works with (a fake) Jira as the
// person who asks. Bob can't chat with it until he connects Jira in his profile;
// then it reads his issues and, once he approves, comments as him. In a group room
// only Bob can approve what it does as him; Alice, who hasn't connected, gets a
// hint and a notice with a button; the admin sees and removes Bob's connection.
import { composerOf, fakeJira } from "./harness.mjs";

export async function connections(s, { eng }) {
  // The wrong token below is refused on purpose.
  s.expectFailure(/PUT \S+\/_fcs\/v1\/account\/connections\/jira$/);
  const bob = await s.login(eng, "bob", "Bob Brown");

  // A direct chat with Tracker: no composer until Bob connects Jira.
  await bob.locator("aside a", { hasText: "Tracker" }).click();
  await bob.getByRole("heading", { name: "Tracker" }).waitFor({ timeout: 15000 });
  const gate = bob.locator(".connection-gate");
  await gate.getByText("works with Jira as you").waitFor({ timeout: 15000 });
  if (await composerOf(bob).count()) throw new Error("the composer should be hidden until Jira is connected");
  await s.screenshot(bob, "19-connection-gate");

  // Profile → Connections, opened at Jira: a wrong token is refused, then his own works.
  await gate.getByRole("button", { name: "Connect Jira" }).click();
  const dialog = bob.getByRole("dialog");
  await dialog.getByRole("heading", { name: "Connections" }).waitFor();
  const token = dialog.getByLabel("Personal access token");
  await token.fill("not-a-real-token-0000");
  await dialog.getByRole("button", { name: "Connect", exact: true }).click();
  await dialog.getByRole("alert").waitFor({ timeout: 15000 });
  await token.fill("bob-jira-token-2468");
  await dialog.getByRole("button", { name: "Connect", exact: true }).click();
  await dialog.getByText(/Connected as\s+Bob Brown \(bob\), token ending in 2468/).waitFor({ timeout: 15000 });
  await dialog.getByText("Used by Tracker").waitFor();
  await s.screenshot(bob, "20-connections-settings");
  await dialog.getByRole("button", { name: "Close", exact: true }).click();

  // Now Tracker reads his issues, with his token.
  const composer = composerOf(bob);
  await composer.waitFor({ timeout: 15000 });
  await composer.fill("show my issues");
  await composer.press("Enter");
  await bob.getByText("OPS-7: Roll out the new build (bob)").waitFor({ timeout: 20000 });
  const searches = fakeJira.requests.filter((r) => r.path === "/rest/api/2/search");
  if (!searches.length || searches.some((r) => r.auth !== "Bearer bob-jira-token-2468")) {
    throw new Error(`Tracker should use Bob's token: ${JSON.stringify(searches)}`);
  }

  // Commenting acts as Bob: he approves it himself.
  await composer.fill("comment on OPS-7: deploying now");
  await composer.press("Enter");
  const card = bob.locator(".approval").last();
  await card.getByText("It acts as you, so only you can approve.").waitFor({ timeout: 20000 });
  await s.screenshot(bob, "21-connection-approval");
  await card.getByRole("button", { name: /Approve/ }).click();
  await bob.getByText("Commented on OPS-7 as Bob Brown (bob).").waitFor({ timeout: 20000 });
  if (!fakeJira.comments.some((c) => c.by === "bob" && c.key === "OPS-7" && c.body === "deploying now")) {
    throw new Error(`the comment should be Bob's: ${JSON.stringify(fakeJira.comments)}`);
  }

  // A group room: Alice (the room's admin) can't approve what Tracker does as Bob.
  const alice = await s.login(eng, "alice", "Alice Anders");
  await alice.getByRole("button", { name: "Create a room" }).first().click();
  await alice.getByLabel("Name").fill("Release desk");
  const picker = alice.getByPlaceholder("Search by name, or enter @user:server");
  await picker.fill("tracker");
  await alice.getByRole("button", { name: /Tracker/ }).click();
  await picker.fill("bob");
  await alice.getByRole("button", { name: /Bob Brown/ }).click();
  await alice.getByRole("button", { name: "Create", exact: true }).click();
  await alice.getByRole("heading", { name: "Release desk" }).waitFor();
  // She hasn't connected Jira: a hint, and a notice with a button when she asks.
  const hint = alice.locator(".connection-hint");
  await hint.getByText("won't answer you until you connect it").waitFor({ timeout: 15000 });
  await composerOf(alice).fill("Tracker, show my issues");
  await composerOf(alice).press("Enter");
  const notice = alice.locator("article", { hasText: "works with Jira as you. Connect your account" });
  await notice.getByRole("button", { name: "Connect Jira" }).waitFor({ timeout: 20000 });
  await s.screenshot(alice, "22-connection-notice");

  await bob.locator(".invite", { hasText: "Release desk" }).getByRole("button", { name: "Accept" }).click({ timeout: 15000 });
  await bob.getByRole("heading", { name: "Release desk" }).waitFor();
  await composerOf(bob).fill("Tracker, comment on OPS-9: certificates rotated");
  await composerOf(bob).press("Enter");
  // In a group room the request is in a thread under Bob's message.
  const openThread = async (page) => {
    await page.locator("article", { hasText: "comment on OPS-9" }).getByRole("button", { name: /repl/ }).click({ timeout: 20000 });
  };
  await openThread(alice);
  const aliceCard = alice.locator(".approval", { hasText: "OPS-9" });
  await aliceCard.getByText("Only Bob Brown can approve: it acts as them.").waitFor({ timeout: 20000 });
  if (await aliceCard.getByRole("button", { name: /Approve/ }).isEnabled()) {
    throw new Error("only Bob should be able to approve");
  }
  await s.screenshot(alice, "23-connection-approval-others");
  await openThread(bob);
  await bob.locator(".approval", { hasText: "OPS-9" }).getByRole("button", { name: /Approve/ }).click();
  await alice.getByText("Commented on OPS-9 as Bob Brown (bob).").first().waitFor({ timeout: 20000 });

  // The notice's button opens Alice's profile at Jira.
  await notice.getByRole("button", { name: "Connect Jira" }).click();
  await alice.getByRole("dialog").getByLabel("Personal access token").waitFor();
  await alice.getByRole("dialog").getByRole("button", { name: "Close", exact: true }).click();

  // The admin sees who connected (never the token) and removes Bob's connection.
  const admin = await s.login(eng, "admin", "Chat Admin");
  await admin.getByText("Server admin").click();
  await admin.getByText("Jira: 1 person connected").waitFor();
  await admin.getByRole("button", { name: "Users", exact: true }).click();
  await admin.getByRole("button", { name: "Bob Brown" }).click();
  const details = admin.locator("tr.details");
  await details.getByText("Jira · Bob Brown (bob)").waitFor();
  if (await details.getByText("2468").count()) throw new Error("the admin must not see the token");
  await s.screenshot(admin, "24-admin-connections");
  admin.once("dialog", (d) => d.accept());
  await details.getByRole("button", { name: "Remove" }).click();
  await details.getByText("Jira · Bob Brown (bob)").waitFor({ state: "detached" });

  // Bob is back to the gate in his chat with Tracker once his client knows.
  await bob.reload();
  await bob.locator("aside a", { hasText: "Tracker" }).first().click();
  await bob.locator(".connection-gate").waitFor({ timeout: 20000 });
}
