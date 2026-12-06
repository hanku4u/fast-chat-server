// Editing documents (artifacts): one person at a time. Alice edits while Bob sees
// that she is (and can't start); her save is version 2, which Bob's panel follows.
// Then Bob edits while a version 3 arrives: he's warned, and saves anyway (4).

/** Run in a page: the session's base URL and access token. */
const SESSION = `(() => {
  const [key, value] = Object.entries(localStorage).find(([k]) => k.startsWith("fcs.session:"));
  return { base: key.slice("fcs.session:".length), token: JSON.parse(value).accessToken };
})()`;

async function api(page, method, path, body) {
  return page.evaluate(
    async ({ SESSION, method, path, body }) => {
      const { base, token } = eval(SESSION);
      const res = await fetch(`${base}/_matrix/client/v3${path}`, {
        method,
        headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json" },
        body: body === undefined ? undefined : JSON.stringify(body),
      });
      return res.json();
    },
    { SESSION, method, path, body },
  );
}

/** Upload text and send it as a version of a document, as a client or agent would. */
async function sendVersion(page, roomId, text, artifact) {
  await page.evaluate(
    async ({ SESSION, roomId, text, artifact }) => {
      const { base, token } = eval(SESSION);
      const up = await fetch(`${base}/_matrix/media/v3/upload?filename=plan.md`, {
        method: "POST",
        headers: { Authorization: `Bearer ${token}`, "Content-Type": "text/markdown" },
        body: text,
      }).then((r) => r.json());
      await fetch(`${base}/_matrix/client/v3/rooms/${encodeURIComponent(roomId)}/send/m.room.message/v${artifact.version}`, {
        method: "PUT",
        headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json" },
        body: JSON.stringify({
          msgtype: "m.file",
          body: artifact.title,
          filename: "launch-plan.md",
          url: up.content_uri,
          info: { mimetype: "text/markdown", size: text.length },
          "fcs.artifact": artifact,
        }),
      });
    },
    { SESSION, roomId, text, artifact },
  );
}

export async function documents(s, { eng }) {
  const alice = await s.login(eng, "alice", "Alice Anders");
  const bob = await s.login(eng, "bob", "Bob Brown");
  const bobId = await bob.evaluate(() => JSON.parse(Object.entries(localStorage).find(([k]) => k.startsWith("fcs.session:"))[1]).userId);

  const { room_id: roomId } = await api(alice, "POST", "/createRoom", { name: "Launch docs", invite: [bobId] });
  await api(bob, "POST", `/rooms/${encodeURIComponent(roomId)}/join`, {});
  const meta = { id: "launchplan1", kind: "markdown", title: "Launch plan", version: 1 };
  await sendVersion(alice, roomId, "# Launch plan\n\n- book the venue\n", meta);

  const panelOf = async (page) => {
    await page.locator("aside .entry", { hasText: "Launch docs" }).click({ timeout: 15000 });
    await page.locator(".artifact-card", { hasText: "Launch plan" }).locator("button.open").click({ timeout: 15000 });
    const panel = page.locator(".artifact-panel");
    await panel.locator(".md li", { hasText: "book the venue" }).waitFor();
    return panel;
  };
  const alicePanel = await panelOf(alice);
  const bobPanel = await panelOf(bob);

  // The panel's left edge resizes it (remembered); a double-click resets it.
  const widthOf = () => alicePanel.evaluate((el) => Math.round(el.getBoundingClientRect().width));
  const before = await widthOf();
  const handle = alicePanel.getByRole("separator", { name: "Resize document panel" });
  const box = await handle.boundingBox();
  await alice.mouse.move(box.x + box.width / 2, box.y + 200);
  await alice.mouse.down();
  await alice.mouse.move(box.x + box.width / 2 - 150, box.y + 200, { steps: 5 });
  await alice.mouse.up();
  const wider = await widthOf();
  if (Math.abs(wider - (before + 150)) > 4) throw new Error(`resized from ${before} to ${wider}, expected +150`);
  if (Number(await alice.evaluate(() => localStorage.getItem("fcs.artifactWidth"))) !== wider) {
    throw new Error("the width should be remembered");
  }
  await handle.focus();
  await alice.keyboard.press("ArrowRight");
  if ((await widthOf()) !== wider - 32) throw new Error("the right arrow should narrow it by 32px");
  await handle.dblclick();
  if (Math.abs((await widthOf()) - before) > 4) throw new Error("a double-click should reset the width");

  // Alice edits: Bob sees it, and can't start editing too.
  await alicePanel.getByRole("button", { name: "Edit" }).click();
  const text = alicePanel.getByLabel("Document text");
  await text.fill("# Launch plan\n\n- book the venue\n- send the invitations\n");
  await bobPanel.getByText("Alice Anders is editing this document.").waitFor({ timeout: 10000 });
  if (!(await bobPanel.getByRole("button", { name: "Edit" }).isDisabled())) throw new Error("Bob shouldn't edit while Alice does");
  await s.screenshot(alice, "23-document-editing");
  await s.screenshot(bob, "24-document-someone-editing");

  // Her save is version 2: both panels show it, and Bob may edit again.
  await alicePanel.getByRole("button", { name: "Save", exact: true }).click();
  await alice.getByText("Saved version 2.").waitFor();
  await alicePanel.locator(".md li", { hasText: "send the invitations" }).waitFor();
  await bobPanel.locator(".md li", { hasText: "send the invitations" }).waitFor({ timeout: 10000 });
  await bobPanel.locator("select").locator("option", { hasText: "2 (latest)" }).waitFor({ state: "attached" });
  await bobPanel.getByText("Alice Anders is editing this document.").waitFor({ state: "detached", timeout: 10000 });

  // Bob edits; meanwhile version 3 is saved (as an agent might): he's warned.
  await bobPanel.getByRole("button", { name: "Edit" }).click();
  await bobPanel.getByLabel("Document text").fill("# Launch plan\n\n- book the venue\n- order catering\n");
  await bobPanel.getByLabel("Title").fill("Launch plan (final)");
  await alicePanel.getByText("Bob Brown is editing this document.").waitFor({ timeout: 10000 });
  await sendVersion(alice, roomId, "# Launch plan\n\n- moved to May\n", { ...meta, version: 3 });
  await bobPanel.getByText("Alice Anders saved version 3 while you were editing.", { exact: false }).waitFor({ timeout: 10000 });
  await s.screenshot(bob, "25-document-changed-meanwhile");
  await bobPanel.getByRole("button", { name: "Save anyway" }).click();
  await bob.getByText("Saved version 4.").waitFor();
  await alicePanel.locator("h3", { hasText: "Launch plan (final)" }).waitFor({ timeout: 10000 });
  await alicePanel.locator(".md li", { hasText: "order catering" }).waitFor();
  await alicePanel.locator("select").locator("option", { hasText: "4 (latest)" }).waitFor({ state: "attached" });

  // Cancelling unsaved changes asks first; then others see nobody editing.
  await alicePanel.getByRole("button", { name: "Edit" }).click();
  await bobPanel.getByText("Alice Anders is editing this document.").waitFor({ timeout: 10000 });
  await alicePanel.getByLabel("Document text").fill("scratch that");
  alice.once("dialog", (dialog) => dialog.accept());
  await alicePanel.getByRole("button", { name: "Cancel" }).click();
  await alicePanel.locator(".md li", { hasText: "order catering" }).waitFor();
  await bobPanel.getByText("Alice Anders is editing this document.").waitFor({ state: "detached", timeout: 10000 });
}
