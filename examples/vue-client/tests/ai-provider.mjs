// Agents on people's own AI providers: Writer (eng) won't talk to Bob until he
// sets up a provider, then answers on Bob's model and key; Alice, without one,
// gets a notice in a group room; the admin sees and removes Bob's provider.
import { composerOf, fakeLlm, LLM_BASE_URL } from "./harness.mjs";

export async function aiProvider(s, { eng }) {
  const bob = await s.login(eng, "bob", "Bob Brown");

  // A direct chat with Writer: no composer until Bob sets up a provider.
  await bob.locator("aside a", { hasText: "Writer" }).click();
  await bob.getByRole("heading", { name: "Writer" }).waitFor({ timeout: 15000 });
  const gate = bob.locator(".provider-gate");
  await gate.getByText("runs on your own AI provider").waitFor({ timeout: 15000 });
  if (await composerOf(bob).count()) throw new Error("the composer should be hidden until a provider is set up");
  await s.screenshot(bob, "14-ai-provider-gate");

  // Profile → AI provider: a self-hosted server, its models, then save.
  await gate.getByRole("button", { name: "Set up AI provider" }).click();
  const dialog = bob.getByRole("dialog");
  await dialog.getByRole("heading", { name: "AI provider" }).waitFor();
  await dialog.getByLabel("Provider").selectOption("openai_compatible");
  await dialog.getByLabel("Server", { exact: true }).selectOption(LLM_BASE_URL);
  await dialog.getByLabel(/API key/).fill("fake-key-4321");
  await dialog.getByRole("button", { name: "Check and list models" }).click();
  await dialog.getByText("Connected: 2 models available.").waitFor({ timeout: 15000 });
  // The listed models are a drop-down: all of them, the first chosen.
  const modelSelect = dialog.getByLabel("Model", { exact: true });
  if ((await modelSelect.inputValue()) !== "fake-large") throw new Error("the first model should be chosen");
  const listed = await modelSelect.locator("option").allTextContents();
  if (listed.length !== 3 || !listed.includes("fake-small")) throw new Error(`models listed: ${listed}`);
  await modelSelect.selectOption("fake-small");
  await modelSelect.selectOption("fake-large");
  await dialog.getByRole("button", { name: "Save AI provider" }).click();
  await dialog.getByText(/Agents answer you with fake-large on 127\.0\.0\.1:\d+, key ending in 4321/).waitFor();
  await s.screenshot(bob, "15-ai-provider-settings");
  await dialog.getByRole("button", { name: "Close", exact: true }).click();

  // Now Writer answers, on Bob's model and key.
  const composer = composerOf(bob);
  await composer.fill("draft a short status update");
  await composer.press("Enter");
  const answer = bob.locator("article", { hasText: "fake-large here. You asked: draft a short status update" });
  await answer.waitFor({ timeout: 20000 });
  await answer.getByText("agent · fake-large").waitFor();
  const chats = fakeLlm.requests.filter((r) => r.path === "chat");
  if (!chats.length || chats.some((r) => r.auth !== "Bearer fake-key-4321" || r.model !== "fake-large")) {
    throw new Error(`Writer should run on Bob's model and key: ${JSON.stringify(chats)}`);
  }
  await s.screenshot(bob, "16-ai-provider-answer");

  // Alice has no provider: a hint in a group room with Writer, and a notice
  // with a button when she asks it something.
  const alice = await s.login(eng, "alice", "Alice Anders");
  await alice.getByRole("button", { name: "Create a room" }).first().click();
  await alice.getByLabel("Name").fill("Writing desk");
  await alice.getByPlaceholder("Search by name, or enter @user:server").fill("writer");
  await alice.getByRole("button", { name: /Writer/ }).click();
  await alice.getByRole("button", { name: "Create", exact: true }).click();
  await alice.getByRole("heading", { name: "Writing desk" }).waitFor();
  await alice.locator(".provider-hint").getByText("won't answer you until you set one up").waitFor({ timeout: 15000 });
  await composerOf(alice).fill("Writer, can you help?");
  await composerOf(alice).press("Enter");
  const notice = alice.locator("article", { hasText: "runs on your own AI provider. Set one up" });
  await notice.getByRole("button", { name: "Set up AI provider" }).waitFor({ timeout: 20000 });
  await s.screenshot(alice, "17-ai-provider-notice");
  await notice.getByRole("button", { name: "Set up AI provider" }).click();
  await alice.getByRole("dialog").getByRole("heading", { name: "AI provider" }).waitFor();
  await alice.getByRole("dialog").getByRole("button", { name: "Close", exact: true }).click();

  // The admin sees Bob's provider (never the key) and removes it.
  const admin = await s.login(eng, "admin", "Chat Admin");
  await admin.getByText("Server admin").click();
  await admin.getByText("people with their own AI provider").waitFor();
  await admin.getByRole("button", { name: "Users", exact: true }).click();
  await admin.getByRole("button", { name: "Bob Brown" }).click();
  const details = admin.locator("tr.details");
  await details.getByText("Self-hosted (OpenAI-compatible) · fake-large").waitFor();
  if (await details.getByText("4321").count()) throw new Error("the admin must not see the key");
  await s.screenshot(admin, "18-admin-ai-provider");
  admin.once("dialog", (d) => d.accept());
  await details.getByRole("button", { name: "Remove key" }).click();
  await details.getByText("None").last().waitFor();

  // Bob is back to the gate once his client knows.
  await bob.reload();
  await bob.locator(".provider-gate").waitFor({ timeout: 20000 });
}
